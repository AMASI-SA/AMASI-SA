import ast,datetime,difflib,hashlib,json,os,pathlib,subprocess,zipfile
R=pathlib.Path(__file__).resolve().parent
ROOTDOCS=pathlib.Path(r'C:\Users\amasi\.codex\worktrees\mezan-ads-readonly-20261226\AMASI-SA')
P={'J':'9849058d6adee3ccbc99c2e92decf06c365c263e','A':'ba2c586f1e83e7a7c7a5f4822fd46393f1b83a07','B':'aaa55411e3bbea040a38478f0f65bf1db6f6416f','D':'982f3b7492ab8863963275a6c98ec95ba4b556cd','TREE':'959fe1976aea89377b7a2407deb8d1bb6bda82b7','RG':'rg5-45da53fcfea37e30246251f88ff4fb8359eb6433a766a41785df9bc419f342c2','INTENT':'fdf0b17f25f1c842b59e671963aeda71d7d92348654881537dc254f04e4e2120'}
ENV=os.environ.copy();ENV['GIT_NO_LAZY_FETCH']='1';ENV['GIT_OPTIONAL_LOCKS']='0'
def git(*args):
 p=subprocess.run(['git','--no-optional-locks','-C',str(ROOTDOCS),*args],capture_output=True,env=ENV);assert p.returncode==0;return p.stdout

def sha(b):return hashlib.sha256(b).hexdigest()
def rec(p):
 p=pathlib.Path(p);return {'path':p.relative_to(R).as_posix(),'bytes':p.stat().st_size,'sha256':sha(p.read_bytes())}
def raw(o):return (json.dumps(o,indent=2,ensure_ascii=True)+'\n').encode()
def save(name,obj):
 with (R/name).open('xb') as f:f.write(raw(obj))
control=R/'MAIN-REHEARSAL-982F3B.py';assert control.exists()
base_driver=(R/'originals/MAIN-BUILD-RECOVERY-02-v2.py').read_text();assert sha(base_driver.encode())=='c4193a2decfdf7f1f05a358575c12411c507f58ef969177f301c398ec1bf531e'
save('PREPARATION01-CLASSIFICATION.json',{'state':'OVERSTRICT_STATIC_PREPARATION_ASSERTION_NOT_TARGET_FAILURE','first_script':rec(R/'FREEZE-CURRENT982-CONTROLS-01.py'),'exit':1,'cause':'Extra immediate-parent A==J assertion was not part of the original maincontrol or required source-base ancestry contract. Actual A parent is58967d71e83f36a9e3ae1d7d9092d3ea29ab0898.','raw_stderr_availability':'Original tool output only, not independently retained as raw stream.','new_maincontrol_and_exact_inverse_proof_already_written_before_failure':True,'continuation':'Verify J ancestor of A; preserve actual parent unchanged.','target_or_project_source_execution':0})
ids={}
for role in ['J','A','B','D']:
 v=git('show','--no-patch','--format=%H %T %P',P[role]).decode().strip().split();assert v[0]==P[role];ids[role]={'sha':v[0],'tree':v[1],'parents':v[2:]}
git('merge-base','--is-ancestor',P['J'],P['A'])
assert ids['B']['parents']==[P['A']] and ids['D']['parents']==[P['J'],P['B']] and ids['D']['tree']==ids['B']['tree']==P['TREE']
intent_bytes=git('show',P['D']+':release/release-intent-v5.json');assert len(intent_bytes)==1795096 and sha(intent_bytes)==P['INTENT']
intent=json.loads(intent_bytes);assert intent['source_git_sha']==P['A'] and intent['source_base_git_sha']==P['J'] and intent['runtime_identity']['release_id']==P['RG']
source=[]
for path in ['AGENTS.md','scripts/production_release_guard.py','scripts/emergent_deployment_adapter.py','scripts/frontend_release_toolchain.py','frontend/package.json','frontend/scripts/build-entry.cjs','backend/frontend_build_identity.py','backend/release_protocol_v5.py']:
 b=git('show',P['D']+':'+path);row=git('ls-tree',P['D'],'--',path).decode().strip().split();source.append({'path':path,'mode':row[0],'git_blob':row[2],'bytes':len(b),'sha256':sha(b)})
