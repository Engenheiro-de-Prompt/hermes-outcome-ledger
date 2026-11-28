"""PSR local pipeline. Experimental drafts, not independent outcome verification.

The external <work>.campaign.json is durable intent, not an export. An explicit
analyze invocation adopts a legacy checkpoint only after validating its frozen
source_accounting_v2 contract under the campaign lock; results are not replayed.
Losing BOTH marker and work is indistinguishable from a fresh campaign. Keep the
parent directory private: advisory locks do not defend against a hostile owner
concurrently replacing/unlinking directory components or the lock itself.
"""
import argparse
from contextlib import closing, contextmanager
import stat
import tempfile
import hashlib
import json
import os
from pathlib import Path
import sys
import time

from psr_model import OllamaClient, parse_json

OBJECTIVE = 'Organizar todo o histórico disponível de interações com o Hermes, desde o início disponível, em Problema/necessidade → Solução → Resultado com evidências.'


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()


def checked_path(path, *, directory=False):
    path=Path(path).absolute()
    if any(p.is_symlink() for p in (path,*path.parents)):
        raise ValueError('symlink_output_refused')
    path=path.resolve()
    if path.exists():
        info=path.stat()
        if directory:
            if not stat.S_ISDIR(info.st_mode): raise ValueError('invalid_output_directory')
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
            raise ValueError('unsafe_artifact_identity')
    return path


def safe_output(work):
    work=checked_path(work,directory=True)
    if Path(__file__).resolve().parent in (work,*work.parents):
        raise ValueError('private_outputs_outside_checkout_required')
    if work.is_dir():
        for p in work.iterdir(): checked_path(p)
    return work


def check_destination_source(db,work):
    # Compare both canonical names (including absent sidecars) and existing inodes.
    db=checked_path(db)
    sources=[checked_path(Path(str(db)+s)) for s in ('','-wal','-shm','-journal')]
    targets=[work,Path(str(work)+'.lock'),Path(str(work)+'.campaign.json')]
    if work.is_dir(): targets.extend(work.iterdir())
    identities={(p.stat().st_dev,p.stat().st_ino) for p in sources if p.exists()}
    for target in targets:
        target=checked_path(target,directory=target==work)
        if (target in sources or any(work in s.parents for s in sources)
                or (target.exists() and (target.stat().st_dev,target.stat().st_ino) in identities)):
            raise ValueError('source_output_collision')


