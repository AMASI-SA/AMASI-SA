#!/usr/bin/env python3
"""PREPARATION ONLY: current ORDER2626/982F update, preservation and original build.
Root + peer exact-byte review precedes execution. No lease, publication or business action.
No previous M984 success/failure is reused as a current result.
"""
from pathlib import Path
import datetime
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile

APP=Path('/app')
# OLD is only the inherited helper's fallback variable. It is this NEW input anchor.
OLD=Path('/tmp/amasi-order2626-982f-input-01')
M='982f3b7492ab8863963275a6c98ec95ba4b556cd'
A='ba2c586f1e83e7a7c7a5f4822fd46393f1b83a07'
B='aaa55411e3bbea040a38478f0f65bf1db6f6416f'
J='9849058d6adee3ccbc99c2e92decf06c365c263e'
TREE='959fe1976aea89377b7a2407deb8d1bb6bda82b7'
BRANCH='hotfix/prod-snap-meta-final'
CONTROL='3d5ea8976380df5d04793b2873b1ac2593094dc67cdf7627ba21f39887729073'
CONTROL_BYTES=6387
INTENT='fdf0b17f25f1c842b59e671963aeda71d7d92348654881537dc254f04e4e2120'
RG='rg5-45da53fcfea37e30246251f88ff4fb8359eb6433a766a41785df9bc419f342c2'
CONTROL_NAME='MAIN-REHEARSAL-982F3B.py'
PRESERVATION=APP/'.release-preserved/AMASI-AI-MANAGEMENT-20261226-root-ORDER2626-982F'
SELECTED=(('backend/__pycache__','backend-__pycache__','directory'),('frontend/node_modules','frontend-node_modules','directory'),('frontend/build','frontend-build','directory'),('frontend/.release','frontend-.release','directory'),('backend/release_identity.json','backend-release_identity.json','file'))
e=None
rows=[]
env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1')
state={'control_version':3,'M':M,'phase':'before_prechecks','cache_preserved':False,'preservation_progress':[],'update_invocations':0,'build_invocations':0,'lease_prepare_publish_business_write':False}

def now():return datetime.datetime.now(datetime.timezone.utc).isoformat()


def run(label,args,*,timeout=90):
    index=len(rows)+1
    state.update({'phase':'command','command_label':label,'command_index':index})
    row={'label':label,'argv':args,'exit':None,'started_utc':now(),'exception_type':None}
    rows.append(row)
    (e/'ORDER2626-COMMANDS.json').write_text(json.dumps(rows,indent=2)+'\n')
    out_path=e/('order2626-'+label+'.stdout')
    err_path=e/('order2626-'+label+'.stderr')
    problem=None
    try:
        # Open original streams before spawn. Timeout/spawn failures cannot
        # bypass retention of bytes already emitted by the child.
        with out_path.open('xb') as out,err_path.open('xb') as err:
            cp=subprocess.run(args,cwd=APP,env=env,stdout=out,stderr=err,timeout=timeout)
        row['exit']=cp.returncode
    except BaseException as exc:
        problem=exc
        row.update({'exception_type':type(exc).__name__,'exception_message':str(exc)[:1200]})
        if isinstance(exc,subprocess.TimeoutExpired):row['timeout_seconds']=exc.timeout
    finally:
        row['finished_utc']=now()
        for name,f in [('stdout',out_path),('stderr',err_path)]:
            try:
                b=f.read_bytes();row[name]={'file':f.name,'bytes':len(b),'sha256':hashlib.sha256(b).hexdigest()}
            except OSError as exc:row[name]={'file':f.name,'retention_inspection_error':type(exc).__name__}
        (e/'ORDER2626-COMMANDS.json').write_text(json.dumps(rows,indent=2)+'\n')
    if problem is not None:raise problem
    if row['exit']!=0:raise RuntimeError(f'{label} exited {row["exit"]}; original streams retained')
    return out_path.read_bytes()


