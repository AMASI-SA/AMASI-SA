from pathlib import Path
import json,subprocess,os,datetime,platform,hashlib,tempfile,sys,shutil,time
sys.dont_write_bytecode=True
MAIN=Path('/app')
EXPECTED_MAIN='0c42a172cc85eda26e1781b50dbaebfd19d5176d'
assert platform.system()=='Linux' and platform.machine() in {'aarch64','x86_64'}
assert MAIN.resolve()==MAIN and MAIN.is_dir() and not MAIN.is_symlink()
prior=list(Path('/tmp').glob('amasi-b0d0-b3b-launch-*'))
assert not prior,'Existing attempt: inspect original receipts; do not rerun blindly'
preflight_root=Path(tempfile.mkdtemp(prefix='amasi-b0d0-b3b-launch-',dir='/tmp')).resolve()
assert preflight_root.parent==Path('/tmp').resolve()
preflight_commands=[]
preflight_env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'}
(preflight_root/'BOOTSTRAP.py').write_bytes(Path(__file__).read_bytes())
(preflight_root/'PREFLIGHT-COMMANDS.json').write_text('[]\n')
print(json.dumps({'state':'OWNED_PREFLIGHT_CREATED_NOT_NATIVE_LAUNCHED','launcher':str(preflight_root)}),flush=True)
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
    preflight={'observed_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'HEAD':head,'branch':branch,'tracked_clean':True,'original_guard':guard,'fresh_origin_production':remote,'host_node':host_node,'host_yarn':'1.22.22','platform':platform.system(),'architecture':platform.machine(),'python':platform.python_version(),'tmp_free_bytes':shutil.disk_usage('/tmp').free,'app_free_bytes':shutil.disk_usage('/app').free,'new_lease_or_publish_or_Main_source_mutation':False,'previous_completed_original_verify_not_repeated':True,'untracked_Main_files_preserved':True}
    (preflight_root/'PREFLIGHT.json').write_text(json.dumps(preflight,indent=2)+'\n')
except BaseException as error:
    (preflight_root/'PREFLIGHT-REFUSAL.json').write_text(json.dumps({'state':'REFUSED_BEFORE_NATIVE_LAUNCH','error_type':type(error).__name__,'message':str(error),'utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'no_abort_or_source_update_or_lease_or_publish':True},indent=2)+'\n')
    print(json.dumps({'state':'REFUSED_BEFORE_NATIVE_LAUNCH','evidence_root':str(preflight_root)}),flush=True)
    raise

_stage='public-helper-download-preparation'
_monitor_pid=None
try:
    from pathlib import Path
    import tempfile,urllib.request,json,hashlib,subprocess,sys,datetime
    source="28a366c8a1107b64531d96055e33a99340d7ca73"
    base="https://raw.githubusercontent.com/AMASI-SA/AMASI-SA/"+source+"/docs/operations/AMASI-AI-MANAGEMENT-20261226/NATIVE-B0D0-PREP/"
    expected={"RUNTIME-FILES-MANIFEST.json":(541,"44ad6485eb4eb51ee82ce9878317edab7123fe9f301340b425a08d4677aeae77"),"linux_rehearsal.py":(24271,"7fcda9469348654201ceded2e8b6a5f2b682e3a685b497e4c101e0de92ae9457"),"proof_check.py":(4331,"5303e40fce095078264d159557f9ed6fc912cb9f767c9aca03b7dcb6762e9429"),"REVIEWED-ENTRYPOINTS.json":(5233,"b161ed24bb468da8977b28e3ad353b2c27adcf69f58a8977f8a1ac3f619046c8")}
    d=preflight_root
    assert d.parent==Path("/tmp").resolve()
    for name,(size,digest) in expected.items():
     _stage='download:'+name
     with urllib.request.urlopen(base+name,timeout=30) as response: raw=response.read(65537)
     assert len(raw)==size and hashlib.sha256(raw).hexdigest()==digest,name
     (d/name).write_bytes(raw)
    _stage='manifest-binding'
    manifest=json.loads((d/"RUNTIME-FILES-MANIFEST.json").read_bytes())
    by_path={row["path"]:row for row in manifest["files"]}
    for name in set(expected)-{"RUNTIME-FILES-MANIFEST.json"}:
     row=by_path[name];assert (row["bytes"],row["sha256"])==expected[name]
    argv=[sys.executable,"-B",str(d/"linux_rehearsal.py"),"--source-sha","b0d0f8e57cbf71ea7f3e5a8204b8767d7eb2f182","--source-base-sha","0c42a172cc85eda26e1781b50dbaebfd19d5176d","--deployment-sha","3b593eebec4aa0a82a02992320ff2f053967c40b","--runtime-release-id","rg5-aaa12e7b07837829e465e6ac0b8bbb4cef19bfcccd135a8474141e7cea5a286c","--candidate-intent-sha256","e30a67d96eb0eae266be8794c5e8e8527db3bee107603b2141011959ad440c21","--expected-host-node",preflight["host_node"]]
    (d/"INPUTS.json").write_text(json.dumps({"argv":argv,"source":source,"downloaded_files":expected},indent=2)+chr(10))
    _stage='prepare-monitor'
    monitor="from pathlib import Path\nimport subprocess,json,datetime,os,hashlib,sys,traceback\np=Path(__file__).resolve().parent\nargv=json.loads((p/'INPUTS.json').read_text())['argv']\ndef now():return datetime.datetime.now(datetime.timezone.utc).isoformat()\ndef save(name,value):\n with (p/name).open('x',encoding='utf-8') as stream:json.dump(value,stream,indent=2);stream.write('\\n')\nchild=None\nnative_exit=None\nfailure=None\nsettled=False\ntry:\n with (p/'native.stdout').open('xb') as out,(p/'native.stderr').open('xb') as err:\n  save('MONITOR-START.json',{'state':'BEFORE_NATIVE_SPAWN','monitor_pid':os.getpid(),'utc':now(),'argv':argv})\n  child=subprocess.Popen(argv,cwd='/app',stdout=out,stderr=err)\n  try:\n   save('NATIVE-SPAWN.json',{'native_pid':child.pid,'monitor_pid':os.getpid(),'utc':now(),'argv':argv})\n  except BaseException as error:\n   failure={'type':type(error).__name__,'message':str(error),'phase':'native_spawn_receipt'}\n   traceback.print_exception(type(error),error,error.__traceback__)\n  native_exit=child.wait()\n  settled=True\nexcept BaseException as error:\n if failure is None:failure={'type':type(error).__name__,'message':str(error),'phase':'native_spawn_or_wait'}\n traceback.print_exception(type(error),error,error.__traceback__)\n if child is not None and child.poll() is not None:\n  native_exit=child.returncode\n  settled=True\ncode=native_exit if settled and failure is None else 1\nif code is None:code=1\nreceipt={'state':'COMPLETED' if settled and failure is None else 'FAILED_RETAINED_OR_NATIVE_OUTCOME_UNKNOWN','exit_code':code,'native_exit_code':native_exit,'native_settled':settled,'failure':failure,'native_pid':None if child is None else child.pid,'monitor_pid':os.getpid(),'finished_utc':now(),'argv':argv,'no_retry':True,'no_foreign_or_tree_kill':True}\ntry:\n for name in ['native.stdout','native.stderr']:\n  path=p/name\n  raw=path.read_bytes() if path.exists() else b''\n  receipt[name]={'exists':path.exists(),'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest(),'stable_after_settlement':settled}\n with (p/'exit').open('x') as stream:stream.write(str(code)+'\\n')\n save('COMPLETION.json',receipt)\nexcept BaseException as error:\n traceback.print_exception(type(error),error,error.__traceback__)\n print(json.dumps({'state':'MONITOR_RECEIPT_STORAGE_FAILURE','root':str(p),'receipt':receipt}),file=sys.stderr,flush=True)\n code=1\nraise SystemExit(code if isinstance(code,int) and 0<=code<=125 else 1)\n"
    import ast
    ast.parse(monitor)
    (d/"monitor.py").write_text(monitor)
    _stage='monitor-spawn'
    with (d/"monitor.stdout").open("wb") as out,(d/"monitor.stderr").open("wb") as err:
     child=subprocess.Popen([sys.executable,"-B",str(d/"monitor.py")],cwd="/app",stdout=out,stderr=err,start_new_session=True)
     _monitor_pid=child.pid
    receipt={"state":"LAUNCHED_NOT_ACCEPTED","launcher":str(d),"monitor_pid":child.pid,"started_utc":datetime.datetime.now(datetime.timezone.utc).isoformat(),"argv":argv,"verified_downloads":expected,"no_lease_prepare_publish_or_main_mutation":True}
    (d/"LAUNCH.json").write_text(json.dumps(receipt,indent=2)+chr(10))
    print(json.dumps(receipt),flush=True)
except BaseException as error:
    refusal={'state':'BOOTSTRAP_CONTROL_REFUSED_NOT_NATIVE_ACCEPTANCE','phase':_stage,'error_type':type(error).__name__,'message':str(error),'utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'launcher':str(preflight_root),'monitor_pid':_monitor_pid,'monitor_may_already_be_running':_monitor_pid is not None,'no_retry_or_abort_or_source_update_or_lease_or_publish':True}
    try:
        with (preflight_root/'BOOTSTRAP-REFUSAL.json').open('x',encoding='utf-8') as stream:
            json.dump(refusal,stream,indent=2);stream.write('\n')
    except BaseException as storage_error:
        print(json.dumps({'state':'BOOTSTRAP_REFUSAL_STORAGE_FAILURE','storage_type':type(storage_error).__name__,'storage_message':str(storage_error),'refusal':refusal}),file=sys.stderr,flush=True)
    print(json.dumps(refusal),file=sys.stderr,flush=True)
    raise
