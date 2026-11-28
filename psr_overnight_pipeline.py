"""Durable overnight coordinator with role-homogeneous MAP and bounded case deltas."""
import argparse
import copy
from contextlib import contextmanager
import itertools
import json
from pathlib import Path
import re
import sys
import time
import psr_overnight as core
import psr_overnight_ledger as ledger_ops
from psr_overnight_native import NativeGemmaClient

FILES=('psr_overnight_pipeline.py','psr_overnight_ledger.py','psr_overnight_native.py',
       'psr_overnight_prompts.py','psr_overnight_report.py')
ENGINE='overnight-delta-native-v1'

@contextmanager
def bindings():
    original_client,original_hashes,original_chunks=core.OvernightClient,core.code_hashes,core.session_chunks
    def hashes():
        root=Path(__file__).parent
        return {**original_hashes(),**{n:core.sha((root/n).read_bytes()) for n in FILES}}
    def chunks(conn,sid,max_id,limit):
        out=[]
        for chunk in original_chunks(conn,sid,max_id,limit):
            for role in dict.fromkeys(e['role'] for e in chunk):
                group=[e for e in chunk if e['role']==role]
                out.extend(group[i:i+4] for i in range(0,len(group),4))
        return out
    core.OvernightClient,core.code_hashes,core.session_chunks=NativeGemmaClient,hashes,chunks
    try:yield
    finally:core.OvernightClient,core.code_hashes,core.session_chunks=original_client,original_hashes,original_chunks


def plan(db,work,since,until,max_calls,model='gemma4-4b:latest',port=11435,num_gpu=99,chunk_bytes=11000,exclude_session=None):
    with bindings():
        p=core.plan(db,work,since,until,max_calls=None,model=model,port=port,
                    num_gpu=num_gpu,chunk_bytes=chunk_bytes,exclude_session=exclude_session)
        chosen=[];excluded=p['scope']['excluded_sessions'];used=0
        for session in p['sessions']:
            count=len(session['chunks'])
            reason=('auxiliary_background_actor' if session['session_id'].startswith('bg_') else
                    'measured_time_budget' if used+count>max_calls else None)
            if reason:excluded.append({'session_id':session['session_id'],'events':session['events'],'reason':reason})
            else:chosen.append(session);used+=count
        p['sessions']=chosen;p['engine']=ENGINE;p['source_sha256']=core.sha(chosen)
        scope=p['scope'];scope.update(selected_sessions=len(chosen),selected_events=sum(s['events'] for s in chosen),
             selected_chunks=used,max_calls=max_calls,excluded_sessions=excluded,
             selection_policy='recent whole closed human Telegram sessions; bg_ auxiliary actors excluded; measured time budget',
             map_partition='role-homogeneous, <=4 parts, full UTF-8 source coverage')
        times=[e['timestamp'] for s in chosen for ch in s['chunks'] for e in ch['parts'] if isinstance(e.get('timestamp'),(int,float))]
        scope['selected_user_messages']=sum(1 for s in chosen for ch in s['chunks'] for e in ch['parts'] if e['role']=='user' and e['event_id'].split(':')[-1].split('/')[0]=='1')
        scope['actual_start_epoch']=min(times) if times else None;scope['actual_end_epoch']=max(times) if times else None
        core.atomic(Path(work)/'plan.json',p)
        return p


def load(work):
    p=core.read_json(Path(work)/'plan.json');cp=core.read_json(Path(work)/'checkpoint.json')
    core.require(p.get('engine')==ENGINE,'engine_changed')
    core.require(p['code_hashes']==core.code_hashes(),'code_hash_changed')
    core.require(p['source_sha256']==core.sha(p['sessions']),'plan_hash_changed')
    return p,cp,core.load_chunks(p)