def record_failure(exc):
    record={'state':'ORDER2626_PRE_EXEC_EXCEPTION_NO_SUCCESS_CLAIM','utc':now(),'exception_type':type(exc).__name__,'exception_message':str(exc)[:1800],'progress':dict(state),'evidence_root':str(e) if e is not None else None,'input_anchor':str(OLD),'commands':rows,'no_guarantee_after_fatal_OS_loss_or_complete_storage_failure':True}
    name='ORDER2626-FAILURE-'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%f')+'-'+str(os.getpid())+'.json'
    raw=json.dumps(record,indent=2)+'\n';retained=[]
    for parent in ([e,OLD] if e is not None else [OLD]):
        try:
            with (parent/name).open('x') as f:f.write(raw)
            retained.append(str(parent/name))
        except OSError:pass
    try:print('ORDER2626_982F_EXCEPTION '+json.dumps({'failure':record,'retained':retained}),file=sys.stderr,flush=True)
    except OSError:pass
    return record,retained


def real_directory(path):
    info=path.lstat()
    assert stat.S_ISDIR(info.st_mode) and not path.is_symlink() and path.resolve()==path
    return info

def trusted_input_anchor():
    info=real_directory(OLD)
    assert OLD.parent==Path('/tmp') and OLD.name=='amasi-order2626-982f-input-01'
    assert info.st_uid==os.getuid() and stat.S_IMODE(info.st_mode)&0o077==0
    assert Path(__file__).absolute().parent==OLD and Path(__file__).resolve().parent==OLD
    return True

def progress():
    state['updated_utc']=now()
    (e/'ORDER2626-PROGRESS.json').write_text(json.dumps(state,indent=2)+'\n')

def status_inactive(label):
    result=json.loads(run(label,[sys.executable,'-B','scripts/production_release_guard.py','status']))
    assert result.get('active') is False, 'original status active; no clear or takeover'

def current_main(label):
    assert run(label+'-branch',['git','branch','--show-current']).decode().strip()==BRANCH
    assert run(label+'-clean',['git','status','--porcelain=v1','--untracked-files=no'])==b''
    assert run(label+'-head',['git','rev-parse','HEAD']).decode().strip()==M
    assert run(label+'-origin',['git','rev-parse','origin/'+BRANCH]).decode().strip()==M
    assert run(label+'-tree',['git','rev-parse','HEAD^{tree}']).decode().strip()==TREE
    assert run(label+'-parents',['git','rev-list','--parents','-n','1',M]).decode().strip().split()==[M,J,B]
    raw=(APP/'release/release-intent-v5.json').read_bytes()
    assert len(raw)==1795096 and hashlib.sha256(raw).hexdigest()==INTENT
    intent=json.loads(raw)
    assert intent['source_git_sha']==A and intent['source_base_git_sha']==J and intent['runtime_identity']['release_id']==RG

def stable_info(info):
    return (info.st_dev,info.st_ino,info.st_mode,info.st_size,info.st_mtime_ns)