save('CURRENT982-IMMUTABLE-SOURCE-PINS-02.json',{'state':'STATIC_GIT_ONLY_CURRENT_REVIEWED_PAIR','identities':ids,'pins':P,'J_ancestor_A':True,'A_actual_parent_retained':ids['A']['parents'],'intent_bytes':len(intent_bytes),'intent_sha256':sha(intent_bytes),'runtime_id':intent['runtime_identity']['release_id'],'source_records':source,'no_new_source_composition_or_guard_patch':True,'target_source_imports_or_execution':0,'originals_docs_commit':'7b968134f4862cc8378485d1330dbdd06720d604'})
# Reuse tested v2 helpers; normalize metadata labels only, not stream/failure logic.
tree=ast.parse(base_driver);lines=base_driver.splitlines(keepends=True)
helpers=[];helper_proof=[]
labels=[('RECOVERY02-COMMANDS.json','ORDER2626-COMMANDS.json'),('recovery02-','order2626-'),('RECOVERY02_PRE_EXEC_EXCEPTION_NO_SUCCESS_CLAIM','ORDER2626_PRE_EXEC_EXCEPTION_NO_SUCCESS_CLAIM'),('RECOVERY02-FAILURE-','ORDER2626-FAILURE-'),('M984_RECOVERY02_EXCEPTION ','ORDER2626_982F_EXCEPTION '),("'old_root'","'input_anchor'")]
for name in ['now','run','record_failure']:
 n=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name==name)
 old=''.join(lines[n.lineno-1:n.end_lineno]);new=old;used=[]
 for a,b in labels:
  if a in new:used.append({'old':a,'new':b,'count':new.count(a)});new=new.replace(a,b)
 reverse=new
 for row in reversed(used):reverse=reverse.replace(row['new'],row['old'])
 assert reverse==old and ast.dump(ast.parse(reverse),include_attributes=False)==ast.dump(ast.parse(old),include_attributes=False)
 helpers.append(new);helper_proof.append({'name':name,'original_sha256':sha(old.encode()),'current_sha256':sha(new.encode()),'byte_exact_without_metadata_changes':old==new,'full_bytes_and_AST_equal_after_only_metadata_label_reversal':True,'metadata_substitutions':used})
