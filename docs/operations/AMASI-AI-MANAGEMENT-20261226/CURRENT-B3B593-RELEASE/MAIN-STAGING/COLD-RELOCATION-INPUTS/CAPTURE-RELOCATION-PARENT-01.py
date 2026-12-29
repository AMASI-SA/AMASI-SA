"""Inert parent capture for one later Root-authorized fixed relocation invocation.

No target import, retry, cleanup, process kill, lease action or publication.
Timeouts retain open-ended original streams and mean UNKNOWN, never settlement.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
import traceback

APP=Path('/app')
PROD='hotfix/prod-snap-meta-final'
J='0c42a172cc85eda26e1781b50dbaebfd19d5176d'
INPUT=Path('/tmp/amasi-relocation-input-hgqlvrcn')
OPERATOR=INPUT/'RELOCATE-OLD-DATEFNS-01.py'
COMMON=INPUT/'ARCHIVE-COMMON-02.py'
DECISION=INPUT/'RELOCATION-DECISION-01.json'
BACKUP=Path('/tmp/amasi-old-date-fns-archive-3jekkjt8')
SOURCE_PINS={
 APP/'scripts/production_release_guard.py':(68995,'4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a'),
 APP/'backend/frontend_build_identity.py':(27060,'7896dfa2c9b4fea8c426b47c5b75e331380c0a4a3f947028aa4f5afa101f9d87'),
 APP/'backend/release_protocol_v5.py':(61486,'54ace456e6b04f825e5d0582962d754c115d6c8cd0d00e65c87e76a32b9cbd69')}
INPUT_PINS={
 OPERATOR:(31116,'d70b629bcfc6cffe1328127315c755a4e2af67b647b5ff6d0f928f1a9c075880'),
 COMMON:(20722,'8447747ccb95acb6bb73108f81aab98df5c38b340c4d83e82a14655280303e69')}
TIMEOUT=600
ROOT=None
ROOT_FD=-1

def need(value,message):
    if not value:raise RuntimeError(message)

def utc():return datetime.now(timezone.utc).isoformat()
def sha(raw):return hashlib.sha256(raw).hexdigest()
def identity(s):return [s.st_dev,s.st_ino,s.st_uid,s.st_gid,s.st_mode,s.st_nlink,s.st_size,s.st_mtime_ns,s.st_ctime_ns]

def directory(path):
    need(path.is_absolute() and '..' not in path.parts,'unsafe absolute directory')
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC
    fd=os.open('/',flags)
    try:
        for part in path.parts[1:]:
            child=os.open(part,flags,dir_fd=fd);os.close(fd);fd=child
            need(os.fstat(fd).st_uid==0,'non-owner directory ancestor')
        return fd
    except BaseException:
        os.close(fd);raise

def pin(path,expected=None,bound=1<<20):
    parent=directory(path.parent)
    try:
        fd=os.open(path.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NOATIME,dir_fd=parent)
        with os.fdopen(fd,'rb') as stream:
            before=os.fstat(stream.fileno())
            need(stat.S_ISREG(before.st_mode) and before.st_uid==0 and before.st_nlink==1 and before.st_size<=bound,'file owner/type/link/size: '+str(path))
            raw=stream.read(bound+1)
            need(len(raw)==before.st_size and identity(os.fstat(stream.fileno()))==identity(before),'file changed during read: '+str(path))
            observed={'path':str(path),'bytes':len(raw),'sha256':sha(raw),'stat':identity(before)}
            if expected is not None:need((len(raw),observed['sha256'])==expected,'exact frozen file mismatch: '+str(path))
            return raw,observed
    finally:os.close(parent)

def new_file(name):
    need(name and '/' not in name and name not in {'.','..'},'unsafe output basename')
    fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=ROOT_FD)
    return os.fdopen(fd,'wb')

def save(name,value):
    raw=value if isinstance(value,bytes) else (json.dumps(value,sort_keys=True,indent=2)+'\n').encode()
    need(len(raw)<=262144,'parent metadata cap')
    with new_file(name) as stream:stream.write(raw);stream.flush();os.fsync(stream.fileno())
    os.fsync(ROOT_FD)

def reserve(label):
    out=new_file(label+'.stdout.raw')
    try:err=new_file(label+'.stderr.raw')
    except BaseException:out.close();raise
    for stream in (out,err):stream.flush();os.fsync(stream.fileno())
    os.fsync(ROOT_FD)
    return out,err

def claim_decision(name,value,expected_parent,progress):
    """Permanent decision-scoped O_EXCL reservation; never remove on failure."""
    parent=directory(INPUT)
    try:
        need(identity(os.fstat(parent))[:5]==expected_parent[:5],'input carrier changed before decision reservation')
        raw=(json.dumps(value,sort_keys=True,indent=2)+'\n').encode();need(len(raw)<=262144,'decision reservation cap')
        progress['create_attempted']=True
        fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=parent)
        progress['created_by_this_call']=True
        with os.fdopen(fd,'wb') as stream:stream.write(raw);stream.flush();os.fsync(stream.fileno())
        os.fsync(parent);progress['fsynced']=True
        progress.update(bytes=len(raw),sha256=sha(raw))
    finally:os.close(parent)

def snapshot(name,held,settled):
    """A separate read FD never changes the child's shared stdout write offset."""
    fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=ROOT_FD)
    try:
        before=os.fstat(fd);original=os.fstat(held.fileno())
        need(identity(before)[:6]==identity(original)[:6] and stat.S_ISREG(before.st_mode) and before.st_uid==0 and before.st_nlink==1,'raw stream replaced')
        total=0;digest=hashlib.sha256()
        while total<before.st_size:
            chunk=os.read(fd,min(1<<20,before.st_size-total))
            need(bool(chunk),'raw prefix shrank while reading');digest.update(chunk);total+=len(chunk)
        after=os.fstat(fd)
        stable=identity(after)==identity(before)
        return {'name':name,'observed_prefix_bytes':total,'prefix_sha256':digest.hexdigest(),'stat_before':identity(before),'stat_after':identity(after),'stable_during_read':stable,'direct_child_wait_completed':settled,'unsettled_direct_child_may_append':not settled,'descendant_writers_excluded':False,'future_file_immutability_proved':False}
    finally:os.close(fd)