def validate_map(payload,events):
    core.require(type(payload) is dict and set(payload)=={'observations'})
    values=payload['observations'];core.require(type(values) is list and 1<=len(values)<=8)
    roles={e['event_id']:e['role'] for e in events};seen=set()
    for obs in values:
        core.require(type(obs) is dict and set(obs)=={'kind','summary','refs'})
        core.require(obs['kind'] in core.KINDS and core.text_ok(obs['summary']))
        refs=core.valid_refs(obs['refs'],roles,nonempty=True);seen.update(refs)
        actual={roles[r] for r in refs}
        if obs['kind'] in ('request','confirmation','correction'):core.require(actual=={'user'},'map_user_role_invalid')
        if obs['kind']=='intervention':core.require(actual<={'assistant','tool'},'map_intervention_role_invalid')
        if obs['kind']=='evidence':core.require(actual=={'tool'},'map_evidence_role_invalid')
        for event in events:
            source=event['text'];summary=obs['summary']
            if len(source)>=180:
                core.require(not any(source[i:i+180] in summary for i in range(len(source)-179)),'raw_echo_rejected')
    core.require(seen==set(roles),'map_uninterpreted_parts')
    return payload


def safe_error(exc):
    text=str(exc)
    return text if re.fullmatch(r'[a-zA-Z0-9_]{1,90}',text) else type(exc).__name__


def invoke(work,cp,key,request,client,deadline,validator,meta,recover,retry):
    row=cp['calls'].get(key)
    if row and row['status']=='ok':
        core.require(core.sha(row['payload'])==row['payload_sha256'],'payload_hash_changed')
        return validator(copy.deepcopy(row['payload']))
    attempts=row.get('attempts',[]) if row else []
    if row and row['status']=='started' and not recover:return None
    if row and row['status']=='error' and not retry:return None
    if len(attempts)>=3:return None
    while len(attempts)<3:
        if time.time()+getattr(client,'timeout',180)+5>=deadline:return None
        sent=copy.deepcopy(request)
        if attempts and attempts[-1].get('error'):
            sent['repair_validation_error']=attempts[-1]['error']
            sent['repair_instruction']='Correct the invalid output. Use each required ID exactly once if possible; respect actor roles. Return no invented facts.'
        item={'started_at':time.time(),'request_sha256':core.sha(sent),'status':'started'}
        if row and row.get('status')=='started':item['recovery_policy']='local_tool_free_at_least_once_explicit'
        attempts.append(item);row={'status':'started','attempts':attempts,'meta':meta}
        cp['calls'][key]=row;core.atomic(Path(work)/'checkpoint.json',cp)
        try:
            result=client.infer(sent);payload=validator(result['payload'])
            item.update(status='ok',ended_at=time.time(),elapsed_seconds=result.get('elapsed_seconds'),
                        generated_tokens=result.get('generated_tokens'),profile=client.profile())
            row.update(status='ok',payload=payload,payload_sha256=core.sha(payload))
            core.atomic(Path(work)/'checkpoint.json',cp)
            return payload
        except Exception as exc:
            item.update(status='error',ended_at=time.time(),error=safe_error(exc));row['status']='error'
            core.atomic(Path(work)/'checkpoint.json',cp)
    return None


def ordered_observations(values):
    def key(obs):
        return min((int(r.split(':')[0]),int(r.split(':')[-1].split('/')[0])) for r in obs['refs'])
    return sorted(values,key=key)


