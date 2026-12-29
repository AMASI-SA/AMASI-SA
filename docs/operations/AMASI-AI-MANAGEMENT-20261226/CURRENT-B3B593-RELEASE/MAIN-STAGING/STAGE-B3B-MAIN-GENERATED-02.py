"""Private operations stager. Default is inert; Root approval/merge precede --execute."""
from pathlib import Path, PurePosixPath
import argparse, base64, ctypes, datetime, hashlib, json, os, re, shutil, stat, subprocess, sys, tarfile, uuid

APP=Path('/app');BASE=APP/'.release-preserved'
TAR=BASE/'AMASI-AI-MANAGEMENT-20261226-root-B3B-NATIVE-RECOVERY-RUN-88c00530e42f4628959368b80f959d0c/mirrors/native/generated-package-inputs.tar.gz'
A='b0d0f8e57cbf71ea7f3e5a8204b8767d7eb2f182';J='0c42a172cc85eda26e1781b50dbaebfd19d5176d';B='3b593eebec4aa0a82a02992320ff2f053967c40b'
TREE='d1772935cd996abdb40da1b68bbf963b079df773';INTENT='e30a67d96eb0eae266be8794c5e8e8527db3bee107603b2141011959ad440c21'
TAR_PIN=(4108716,'0e9eb2d8f7fcffae4f71f5b060a0a666b1b64d379d39093d44f0120c9a865f9c')
TARGETS=('frontend/build','frontend/.release/reproducible-build.json','backend/release_identity.json')
ENTRY={'scripts/production_release_guard.py':'4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a','backend/frontend_build_identity.py':'7896dfa2c9b4fea8c426b47c5b75e331380c0a4a3f947028aa4f5afa101f9d87','backend/release_protocol_v5.py':'54ace456e6b04f825e5d0582962d754c115d6c8cd0d00e65c87e76a32b9cbd69'}
FLOOR=24*1024**2  # separate conservative stager policy, NOT an AGENTS/guard requirement
META_CAP=1024**2
sha=lambda raw:hashlib.sha256(raw).hexdigest()
encode=lambda value:(json.dumps(value,sort_keys=True,indent=2)+'\n').encode()
now=lambda:datetime.datetime.now(datetime.timezone.utc).isoformat()

def check(value,reason):
 if not value:raise RuntimeError(reason)

def relative(name):
 p=PurePosixPath(name)
 check(name and '\\' not in name and '\x00' not in name and not p.is_absolute() and p.parts and all(x not in {'.','..'} for x in p.parts) and p.as_posix()==name,'unsafe archive/relative path');return p.as_posix()

def real_path(path):
 check(path.is_absolute() and path.resolve()==path and all(not x.is_symlink() for x in (path,*path.parents)),'symlink/redirected path')

def sync_dir(path):
 fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
 try:os.fsync(fd)
 finally:os.close(fd)

def dirs(path):
 missing=[];current=path
 while not current.exists():check(not current.is_symlink(),'parent symlink');missing.append(current);current=current.parent
 real_path(current)
 for p in reversed(missing):p.mkdir(mode=0o700);sync_dir(p.parent);sync_dir(p)

def file_hash(path):
 real_path(path);s=path.lstat();check(stat.S_ISREG(s.st_mode),'nonregular input')
 h=hashlib.sha256()
 with path.open('rb') as f:
  before=os.fstat(f.fileno())
  for raw in iter(lambda:f.read(65536),b''):h.update(raw)
  after=os.fstat(f.fileno())
 check((before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)==(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns),'input changed while read')
 return s.st_size,h.hexdigest()

def inspect_tar(path,fixed=True):
 if fixed:check(file_hash(path)==TAR_PIN,'actual Native2 TAR hash/size mismatch')
 rows=[];names=set();selected=[]
 with tarfile.open(path,'r:gz') as archive:
  for m in archive.getmembers():
   name=relative(m.name.rstrip('/'));check(name not in names,'duplicate TAR path');names.add(name)
   check((m.isfile() or m.isdir()) and not (m.mode&0o7000),'link/special/privileged TAR member')
   chosen=name=='frontend/build' or name.startswith('frontend/build/') or name in TARGETS[1:]
   check(chosen or name=='release/release-intent-v5.json','unexpected TAR path')
   h=None
   if m.isfile():
    with archive.extractfile(m) as f:
     digest=hashlib.sha256();size=0
     for raw in iter(lambda:f.read(65536),b''):digest.update(raw);size+=len(raw)
    check(size==m.size,'TAR body size mismatch');h=digest.hexdigest()
   row={'path':name,'bytes':m.size,'sha256':h,'mode':m.mode,'directory':m.isdir()};rows.append(row)
   if chosen:selected.append(row)
   if fixed and name=='release/release-intent-v5.json':check((m.size,h)==(1796716,INTENT),'tracked intent witness mismatch')
 if fixed:
  check(len(rows)==402 and sum(not x['directory'] for x in rows)==396 and sum(x['bytes'] for x in rows if not x['directory'])==14199926,'actual TAR layout mismatch')
  check(sum(not x['directory'] for x in selected)==395 and sum(x['path'].startswith('frontend/build/') and not x['directory'] for x in selected)==393,'selected layout mismatch')
 return selected

