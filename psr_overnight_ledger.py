"""Bounded-context case deltas; previous evidence is retained by deterministic union."""
import copy

FIELDS = ('case_id','problem','solution','result','status','problem_event_ids',
          'solution_event_ids','result_event_ids','limitations')
STATUSES = ('unknown','partial','reported_resolved')
REF_FIELDS = ('problem_event_ids','solution_event_ids','result_event_ids')


def compact_context(ledger):
    cases=[]
    for original in ledger['cases'][-3:]:
        row={k:copy.deepcopy(original[k]) for k in FIELDS}
        for key in ('problem','solution','result'):
            row[key]=row[key][:350]
        row['problem_event_ids']=row['problem_event_ids'][:1]
        row['solution_event_ids']=row['solution_event_ids'][-2:]
        row['result_event_ids']=row['result_event_ids'][-2:]
        row['limitations']=[s[:160] for s in row['limitations'][-2:]]
        cases.append(row)
    return {'cases':cases,'pending_refs':[]}


def prepare(batch, ledger, all_roles, phase='window'):
    context=compact_context(ledger)
    required={r for obs in batch for r in obs['refs']}
    allowed=required|{r for c in context['cases'] for f in REF_FIELDS for r in c[f]}
    requests={r for obs in batch if obs['kind']=='request' for r in obs['refs']
              if all_roles[r]=='user'}
    confirmations={r for obs in batch if obs['kind']=='confirmation' for r in obs['refs']
                   if all_roles[r]=='user'}
    if phase=='consolidate':
        # A short index permits continuity checks without re-emitting complete old evidence.
        index=[{'case_id':c['case_id'],'problem_excerpt':c['problem'][:120],
                'problem_event_ids':c['problem_event_ids'][:1],'status':c['status']}
               for c in ledger['cases']]
        allowed.update(r for c in index for r in c['problem_event_ids'])
    else:
        index=[]
    return {'ledger':context,'reference_roles':{r:all_roles[r] for r in sorted(allowed)},
            'required_refs':sorted(required),'request_refs':sorted(requests),
            'confirmation_refs':sorted(confirmations),'case_index':index,
            'delta_contract':'Only changed/new cases. Host preserves all previous cases and references.'}


def validate(payload, roles, required, request_refs=()):
    from psr_overnight import CASE_FIELDS,require,valid_refs,text_ok
    require(type(payload) is dict and set(payload)=={'cases','pending_refs'})
    require(type(payload['cases']) is list)
    pending=valid_refs(payload['pending_refs'],roles);covered=set();ids=set()
    for c in payload['cases']:
        require(type(c) is dict and set(c)==set(CASE_FIELDS))
        require(all(text_ok(c[k]) or (k in ('solution','result') and c[k]=='') for k in ('case_id','problem','solution','result')))
        require(c['case_id'] not in ids,'duplicate_case_id');ids.add(c['case_id'])
        require(c['status'] in STATUSES)
        require(type(c['limitations']) is list and all(text_ok(v) for v in c['limitations']))
        p,s,r=(valid_refs(c[k],roles) for k in REF_FIELDS)
        require(bool(p) and all(roles[v]=='user' for v in p),'problem_role_invalid')
        require(all(roles[v] in ('assistant','tool') for v in s),'solution_role_invalid')
        if c['status']=='reported_resolved':
            require(any(roles[v] in ('user','tool') for v in r),'assistant_not_success_evidence')
        covered.update(p|s|r)
    require(set(required)<=covered|pending,'synthesis_refs_missing')
    require(not(pending&covered),'pending_reference_already_assigned')
    assigned_requests={r for c in payload['cases'] for r in c['problem_event_ids']}
    require(set(request_refs)<=assigned_requests,'request_unassigned')
    for c in payload['cases']:
        if c['status']=='reported_resolved':
            require(not(set(c['result_event_ids'])&set(c['problem_event_ids'])),
                    'request_not_confirmation')
    return payload


def merge(ledger, delta, context_ids, step):
    result=copy.deepcopy(ledger)
    by_id={c['case_id']:c for c in result['cases']}
    for n,incoming in enumerate(delta['cases']):
        row=copy.deepcopy(incoming);key=row['case_id'];old=by_id.get(key)
        same=(old is not None and key in context_ids and
              bool(set(old['problem_event_ids'])&set(row['problem_event_ids'])))
        if same:
            milestone={k:copy.deepcopy(old[k]) for k in FIELDS}
            history=old.get('milestones',[])
            for field in REF_FIELDS:
                row[field]=list(dict.fromkeys(old[field]+row[field]))
            row['limitations']=list(dict.fromkeys(old['limitations']+row['limitations']))
            row['milestones']=history+[milestone]
            result['cases'][result['cases'].index(old)]=row
        else:
            key=f'b{step}_{n}_{key}'
            while key in by_id:key='n_'+key
            row['case_id']=key
            result['cases'].append(row)
        by_id[key]=row
    assigned={r for c in result['cases'] for f in REF_FIELDS for r in c[f]}
    result['pending_refs']=sorted((set(ledger['pending_refs'])|set(delta['pending_refs']))-assigned)
    return result