def preserve_generated():
    # Exact fixed paths only. No Source, .env, requirements or old preservation tree.
    real_directory(APP);real_directory(APP/'backend');real_directory(APP/'frontend')
    assert not PRESERVATION.exists() and not PRESERVATION.is_symlink(), 'exclusive current preservation gate already exists'
    assert run('selected-paths-not-tracked',['git','ls-files','--',*[x[0] for x in SELECTED]])==b''
    parent=PRESERVATION.parent
    if parent.exists() or parent.is_symlink():real_directory(parent)
    else:parent.mkdir(mode=0o700);real_directory(parent)
    PRESERVATION.mkdir(mode=0o700)
    dst_info=real_directory(PRESERVATION)
    state.update({'phase':'preservation_root_created','preservation_root':str(PRESERVATION)})
    progress()
    for relative,destination,kind in SELECTED:
        src=APP/relative;dst=PRESERVATION/destination
        real_directory(src.parent)
        assert not dst.exists() and not dst.is_symlink()
        row={'source':str(src),'destination':str(dst),'present':src.exists() or src.is_symlink(),'deleted':False,'state':'before_inspection','tree_content_hash_claim':False}
        state['preservation_progress'].append(row);progress()
        if not row['present']:
            row['state']='ABSENT_OPTIONAL_NO_MOVE';progress();continue
        info=src.lstat()
        assert not src.is_symlink() and info.st_dev==dst_info.st_dev
        assert stat.S_ISDIR(info.st_mode) if kind=='directory' else stat.S_ISREG(info.st_mode)
        before=stable_info(info);row.update({'stat_before':list(before),'uid':info.st_uid,'gid':info.st_gid})
        members=[]
        if relative=='backend/__pycache__':
            names=sorted(p.name for p in src.iterdir())
            assert names==['frontend_build_identity.cpython-311.pyc','release_protocol_v5.cpython-311.pyc'], 'unexpected cache entries; preserve refusal, no retry'
            for f in sorted(src.iterdir()):
                fi=f.lstat();assert stat.S_ISREG(fi.st_mode) and not f.is_symlink() and fi.st_size<=1048576
                b=f.read_bytes();assert stable_info(f.lstat())==stable_info(fi)
                members.append({'name':f.name,'bytes':len(b),'sha256':hashlib.sha256(b).hexdigest(),'stat':list(stable_info(fi))})
        elif kind=='file':
            assert info.st_size<=4194304
            b=src.read_bytes();assert stable_info(src.lstat())==before
            row['bytes']=len(b);row['sha256']=hashlib.sha256(b).hexdigest()
        assert stable_info(src.lstat())==before
        row['cache_members']=members;row['state']='BEFORE_SAME_FILESYSTEM_RENAME';progress()
        os.rename(src,dst)
        row['state']='RENAMED_PENDING_POSTCHECK';state['phase']='generated_path_renamed'
        if relative=='backend/__pycache__':state['cache_preserved']=True
        progress()
        assert not src.exists() and not src.is_symlink()
        assert stable_info(dst.lstat())==before
        if members:
            for x in members:
                f=dst/x['name'];assert stable_info(f.lstat())==tuple(x['stat']) and hashlib.sha256(f.read_bytes()).hexdigest()==x['sha256']
        elif kind=='file':assert hashlib.sha256(dst.read_bytes()).hexdigest()==row['sha256']
        row['same_filesystem_inode_mode_size_mtime_preserved']=True;row['state']='PRESERVED_SAME_OBJECT_NO_DELETION';progress()
    assert all(x['state'] in {'ABSENT_OPTIONAL_NO_MOVE','PRESERVED_SAME_OBJECT_NO_DELETION'} for x in state['preservation_progress'])
    state['phase']='preservation_complete';progress()