header='''#!/usr/bin/env python3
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
CONTROL='@CONTROL_SHA@'
CONTROL_BYTES=@CONTROL_BYTES@
INTENT='fdf0b17f25f1c842b59e671963aeda71d7d92348654881537dc254f04e4e2120'
RG='rg5-45da53fcfea37e30246251f88ff4fb8359eb6433a766a41785df9bc419f342c2'
CONTROL_NAME='MAIN-REHEARSAL-982F3B.py'
PRESERVATION=APP/'.release-preserved/AMASI-AI-MANAGEMENT-20261226-root-ORDER2626-982F'
SELECTED=(('backend/__pycache__','backend-__pycache__','directory'),('frontend/node_modules','frontend-node_modules','directory'),('frontend/build','frontend-build','directory'),('frontend/.release','frontend-.release','directory'),('backend/release_identity.json','backend-release_identity.json','file'))
e=None
rows=[]
env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1')
state={'control_version':3,'M':M,'phase':'before_prechecks','cache_preserved':False,'preservation_progress':[],'update_invocations':0,'build_invocations':0,'lease_prepare_publish_business_write':False}

'''.replace('@CONTROL_SHA@',sha(control.read_bytes())).replace('@CONTROL_BYTES@',str(control.stat().st_size))
body='''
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
    (e/'ORDER2626-PROGRESS.json').write_text(json.dumps(state,indent=2)+'\\n')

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
    (e/'ORDER2626-PROVENANCE.json').write_text(json.dumps(provenance,indent=2)+'\\n')
    # No diagnostic or approval gap: the original build begins with its own inactive/HEAD/clean gates.
    with (e/'build-dispatch-started.json').open('x') as f:json.dump({'M':M,'utc':now()},f)
    state.update({'phase':'dispatch_original_unchanged_build','build_invocations':1})
    run('original-main-build',[sys.executable,'-B',str(control),'build',str(e)],timeout=1800)
    result_raw=(e/'build-result.json').read_bytes();result=json.loads(result_raw)
    assert result.get('passed') is True and result['deployment_D']==M and result['source_A']==A and result['runtime_release_id']==RG
    assert result['lease_created'] is False and result['publication_clicked'] is False
    state.update({'phase':'original_main_build_passed_not_deployment','build_result_sha256':hashlib.sha256(result_raw).hexdigest(),'generated_regular_files_dynamic':result.get('generated_regular_files')});progress()
    final={'state':'CURRENT982_MAIN_UPDATE_PRESERVATION_BUILD_PASS_NOT_DEPLOYMENT','D':M,'A':A,'RG':RG,'update_result_sha256':hashlib.sha256(update_raw).hexdigest(),'build_result_sha256':hashlib.sha256(result_raw).hexdigest(),'generated_regular_files_dynamic':result.get('generated_regular_files'),'lease_prepare_publish_business_write':False,'package_counts_not_inferred_from_old_release':True,'operation_lock_or_external_writer_exclusion':'NOT_CLAIMED','utc':now()}
    (e/'ORDER2626-RESULT.json').write_text(json.dumps(final,indent=2)+'\\n')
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
'''
# Correct explicit source bytes: escaped newlines in the builder become normal Python string escapes.
body=body.replace('\\\\n','\\n')
driver_text=header+'\n\n'.join(helpers)+'\n'+body
ast.parse(driver_text)
driver=R/'PREPARE-ORDER2626-982F-01.py'
with driver.open('xb') as f:f.write(driver_text.encode())
# Verify the tested helper bodies in the final file, after the declared metadata labels only.
target_tree=ast.parse(driver_text);target_lines=driver_text.splitlines(keepends=True)
for entry in helper_proof:
 node=next(x for x in target_tree.body if isinstance(x,ast.FunctionDef) and x.name==entry['name'])
 text=''.join(target_lines[node.lineno-1:node.end_lineno]);assert sha(text.encode())==entry['current_sha256']