def disk_plan(selected,free,block=4096):
 files=[x for x in selected if not x['directory']];allocated=sum(((x['bytes']+block-1)//block)*block for x in files)
 identity=next((x['bytes'] for x in files if x['path']==TARGETS[2]),0)
 identity_tmp=((identity+block-1)//block)*block
 need=allocated+META_CAP+identity_tmp+FLOOR
 return {'selected_bytes':sum(x['bytes'] for x in files),'staging_allocated_upper':allocated,'metadata_reserve':META_CAP,'later_original_API_identity_temp_reserve':identity_tmp,'remaining_floor':FLOOR,'floor_policy':'stager conservative decision only, not AGENTS','required_free':need,'live_free':free,'fits':free>=need,'preserved_old_bytes_new_allocation':0}

def target_snapshot(root,name,uid):
 path=root/relative(name)
 if not path.exists() and not path.is_symlink():return None
 real_path(path);rows=[]
 def walk(p):
  real_path(p);s=p.lstat();check(s.st_uid==uid and (stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode)),'foreign/special existing target')
  rows.append({'path':p.relative_to(path).as_posix(),'id':[s.st_dev,s.st_ino,s.st_mode,s.st_mtime_ns],'bytes':s.st_size if p.is_file() else 0,'sha256':file_hash(p)[1] if p.is_file() else None})
  if p.is_dir():
   for child in sorted(p.iterdir()):walk(child)
 walk(path);return rows

def move_noreplace(source,destination):
 # No fallback to overwrite-capable rename. Kernel support remains an actual-run prerequisite.
 libc=ctypes.CDLL(None,use_errno=True);fn=getattr(libc,'renameat2',None);check(fn is not None,'renameat2 NOREPLACE unavailable')
 fn.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint];fn.restype=ctypes.c_int
 if fn(-100,os.fsencode(source),-100,os.fsencode(destination),1):raise OSError(ctypes.get_errno(),'NOREPLACE move refused',str(destination))
 sync_dir(source.parent)
 if destination.parent!=source.parent:sync_dir(destination.parent)

def adopt(root,task,old,uid,event,mover=move_noreplace,new=None):
 for name in TARGETS:
  target=root/name;staged=task/'staged'/name;preserved=task/'preserved'/name
  check(target_snapshot(root,name,uid)==old[name],'external target change; no overwrite/rollback')
  real_path(staged)
  if new is not None:check(target_snapshot(task/'staged',name,uid)==new[name],'staged target changed')
  dirs(target.parent);dirs(preserved.parent)
  check(staged.stat().st_dev==target.parent.stat().st_dev==task.stat().st_dev,'cross-filesystem adoption refused')
  if old[name] is not None:event('BEFORE_PRESERVE',{'target':name});mover(target,preserved);event('PRESERVED',{'target':name})
  event('BEFORE_INSTALL',{'target':name});mover(staged,target);event('INSTALLED',{'target':name})

def extract_selected(path,task,selected):
 by_name={x['path']:x for x in selected}
 with tarfile.open(path,'r:gz') as archive:
  for member in archive:
   name=relative(member.name.rstrip('/'))
   if name not in by_name:continue  # tracked intent is never written
   row=by_name[name];destination=task/'staged'/name
   if row['directory']:dirs(destination);continue
   dirs(destination.parent);h=hashlib.sha256()
   with archive.extractfile(member) as src,destination.open('xb') as dest:
    for raw in iter(lambda:src.read(65536),b''):dest.write(raw);h.update(raw)
    os.fchmod(dest.fileno(),row['mode']);dest.flush();os.fsync(dest.fileno())
   check((destination.stat().st_size,h.hexdigest())==(row['bytes'],row['sha256']),'staged data mismatch');sync_dir(destination.parent)
 for row in sorted(selected,key=lambda x:x['path'].count('/'),reverse=True):
  if row['directory']:p=task/'staged'/row['path'];os.chmod(p,row['mode']);sync_dir(p)
 check(file_hash(path)==TAR_PIN,'original TAR changed during staging')

def verify_staged(task,selected):
 for row in selected:
  p=task/'staged'/row['path'];real_path(p)
  check((p.is_dir() if row['directory'] else p.is_file()) and stat.S_IMODE(p.stat().st_mode)==row['mode'],'staged type/mode changed')
  if not row['directory']:check(file_hash(p)==(row['bytes'],row['sha256']),'staged bytes changed')

def gate_exception(error):
 message=str(error).encode('utf-8')
 return {'type':type(error).__name__,'message_prefix_utf8':message[:512].decode('utf-8',errors='replace'),'message_bytes':len(message),'message_sha256':sha(message),'message_truncated':len(message)>512,'timed_out':isinstance(error,subprocess.TimeoutExpired),'timeout_seconds':getattr(error,'timeout',None)}

def stream_bytes(value):
 if value is None:return None
 check(isinstance(value,(bytes,str)),'unexpected captured stream type')
 return value if isinstance(value,bytes) else value.encode('utf-8')

def gate_refusal_bytes(records,error,cap=META_CAP):
 check(cap>=4096,'receipt cap too small');remaining=cap//4;items=[]
 for row in records[:64]:
  item={k:v for k,v in row.items() if k not in {'stdout','stderr'}}
  for name in ('stdout','stderr'):
   original=row.get(name);raw=stream_bytes(original)
   if raw is None:item[name]={'available':False,'original_bytes':None,'sha256':None,'retained_bytes':0,'base64':None,'truncated':False,'not_received_not_measured_zero':True};continue
   prefix=raw[:remaining];remaining-=len(prefix)
   item[name]={'available':True,'original_type':type(original).__name__,'str_encoding_if_needed':'utf-8' if isinstance(original,str) else None,'original_bytes':len(raw),'sha256':sha(raw),'retained_bytes':len(prefix),'base64':base64.b64encode(prefix).decode('ascii'),'truncated':len(prefix)!=len(raw)}
  items.append(item)
 envelope={'state':'ORIGINAL_PREFLIGHT_REFUSAL_RAW_RECEIPT','error':gate_exception(error),'records_total':len(records),'records_retained':len(items),'record_count_truncated':len(items)!=len(records),'records':items,'serialized_cap_bytes':cap,'raw_prefix_budget_bytes':cap//4,'no_app_receipt_write':True}
 raw=encode(envelope)
 if len(raw)>cap:
  raw=encode({'state':'ORIGINAL_PREFLIGHT_REFUSAL_RAW_RECEIPT_METADATA_CAP','error':gate_exception(error),'records_total':len(records),'records_retained':0,'record_count_truncated':True,'metadata_and_raw_not_retained_due_cap':True,'uncapped_receipt_bytes':len(raw),'uncapped_receipt_sha256':sha(raw),'serialized_cap_bytes':cap,'no_app_receipt_write':True})
 check(len(raw)<=cap,'bounded refusal envelope overflow');return raw

def preflight(expected,records):
 try:_preflight_body(expected,records)
 except BaseException as error:
  sys.stderr.write(gate_refusal_bytes(records,error).decode('utf-8'));sys.stderr.flush()
  raise

def _preflight_body(expected,records):
 check(re.fullmatch('[0-9a-f]{40}',expected or '') and expected not in {A,J,B},'exact prospective normal-merge D required')
 real_path(APP)
 for name,digest in ENTRY.items():check(file_hash(APP/name)[1]==digest,'original guard/import bytes changed')
 check(file_hash(APP/'release/release-intent-v5.json')[1]==INTENT,'current tracked intent mismatch')
 check(not any(k.startswith('GIT_CONFIG') or k in {'GIT_DIR','GIT_WORK_TREE','GIT_INDEX_FILE','GIT_OBJECT_DIRECTORY','GIT_ALTERNATE_OBJECT_DIRECTORIES'} for k in os.environ),'unexpected Git routing environment; do not clear')
 def command(argv):
  try:result=subprocess.run(argv,cwd=APP,env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'},capture_output=True,timeout=45)
  except BaseException as error:
   records.append({'argv':argv,'exit':getattr(error,'returncode',None),'exception':gate_exception(error),'stdout':getattr(error,'stdout',getattr(error,'output',None)),'stderr':getattr(error,'stderr',None)})
   raise
  records.append({'argv':argv,'exit':result.returncode,'stdout':result.stdout,'stderr':result.stderr});check(sum(len(x['stdout'])+len(x['stderr']) for x in records)<=META_CAP//2,'raw gate receipt bound')
  check(result.returncode==0,'original read-only gate failed');return result.stdout.decode().strip()
 def git(*args):return command(['git','--no-optional-locks',*args])
 check(git('rev-parse','HEAD')==expected and git('rev-parse','HEAD^{tree}')==TREE,'Main D/tree mismatch')
 check(git('show','-s','--format=%P',expected)==J+' '+B,'expected normal merge parents mismatch')
 check(git('symbolic-ref','--short','HEAD')=='hotfix/prod-snap-meta-final' and git('status','--porcelain','--untracked-files=no')=='','Main branch/tracked state mismatch')
 check(git('ls-files','--',*TARGETS)=='','generated target is tracked')
 check(git('ls-remote','--exit-code','origin','refs/heads/hotfix/prod-snap-meta-final').split()[0]==expected,'fresh origin D mismatch')
 guard=json.loads(command([sys.executable,'-B','scripts/production_release_guard.py','status']))
 check(guard.get('active') is False and guard.get('incomplete_lease_directory',False) is False,'original guard not inactive')
 check(git('rev-parse','HEAD')==expected and git('status','--porcelain','--untracked-files=no')=='','Main changed during gate')

def main(argv=None):
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--execute',action='store_true');p.add_argument('--expected-d');args=p.parse_args(argv)
 if not args.execute:
  print(json.dumps({'state':'INERT_PLAN_NO_COMMANDS_OR_WRITES','targets':TARGETS,'never_write':'release/release-intent-v5.json','required':'Owner approval + actual normal merge D, then --execute --expected-d fullSHA','floor':FLOOR}));return 0
 check(os.name=='posix' and not sys.flags.optimize,'real POSIX/assertions required');records=[];task=None;meta_used=0;events=[]
 try:
  preflight(args.expected_d,records);selected=inspect_tar(TAR);uid=os.geteuid();old={name:target_snapshot(APP,name,uid) for name in TARGETS}
  plan=disk_plan(selected,shutil.disk_usage(APP).free,os.statvfs(APP).f_frsize);check(plan['fits'],'insufficient live space; no target mutation')
  check(len(encode(old))+sum(len(x['stdout'])+len(x['stderr']) for x in records)<META_CAP//2,'metadata bound before mutation')
  dirs(BASE);task=BASE/('AMASI-AI-MANAGEMENT-20261226-root-B3B-MAIN-STAGE-'+uuid.uuid4().hex);task.mkdir(mode=0o700);sync_dir(BASE)
  def put(name,raw):
   nonlocal meta_used
   check(meta_used+len(raw)<=META_CAP and shutil.disk_usage(APP).free>=FLOOR+len(raw),'bounded receipt write refused');path=task/name
   with path.open('xb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
   sync_dir(task);meta_used+=len(raw)
  def event(phase,details):
   row={'phase':phase,'utc':now(),**details};events.append(row);put('phase-%02d.json'%len(events),encode(row))
  put('START.json',encode({'state':'STAGING_ONLY_NOT_PREPARE_OR_PUBLICATION','D':args.expected_d,'tree':TREE,'B':B,'tar':TAR_PIN,'disk':plan,'old':old}))
  for i,row in enumerate(records):
   for stream in ('stdout','stderr'):put('gate-%02d.%s'%(i,stream),row[stream])
   put('gate-%02d.json'%i,encode({k:v for k,v in row.items() if k not in {'stdout','stderr'}}))
  event('BEFORE_EXTRACT',{});extract_selected(TAR,task,selected);event('STAGED_VERIFIED',{'files':395,'bytes':plan['selected_bytes']})
  verify_staged(task,selected);new={name:target_snapshot(task/'staged',name,uid) for name in TARGETS}
  second=[];preflight(args.expected_d,second)
  for i,row in enumerate(second):
   for stream in ('stdout','stderr'):put('pre-adopt-%02d.%s'%(i,stream),row[stream])
   put('pre-adopt-%02d.json'%i,encode({k:v for k,v in row.items() if k not in {'stdout','stderr'}}))
  check(shutil.disk_usage(APP).free>=FLOOR+META_CAP-meta_used+plan['later_original_API_identity_temp_reserve'],'remaining space changed before adoption')
  adopt(APP,task,old,uid,event,new=new)
  event('DONE',{'state':'THREE_TARGETS_STAGED_ONLY_ROOT_ORIGINAL_APIS_STILL_REQUIRED'})
  print(json.dumps({'state':'STAGED_ONLY_NOT_RELEASE_ACCEPTANCE','task':str(task),'original_materialize_verify_prepare':'NOT_RUN','rollback':'NONE; preserved originals remain; never overwrite external changes'}));return 0
 except BaseException as error:
  if task is not None:
   try:put('FAILURE.json',encode({'state':'PARTIAL_RETAINED_NO_ROLLBACK','error':repr(error),'events':events}))
   except BaseException:pass
  print(json.dumps({'state':'STAGER_REFUSED_OR_PARTIAL_NO_ACCEPTANCE','error':repr(error),'task':None if task is None else str(task),'no_automatic_rollback':True}),file=sys.stderr)
  raise

if __name__=='__main__':raise SystemExit(main())
