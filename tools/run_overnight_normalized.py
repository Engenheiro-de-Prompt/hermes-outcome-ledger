"""Supplementary driver: native case facts unchanged; pending references are deterministic."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import sys
import time


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--work',required=True);parser.add_argument('--deadline',required=True);parser.add_argument('--hold-until',required=True);a=parser.parse_args()
    base=(Path.home() / '.local/share/hermes-outcome-ledger');pointer=json.loads((base/'active-overnight.json').read_text())
    work=Path(a.work);runtime=Path(pointer['runtime']);assert work.resolve()==Path(pointer['work']).resolve() and runtime.resolve().is_relative_to(base)
    sys.path.insert(0,str(runtime))
    import psr_overnight_pipeline as engine,psr_overnight as core
    from psr_overnight_native import NativeGemmaClient
    from tools.run_overnight_campaign import finalize
    code_sha=hashlib.sha256(Path(__file__).read_bytes()).hexdigest();receipts=work/'native-response-receipts';receipts.mkdir(mode=0o700,exist_ok=True)
    with engine.bindings(),core.coordinator(work):
        plan,cp,_=engine.load(work)
        adapters=cp.setdefault('execution_adapters',[])
        record={'code_sha256':code_sha,'code_path':str(Path(__file__).resolve()),'normalization':'pending_refs = current_required_refs minus case citations; case facts/citations/status unchanged','added_at':time.time()}
        if not any(r['code_sha256']==code_sha for r in adapters):adapters.append(record)
        core.atomic(work/'checkpoint.json',cp)
    native=NativeGemmaClient(plan['profile']['base_url'],plan['profile']['model'],plan['profile'].get('num_gpu',99))
    class Adapter:
        def __getattr__(self,name):return getattr(native,name)
        def profile(self):return native.profile()
        def infer(self,request):
            response=native.infer(request);raw=copy.deepcopy(response['payload']);normalized=copy.deepcopy(raw)
            if request['stage']=='synthesis':
                covered={r for c in raw['cases'] for f in ('problem_event_ids','solution_event_ids','result_event_ids') for r in c[f]}
                normalized['pending_refs']=sorted(set(request['required_refs'])-covered)
            receipt={'request_sha256':core.sha(request),'native_profile':native.profile(),'adapter_sha256':code_sha,
                'native_structured_payload':raw,'normalized_payload_sha256':core.sha(normalized),
                'pending_refs_derived':request['stage']=='synthesis','case_facts_changed':False,
                'elapsed_seconds':response.get('elapsed_seconds'),'generated_tokens':response.get('generated_tokens')}
            core.atomic(receipts/(core.sha(request)+'-'+str(time.time_ns())+'.json'),receipt)
            response['payload']=normalized;return response
    exit_code=0
    try:
        report=engine.run(work,a.deadline,recover_uncertain=True,retry_errors=True,client=Adapter());finalize(work,report)
        print(json.dumps({'event':'analysis_finished','coverage':report['coverage'],'case_count':len(report['cases'])}),flush=True)
        if not report['coverage']['complete']:exit_code=2
    except Exception as exc:
        core.atomic(work/'runner-error.json',{'error':engine.safe_error(exc),'time':time.time()});print(json.dumps({'event':'runner_error','error':engine.safe_error(exc)}),flush=True);exit_code=2
    remaining=core.stamp(a.hold_until)-time.time()
    if remaining>0:time.sleep(remaining)
    return exit_code

if __name__=='__main__':raise SystemExit(main())