def synthesize(work,p,cp,client,deadline,recover,retry):
    all_roles={e['event_id']:e['role'] for s in p['sessions'] for ch in s['chunks'] for e in ch['parts']}
    order=0
    for session in p['sessions']:
        sid=session['session_id'];ledger={'cases':[],'pending_refs':[]};observations=[]
        if any(cp['calls'].get('map:'+ch['chunk_id'],{}).get('status')!='ok' for ch in session['chunks']):continue
        for ch in session['chunks']:observations.extend(cp['calls']['map:'+ch['chunk_id']]['payload']['observations'])
        observations=ordered_observations(observations)
        frames=core.batches(observations,limit=4800)
        for index,batch in enumerate(frames):
            prepared=ledger_ops.prepare(batch,ledger,all_roles)
            request={'stage':'synthesis','phase':'window','session_id':sid,'observations':batch,**prepared}
            key=f'synth:{sid}:{index}'
            context_ids={c['case_id'] for c in prepared['ledger']['cases']}
            meta={'sid':sid,'phase':'window','order':order,'index':index,'roles':prepared['reference_roles'],
                  'required_refs':prepared['required_refs'],'request_refs':prepared['request_refs'],
                  'context_ids':sorted(context_ids)}
            validator=lambda value,pr=prepared:ledger_ops.validate(value,pr['reference_roles'],pr['required_refs'],pr['request_refs'])
            value=invoke(work,cp,key,request,client,deadline,validator,meta,recover,retry)
            if value is None:break
            ledger=ledger_ops.merge(ledger,value,context_ids,index);order+=1
        else:
            # Bounded continuity review. All earlier case records remain immutable in the journal.
            prepared=ledger_ops.prepare([],ledger,all_roles,'consolidate')
            index_groups=core.batches(prepared['case_index'],limit=5000) or [[]]
            for j,group in enumerate(index_groups):
                bounded=copy.deepcopy(prepared);bounded['case_index']=group
                allowed={r for c in bounded['ledger']['cases'] for f in ledger_ops.REF_FIELDS for r in c[f]}
                allowed.update(r for c in group for r in c['problem_event_ids'])
                bounded['reference_roles']={r:all_roles[r] for r in allowed}
                request={'stage':'synthesis','phase':'consolidate','session_id':sid,'observations':[],**bounded}
                key=f'consolidate:{sid}:{j}'
                context_ids={c['case_id'] for c in bounded['ledger']['cases']}
                meta={'sid':sid,'phase':'consolidate','order':order,'index':len(frames)+j,
                      'roles':bounded['reference_roles'],'required_refs':[],'request_refs':[],
                      'context_ids':sorted(context_ids)}
                invoke(work,cp,key,request,client,deadline,
                     lambda value,pr=bounded:ledger_ops.validate(value,pr['reference_roles'],[]),meta,recover,retry)
                order+=1


def build_report(work,p,cp,chunks):
    refs={e['event_id']:{k:v for k,v in e.items() if k!='text'} for events in chunks.values() for e in events}
    observations=[];map_done=0;all_cases=[];pending=[];synth_done=0;synth_total=0
    for session in p['sessions']:
        sid=session['session_id'];ledger={'cases':[],'pending_refs':[]};session_obs=[];all_maps=True
        for ch in session['chunks']:
            row=cp['calls'].get('map:'+ch['chunk_id'],{})
            if row.get('status')!='ok':all_maps=False;continue
            core.require(core.sha(row['payload'])==row['payload_sha256'],'payload_hash_changed')
            value=validate_map(row['payload'],chunks[ch['chunk_id']]);map_done+=1
            observations.extend(value['observations']);session_obs.extend(value['observations'])
        session_obs=ordered_observations(session_obs)
        if all_maps:synth_total+=len(core.batches(session_obs,limit=4800))
        else:synth_total+=1
        rows=sorted((r for k,r in cp['calls'].items() if k.startswith(('synth:','consolidate:')) and r.get('meta',{}).get('sid')==sid and r['status']=='ok'),key=lambda r:r['meta']['order'])
        for row in rows:
            core.require(core.sha(row['payload'])==row['payload_sha256'],'payload_hash_changed')
            meta=row['meta'];core.require(all(r in refs and refs[r]['role']==role for r,role in meta['roles'].items()),'reference_role_changed')
            value=ledger_ops.validate(row['payload'],meta['roles'],meta['required_refs'],meta['request_refs'])
            if meta['phase']=='window':ledger=ledger_ops.merge(ledger,value,set(meta['context_ids']),meta['index'])
            # The final review cannot erase prior outcomes without new original evidence.
            synth_done+=1
        if all_maps:
            roles={r:v['role'] for r,v in refs.items()}
            idx=ledger_ops.prepare([],ledger,roles,'consolidate')['case_index']
            synth_total+=max(1,len(core.batches(idx,limit=5000)))
        for case in ledger['cases']:
            case['case_id']=sid+':'+case['case_id'];case['session_id']=sid
        all_cases.extend(ledger['cases']);pending.extend(ledger['pending_refs'])
    historical=[];errors=[]
    for key,row in cp['calls'].items():
        for attempt in row.get('attempts',[]):
            if attempt['status']!='ok':historical.append({'call':key,**attempt})
        if row['status']!='ok':errors.append({'call':key,'status':row['status'],'error':row.get('attempts',[{}])[-1].get('error')})
    selected=p['scope']['selected_chunks'];complete=bool(selected and map_done==selected and synth_done==synth_total and not errors)
    report={'version':ENGINE,'generated_at':time.time(),'scope':p['scope'],'coverage':{
        'map_total':selected,'map_done':map_done,'synthesis_total':synth_total,'synthesis_done':synth_done,'complete':complete},
        'cases':all_cases,'observations':observations,'pending_refs':sorted(set(pending)),
        'references':refs,'errors':errors,'historical_failed_attempts':historical,
        'validation':{'structural':'validated','citations':'validated_against_frozen_original_roles',
          'source_integrity_verified':True,'semantic_review':'local_model_provisional',
          'reconciliation':'bounded incremental case deltas; no global uniqueness claim'},
        'provenance':{'source_sha256':p['source_sha256'],'code_hashes':p['code_hashes'],'profile':p['profile'],
          'raw_content_copied':False,'original_database_mode':'read_only','engine':ENGINE}}
    core.atomic(Path(work)/'report.json',report)
    from psr_overnight_report import render_html,report_markdown
    core.atomic(Path(work)/'dashboard.html',render_html(report),text=True)
    core.atomic(Path(work)/'resumo.md',report_markdown(report),text=True)
    return report