def capture(label,argv,timeout,streams=None):
    streams=reserve(label) if streams is None else streams
    out,err=streams;proc=None;exit_code=None;error=None;started=time.monotonic();deadline=started+timeout;record={'label':label,'argv':argv,'cwd':str(APP),'timeout_seconds':timeout,'start_utc':utc(),'popen_attempted':False,'deadline_starts_before_Popen':True}
    try:
        save(label+'.START.json',record)
        need(time.monotonic()<deadline,'capture deadline elapsed before process admission')
        record['popen_attempted']=True
        proc=subprocess.Popen(argv,cwd=APP,stdin=subprocess.DEVNULL,stdout=out,stderr=err,close_fds=True)
        record['pid']=proc.pid
        save(label+'.PID.json',{'pid':proc.pid,'utc':utc(),'direct_held_child_only':True})
        try:
            remaining=deadline-time.monotonic()
            if remaining<=0:raise subprocess.TimeoutExpired(argv,timeout)
            exit_code=proc.wait(timeout=remaining)
            save(label+'.WAIT.json',{'pid':proc.pid,'exit_code':exit_code,'utc':utc(),'direct_held_child_wait_completed':True,'global_or_descendant_settlement_proved':False})
        except subprocess.TimeoutExpired as exception:
            error={'type':type(exception).__name__,'message':str(exception),'unknown_child_may_remain':True}
            save(label+'.WAIT.json',{'pid':proc.pid,'exit_code':None,'utc':utc(),'state':'TIMEOUT_UNKNOWN_CHILD_MAY_REMAIN_NO_KILL_NO_RETRY','exception':error})
    except BaseException as exception:
        captured_error={'type':type(exception).__name__,'message':str(exception)[:2048],'unknown_child_may_remain':True}
        if error is None:error=captured_error
        else:error['receipt_exception']=captured_error
        trace=traceback.format_exc().encode()
        try:save(label+'.PYTHON-EXCEPTION.txt',trace)
        finally:sys.stderr.write(trace.decode(errors='replace'));sys.stderr.flush()
    finally:
        try:
            for stream in streams:stream.flush();os.fsync(stream.fileno())
            record.update(end_utc=utc(),elapsed_seconds=time.monotonic()-started,exit_code=exit_code,exception=error,direct_child_wait_completed=exit_code is not None,global_or_descendant_settlement_proved=False)
            record['state']='DIRECT_CHILD_OS_EXIT_OBSERVED' if exit_code is not None else 'UNKNOWN_CHILD_MAY_REMAIN_NO_KILL_NO_RETRY'
            record['stdout']=snapshot(label+'.stdout.raw',out,exit_code is not None)
            record['stderr']=snapshot(label+'.stderr.raw',err,exit_code is not None)
            save(label+'.RESULT.json',record)
        finally:
            out.close();err.close()
    return record