# No deletion, guard writes, live calls or variable-selected preservation paths are present.
assert 'os.remove(' not in driver_text and 'unlink(' not in driver_text and 'rmtree(' not in driver_text
assert 'prepare --actor' not in driver_text and 'prepublish' not in driver_text and 'abort' not in driver_text
save('CURRENT982-DRIVER-HELPER-REUSE-PROOF-01.json',{'state':'STATIC_EXACT_V2_HELPER_LOGIC_WITH_DECLARED_METADATA_LABELS_ONLY','base_driver':rec(R/'originals/MAIN-BUILD-RECOVERY-02-v2.py'),'current_driver':rec(driver),'helpers':helper_proof,'same_stream_open_before_spawn_timeout_spawn_nonzero_rethrow_original_bytes_hashes':True,'old_five_helper_tests_reference_only_not_current_execution':rec(R/'originals/MAIN-BUILD-RECOVERY-02-v2-HELPER-CONTROLS.json'),'new_preservation_and_main_orchestration':'NOT_RUN_STATIC_REVIEW_REQUIRED','target_Code_service_Source_guard_or_driver_execution':0})
with (R/'V2-TO-CURRENT982-DRIVER-01.patch').open('xb') as f:f.write(''.join(difflib.unified_diff(base_driver.splitlines(True),driver_text.splitlines(True),fromfile='MAIN-BUILD-RECOVERY-02-v2.py',tofile=driver.name)).encode())
report={
 'state':'CURRENT982_INPUTS_FROZEN_PREPARATION_ONLY_ROOT_PEER_REVIEW_REQUIRED_NOT_RUN',
 'current_pins':P,'current_maincontrol':rec(control),'driver':rec(driver),'source_pins':rec(R/'CURRENT982-IMMUTABLE-SOURCE-PINS-02.json'),
 'originals_docs_commit':'7b968134f4862cc8378485d1330dbdd06720d604','original_maincontrol_bytes_sha256':rec(R/'originals/MAIN-REHEARSAL-M984905.py'),'original_v2_driver':rec(R/'originals/MAIN-BUILD-RECOVERY-02-v2.py'),
 'maincontrol_delta':'Literal pins, owned evidence prefix and source_A metadata only; full inverse bytes/AST exact. No guard, phase, command or validation logic changes.',
 'driver_helper_reuse':'now byte-exact; run and record_failure byte/AST-exact after declared metadata-label reversal only. Existing5case controls apply to original v2 only; not a new-driver test result.',
 'new_driver_order':['New private /tmp input anchor and exclusive attempt marker; allocate fresh same-prefix evidence root and immediately retain pointer in anchor.','Original inactive status before any /app mutation.','Invoke unchanged reviewed current maincontrol update exactly once; require its actual passed update-result from THIS evidence root, no old result copy.','Fresh actual inactive/exact current HEAD/branch/origin/tree/parents/intent/clean gates before preservation.','Exclusive new preservation root; ALL five subtrees untracked; real/resolved source and preservation parents; existing paths only via same-filesystem rename, inode/mode/size/mtime proof, opaque current cache/file hashes, partial-progress receipts.','Immediately invoke unchanged maincontrol build once in SAME evidence root; outer streaming retention allows1800s, original per-process PYTHONDONTWRITEBYTECODE=1 and -B.','Retain original update/build streams and return codes/hashes, own stage/progress/failure receipts. A first failure ends attempt with no retry/prepare/publish.'],
 'preservation_paths':['backend/__pycache__','frontend/node_modules','frontend/build','frontend/.release','backend/release_identity.json'],
 'preservation_root':'/app/.release-preserved/AMASI-AI-MANAGEMENT-20261226-root-ORDER2626-982F',
 'input_anchor':'/tmp/amasi-order2626-982f-input-01','input_anchor_must_be_fresh_private_real_owned_and_preinstalled_by_Root':True,
 'current_cache_expected_names':['frontend_build_identity.cpython-311.pyc','release_protocol_v5.cpython-311.pyc'],
 'limits':['All current982 update/preservation/build/guard/Code/target execution counts are0. No live/current package counts or success is inferred.','New main orchestration and preservation helpers are unexecuted; Root plus R11 actual-byte review is required before any target invocation.','Directory moves preserve the same filesystem object, not a recursively hashed content-tree claim. File/cache hashes are bounded; no hard atomic exclusion of external writers is claimed.','1800s outer timeout preserves original emitted streams; it is not a hard descendant process-tree cancellation or fatal OS/storage survival guarantee.','If the fresh input anchor is untrusted, no fallback file is written there; the Root launcher must retain original early stdout/stderr.','No Source/env/requirements edit, cache deletion, foreign lease clear, helper/source startup, new H09 authority, or publication action.','A-source immediate parent is58967d..., not J; original extra static assertion failure is retained, corrected to true J ancestry without modifying current Source or maincontrol logic.'],
 'proofs':[rec(R/'MAIN-CONTROL-982F3B-DELTA-PROOF-01.json'),rec(R/'CURRENT982-DRIVER-HELPER-REUSE-PROOF-01.json'),rec(R/'PREPARATION01-CLASSIFICATION.json')],
 'next':'Root and R11 independent static actual-byte review. No target invocation by author; Root sole operator and current authorization owner.',
 'utc':datetime.datetime.now(datetime.timezone.utc).isoformat()}
save('REPORT.json',report)
manifest={'state':report['state'],'files':[rec(p) for p in sorted(R.rglob('*')) if p.is_file() and p.name not in {'MANIFEST.json'}],'new_target_execution':0,'no_current_H09_or_release_Source_mutation':True}
save('MANIFEST.json',manifest)
print(json.dumps({'state':report['state'],'maincontrol':rec(control),'driver':rec(driver),'report_sha256':sha((R/'REPORT.json').read_bytes()),'manifest_sha256':sha((R/'MANIFEST.json').read_bytes()),'helper_proof_sha256':sha((R/'CURRENT982-DRIVER-HELPER-REUSE-PROOF-01.json').read_bytes()),'subject_execution':0}))