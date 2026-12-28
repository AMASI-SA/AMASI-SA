from pathlib import Path
import json,subprocess,os,datetime,platform,hashlib,tempfile,sys,shutil,time
sys.dont_write_bytecode=True
MAIN=Path('/app')
EXPECTED_MAIN='ec1c0e62de825a292f2e156717ec5b3f61449630'
assert platform.system()=='Linux' and platform.machine() in {'aarch64','x86_64'}
assert MAIN.resolve()==MAIN and MAIN.is_dir() and not MAIN.is_symlink()
prior=list(Path('/tmp').glob('amasi-a23b8cc-launch-*'))
assert not prior,'Existing attempt: inspect original receipts; do not rerun blindly'
preflight_root=Path(tempfile.mkdtemp(prefix='amasi-a23b8cc-launch-',dir='/tmp')).resolve()
assert preflight_root.parent==Path('/tmp').resolve()
preflight_commands=[]
preflight_env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'}
(preflight_root/'BOOTSTRAP.py').write_bytes(Path(__file__).read_bytes())
(preflight_root/'PREFLIGHT-COMMANDS.json').write_text('[]\n')
def preflight_run(label,argv):
    idx=len(preflight_commands)+1
    stem=f'preflight-{idx:02d}-{label}'
    started=datetime.datetime.now(datetime.timezone.utc).isoformat()
    started_clock=time.monotonic()
    result=None
    failure=None
    try:
        result=subprocess.run(argv,cwd='/app',env=preflight_env,capture_output=True,timeout=45)
    except BaseException as error:
        failure=error
    row={'label':label,'argv':argv,'exit_code':None if result is None else result.returncode,'started_utc':started,'finished_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'elapsed_seconds':time.monotonic()-started_clock,'timed_out':isinstance(failure,subprocess.TimeoutExpired)}
    if failure is not None:
        row['failure']={'type':type(failure).__name__,'message':str(failure)}
        if isinstance(failure,subprocess.TimeoutExpired):
            row['timeout_seconds']=failure.timeout
    stream_source=result if result is not None else failure
    for name in ['stdout','stderr']:
        raw=getattr(stream_source,name,None)
        raw=b'' if raw is None else raw.encode('utf-8') if isinstance(raw,str) else raw
        assert isinstance(raw,bytes)
        filename=stem+'.'+name
        (preflight_root/filename).write_bytes(raw)
        row[name]={'path':filename,'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}
    preflight_commands.append(row)
    (preflight_root/'PREFLIGHT-COMMANDS.json').write_text(json.dumps(preflight_commands,indent=2)+'\n')
    if failure is not None:
        raise failure
    assert result.returncode==0,(label,result.returncode,'raw original streams retained')
    return result.stdout.decode().strip()
try:
    entrypoints={
      'scripts/production_release_guard.py':'4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a',
      'backend/frontend_build_identity.py':'7896dfa2c9b4fea8c426b47c5b75e331380c0a4a3f947028aa4f5afa101f9d87',
      'backend/release_protocol_v5.py':'54ace456e6b04f825e5d0582962d754c115d6c8cd0d00e65c87e76a32b9cbd69'}
    for name,digest in entrypoints.items():
        target=MAIN/name
        assert target.resolve().is_relative_to(MAIN) and target.is_file() and not target.is_symlink()
        assert hashlib.sha256(target.read_bytes()).hexdigest()==digest,name
    head=preflight_run('head',['git','rev-parse','HEAD'])
    branch=preflight_run('branch',['git','branch','--show-current'])
    tracked=preflight_run('tracked',['git','status','--porcelain','--untracked-files=no'])
    assert head==EXPECTED_MAIN and branch=='hotfix/prod-snap-meta-final' and tracked==''
    guard=json.loads(preflight_run('original-status',['python3','-B','scripts/production_release_guard.py','status']))
    assert isinstance(guard,dict) and guard.get('active') is False and guard.get('incomplete_lease_directory',False) is False
    remote=preflight_run('fresh-origin',['git','ls-remote','--exit-code','origin','refs/heads/hotfix/prod-snap-meta-final']).split()[0]
    assert remote==EXPECTED_MAIN
    host_node=preflight_run('host-node',['node','--version']).removeprefix('v')
    assert host_node in {'20.20.2','24.19.0'},'Host change requires fresh input review; no environment edits'
    assert preflight_run('host-yarn',['yarn','--version'])=='1.22.22'
    assert preflight_run('head-after',['git','rev-parse','HEAD'])==EXPECTED_MAIN
    assert preflight_run('tracked-after',['git','status','--porcelain','--untracked-files=no'])==''
    preflight={'observed_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'HEAD':head,'branch':branch,'tracked_clean':True,'original_guard':guard,'fresh_origin_production':remote,'host_node':host_node,'host_yarn':'1.22.22','platform':platform.system(),'architecture':platform.machine(),'python':platform.python_version(),'tmp_free_bytes':shutil.disk_usage('/tmp').free,'app_free_bytes':shutil.disk_usage('/app').free,'new_lease_or_publish_or_Main_source_mutation':False,'previous_completed_PR2607_verify_not_repeated':True,'untracked_Main_files_preserved':True}
    (preflight_root/'PREFLIGHT.json').write_text(json.dumps(preflight,indent=2)+'\n')
except BaseException as error:
    (preflight_root/'PREFLIGHT-REFUSAL.json').write_text(json.dumps({'state':'REFUSED_BEFORE_NATIVE_LAUNCH','error_type':type(error).__name__,'message':str(error),'utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'no_abort_or_source_update_or_lease_or_publish':True},indent=2)+'\n')
    print(json.dumps({'state':'REFUSED_BEFORE_NATIVE_LAUNCH','evidence_root':str(preflight_root)}),flush=True)
    raise

from pathlib import Path
import tempfile,urllib.request,json,hashlib,subprocess,sys,datetime
source="08f8f8622b8ec73d110f536ed43cb7471b02ea52"
base="https://raw.githubusercontent.com/AMASI-SA/AMASI-SA/"+source+"/docs/operations/AMASI-AI-MANAGEMENT-20261226/B5887-NATIVE-CODE-ENV-RUNNER/"
expected={"RUNTIME-FILES-MANIFEST.json":(766,"9d13877a713bd75d7c4925246bcd056b2e4ed0fa4350ebceb6ea2083cca07a03"),"linux_rehearsal.py":(24271,"7fcda9469348654201ceded2e8b6a5f2b682e3a685b497e4c101e0de92ae9457"),"proof_check.py":(4331,"5303e40fce095078264d159557f9ed6fc912cb9f767c9aca03b7dcb6762e9429"),"REVIEWED-ENTRYPOINTS.json":(5345,"0ac293f89e2f75f189fc7403bce8496153e9985bb48d1ed1839bcdaa83566efb")}
d=preflight_root
assert d.parent==Path("/tmp").resolve()
for name,(size,digest) in expected.items():
 with urllib.request.urlopen(base+name,timeout=30) as response: raw=response.read(65537)
 assert len(raw)==size and hashlib.sha256(raw).hexdigest()==digest,name
 (d/name).write_bytes(raw)
manifest=json.loads((d/"RUNTIME-FILES-MANIFEST.json").read_bytes())
by_path={row["path"]:row for row in manifest["files"]}
for name in set(expected)-{"RUNTIME-FILES-MANIFEST.json"}:
 row=by_path[name];assert (row["bytes"],row["sha256"])==expected[name]
argv=[sys.executable,"-B",str(d/"linux_rehearsal.py"),"--source-sha","a23f7b54e111e43ca751a4fa88ba265ffd0f381a","--source-base-sha","ec1c0e62de825a292f2e156717ec5b3f61449630","--deployment-sha","8cc3bf068ae6eda9285c3d2f63b57e0ee6f00a2e","--runtime-release-id","rg5-e12e0ceebe007455d889c1c5efa61e5a5946c9b315cf775d26504828fc2f2a05","--candidate-intent-sha256","3cbfbff3efd507f2c6a504a6d755179741e15c7cc64f957ec7de941786137964","--expected-host-node",preflight["host_node"]]
(d/"INPUTS.json").write_text(json.dumps({"argv":argv,"source":source,"downloaded_files":expected},indent=2)+chr(10))
monitor="""from pathlib import Path
import subprocess,json,datetime,os,hashlib
p=Path(__file__).resolve().parent
argv=json.loads((p/'INPUTS.json').read_text())['argv']
with (p/'native.stdout').open('wb') as out,(p/'native.stderr').open('wb') as err:
 result=subprocess.run(argv,cwd='/app',stdout=out,stderr=err)
(p/'exit').write_text(str(result.returncode)+chr(10))
receipt={'exit_code':result.returncode,'monitor_pid':os.getpid(),'finished_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'argv':argv}
for name in ['native.stdout','native.stderr']:
 raw=(p/name).read_bytes();receipt[name]={'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}
(p/'COMPLETION.json').write_text(json.dumps(receipt,indent=2)+chr(10))
"""
import ast
ast.parse(monitor)
(d/"monitor.py").write_text(monitor)
with (d/"monitor.stdout").open("wb") as out,(d/"monitor.stderr").open("wb") as err:
 child=subprocess.Popen([sys.executable,"-B",str(d/"monitor.py")],cwd="/app",stdout=out,stderr=err,start_new_session=True)
receipt={"state":"LAUNCHED_NOT_ACCEPTED","launcher":str(d),"monitor_pid":child.pid,"started_utc":datetime.datetime.now(datetime.timezone.utc).isoformat(),"argv":argv,"verified_downloads":expected,"no_lease_prepare_publish_or_main_mutation":True}
(d/"LAUNCH.json").write_text(json.dumps(receipt,indent=2)+chr(10))
print(json.dumps(receipt),flush=True)
