"""Capture exactly one pinned local bootstrap child. No download launcher."""
from pathlib import Path
import argparse,datetime,hashlib,json,os,platform,subprocess,sys,tempfile,traceback

EXPECTED_BYTES=11653
EXPECTED_SHA256='af2795fe68723e5810bc2896cf3af613e045cc7844142304dffe3c3e930d0c3c'
EXPECTED_NAME='BOOTSTRAP-B0D0-B3B-01.py'
OUTER_PREFIX='amasi-b0d0-b3b-outer-'
DOWNLOAD_PREFIX='amasi-b0d0-b3b-bootstrap-'
def now():return datetime.datetime.now(datetime.timezone.utc).isoformat()
def save(root,name,value):
 with (root/name).open('x',encoding='utf-8') as stream:json.dump(value,stream,indent=2);stream.write('\n')
def digest(path):
 h=hashlib.sha256();size=0
 with path.open('rb') as stream:
  for chunk in iter(lambda:stream.read(1024*1024),b''):size+=len(chunk);h.update(chunk)
 return {'bytes':size,'sha256':h.hexdigest()}
def main():
 if platform.system()!='Linux' or os.name!='posix':raise RuntimeError('Real Linux required; no emulation')
 tmp=Path('/tmp').resolve(strict=True)
 prior=sorted(str(path) for path in tmp.glob(OUTER_PREFIX+'*'))
 root=Path(tempfile.mkdtemp(prefix=OUTER_PREFIX,dir='/tmp')).resolve()
 if root.parent!=tmp or root.is_symlink():raise RuntimeError('Unexpected owned capture root')
 print(json.dumps({'state':'EARLY_OUTER_CAPTURE_CREATED','root':str(root),'utc':now()}),flush=True)
 child=None;bootstrap_exit=None;failure=None;cleanup_errors=[];phase='before-bootstrap-validation';killed_owned_child=False;settled=False
 argv=None
 try:
  save(root,'OUTER-START.json',{'state':'BEFORE_ARGUMENTS_OR_CHILD','utc':now(),'argv':sys.argv,'prior_capture_roots':prior,'expected_bootstrap':{'bytes':EXPECTED_BYTES,'sha256':EXPECTED_SHA256},'no_execution_or_publication_acceptance':True})
  with (root/'bootstrap.stdout').open('xb') as out,(root/'bootstrap.stderr').open('xb') as err:
   if prior:raise RuntimeError('Prior capture namespace exists: inspect original, no retry')
   if sys.flags.optimize or not __debug__:raise RuntimeError('Assertion-enabled Python required')
   if sys.version_info<(3,11):raise RuntimeError('Python >=3.11 required')
   parser=argparse.ArgumentParser(description=__doc__)
   parser.add_argument('--bootstrap',required=True)
   args=parser.parse_args()
   target=Path(args.bootstrap)
   if not target.is_absolute() or target.name!=EXPECTED_NAME or target.is_symlink() or not target.is_file():raise RuntimeError('Unexpected bootstrap input file')
   if target.parent.is_symlink() or target.parent.resolve().parent!=tmp or not target.parent.name.startswith(DOWNLOAD_PREFIX):raise RuntimeError('Expected owned /tmp bootstrap-download namespace')
   if target.resolve()!=target:raise RuntimeError('Redirected bootstrap input')
   raw=target.read_bytes()
   if len(raw)!=EXPECTED_BYTES or hashlib.sha256(raw).hexdigest()!=EXPECTED_SHA256:raise RuntimeError('Pinned bootstrap differs; child not started')
   copy=root/EXPECTED_NAME
   with copy.open('xb') as stream:stream.write(raw)
   if copy.read_bytes()!=raw:raise RuntimeError('Execution-copy readback mismatch')
   argv=[sys.executable,'-B',str(copy)]
   save(root,'CHILD-PLANNED.json',{'utc':now(),'argv':argv,'cwd':'/app','input':str(target),'execution_copy':str(copy),'bootstrap':{'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()},'timeout_seconds':900,'inherited_markers_removed_or_changed':False,'only_env_override':'PYTHONDONTWRITEBYTECODE=1'})
   phase='bootstrap-spawn'
   child=subprocess.Popen(argv,cwd='/app',env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'},stdin=subprocess.DEVNULL,stdout=out,stderr=err)
   phase='bootstrap-spawn-receipt'
   save(root,'CHILD-SPAWNED.json',{'utc':now(),'pid':child.pid,'argv':argv})
   phase='bootstrap-wait'
   bootstrap_exit=child.wait(timeout=900)
   settled=True
 except BaseException as error:
  failure={'type':type(error).__name__,'message':str(error),'phase':phase,'timeout_seconds':getattr(error,'timeout',None)}
  traceback.print_exception(type(error),error,error.__traceback__)
  try:
   with (root/'OUTER-ERROR.txt').open('x',encoding='utf-8') as stream:traceback.print_exception(type(error),error,error.__traceback__,file=stream)
  except BaseException as storage_error:cleanup_errors.append({'phase':'outer-error-storage','type':type(storage_error).__name__,'message':str(storage_error)})
  if child is not None:
   try:
    if child.poll() is None:
     child.kill();killed_owned_child=True
    bootstrap_exit=child.wait(timeout=30);settled=True
   except BaseException as cleanup_error:cleanup_errors.append({'phase':'owned-direct-bootstrap-settlement','type':type(cleanup_error).__name__,'message':str(cleanup_error)})
 finally:
  result={'state':'BOOTSTRAP_EXIT0_NATIVE_OUTCOME_PENDING' if failure is None and settled and bootstrap_exit==0 else 'BOOTSTRAP_REFUSAL_OR_FAILED_CAPTURE_RETAINED','utc':now(),'phase':phase,'bootstrap_exit_code':bootstrap_exit,'bootstrap_settled':settled,'bootstrap_pid':None if child is None else child.pid,'argv':argv,'failure':failure,'cleanup_errors':cleanup_errors,'killed_owned_direct_bootstrap':killed_owned_child,'background_monitor_or_native_settlement_not_inferred':True,'no_process_group_or_foreign_kill':True,'no_retry':True,'native_build_HTTP_or_publication_acceptance':False,'root':str(root)}
  for name in ('bootstrap.stdout','bootstrap.stderr'):
   path=root/name
   try:result[name]={'exists':path.exists(),**(digest(path) if path.exists() else {})}
   except BaseException as stream_error:result[name]={'hash_error_type':type(stream_error).__name__,'message':str(stream_error)};cleanup_errors.append({'phase':'stream-hash','file':name})
  code=bootstrap_exit if failure is None and settled and not cleanup_errors and isinstance(bootstrap_exit,int) and 0<=bootstrap_exit<=125 else 1
  result['outer_exit_code']=code
  try:save(root,'RESULT.json',result)
  except BaseException as storage_error:
   print(json.dumps({'state':'RESULT_STORAGE_FAILURE','type':type(storage_error).__name__,'message':str(storage_error),'result':result}),file=sys.stderr,flush=True);code=1
  print(json.dumps({'state':result['state'],'root':str(root),'outer_exit_code':code}),flush=True)
 return code
if __name__=='__main__':raise SystemExit(main())