def write_atomic(path, value):
    write_text_atomic(path,json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n')


def write_text_atomic(path,text):
    path=checked_path(path)
    if path.exists() and path.read_bytes()==text.encode('utf-8'):
        return  # adoption/resume leaves existing result artifacts untouched
    fd,name=tempfile.mkstemp(prefix='.'+path.name+'.',suffix='.tmp',dir=path.parent)
    tmp=Path(name)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            f.write(text);f.flush();os.fsync(f.fileno())
        checked_path(path)
        os.replace(tmp,path)
        fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try: os.fsync(fd)
        finally: os.close(fd)
    finally:
        if tmp.exists(): tmp.unlink()


def source_watermark(db):
    from psr_source import _snapshot
    with _snapshot(db) as conn:
        value=conn.execute('SELECT max(id) FROM messages').fetchone()[0]
    if value is not None and type(value) is not int:
        raise ValueError('integer_source_ids_required')
    return value or 0


def frozen_windows(db,session_ids,max_chars,watermark):
    from psr_source import iter_windows,_window
    with closing(iter_windows(db,session_ids=session_ids,max_events=24,max_chars=max_chars)) as windows:
        for w in windows:
            events=[e for e in w['events'] if int(e['event_id'])<=watermark]
            if events: yield _window(events)
            if any(int(e['event_id'])>watermark for e in w['events']): break


def plan(db,session_ids,max_chars,watermark):
    result=[]
    with closing(frozen_windows(db,session_ids,max_chars,watermark)) as windows:
        for w in windows:
            result.append({'window_id':w['window_id'],'session_ids':w['session_ids'],
                           'limitations':w['limitations'],'event_count':len(w['events']),
                           'event_refs':[{'event_id':e['event_id'],'session_id':e['session_id'],
                                          'content_sha256':e['content_sha256'],'part':e['part']} for e in w['events']]})
    return result


def materialize_window(db,meta,max_chars,watermark):
    """Read only the current window's referenced messages; close SQLite before use.

    References are frozen by plan(), not a live LIMIT/OFFSET. Project exactly as
    psr_source does, including tool_calls, parts, timestamps and full-text hashes.
    No corpus-sized raw cache or long-lived generator is retained.
    """
    from psr_source import _snapshot,_columns,_TIMESTAMP_SQL,_window
    refs=meta['event_refs']
    ids=list(dict.fromkeys(int(ref['event_id']) for ref in refs))
    if any(mid>watermark for mid in ids): raise ValueError('source_changed_during_run')
    events=[]
    with _snapshot(db) as conn:
        cols=_columns(conn,'messages')
        stamp=_TIMESTAMP_SQL if 'timestamp' in cols else 'NULL'
        tool='tool_name' if 'tool_name' in cols else 'NULL'
        calls='tool_calls' if 'tool_calls' in cols else 'NULL'
        for mid,sid,role,text,ts,name,tool_calls in conn.execute(
                f'SELECT id, session_id, role, content, {stamp}, {tool}, {calls} FROM messages '
                'WHERE id IN ('+','.join('?' for _ in ids)+') ORDER BY id',ids):
            if tool_calls is not None:
                try: structured=json.loads(tool_calls)
                except (ValueError,TypeError): structured=tool_calls
                text=json.dumps({'content':text,'tool_calls':structured},ensure_ascii=False,
                                sort_keys=True,separators=(',',':'))
            else: text='' if text is None else str(text)
            sha=hashlib.sha256(text.encode('utf-8')).hexdigest()
            total=max(1,(len(text)+max_chars-1)//max_chars)
            for ref in refs:
                if ref['event_id']!=str(mid): continue
                part=ref['part']
                events.append({'event_id':str(mid),'session_id':str(sid),'role':str(role),
                    'text':text[(part-1)*max_chars:part*max_chars],'timestamp':ts,'tool_name':name,
                    'content_sha256':sha,'part':part,'total_parts':total})
    if not events: raise ValueError('source_changed_during_run')
    window=_window(events)
    if window['window_id']!=meta['window_id']:
        raise ValueError('source_changed_during_run')
    return window


@contextmanager
def report_on_failure(work):
    try: yield
    except BaseException:
        # Only persisted, validated state is reported. Never replace the primary
        # exception (including KeyboardInterrupt) with a secondary report error.
        try: _report_only(work)
        except BaseException: pass
        raise


def account_payload(payload,events):
    # Inventory, not the LLM, owns completeness. Never invent a case association.
    from psr_report import validate_cases
    if type(payload) is not dict or set(payload)!= {'cases','unassigned_event_ids'}:
        raise ValueError('invalid_payload_fields')
    if type(payload['cases']) is not list or type(payload['unassigned_event_ids']) is not list:
        raise ValueError('invalid_reference_lists')
    cited=list(payload['unassigned_event_ids'])
    for case in payload['cases']:
        if type(case) is not dict: raise ValueError('invalid_case_fields')
        for key in ('problem_event_ids','solution_event_ids','result_event_ids'):
            if type(case.get(key)) is not list: raise ValueError('invalid_reference_lists')
            cited.extend(case[key])
    if any(type(value) is not str for value in cited): raise ValueError('invalid_reference_lists')
    seen=set(cited)
    missing=list(dict.fromkeys(e['event_id'] for e in events if e['event_id'] not in seen))
    complete={**payload,'unassigned_event_ids':list(payload['unassigned_event_ids'])+missing}
    validate_cases(complete,events)  # status, roles, IDs, duplicates and narrative contracts unchanged
    return complete


def accounting_row(generated,events,profile):
    """Accept only literal, zero-inference accounting, never semantic extraction.

    Unlike model suggestions, an offline hook must already account for every ID;
    inventory completion must not silently repair a broken deterministic policy.
    Only allowlisted scalars and references are retained, never hook/source text.
    """
    if (type(generated) is not dict
            or generated.get('processing_mode')!='accounting_only'
            or generated.get('profile',profile)!=profile
            or any(e['role']=='user' for e in events)):
        raise ValueError('invalid_accounting_only_result')
    payload=generated.get('payload')
    if type(payload) is not dict: raise ValueError('invalid_payload_fields')
    complete=account_payload(payload,events)
    ids={e['event_id'] for e in events}
    if (payload['cases']!=[] or set(payload['unassigned_event_ids'])!=ids
            or len(payload['unassigned_event_ids'])!=len(ids)):
        raise ValueError('invalid_accounting_only_result')
    metrics=('elapsed_seconds','load_seconds','prompt_tokens','generated_tokens')
    if any(type(generated.get(k)) not in (int,float) or generated[k]!=0 for k in metrics):
        raise ValueError('invalid_accounting_only_result')
    return {'status':'ok','processing_mode':'accounting_only','cases':[],
            'unassigned_event_ids':complete['unassigned_event_ids'],
            'unassigned_added_by_inventory':0,**{k:0 for k in metrics}}


def accounting_prepass(db,cp,state,client,max_chars,watermark):
    """Stream pending refs with closed RO snapshots; commit once before any RPC.

    Existing ok/error/started rows are never passed to the hook, even with an
    explicit recovery flag. Classes without the optional hook keep the old path.
    No source windows are cached across iterations.
    """
    hook=getattr(client,'accounting_only',None)
    if hook is None: return
    if not callable(hook): raise ValueError('invalid_accounting_only_hook')
    profile=state['profile']
    if not isinstance(profile.get('accounting_policy'),str) or not profile['accounting_policy']:
        raise ValueError('accounting_policy_required')
    changed=False
    for meta in state['plan']:
        if meta['window_id'] in state['results']: continue
        if client.profile()!=profile: raise ValueError('source_or_profile_changed')
        window=materialize_window(db,meta,max_chars,watermark)
        generated=hook(window['events'])
        if client.profile()!=profile: raise ValueError('source_or_profile_changed')
        if generated is not None:
            state['results'][meta['window_id']]=accounting_row(generated,window['events'],profile)
            changed=True
        del window,generated
    if changed:
        write_atomic(cp,state)  # fail closed: no RPC until fsync + replace succeed


def confirmed_reuse_prepass(db,work,cp,state,client,max_chars,watermark,session_ids):
    """Import pinned, independently revalidated results; never modify a source.

    Source integrity is a campaign-level failure, whereas obsolete case content
    simply remains pending. Accumulate privately and commit at most once, before
    any inference. All SQLite reads end before user-supplied validation hooks.
    """
    from copy import deepcopy
    from psr_model import SCHEMA
    from psr_report import validate_cases
    hook=getattr(client,'confirmed_reuse_sources',None)
    if hook is None: return
    if not callable(hook): raise ValueError('invalid_confirmed_reuse_hook')
    profile=state['profile']
    if client.profile()!=profile: raise ValueError('source_or_profile_changed')
    sources=deepcopy(hook())
    if client.profile()!=profile: raise ValueError('source_or_profile_changed')
    if (type(sources) is not list
            or profile.get('confirmed_reuse_sources_sha256')!=digest(sources)):
        raise ValueError('confirmed_reuse_sources_changed')
    validator=getattr(client,'validate_reused_payload',None)
    if validator is not None and not callable(validator):
        raise ValueError('invalid_reused_payload_validator')
    validated=[]
    for source in sources:
        if (type(source) is not dict or set(source)!={'work','contract','checkpoint_sha256'}
                or any(type(source[k]) is not str for k in source)):
            raise ValueError('invalid_confirmed_reuse_source')
        origin=safe_output(source['work'])
        if (origin==work or origin.parent!=work.parent or not origin.is_dir()
                or origin.stat().st_uid!=os.getuid() or origin.stat().st_mode & 0o077):
            raise ValueError('unsafe_confirmed_reuse_source')
        source_cp=checked_path(origin/'checkpoint.json')
        raw=source_cp.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=source['checkpoint_sha256']:
            raise ValueError('confirmed_reuse_checkpoint_changed')
        legacy=read_checkpoint(source_cp,raw=raw)
        marker=campaign_marker(origin)
        config=parse_json(checked_path(origin/'source-manifest.json').read_text())
        if (marker is None or marker['contract']!=source['contract']
                or legacy['contract']!=source['contract'] or type(config) is not dict
                or config.get('work')!=str(origin)
                or config.get('checkpoint_contract')!=legacy['contract']
                or config.get('source_watermark')!=legacy['watermark']
                or config.get('max_chars')!=legacy['scope'].get('max_chars')):
            raise ValueError('confirmed_reuse_contract_changed')
        # Old manifests encode model/runtime parameters at top level; newer
        # manifests may additionally freeze the complete profile by value.
        old_profile=legacy['profile']
        for key in ('profile','frozen_profile'):
            if key in config and digest(config[key])!=digest(old_profile):
                raise ValueError('confirmed_reuse_profile_changed')
        for key in old_profile:
            if key in config and digest(config[key])!=digest(old_profile[key]):
                raise ValueError('confirmed_reuse_profile_changed')
        if any(key not in config for key in ('base_url','model')):
            raise ValueError('confirmed_reuse_profile_changed')
        old_chars=legacy['scope']['max_chars']
        old_sessions=legacy['scope'].get('selected_sessions')
        if type(old_chars) is not int or old_chars<1:
            raise ValueError('confirmed_reuse_contract_changed')
        old_plan=plan(db,old_sessions,old_chars,legacy['watermark'])
        recomputed=digest({'policy':'source_accounting_v2','plan':old_plan,
            'profile':old_profile,'max_chars':old_chars,'watermark':legacy['watermark'],
            'source_path':str(Path(db).absolute()),
            'sessions':sorted(old_sessions) if old_sessions is not None else None})
        if digest(old_plan)!=digest(legacy['plan']) or recomputed!=source['contract']:
            raise ValueError('confirmed_reuse_contract_changed')
        validated.append((source,legacy))
    additions={}
    fields=SCHEMA['properties']['cases']['items']['properties']
    for source,legacy in validated:
        metas={m['window_id']:m for m in legacy['plan']}
        for meta in state['plan']:
            wid=meta['window_id']
            if wid in state['results'] or wid in additions: continue
            row=legacy['results'].get(wid,{})
            if (row.get('status')!='ok'
                    or row.get('processing_mode') not in ('local_model','validated_reuse')
                    or wid not in metas or digest(metas[wid])!=digest(meta)):
                continue
            window=materialize_window(db,meta,max_chars,watermark)
            if client.profile()!=profile: raise ValueError('source_or_profile_changed')
            try:
                cases=[]
                for case in row['cases']:
                    item={k:deepcopy(case[k]) for k in fields}
                    # Persisted IDs were namespaced by the producing window.
                    if item['case_id'].startswith(wid+':'):
                        item['case_id']=item['case_id'][len(wid)+1:]
                    cases.append(item)
                payload={'cases':cases,'unassigned_event_ids':deepcopy(row['unassigned_event_ids'])}
                complete=account_payload(payload,window['events'])
                normalized=validate_cases(complete,window['events'])
                if validator is not None:
                    detached=deepcopy(complete)
                    before=digest(detached)
                    verdict=validator(detached,deepcopy(window['events']))
                    if verdict is False or digest(detached)!=before:
                        raise ValueError('reused_payload_modified')
            except (ValueError,TypeError,KeyError):
                continue  # preserve incompatible originals; no repair or fabrication
            finally:
                if client.profile()!=profile: raise ValueError('source_or_profile_changed')
            for case in normalized:
                case.update(case_id=wid+':'+case['case_id'],session_ids=meta['session_ids'],window_id=wid)
            additions[wid]={'status':'ok','processing_mode':'validated_reuse',
                'cases':normalized,'unassigned_event_ids':complete['unassigned_event_ids'],
                'unassigned_added_by_inventory':len(complete['unassigned_event_ids'])-len(payload['unassigned_event_ids']),
                'elapsed_seconds':0,'load_seconds':0,'prompt_tokens':0,'generated_tokens':0,
                'reuse_provenance':{**source,'profile':deepcopy(legacy['profile'])}}
            del window
    if additions:
        updated={**state,'results':{**state['results'],**additions}}
        write_atomic(cp,updated)
        state['results']=updated['results']


def processing_order(manifest,client,profile):
    """Validate scheduling only: callbacks cannot change the frozen campaign scope.

    Give the hook a detached metadata-only copy, then resolve its permutation to
    original metadata. Neither retained callback aliases nor in-place sorting can
    mutate the canonical plan, contract, accounting prepass or persisted reports.
    """
    hook=getattr(client,'order_windows',None)
    if hook is None: return manifest
    if not callable(hook): raise ValueError('invalid_processing_order_hook')
    policy=profile.get('processing_order_policy')
    if not isinstance(policy,str) or not policy.strip():
        raise ValueError('processing_order_policy_required')
    if client.profile()!=profile: raise ValueError('source_or_profile_changed')
    ordered=hook(parse_json(json.dumps(manifest,ensure_ascii=False,allow_nan=False)))
    if client.profile()!=profile: raise ValueError('source_or_profile_changed')
    # Canonical JSON comparison is type-sensitive (True != 1, 1.0 != 1) and
    # includes every nested reference and limitation, not just window IDs.
    def frozen(meta):
        encoded=json.dumps(meta,sort_keys=True,ensure_ascii=False,allow_nan=False)
        pending=[meta]
        while pending:
            value=pending.pop()
            if type(value) is dict:
                if any(type(key) is not str for key in value):
                    raise ValueError('invalid_processing_order')
                pending.extend(value.values())
            elif type(value) is list:
                pending.extend(value)
            elif type(value) not in (str,int,float,bool,type(None)):
                raise ValueError('invalid_processing_order')
        return encoded
    originals={frozen(meta):meta for meta in manifest}
    if type(ordered) is not list or len(ordered)!=len(manifest):
        raise ValueError('invalid_processing_order')
    try:
        keys=[frozen(meta) for meta in ordered]
    except (ValueError,TypeError,RecursionError):
        raise ValueError('invalid_processing_order') from None
    if len(set(keys))!=len(keys) or set(keys)!=set(originals):
        raise ValueError('invalid_processing_order')
    return [originals[key] for key in keys]


def make_report(state):
    cases=[]; windows=[]
    for meta in state['plan']:
        row=state['results'].get(meta['window_id'],{'status':'pending'})
        windows.append({**meta,**{k:v for k,v in row.items() if k!='cases'}})
        cases.extend(row.get('cases',[]))
    scope={**state['scope'],'source_scope':'Seleção explícita no banco fornecido, limitada ao watermark; não equivale a todas as instalações.'}
    return {'objective':OBJECTIVE,'scope':scope,'cases':cases,'windows':windows,
            'models':[{**state['profile'],
                       'elapsed_seconds':sum(w.get('elapsed_seconds',0) for w in windows),
                       'valid_windows':sum(w['status']=='ok' for w in windows),
                       'error_windows':sum(w['status']=='error' for w in windows)}], 'limitations':[
                'EXPERIMENTAL / PARCIAL: fichas provisórias geradas por modelo local; revisão humana pendente.',
                'Eventos não associados pelo modelo são conservados como não atribuídos pelo inventário; isso não é análise semântica nem reparação de alegações.',
                'As fichas são locais a cada janela: reconciliação entre janelas e sessões ainda não implementada; contagem não é de demandas únicas.',
                'Todos os papéis textuais e chamadas de ferramentas disponíveis são considerados; reasoning e system_prompt não são lidos.',
                'Primeira data disponível não comprova primeira instalação; banco selecionado não inclui automaticamente fontes apagadas ou outras instalações.',
                'IDs e hashes ancoram a fonte; não comprovam fidelidade semântica ou resultado real.',
                'Janelas accounting_only têm contabilidade determinística de referências, sem análise semântica nem inferência do modelo.',
                'Janelas sem pedido identificável permanecem não atribuídas; não são descartadas nem casos resolvidos.',
                'Conteúdo da fonte fica em memória; checkpoint conserva sínteses novas e referências, não transcrições brutas.']}


@contextmanager
def campaign_lock(work):
    import fcntl
    lock_path=checked_path(Path(str(work)+'.lock'))
    fd=os.open(lock_path,os.O_RDONLY|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size!=0:
            raise ValueError('unsafe_lock_identity')
        try: fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: raise ValueError('campaign_busy') from None
        try: yield
        finally: fcntl.flock(fd,fcntl.LOCK_UN)
    finally: os.close(fd)


def report_only(work):
    work=safe_output(work)
    with campaign_lock(work):
        return _report_only(work)


def campaign_marker(work):
    path=checked_path(Path(str(work)+'.campaign.json'))
    if not path.exists(): return None
    marker=parse_json(path.read_text())
    if (type(marker) is not dict or set(marker)!={'schema_version','work','contract','origin'}
            or type(marker['schema_version']) is not int or marker['schema_version']!=1
            or marker['work']!=str(work) or marker['origin'] not in ('new','legacy_validated')
            or type(marker['contract']) is not str or len(marker['contract'])!=64
            or any(c not in '0123456789abcdef' for c in marker['contract'])
            or not (work/'checkpoint.json').is_file()):
        raise ValueError('campaign_state_lost_or_invalid')
    return marker


def read_checkpoint(path, *, raw=None):
    # A pinned source is decoded from the exact bytes whose SHA was verified,
    # not a second, potentially different read of its pathname.
    path=checked_path(path)
    state=parse_json(path.read_text() if raw is None else raw.decode('utf-8'))
    if (type(state) is not dict
            or set(state)!={'schema_version','watermark','contract','profile','plan','scope','results'}
            or type(state['schema_version']) is not int or state['schema_version']!=1
            or type(state['watermark']) is not int or state['watermark']<0
            or type(state['contract']) is not str or len(state['contract'])!=64
            or type(state['profile']) is not dict or type(state['scope']) is not dict
            or type(state['plan']) is not list or type(state['results']) is not dict):
        raise ValueError('invalid_checkpoint')
    ids=[]
    for meta in state['plan']:
        if type(meta) is not dict or type(meta.get('window_id')) is not str:
            raise ValueError('invalid_checkpoint')
        ids.append(meta['window_id'])
    if len(ids)!=len(set(ids)) or not set(state['results']).issubset(ids):
        raise ValueError('invalid_checkpoint')
    for row in state['results'].values():
        if type(row) is not dict or row.get('status') not in ('started','ok','error'):
            raise ValueError('invalid_checkpoint')
        if row['status']!='started' and type(row.get('cases')) is not list:
            raise ValueError('invalid_checkpoint')
        if 'attempt_history' in row:
            history=row['attempt_history']
            if type(history) is not list or not 1 <= len(history) <= 99:
                raise ValueError('invalid_checkpoint')
            for attempt in history:
                if (type(attempt) is not dict or attempt.get('status') not in ('started','error')
                        or set(attempt)-{'status','started_at','elapsed_seconds','reason','recovery_authorization'}
                        or attempt_summary(attempt)!=attempt):
                    raise ValueError('invalid_checkpoint')
        if 'recovery_policy' in row and row['recovery_policy']!='local_tool_free_at_least_once':
            raise ValueError('invalid_checkpoint')
        if 'retry_eligible' in row and type(row['retry_eligible']) is not bool:
            raise ValueError('invalid_checkpoint')
        if ('attempt_count' in row and (type(row['attempt_count']) is not int
                or row['attempt_count']!=len(row.get('attempt_history',[]))+1)):
            raise ValueError('invalid_checkpoint')
        if ('recovery_authorization' in row
                and row['recovery_authorization'] not in ('recover_uncertain','retry_errors')):
            raise ValueError('invalid_checkpoint')
    return state


def _report_only(work):
    from psr_report import render
    marker=campaign_marker(work)
    state=read_checkpoint(work/'checkpoint.json')
    if marker is not None and marker['contract']!=state['contract']:
        raise ValueError('campaign_state_lost_or_invalid')
    report=make_report(state)
    write_atomic(work/'report.json',report)
    write_text_atomic(work/'dashboard.html',render(report))
    return report


# Only these transport codes may authorize another tool-free local request.
# Legacy local_http_failure has no status detail: replay is explicitly at-least-once.
RETRY_CODES=frozenset({'local_http_failure','local_transport_failure',
    'local_inference_deadline'} | {
    'local_http_'+str(code) for code in (408,429,500,502,503,504)})


def attempt_summary(row):
    result={'status':row['status']}
    for key in ('started_at','elapsed_seconds'):
        value=row.get(key)
        if type(value) in (int,float) and 0 <= value < float('inf'):
            result[key]=value
    if 'reason' in row:
        result['reason']=row['reason'] if type(row['reason']) is str and row['reason'] in RETRY_CODES else 'inference_or_case_contract_failed'
    if row.get('recovery_authorization') in ('recover_uncertain','retry_errors'):
        result['recovery_authorization']=row['recovery_authorization']
    return result


def retryable(row,recover_uncertain,retry_errors,retry_attempts):
    if row is None: return True
    if len(row.get('attempt_history',[]))+1 >= retry_attempts: return False
    return ((row['status']=='started' and recover_uncertain) or
            (row['status']=='error' and retry_errors and row.get('reason') in RETRY_CODES
             and row.get('retry_eligible',True)))


def require_local_tool_free(profile):
    from urllib.parse import urlsplit
    url=profile.get('base_url','')
    try:
        parts=urlsplit(url)
        valid=(parts.scheme=='http' and parts.hostname=='127.0.0.1'
               and parts.port is not None and 1 <= parts.port <= 65535
               and url in ('http://127.0.0.1:'+str(parts.port),
                           'http://127.0.0.1:'+str(parts.port)+'/'))
    except (ValueError,TypeError): valid=False
    if (not valid or profile.get('transport','chat') not in ('chat','lfm_chatml_raw')
            or profile.get('tools') or profile.get('tool_free') is False):
        raise ValueError('local_tool_free_recovery_required')


def analyze(db,work,client,session_ids=None,max_windows=None,max_chars=9000,
            recover_uncertain=False,retry_errors=False,retry_attempts=3):
    if (type(recover_uncertain) is not bool or type(retry_errors) is not bool
            or type(retry_attempts) is not int or not 1 <= retry_attempts <= 100):
        raise ValueError('invalid_recovery_policy')
    if max_windows is not None and (type(max_windows) is not int or max_windows < 0):
        raise ValueError('invalid_work_limit')
    if type(max_chars) is not int or max_chars < 1:
        raise ValueError('invalid_character_limit')
    work=safe_output(work)
    check_destination_source(db,work)
    work.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    with campaign_lock(work):
        check_destination_source(db,work)
        return _analyze(db,work,client,session_ids,max_windows,max_chars,
                        recover_uncertain,retry_errors,retry_attempts)


def _analyze(db,work,client,session_ids=None,max_windows=None,max_chars=9000,
             recover_uncertain=False,retry_errors=False,retry_attempts=3):
    from psr_source import inventory
    from psr_report import validate_cases
    db=Path(db);work=safe_output(work)
    # A client's profile may be a mutable object; campaign identity must not be.
    profile=parse_json(json.dumps(client.profile(),ensure_ascii=False,allow_nan=False))
    marker_path=Path(str(work)+'.campaign.json')
    marker=campaign_marker(work)
    if marker is None and not work.exists():
        marker={'schema_version':1,'work':str(work),'contract':None,'origin':'new'}
        write_atomic(marker_path,marker)  # durable intent BEFORE creating the work tree
    if work.exists() and not (work/'checkpoint.json').is_file():
        raise ValueError('existing_output_without_checkpoint')
    work.mkdir(mode=0o700,parents=True,exist_ok=True)
    directory_fd=os.open(work,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try: os.fchmod(directory_fd,0o700)
    finally: os.close(directory_fd)
    cp=work/'checkpoint.json'
    state=read_checkpoint(cp) if cp.exists() else None
    watermark=state['watermark'] if state is not None else source_watermark(db)
    if type(watermark) is not int or watermark<0: raise ValueError('invalid_source_watermark')
    manifest=plan(db,session_ids,max_chars,watermark)
    contract=digest({'policy':'source_accounting_v2','plan':manifest,'profile':profile,'max_chars':max_chars,
                     'watermark':watermark,'source_path':str(db.absolute()),
                     'sessions':sorted(session_ids) if session_ids is not None else None})
    if state is not None:
        if (state['contract']!=contract or state['plan']!=manifest or state['profile']!=profile):
            raise ValueError('source_or_profile_changed')
        if marker is not None and marker['contract']!=contract:
            raise ValueError('campaign_state_lost_or_invalid')
        if not recover_uncertain and any(row.get('status')=='started' for row in state['results'].values()):
            raise ValueError('uncertain_previous_inference_no_replay')
        if any(row['status']=='started' and not retryable(row,True,False,retry_attempts)
               for row in state['results'].values()):
            raise ValueError('recovery_attempt_limit')
    else:
        state={'schema_version':1,'watermark':watermark,'contract':contract,'profile':profile,'plan':manifest,
               'scope':{'inventory':inventory(db),'selected_sessions':session_ids,'partial':True,
                        'event_count':len({e['event_id'] for w in manifest for e in w['event_refs']}),
                        'session_count':len({s for w in manifest for s in w['session_ids']}),
                        'window_count':len(manifest),'max_chars':max_chars,
                        'source_scope':'Seleção explícita no banco fornecido, limitada ao watermark; não equivale a todas as instalações.',
                        'watermark':watermark,'planned_windows':len(manifest),'coverage':'selected windows only; not whole historical outcome analysis'},'results':{}}
        write_atomic(cp,state)
    if marker is None or marker['contract'] is None:
        write_atomic(marker_path,{'schema_version':1,'work':str(work),'contract':contract,
                                 'origin':'legacy_validated' if marker is None else 'new'})
    attempts=0
    with report_on_failure(work):
        inference_order=processing_order(manifest,client,state['profile'])
        confirmed_reuse_prepass(db,work,cp,state,client,max_chars,watermark,session_ids)
        accounting_prepass(db,cp,state,client,max_chars,watermark)
        index=-1
        repeat=False
        w=None
        while True:
            if not repeat:
                index+=1
                if index>=len(inference_order): break
            repeat=False
            wid=inference_order[index]['window_id']
            previous=state['results'].get(wid)
            if not retryable(previous,recover_uncertain,retry_errors,retry_attempts): continue
            if max_windows is not None and attempts>=max_windows: break
            if client.profile()!=state['profile']: raise ValueError('source_or_profile_changed')
            w=materialize_window(db,inference_order[index],max_chars,watermark)
            audit={}
            if previous:
                require_local_tool_free(state['profile'])
                audit={'attempt_history':previous.get('attempt_history',[])+[
                    attempt_summary(previous)],
                    'recovery_policy':'local_tool_free_at_least_once',
                    'recovery_authorization':'recover_uncertain' if previous['status']=='started' else 'retry_errors'}
            write_ahead={'status':'started','processing_mode':'local_model','started_at':time.time(),
                        'attempt_count':len(audit.get('attempt_history',[]))+1,**audit}
            state['results'][wid]=write_ahead;write_atomic(cp,state)
            started=time.monotonic(); attempts+=1
            inference_complete=False
            generated={}
            try:
                generated=client.infer(w['events'])
                inference_complete=True
                original_payload=generated['payload']
                generated['payload']=account_payload(original_payload,w['events'])
                suggested_unassigned=len(original_payload['unassigned_event_ids'])
                cases=validate_cases(generated['payload'],w['events'])
                for c in cases:
                    c['case_id']=wid+':'+c['case_id'];c['session_ids']=w['session_ids'];c['window_id']=wid
                row={'status':'ok','cases':cases,'elapsed_seconds':generated['elapsed_seconds'],
                     **{k:generated[k] for k in ('load_seconds','prompt_tokens','generated_tokens') if k in generated},
                     'unassigned_event_ids':generated['payload']['unassigned_event_ids'],
                     'unassigned_added_by_inventory':len(generated['payload']['unassigned_event_ids'])-suggested_unassigned}
            except (ValueError,TypeError,KeyError,OSError) as exc:
                safe_codes={'problem_requires_user', 'duplicate_reference', 'private_outputs_outside_checkout_required', 'existing_output_without_checkpoint', 'symlink_output_refused', 'integer_source_ids_required', 'duplicate_json_field', 'symlink_artifact_refused', 'solution_requires_assistant_or_tool', 'invalid_case_fields', 'invalid_case_status', 'duplicate_case_id', 'source_or_profile_changed', 'source_changed_during_run', 'invalid_runtime_overrides', 'invalid_report_scalar', 'invalid_work_limit', 'response_too_large', 'unaccounted_event', 'nonfinite_report_value', 'numeric_loopback_only', 'reference_outside_window', 'conflicting_event_identity', 'invalid_event_fields', 'unsupported_transport', 'claim_evidence_mismatch', 'invalid_cases', 'invalid_event_part', 'incomplete_model_output', 'symlink_lock_refused', 'invalid_events', 'assigned_and_unassigned', 'invalid_event_text', 'local_inference_failed', 'uncertain_previous_inference_no_replay', 'local_http_failure', 'invalid_reference_lists', 'invalid_payload_fields', 'campaign_busy', 'invalid_identifier', 'invalid_case_text', 'invalid_source_watermark', 'duplicate_event_part', 'invalid_reference_list', 'invalid_character_limit', 'nonfinite_json', 'reported_resolution_requires_user_or_tool', 'invalid_local_profile'}
                api_codes = {'api_transport_failure','api_inference_deadline','api_privacy_confirmation_missing',
                             'api_invalid_response','api_invalid_content','api_response_too_large',
                             'api_error','api_capacity_busy'} | {'api_http_'+str(code) for code in range(100,600)}
                reason=str(exc) if type(exc) is ValueError and str(exc) in safe_codes | RETRY_CODES | api_codes | {'local_context_budget_exceeded'} else 'inference_or_case_contract_failed'
                row={'status':'error','reason':reason,
                     'elapsed_seconds':time.monotonic()-started,'cases':[],
                     'retry_eligible':not inference_complete and reason in RETRY_CODES-{'local_http_failure'}}
            if client.profile()!=state['profile']:
                raise ValueError('source_or_profile_changed')
            if row['status']=='ok' and generated.get('profile',state['profile'])!=state['profile']:
                raise ValueError('source_or_profile_changed')
            state['results'][wid]={**write_ahead,**row};write_atomic(cp,state)
            repeat=retryable(state['results'][wid],False,retry_errors,retry_attempts)
            if row['status']=='error' and not repeat and (not inference_complete or row['reason'] in RETRY_CODES):
                break  # systemic outage: leave the rest pending rather than poison the corpus
    return _report_only(work)


def api_client_from_args(args):
    """Explicit consumer credential; never consult Hermes/provider credentials."""
    from api_client import ClientError, privacy_destination
    from psr_api import ApiPSRClient
    try:
        parts = privacy_destination(args.base_url)
        if parts.scheme == 'https' and not args.allow_relay:
            raise ValueError('relay_consent_required')
        if args.num_gpu is not None or args.num_thread is not None:
            raise ValueError('api_runtime_overrides_not_supported')
        if args.recover_uncertain or args.retry_errors:
            raise ValueError('api_recovery_not_supported')
        options = dict(timeout=args.timeout, num_ctx=args.num_ctx,
                       num_predict=args.num_predict, allow_relay=args.allow_relay)
        # Validate URL/profile before opening any private file. No network in init.
        ApiPSRClient(args.base_url, args.model, key='validation-only-synthetic', **options)
        value = args.key_file or os.environ.get('HERMES_PSR_API_KEY_FILE')
        if not value:
            raise ValueError('key_not_provisioned')
        path = Path(value).expanduser()
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_size > 4096 or info.st_uid != os.getuid()
                    or info.st_mode & 0o077):
                raise ValueError('invalid_private_key_file')
            with os.fdopen(fd, 'r', encoding='utf-8', closefd=False) as stream:
                key = stream.read(4097).strip()
        finally:
            os.close(fd)
        return ApiPSRClient(args.base_url, args.model, key=key, **options)
    except ClientError as exc:
        raise ValueError('invalid_api_configuration') from None


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
    inv=sub.add_parser('inventory');inv.add_argument('--db',type=Path,required=True)
    a=sub.add_parser('analyze');a.add_argument('--db',type=Path,required=True);a.add_argument('--work',type=Path,required=True)
    group=a.add_mutually_exclusive_group(required=True);group.add_argument('--session',action='append');group.add_argument('--all',action='store_true')
    a.add_argument('--base-url',required=True);a.add_argument('--model',required=True)
    a.add_argument('--max-windows',type=int);a.add_argument('--max-chars',type=int,default=9000)
    a.add_argument('--recover-uncertain',action='store_true',
                   help='Explicitly replay uncertain local tool-free calls (at-least-once, audited).')
    a.add_argument('--retry-errors',action='store_true',
                   help='Retry only allowlisted transient transport errors; legacy HTTP errors are ambiguous.')
    a.add_argument('--retry-attempts',type=int,default=3,
                   help='Total attempts per window including previous calls (1..100; default 3).')
    a.add_argument('--num-ctx',type=int,default=8192);a.add_argument('--num-predict',type=int,default=1600)
    a.add_argument('--transport',choices=('chat','lfm_chatml_raw','openai'),default='chat')
    a.add_argument('--key-file',help='Private CLIENT key file; only for --transport openai.')
    a.add_argument('--allow-relay',action='store_true',help='Explicitly authorize HTTPS API transit of selected source events.')
    a.add_argument('--timeout',type=float,default=180,help='Inference deadline in seconds (API relay has its own upstream deadline).')
    a.add_argument('--num-gpu',type=int);a.add_argument('--num-thread',type=int)
    r=sub.add_parser('report');r.add_argument('--work',type=Path,required=True)
    args=p.parse_args(argv);os.umask(0o077)
    try:
        if args.command=='inventory':
            from psr_source import inventory
            print(json.dumps(inventory(args.db),ensure_ascii=False));return 0
        if args.command=='report': report=report_only(args.work)
        else:
            if args.transport == 'openai':
                client=api_client_from_args(args)
            else:
                if args.key_file or args.allow_relay:
                    raise ValueError('api_flags_require_openai_transport')
                client=OllamaClient(args.base_url,args.model,timeout=args.timeout,
                                    num_ctx=args.num_ctx,num_predict=args.num_predict,
                                    transport=args.transport,num_gpu=args.num_gpu,num_thread=args.num_thread)
            report=analyze(args.db,args.work,client,session_ids=args.session,max_windows=args.max_windows,max_chars=args.max_chars,
                           recover_uncertain=args.recover_uncertain,retry_errors=args.retry_errors,
                           retry_attempts=args.retry_attempts)
        ok=sum(w['status']=='ok' for w in report['windows'])
        print(json.dumps({'windows_ok':ok,'planned_windows':len(report['windows']),
                          'draft_cases':len(report['cases']),'human_review':'pending',
                          'artifacts':{'dashboard_html':str(args.work/'dashboard.html'),'report_json':str(args.work/'report.json')}}))
        return 0 if ok==len(report['windows']) else 1
    except (OSError,ValueError,KeyError,TypeError):
        print('PSR refused: source, contract, checkpoint or destination invalid; no raw content logged.',file=sys.stderr);return 2


if __name__=='__main__':raise SystemExit(main())
