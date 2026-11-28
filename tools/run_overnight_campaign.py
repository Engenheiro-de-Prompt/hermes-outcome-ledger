"""One-night local coordinator, frozen receipts and temporary sleep inhibition lifetime."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time
import psr_overnight as core
import psr_overnight_pipeline as engine


def finalize(work,report):
    work=Path(work)
    # The original frozen source must still match immediately before the receipt.
    with engine.bindings():
        engine.load(work)
    coverage=report['coverage']
    complete=bool(coverage['complete'] and coverage['map_total']>0 and
                  coverage['map_done']==coverage['map_total'] and
                  coverage['synthesis_done']==coverage['synthesis_total'] and not report['errors'])
    hashes={name:hashlib.sha256((work/name).read_bytes()).hexdigest()
            for name in ('report.json','dashboard.html','resumo.md')}
    core.atomic(work/'delivery-validation.json',{
        'validated_at':time.time(),'complete':complete,'source_integrity_verified':True,
        'structural_references_validated':True,'manual_semantic_audit':False,
        'sha256':hashes,'case_count':len(report['cases']),'coverage':coverage})
    return complete


def main():
    p=argparse.ArgumentParser();p.add_argument('--work',required=True);p.add_argument('--deadline',required=True)
    p.add_argument('--hold-until',required=True)
    args=p.parse_args();work=Path(args.work)
    print(json.dumps({'event':'started','time':time.time(),'work':str(work)}),flush=True)
    result=False
    try:
        report=engine.run(work,args.deadline,recover_uncertain=True,retry_errors=True)
        result=finalize(work,report)
        print(json.dumps({'event':'finalized','coverage':report['coverage'],'cases':len(report['cases']),
                          'complete':result,'time':time.time()}),flush=True)
    except Exception as exc:
        core.atomic(work/'runner-error.json',{'error':engine.safe_error(exc),'time':time.time()})
        print(json.dumps({'event':'blocked','error':engine.safe_error(exc),'time':time.time()}),flush=True)
    # Sleep here is deliberate: keep the systemd inhibitor alive through the scheduled send.
    remaining=core.stamp(args.hold_until)-time.time()
    if remaining>0:time.sleep(remaining)
    return 0 if result else 2

if __name__=='__main__':raise SystemExit(main())
