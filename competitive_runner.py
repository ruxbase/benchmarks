#!/usr/bin/env python3
"""Bounded process/journal rehearsal for Phase 04D.2; live execution disabled."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import competitive_plan as plan

ROOT=Path(__file__).resolve().parent
REHEARSAL_CAP=60
RAW_CAP=16384
WORKER="import json,sys; print(json.dumps(json.loads(sys.argv[1]),sort_keys=True,allow_nan=False))"


def encoded(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def schedule(contract):
    if contract!=plan.compile_plan(contract['platform_order']):
        raise ValueError('plan differs from compiled contract')
    rows=[]
    for stage in contract['stages']:
        s=dict(stage,trials=[],rehearsal_state='NOT_RUN')
        if s['disposition']=='REVIEW_REQUIRED':
            rates={'B02':[100]*3,'B03':[100]*3,'B04':[None],'B05':[None],
                   'B07':[100]*3+[500]*3+[1000]*3}[s['scenario']]
            for i,rate in enumerate(rates,1):
                s['trials'].append({'id':f"{s['platform']}-{s['scenario']}-{i:02d}",
                    'platform':s['platform'],'scenario':s['scenario'],'cohort':s['cohort'],
                    'rate':rate,'duration_seconds':10 if rate is not None else None,
                    'slot_seconds':s['budget_seconds']//len(rates),'state':'NOT_RUN'})
        else:
            s['rehearsal_state']='NOT_APPLICABLE' if s['disposition']=='NOT_EQUIVALENT' else 'BLOCKED'
        rows.append(s)
    return rows


def child(spec,deadline,path):
    env={k:v for k,v in os.environ.items() if k in ('PATH','SYSTEMROOT','TMPDIR')}
    return run_process([sys.executable,'-I','-c',WORKER,encoded(spec).decode()],deadline,path,env)


def run_process(argv,deadline,path,env):
    """Internal process-group controller. Public CLIs construct fixed argv."""
    remaining=deadline-time.monotonic()-1
    if remaining<=0:
        return 'TIMEOUT',None
    with path.open('xb') as f:
        p=subprocess.Popen(argv,env=env,stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.DEVNULL,start_new_session=True)
        try:
            rc=p.wait(timeout=max(0,deadline-time.monotonic()-1))
            return ('COMPLETED' if rc==0 else 'FAIL'),rc
        except BaseException as exc:
            try: os.killpg(p.pid,signal.SIGKILL)
            except ProcessLookupError: pass
            p.wait(timeout=1)
            if isinstance(exc,subprocess.TimeoutExpired): return 'TIMEOUT',None
            raise


def save(out,result):
    temp=out/'campaign.tmp'
    with temp.open('x',encoding='utf-8') as f:
        json.dump(result,f,indent=2,allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    temp.replace(out/'campaign.json')


def inspect_raw(path,expected):
    if not path.is_file() or path.is_symlink(): return None,False
    with path.open('rb') as f: raw=f.read(RAW_CAP+1)
    if len(raw)>RAW_CAP: return {'file':path.name,'status':'OVERSIZED_RETAINED'},False
    evidence={'file':path.name,'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw)}
    try: valid=json.loads(raw)==expected
    except (ValueError,UnicodeError): valid=False
    return evidence,valid


def rehearse(out,order=None):
    contract=plan.compile_plan(order)
    stages=schedule(contract)
    out=Path(out).resolve()
    if out.is_relative_to(ROOT): raise ValueError('private output outside checkout required')
    out.mkdir(mode=0o700,parents=False,exist_ok=False)
    start=time.monotonic()
    deadline=start+min(plan.CAP,REHEARSAL_CAP)
    result={'schema':1,'kind':'COMPETITIVE_RUNNER_REHEARSAL','status':'REHEARSAL_INCOMPLETE',
            'ranked_ready':False,'competitive_admission':'HOLD','actual_workloads_executed':0,
            'execution':'DISABLED','schedule_status':'PROPOSED_NOT_APPROVED','plan_sha256':digest(contract),
            'cap_seconds':plan.CAP,'rehearsal_cap_seconds':REHEARSAL_CAP,'stages':stages,
            'platform_order':contract['platform_order'],'required_gates':contract['required_gates'],
            'resource_measurement':'NOT_RUN','platform_activation':'NOT_RUN','setup_timing':'NOT_RUN'}
    failed=False
    try:
        save(out,result)
        for stage in stages:
            if not stage['trials']: continue
            if failed or time.monotonic()>=deadline:
                failed=True
                continue
            stage_deadline=min(deadline,time.monotonic()+stage['budget_seconds'])
            stage['rehearsal_state']='INCOMPLETE'
            for trial in stage['trials']:
                if failed or time.monotonic()>=stage_deadline:
                    failed=True
                    break
                begin=time.monotonic()
                trial_deadline=min(stage_deadline,begin+trial['slot_seconds'])
                expected={'kind':'SYNTHETIC_CONTROL_RECEIPT','ranked_ready':False,
                          'plan_sha256':result['plan_sha256'],'trial':dict(trial),
                          'workload_executed':False,'resources_measured':False}
                trial['state']='STARTED'
                save(out,result)
                raw=out/(trial['id']+'.json')
                try:
                    state,rc=child(expected,trial_deadline,raw)
                    trial['exit_code']=rc
                    evidence,valid=inspect_raw(raw,expected)
                    if evidence is not None: trial['evidence']=evidence
                    if time.monotonic()>=trial_deadline: state='TIMEOUT'
                    if state=='COMPLETED': state='REHEARSED' if rc==0 and valid else 'INVALID_EVIDENCE'
                    trial['state']=state
                except (OSError,ValueError,TypeError,subprocess.SubprocessError) as exc:
                    trial.update(state='INVALID_EVIDENCE',failure_class=type(exc).__name__)
                finally:
                    trial['elapsed_seconds']=round(time.monotonic()-begin,6)
                    if trial['state']=='STARTED': trial['state']='INTERRUPTED'
                    save(out,result)
                if trial['state']!='REHEARSED':
                    failed=True
                    break
            if not failed: stage['rehearsal_state']='REHEARSED'
            save(out,result)
        if not failed and time.monotonic()<deadline:
            result['status']='REHEARSAL_COMPLETE_WITH_BLOCKERS'
    finally:
        result['elapsed_seconds']=round(time.monotonic()-start,6)
        save(out,result)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--rehearse',action='store_true',required=True)
    p.add_argument('--order',type=lambda x:x.split(','))
    p.add_argument('--out',required=True)
    a=p.parse_args()
    try:
        result=rehearse(a.out,a.order)
        print(result['status'])
        return 0 if result['status']=='REHEARSAL_COMPLETE_WITH_BLOCKERS' else 1
    except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError):
        print('Rehearsal refused or incomplete; live execution disabled.',file=sys.stderr)
        return 2


if __name__=='__main__':
    raise SystemExit(main())