def gate_result(record):
    need(record['exit_code'] is not None,'preflight timeout/spawn uncertainty; no target')
    need(record['exit_code']==0 and record['exception'] is None,'original preflight command refused; no target')
    need(record['stdout']['stable_during_read'] and record['stderr']['stable_during_read'],'original gate streams changed during snapshot')
    raw,observed=pin(ROOT/record['stdout']['name'],bound=262144)
    need((observed['bytes'],observed['sha256'])==(record['stdout']['observed_prefix_bytes'],record['stdout']['prefix_sha256']),'original gate stdout changed before parsing')
    return raw

def main(argv=None):
    global ROOT,ROOT_FD
    need(not sys.flags.optimize and sys.dont_write_bytecode,'unoptimized Python with effective -B required; environment is not cleared')
    parser=argparse.ArgumentParser();parser.add_argument('--run',action='store_true');parser.add_argument('--decision-sha');args=parser.parse_args(argv)
    if not args.run:
        print(json.dumps({'state':'INERT_PARENT_PREPARATION_NOT_AUTHORIZED','target':str(OPERATOR),'target_timeout_seconds':TIMEOUT,'Root_separate_decision_checkpoint_and_once_invocation_required':True}));return 0
    need(sys.platform=='linux' and os.geteuid()==0 and Path.cwd()==APP,'Linux UID0 and exact /app cwd required')
    need(isinstance(args.decision_sha,str) and re.fullmatch('[0-9a-f]{64}',args.decision_sha),'exact Root decision SHA required')
    records=[];target=None;target_consumed=False;target_streams=None;error=None;state='PARENT_INITIALIZING';result=None
    reservation={'path':str(INPUT/('RELOCATION-CONSUMED-'+args.decision_sha+'.json')),'create_attempted':False,'created_by_this_call':False,'fsynced':False,'never_remove_or_reuse':True}
    try:
        tmp=directory(Path('/tmp'))
        try:
            ROOT=Path(tempfile.mkdtemp(prefix='amasi-date-fns-relocation-parent-',dir='/tmp'));ROOT_FD=directory(ROOT)
            need(stat.S_IMODE(os.fstat(ROOT_FD).st_mode)==0o700,'private parent mode required');os.fsync(ROOT_FD);os.fsync(tmp)
        finally:os.close(tmp)
        save('START.json',{'utc':utc(),'state':'PARENT_STARTED_TARGET_NOT_ATTEMPTED','expected_J':J,'decision_sha256':args.decision_sha,'policy':'No retry, kill, cleanup, lease or publication; Root owns authorization.'})
        print(json.dumps({'state':'PARENT_CAPTURE_STARTED_NOT_TARGET_ACCEPTANCE','parent_root':str(ROOT)}),flush=True)
        program,program_pin=pin(Path(__file__).absolute(),bound=65536);save('PROGRAM.py',program)
        source_observed={str(path):pin(path,expected)[1] for path,expected in SOURCE_PINS.items()}
        input_fd=directory(INPUT)
        try:
            input_parent=identity(os.fstat(input_fd))
            need((stat.S_IMODE(input_parent[4])&0o022)==0,'input carrier writable by non-owner')
        finally:os.close(input_fd)
        input_observed={str(path):pin(path,expected)[1] for path,expected in INPUT_PINS.items()}
        decision_raw,decision_pin=pin(DECISION,bound=32768)
        need(decision_pin['sha256']==args.decision_sha,'Root decision bytes mismatch')
        need(isinstance(json.loads(decision_raw),dict),'Root decision must be JSON object; target validates exact authority schema')
        save('ROOT-DECISION.json',decision_raw)
        pins={'source':source_observed,'inputs':input_observed,'input_carrier_stat':input_parent,'decision':decision_pin,'caller':program_pin};save('PINS.json',pins)
        commands=[
          ['python3','-B','scripts/production_release_guard.py','status'],
          ['git','branch','--show-current'],['git','rev-parse','HEAD'],
          ['git','status','--porcelain','--untracked-files=no'],
          ['git','ls-remote','--exit-code','origin','refs/heads/'+PROD]]
        outputs=[]
        for index,command in enumerate(commands,1):
            record=capture('GATE-'+str(index).zfill(2),command,30);records.append(record);outputs.append(gate_result(record))
        status=json.loads(outputs[0])
        need(isinstance(status,dict) and status.get('active') is False and status.get('incomplete_lease_directory',False) is False,'original lease active/incomplete or invalid')
        need(outputs[1].decode().strip()==PROD and outputs[2].decode().strip()==J and outputs[3]==b'','branch/head/tracked cleanliness mismatch')
        need(outputs[4].decode().splitlines()==[J+'\trefs/heads/'+PROD],'fresh exact production ls-remote mismatch')
        final_pins={str(path):pin(path,expected)[1] for path,expected in {**SOURCE_PINS,**INPUT_PINS}.items()}
        final_decision,final_decision_pin=pin(DECISION,bound=32768)
        need(final_decision==decision_raw,'decision changed after original gates')
        final_program=pin(Path(__file__).absolute(),(len(program),sha(program)),bound=65536)[1]
        save('FINAL-PINS.json',{'files':final_pins,'decision':final_decision_pin,'caller':final_program})
        command=['python3','-B',str(OPERATOR),'--relocate','--decision',str(DECISION),'--decision-sha',args.decision_sha,'--backup-root',str(BACKUP)]
        target_streams=reserve('TARGET')
        consumed={'utc':utc(),'state':'ONE_TARGET_CAPTURE_ATTEMPT_CONSUMED_BEFORE_SPAWN','argv':command,'cwd':str(APP),'pins':pins,'last_pin_recheck':'FINAL-PINS.json','decision_original':'ROOT-DECISION.json','decision_bytes':len(decision_raw),'decision_sha256':sha(decision_raw),'caller_original':'PROGRAM.py','caller_sha256':sha(program),'stdout_original':'TARGET.stdout.raw','stderr_original':'TARGET.stderr.raw','parent_root':str(ROOT),'scoped_reservation_path':reservation['path'],'preflight_original_records':[r['label']+'.RESULT.json' for r in records],'retry_or_kill_or_auto_rollback':False}
        claim_decision(Path(reservation['path']).name,consumed,input_parent,reservation)
        save('RESERVATION.json',reservation);save('CONSUMED.json',consumed)
        target_consumed=True
        target=capture('TARGET',command,TIMEOUT,target_streams);target_streams=None
        state='UNKNOWN_CHILD_MAY_REMAIN_NO_RETRY' if target['exit_code'] is None else 'TARGET_OS_EXIT_OBSERVED_NOT_RELOCATION_ACCEPTANCE'
    except BaseException as exception:
        error={'type':type(exception).__name__,'message':str(exception)[:2048]}
        trace=traceback.format_exc().encode()
        try:
            if ROOT_FD>=0:save('PARENT-PYTHON-EXCEPTION.txt',trace)
        finally:sys.stderr.write(trace.decode(errors='replace'));sys.stderr.flush()
        state='UNKNOWN_CHILD_MAY_REMAIN_NO_RETRY' if target_consumed or any(r['exit_code'] is None for r in records) else 'PREFLIGHT_REFUSED_TARGET_NOT_ATTEMPTED'
    finally:
        if target_streams is not None:
            for stream in target_streams:
                if not stream.closed:stream.flush();os.fsync(stream.fileno());stream.close()
        target_attempted=target['popen_attempted'] if target is not None else None if target_consumed else False
        result={'state':state,'utc':utc(),'parent_root':str(ROOT) if ROOT else None,'decision_reservation':reservation,'target_capture_attempt_consumed':target_consumed,'target_popen_attempted':target_attempted,'target':target,'preflight':records,'error':error,'relocation_or_publication_acceptance':False,'no_global_settlement_claim':True,'no_retry_or_cleanup_or_kill':True}
        try:
            if ROOT_FD>=0:save('RESULT.json',result)
        finally:
            if ROOT_FD>=0:os.close(ROOT_FD);ROOT_FD=-1
        print(json.dumps(result,sort_keys=True),flush=True)
    if state=='UNKNOWN_CHILD_MAY_REMAIN_NO_RETRY':return 2
    return 0 if target is not None and target['exit_code']==0 and target['exception'] is None and error is None else 1

if __name__=='__main__':
    raise SystemExit(main())
