"""Synthetic-only qualification of the actual overnight client/prompts."""
import json
import time
from pathlib import Path
from psr_overnight_native import NativeGemmaClient
from psr_overnight import atomic
from psr_overnight_pipeline import validate_map
from psr_overnight_ledger import validate as validate_ledger

def validate_synth(payload,roles):
    return validate_ledger(payload,roles,set(roles))
from tools.qualify_self_audit import controls


def main():
    out=Path.home()/'.local/share/hermes-outcome-ledger/overnight-gemma-native-controls'
    out.mkdir(mode=0o700,parents=True,exist_ok=True)
    client=NativeGemmaClient('http://127.0.0.1:11435','gemma4-4b:latest',99)
    import hashlib
    out=out/(hashlib.sha256(json.dumps(client.profile(),sort_keys=True).encode()).hexdigest()[:16]+'-'+str(time.time_ns()))
    out.mkdir(mode=0o700)
    results=[]
    for name,events in controls():
        ctrl={'name':name,'events':events}
        row={'name':name,'stages':{}};observations=[]
        for stage in ('map','synthesis'):
            request=({'stage':'map','events':events} if stage=='map' else
                     {'stage':'synthesis','phase':'window','session_id':'synthetic',
                      'observations':observations,'ledger':{'cases':[],'pending_refs':[]},
                      'reference_roles':{e['event_id']:e['role'] for e in events}})
            began=time.monotonic()
            try:
                response=client.infer(request);payload=response['payload']
                atomic(out/(ctrl['name']+'-'+stage+'.json'),response)
                if stage=='map':
                    validate_map(payload,events);observations=payload['observations']
                    for obs in observations:
                        roles={e['role'] for e in events if e['event_id'] in obs['refs']}
                        if obs['kind']=='confirmation':
                            assert roles=={'user'} and ctrl['name']=='explicit_confirmation'
                else:
                    validate_synth(payload,{e['event_id']:e['role'] for e in events})
                    assert len(payload['cases'])==1
                    status=payload['cases'][0]['status']
                    if ctrl['name']=='explicit_confirmation':assert status=='reported_resolved'
                    elif ctrl['name']=='unanswered_request':assert status=='unknown'
                    else:assert status!='reported_resolved'
                value={'passed':True,'tokens':response.get('generated_tokens'),
                       'seconds':round(time.monotonic()-began,3)}
            except Exception as exc:
                value={'passed':False,'error_type':type(exc).__name__,
                       'error_code':str(exc)[:90] if isinstance(exc,(ValueError,AssertionError)) else None,
                       'seconds':round(time.monotonic()-began,3)}
            row['stages'][stage]=value
            print(json.dumps({'control':ctrl['name'],'stage':stage,**value}),flush=True)
        results.append(row)
        atomic(out/'summary.json',{'synthetic_only':True,'profile':client.profile(),'results':results,
            'all_passed':all(v['passed'] for r in results for v in r['stages'].values())})
    return int(not all(v['passed'] for r in results for v in r['stages'].values()))

if __name__=='__main__':raise SystemExit(main())