def main():
    global e,rows,env
    trusted_input_anchor();real_directory(APP)
    original=(OLD/CONTROL_NAME).read_bytes()
    assert len(original)==CONTROL_BYTES and hashlib.sha256(original).hexdigest()==CONTROL
    assert not PRESERVATION.exists() and not PRESERVATION.is_symlink()
    with (OLD/'ORDER2626-982F-started.json').open('x') as f:json.dump({'utc':now(),'state':'ONE_CURRENT982_PREPARATION_ATTEMPT_STARTED_NOT_SUCCESS','M':M},f)
    e=Path(tempfile.mkdtemp(prefix='amasi-order2626-982f-release-',dir='/tmp'))
    assert e.resolve()==e and e.parent==Path('/tmp')
    state.update({'evidence_root':str(e),'phase':'root_allocated'})
    with (OLD/'ORDER2626-ROOT-ALLOCATED.json').open('x') as f:json.dump({'root':str(e),'utc':now(),'control_version':3},f)
    print('ORDER2626_982F_ROOT_ALLOCATED '+json.dumps({'root':str(e),'utc':now(),'control_version':3}),flush=True)
    control=e/CONTROL_NAME
    with control.open('xb') as f:f.write(original)
    assert control.read_bytes()==original
    # First application command is original inactive status, before any /app mutation.
    status_inactive('status-before-update')
    state.update({'phase':'dispatch_original_update','update_invocations':1});progress()
    with (e/'update-dispatch-started.json').open('x') as f:json.dump({'M':M,'utc':now()},f)
    run('original-main-update',[sys.executable,'-B',str(control),'update',str(e)],timeout=180)
    update_raw=(e/'update-result.json').read_bytes();update=json.loads(update_raw)
    assert update.get('passed') is True and update['deployment_D']==M and update['source_A']==A and update['runtime_release_id']==RG
    assert update['lease_created'] is False and update['publication_clicked'] is False
    state.update({'phase':'actual_same_root_update_passed','update_result_sha256':hashlib.sha256(update_raw).hexdigest()});progress()
    current_main('after-update')
    status_inactive('status-before-preservation')
    assert run('head-immediately-before-preserve',['git','rev-parse','HEAD']).decode().strip()==M
    assert run('clean-immediately-before-preserve',['git','status','--porcelain=v1','--untracked-files=no'])==b''
    preserve_generated()
    provenance={'state':'CURRENT982_ACTUAL_UPDATE_AND_PRESERVATION_DONE_LAUNCHING_UNCHANGED_BUILD_NOT_PASSED','utc':now(),'pins':{'D':M,'A':A,'B':B,'J':J,'TREE':TREE,'RG':RG,'intent_sha256':INTENT},'control_sha256':CONTROL,'actual_update_result_sha256':hashlib.sha256(update_raw).hexdigest(),'actual_update_same_new_root_not_copied_old_success':True,'preservation_progress':state['preservation_progress'],'old_M984_results_and_backup_untouched':True,'source_or_environment_file_modified_by_preservation':False,'lease_prepare_publish_business_write':False,'operation_lock_or_external_writer_exclusion':'NOT_CLAIMED','hard_atomic_preserve_to_build_exclusion':'NOT_CLAIMED','package_counts':'DYNAMIC_OR_UNKNOWN_FROM_CURRENT_ORIGINAL_BUILD_OUTPUTS_NO_OLD_COUNTS'}
    (e/'ORDER2626-PROVENANCE.json').write_text(json.dumps(provenance,indent=2)+'\n')
    # No diagnostic or approval gap: the original build begins with its own inactive/HEAD/clean gates.
    with (e/'build-dispatch-started.json').open('x') as f:json.dump({'M':M,'utc':now()},f)
    state.update({'phase':'dispatch_original_unchanged_build','build_invocations':1})
    run('original-main-build',[sys.executable,'-B',str(control),'build',str(e)],timeout=1800)
    result_raw=(e/'build-result.json').read_bytes();result=json.loads(result_raw)
    assert result.get('passed') is True and result['deployment_D']==M and result['source_A']==A and result['runtime_release_id']==RG
    assert result['lease_created'] is False and result['publication_clicked'] is False
    state.update({'phase':'original_main_build_passed_not_deployment','build_result_sha256':hashlib.sha256(result_raw).hexdigest(),'generated_regular_files_dynamic':result.get('generated_regular_files')});progress()
    final={'state':'CURRENT982_MAIN_UPDATE_PRESERVATION_BUILD_PASS_NOT_DEPLOYMENT','D':M,'A':A,'RG':RG,'update_result_sha256':hashlib.sha256(update_raw).hexdigest(),'build_result_sha256':hashlib.sha256(result_raw).hexdigest(),'generated_regular_files_dynamic':result.get('generated_regular_files'),'lease_prepare_publish_business_write':False,'package_counts_not_inferred_from_old_release':True,'operation_lock_or_external_writer_exclusion':'NOT_CLAIMED','utc':now()}
    (e/'ORDER2626-RESULT.json').write_text(json.dumps(final,indent=2)+'\n')
    print('ORDER2626_982F_MAIN_PREPARATION '+json.dumps(final),flush=True)

if __name__=='__main__':
    try:main()
    except BaseException as exc:
        # Never use a redirected/untrusted fallback path. Caller must retain these early streams.
        try:anchor_safe=trusted_input_anchor()
        except BaseException:anchor_safe=False
        if anchor_safe:record_failure(exc)
        else:
            try:print('ORDER2626_UNTRUSTED_ANCHOR_REFUSED '+json.dumps({'exception_type':type(exc).__name__,'exception_message':str(exc)[:1800],'no_file_written_to_untrusted_anchor':True}),file=sys.stderr,flush=True)
            except OSError:pass
        raise SystemExit(130 if isinstance(exc,KeyboardInterrupt) else 1)