def run(work,deadline,recover_uncertain=False,retry_errors=False,client=None):
    with bindings(),core.coordinator(work) as work:
        p,cp,chunks=load(work);profile=p['profile']
        client=client or NativeGemmaClient(profile['base_url'],profile['model'],profile.get('num_gpu',99))
        core.require(client.profile()==profile,'profile_changed');end=core.stamp(deadline)
        build_report(work,p,cp,chunks)
        for session in p['sessions']:
            for ch in session['chunks']:
                events=chunks[ch['chunk_id']];request={'stage':'map','events':events}
                invoke(work,cp,'map:'+ch['chunk_id'],request,client,end,
                    lambda value,events=events:validate_map(value,events),
                    {'sid':session['session_id'],'phase':'map'},recover_uncertain,retry_errors)
        synthesize(work,p,cp,client,end,recover_uncertain,retry_errors)
        # Re-read source before calling this coverage complete.
        chunks=core.load_chunks(p)
        return build_report(work,p,cp,chunks)


def report(work):
    with bindings(),core.coordinator(work) as work:
        p,cp,chunks=load(work)
        return build_report(work,p,cp,chunks)


def main(argv=None):
    parser=argparse.ArgumentParser();sub=parser.add_subparsers(dest='command',required=True)
    a=sub.add_parser('plan');a.add_argument('--db',required=True);a.add_argument('--work',required=True)
    a.add_argument('--since',required=True);a.add_argument('--until',required=True);a.add_argument('--max-calls',type=int,required=True)
    a.add_argument('--model',default='gemma4-4b:latest');a.add_argument('--port',type=int,default=11435);a.add_argument('--num-gpu',type=int,default=99);a.add_argument('--chunk-bytes',type=int,default=11000);a.add_argument('--exclude-session')
    a=sub.add_parser('run');a.add_argument('--work',required=True);a.add_argument('--deadline',required=True);a.add_argument('--recover-uncertain',action='store_true');a.add_argument('--retry-errors',action='store_true')
    a=sub.add_parser('report');a.add_argument('--work',required=True)
    args=vars(parser.parse_args(argv));command=args.pop('command')
    try:
        value=globals()[command](**args)
        print(json.dumps({'command':command,'scope':value.get('scope'),'coverage':value.get('coverage'),
                          'cases':len(value.get('cases',[])),'errors':len(value.get('errors',[]))},ensure_ascii=False),flush=True)
        return 0 if command=='plan' or value['coverage']['complete'] else 2
    except Exception as exc:
        print(json.dumps({'error':safe_error(exc)}),flush=True);return 2

if __name__=='__main__':raise SystemExit(main())
