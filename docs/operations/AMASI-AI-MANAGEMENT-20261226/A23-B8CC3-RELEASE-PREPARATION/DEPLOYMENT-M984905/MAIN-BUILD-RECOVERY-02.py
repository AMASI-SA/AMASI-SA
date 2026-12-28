#!/usr/bin/env python3
"""Preserve recreated bytecode immediately before the unchanged reviewed build.

An explicit second main-workspace attempt, not a rerun of update or a rewrite
of the refused first build. No lease, publication or business operation.
"""
from pathlib import Path
import datetime
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile

APP=Path('/app')
OLD=Path('/tmp/amasi-b8cc-m984905-release-z_p7n1zc')
M='9849058d6adee3ccbc99c2e92decf06c365c263e'
A='a23f7b54e111e43ca751a4fa88ba265ffd0f381a'
B='8cc3bf068ae6eda9285c3d2f63b57e0ee6f00a2e'
J='ec1c0e62de825a292f2e156717ec5b3f61449630'
TREE='f31f76f298388b3621c024db54c2e9d553dbc41f'
BRANCH='hotfix/prod-snap-meta-final'
CONTROL='ebf334d8003c029e71c4b618430245224c81ef688acbb53ea6dd2b4d834a945c'
INTENT='3cbfbff3efd507f2c6a504a6d755179741e15c7cc64f957ec7de941786137964'
RG='rg5-e12e0ceebe007455d889c1c5efa61e5a5946c9b315cf775d26504828fc2f2a05'

def now():return datetime.datetime.now(datetime.timezone.utc).isoformat()

assert APP.resolve()==APP and OLD.resolve()==OLD and OLD.is_dir()
update_bytes=(OLD/'update-result.json').read_bytes()
update=json.loads(update_bytes)
first=json.loads((OLD/'build-result.json').read_bytes())
assert update['passed'] is True and update['deployment_D']==M
assert first['passed'] is False and first['deployment_D']==M and first['commands']==5
assert json.loads((OLD/'CANONICAL-02-RESULT.json').read_bytes())['passed'] is True
original=(OLD/'MAIN-REHEARSAL-M984905.py').read_bytes()
assert len(original)==6380 and hashlib.sha256(original).hexdigest()==CONTROL
with (OLD/'RECOVERY02-started.json').open('x') as f:json.dump({'utc':now(),'state':'SECOND_MAIN_BUILD_RECOVERY_STARTED_NOT_SUCCESS','M':M},f)
e=Path(tempfile.mkdtemp(prefix='amasi-b8cc-m984905-release-',dir='/tmp'))
assert e.resolve()==e and e.parent==Path('/tmp')
rows=[]
env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1')

def run(label,args):
    cp=subprocess.run(args,cwd=APP,env=env,capture_output=True,timeout=90)
    row={'label':label,'argv':args,'exit':cp.returncode}
    for name in ['stdout','stderr']:
        b=getattr(cp,name);n='recovery02-'+label+'.'+name
        (e/n).write_bytes(b);row[name]={'file':n,'bytes':len(b),'sha256':hashlib.sha256(b).hexdigest()}
    rows.append(row);(e/'RECOVERY02-COMMANDS.json').write_text(json.dumps(rows,indent=2)+'\n')
    assert cp.returncode==0,(label,cp.returncode,'original streams retained')
    return cp.stdout

assert json.loads(run('status',[sys.executable,'-B','scripts/production_release_guard.py','status'])).get('active') is False
assert run('branch',['git','branch','--show-current']).decode().strip()==BRANCH
assert run('clean',['git','status','--porcelain=v1','--untracked-files=no'])==b''
assert run('head',['git','rev-parse','HEAD']).decode().strip()==M
run('fetch',['git','fetch','--no-tags','origin',f'refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}'])
assert run('fresh-origin',['git','rev-parse','origin/'+BRANCH]).decode().strip()==M
assert run('tree',['git','rev-parse','HEAD^{tree}']).decode().strip()==TREE
assert run('parents',['git','rev-list','--parents','-n','1',M]).decode().strip().split()==[M,J,B]
raw=(APP/'release/release-intent-v5.json').read_bytes()
assert len(raw)==1795097 and hashlib.sha256(raw).hexdigest()==INTENT
intent=json.loads(raw);assert intent['source_git_sha']==A and intent['runtime_identity']['release_id']==RG
assert json.loads(run('status-before-preserve',[sys.executable,'-B','scripts/production_release_guard.py','status'])).get('active') is False
assert run('head-before-preserve',['git','rev-parse','HEAD']).decode().strip()==M

# Only the observed untracked compiled-cache directory may move. No deletion.
cache=APP/'backend/__pycache__'
preservation=APP/'.release-preserved/AMASI-AI-MANAGEMENT-20261226-root-M984905'
dest=preservation/'backend-cache-before-build-02'
assert (APP/'backend').resolve()==APP/'backend'
assert preservation.is_dir() and preservation.resolve()==preservation
assert not dest.exists() and not dest.is_symlink()
assert run('cache-not-tracked',['git','ls-files','--','backend/__pycache__'])==b''
preserved={'present':cache.exists() or cache.is_symlink(),'deleted':False}
if preserved['present']:
    info=cache.lstat();assert stat.S_ISDIR(info.st_mode) and not cache.is_symlink()
    names=sorted(p.name for p in cache.iterdir())
    assert names==['frontend_build_identity.cpython-311.pyc','release_protocol_v5.cpython-311.pyc'], 'unexpected cache contents: refuse'
    members=[]
    for f in sorted(cache.iterdir()):
        q=f.lstat();assert stat.S_ISREG(q.st_mode)
        members.append({'name':f.name,'bytes':q.st_size,'sha256':hashlib.sha256(f.read_bytes()).hexdigest()})
    os.rename(cache,dest)
    moved=dest.lstat()
    assert (info.st_dev,info.st_ino,info.st_mode,info.st_size)==(moved.st_dev,moved.st_ino,moved.st_mode,moved.st_size)
    for x in members:assert hashlib.sha256((dest/x['name']).read_bytes()).hexdigest()==x['sha256']
    preserved.update({'destination':str(dest),'same_device_inode_mode_size':True,'members':members})
assert not cache.exists() and not cache.is_symlink()
(e/'update-result.json').write_bytes(update_bytes)
assert (e/'update-result.json').read_bytes()==update_bytes
control=e/'MAIN-REHEARSAL-M984905.py';control.write_bytes(original)
provenance={'state':'SECOND_MAIN_BUILD_ATTEMPT_PREPARED_AND_LAUNCHING_NOT_PASSED','utc':now(),'M':M,'evidence_root':str(e),'original_control_sha256':CONTROL,'first_failed_root':str(OLD),'first_failure_sha256':hashlib.sha256((OLD/'build-result.json').read_bytes()).hexdigest(),'update_result':'Byte-exact copy of original successful update, not a new update execution','update_result_sha256':hashlib.sha256(update_bytes).hexdigest(),'preserved_recreated_cache':preserved,'source_or_environment_file_modified':False,'lease_prepare_publish_business_write':False,'fresh_original_status_inactive_and_M_origin_proof':True,'operation_lock_or_external_writer_exclusion':'NOT_CLAIMED'}
(e/'RECOVERY02-PROVENANCE.json').write_text(json.dumps(provenance,indent=2)+'\n')
(OLD/'RECOVERY02-ROOT.json').write_text(json.dumps({'root':str(e),'utc':now()},indent=2)+'\n')
print('M984_BUILD_RECOVERY02 '+json.dumps(provenance),flush=True)
# No intervening diagnostic or approval wait: original builder rechecks its gates.
os.execve(sys.executable,[sys.executable,'-B',str(control),'build',str(e)],env)
