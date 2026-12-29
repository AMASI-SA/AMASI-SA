"""Owned Linux FS-only stager probe; no Main gate, execution, adoption or publication authority."""
from pathlib import Path
import argparse,datetime,errno,hashlib,importlib.util,json,os,stat,sys,tempfile,time

OP_NAME='STAGE-B3B-MAIN-GENERATED-02.py'
OP_PIN=(16354,'09b1cb479d7516560eb504240f827275fdedf8dc3f43b51737c9fc59421783c9')
BASE=Path('/app/.release-preserved')
TAR=BASE/'AMASI-AI-MANAGEMENT-20261226-root-B3B-NATIVE-RECOVERY-RUN-88c00530e42f4628959368b80f959d0c/mirrors/native/generated-package-inputs.tar.gz'
TAR_PIN=(4108716,'0e9eb2d8f7fcffae4f71f5b060a0a666b1b64d379d39093d44f0120c9a865f9c')
TARGETS=('frontend/build','frontend/.release/reproducible-build.json','backend/release_identity.json')
CAP=65536
sha=lambda b:hashlib.sha256(b).hexdigest()
def need(ok,reason):
 if not ok:raise RuntimeError(reason)
def real(p):
 need(p.is_absolute() and p.resolve()==p and all(not x.is_symlink() for x in (p,*p.parents)),'redirected path')
def digest(p):
 real(p);s=p.lstat();need(stat.S_ISREG(s.st_mode),'not regular');h=hashlib.sha256()
 with p.open('rb') as f:
  before=os.fstat(f.fileno())
  for b in iter(lambda:f.read(65536),b''):h.update(b)
  after=os.fstat(f.fileno())
 need((before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)==(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns),'read changed')
 return s.st_size,h.hexdigest()
p=argparse.ArgumentParser(description=__doc__);p.add_argument('--operator',required=True);p.add_argument('--expected-sha256',required=True);p.add_argument('--tar',default=str(TAR));a=p.parse_args()
need(os.name=='posix' and sys.platform=='linux' and not sys.flags.optimize and sys.dont_write_bytecode,'Linux/nonoptimized/bytecode-off invocation required')
op=Path(a.operator);real(op)
need(op.name==OP_NAME and op.parent.parent==BASE and op.parent.name.startswith('AMASI-AI-MANAGEMENT-20261226-root-B3B-'),'operator outside owned B3B input carrier')
need(op.stat().st_uid==os.geteuid() and op.parent.stat().st_uid==os.geteuid(),'foreign operator/carrier')
need(a.expected_sha256==OP_PIN[1] and digest(op)==OP_PIN,'operator pin mismatch')
need(Path(a.tar)==TAR and digest(TAR)==TAR_PIN,'fixed accepted Native2 TAR required')
ROOT=Path(tempfile.mkdtemp(prefix='amasi-b3b-stager-fs-probe-',dir='/tmp'));real(ROOT)
need(ROOT.parent==Path('/tmp') and ROOT.stat().st_uid==os.geteuid() and stat.S_IMODE(ROOT.stat().st_mode)==0o700,'owned fresh temporary root required')
started=time.monotonic();uid=os.geteuid();attempts=[];cases=[];moves=[];m=None

def fenced(value):
 if isinstance(value,int):value=os.readlink('/proc/self/fd/'+str(value))
 path=Path(os.fsdecode(value));need(path.is_absolute(),'relative mutation refused')
 resolved=path.resolve();need(resolved==ROOT or resolved.is_relative_to(ROOT),'write outside exact owned root')
 return path

def audit(event,args):
 forbidden=event.startswith(('subprocess.','socket.','os.system','os.exec','os.spawn','os.fork'))
 forbidden=forbidden or event in {'os.remove','os.rmdir','os.rename','os.link','os.symlink','shutil.rmtree'}
 if forbidden:
  if len(attempts)<32:attempts.append(event)
  raise RuntimeError('FS_PROBE_FORBIDDEN_OPERATION:'+event)
 if event=='open':
  flags=args[2] if len(args)>2 else 0
  if flags and flags&(os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND):fenced(args[0])
 if event in {'os.mkdir','os.chmod','os.chown','os.utime','os.truncate'}:fenced(args[0])
 if event=='import' and str(args[0]).split('.')[0] in {'mezan_mcp','snapchat_v2','motor','pymongo','dotenv','requests','httpx'}:
  if len(attempts)<32:attempts.append('Source/SDK import')
  raise RuntimeError('FS_PROBE_FORBIDDEN_IMPORT')
sys.addaudithook(audit)

def mkdir(p):fenced(p);m.dirs(p);return p
def write(p,b):
 fenced(p);mkdir(p.parent)
 with p.open('xb') as f:f.write(b);f.flush();os.fsync(f.fileno())
 m.sync_dir(p.parent)
def mover(source,destination):
 for path in (source,destination):fenced(path);real(path.parent)
 need(source!=destination and source.exists() and not source.is_symlink(),'invalid fixture move')
 # Delegates to actual reviewed libc renameat2, not a replacement syscall/mock.
 m.move_noreplace(source,destination);moves.append((str(source.relative_to(ROOT)),str(destination.relative_to(ROOT))))
def snapshots(root):return {name:m.target_snapshot(root,name,uid) for name in TARGETS}
def expected_refusal(fn,text):
 try:fn()
 except RuntimeError as error:need(text in str(error),'wrong refusal');return
 raise RuntimeError('expected refusal absent')
def tiny(label):
 main=mkdir(ROOT/label/'main');task=mkdir(ROOT/label/'task')
 for name in TARGETS:
  leaf=name+'/old.bin' if name==TARGETS[0] else name
  staged=name+'/new.bin' if name==TARGETS[0] else name
  write(main/leaf,b'OLD-SYNTHETIC:'+name.encode())
  write(task/'staged'/staged,b'NEW-SYNTHETIC:'+name.encode())
 return main,task,snapshots(main),snapshots(task/'staged')
def verify_files(root,selected):
 expected={r['path']:r for r in selected if not r['directory']};actual={}
 for path in root.rglob('*'):
  s=path.lstat();need(s.st_uid==uid and not path.is_symlink() and (stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode)),'unexpected extracted type/owner')
  if path.is_file():actual[path.relative_to(root).as_posix()]={'bytes':s.st_size,'mode':stat.S_IMODE(s.st_mode),'sha256':digest(path)[1]}
 need(set(actual)==set(expected),'selected file set changed')
 for name,row in expected.items():need(actual[name]=={k:row[k] for k in ('bytes','mode','sha256')},'selected file record changed')
 for row in selected:
  if row['directory']:
   path=root/row['path'];need(path.is_dir() and stat.S_IMODE(path.stat().st_mode)==row['mode'],'selected directory changed')
 return {'files':len(actual),'bytes':sum(r['bytes'] for r in actual.values()),'records_sha256':sha(json.dumps(actual,sort_keys=True,separators=(',',':')).encode())}

def directory_sync_filehash():
 path=mkdir(ROOT/'basic');write(path/'sample',b'owned-fixture');m.sync_dir(path)
 need(m.file_hash(path/'sample')==(13,sha(b'owned-fixture')),'file hash mismatch')
 return {'real_directory_fsync':True,'real_filehash':True}
def native_extraction():
 global selected,native_task,native_records
 selected=m.inspect_tar(TAR);need(sum(not r['directory'] for r in selected)==395,'selected395 required')
 block=os.statvfs(ROOT).f_frsize;need(0<block<=1024**2,'unsupported allocation block')
 need(m.FLOOR==24*1024**2 and m.META_CAP==1024**2,'reviewed policies changed')
 allocated=sum(((r['bytes']+block-1)//block)*block for r in selected if not r['directory'])
 free=os.statvfs(ROOT).f_bavail*block
 need(free>=allocated+m.FLOOR+m.META_CAP+1024**2,'temporary filesystem floor/reserve unavailable')
 native_task=mkdir(ROOT/'native-task');m.extract_selected(TAR,native_task,selected);m.verify_staged(native_task,selected)
 native_records=verify_files(native_task/'staged',selected)
 need(not (native_task/'staged/release/release-intent-v5.json').exists(),'tracked intent extracted')
 return {**native_records,'selected_directories':sum(r['directory'] for r in selected),'tmp_free_gate_passed':True,'runtime_policies_unchanged':True}
def noreplace_success():
 path=mkdir(ROOT/'noreplace-ok');write(path/'source',b'source');before=(path/'source').stat();mover(path/'source',path/'destination');after=(path/'destination').stat()
 need(not (path/'source').exists() and (path/'destination').read_bytes()==b'source' and (before.st_dev,before.st_ino)==(after.st_dev,after.st_ino),'move identity lost')
 return {'real_renameat2_success':True}
def noreplace_occupied():
 path=mkdir(ROOT/'noreplace-occupied');write(path/'source',b'keep-source');write(path/'destination',b'keep-occupant');before=[m.target_snapshot(path,n,uid) for n in ('source','destination')]
 try:mover(path/'source',path/'destination')
 except OSError as error:need(error.errno==errno.EEXIST,'unsupported/unexpected NOREPLACE refusal')
 else:raise RuntimeError('occupied destination overwritten')
 need([m.target_snapshot(path,n,uid) for n in ('source','destination')]==before,'occupied move changed original')
 return {'occupied_refused_EEXIST':True,'both_originals_unchanged':True}
def adopt_three():
 main=mkdir(ROOT/'native-adopt-main')
 for name in TARGETS:write(main/(name+'/old.bin' if name==TARGETS[0] else name),b'OLD-SYNTHETIC:'+name.encode())
 old=snapshots(main);new=snapshots(native_task/'staged');events=[]
 m.adopt(main,native_task,old,uid,lambda phase,detail:events.append((phase,detail)),mover=mover,new=new)
 need(snapshots(main)==new,'installed identities differ')
 need(snapshots(native_task/'preserved')==old,'preserved original identities differ')
 need(len(events)==12 and [x[0] for x in events]==['BEFORE_PRESERVE','PRESERVED','BEFORE_INSTALL','INSTALLED']*3,'adoption event sequence changed')
 installed=verify_files(main,selected);need(installed==native_records,'installed395 changed')
 return {**installed,'three_targets_adopted_in_fixture_only':True,'three_originals_preserved_same_identity':True,'events':len(events),'automatic_rollback':False}
def staged_tamper():
 main,task,old,new=tiny('staged-tamper');path=task/'staged/frontend/build/new.bin'
 with path.open('ab') as f:f.write(b'+TAMPER');f.flush();os.fsync(f.fileno())
 count=len(moves);events=[]
 expected_refusal(lambda:m.adopt(main,task,old,uid,lambda p,d:events.append(p),mover=mover,new=new),'staged target changed')
 need(snapshots(main)==old and len(moves)==count and events==[] and not (task/'preserved').exists(),'tamper refusal clobbered targets')
 need(path.read_bytes().endswith(b'+TAMPER'),'tamper evidence removed')
 return {'refused_before_move':True,'old_targets_unchanged':True,'tamper_retained':True}
def target_tamper():
 main,task,old,new=tiny('target-tamper');path=main/'frontend/build/old.bin'
 with path.open('ab') as f:f.write(b'+EXTERNAL-CHANGE');f.flush();os.fsync(f.fileno())
 changed=snapshots(main);count=len(moves);events=[]
 expected_refusal(lambda:m.adopt(main,task,old,uid,lambda p,d:events.append(p),mover=mover,new=new),'external target change; no overwrite/rollback')
 need(snapshots(main)==changed and snapshots(task/'staged')==new and len(moves)==count and events==[],'external change clobbered or rollback attempted')
 return {'refused_before_move':True,'current_changed_target_retained':True,'staged_targets_unchanged':True,'automatic_rollback':False}

REQUESTED=[directory_sync_filehash,native_extraction,noreplace_success,noreplace_occupied,adopt_three,staged_tamper,target_tamper]
failure=None
try:
 spec=importlib.util.spec_from_file_location('owned_stager02_fs_probe',op);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
 need(m.TAR==TAR and m.TAR_PIN==TAR_PIN and m.TARGETS==TARGETS,'operator interface/pins changed')
 for fn in REQUESTED:
  try:details=fn();cases.append({'name':fn.__name__,'result':'PASS','details':details})
  except BaseException as error:
   failure={'type':type(error).__name__,'prefix':str(error)[:512]};cases.append({'name':fn.__name__,'result':'FAIL','error':failure});break
except BaseException as error:failure={'type':type(error).__name__,'prefix':str(error)[:512]}
for fn in REQUESTED[len(cases):]:cases.append({'name':fn.__name__,'result':'NOT_RUN'})
try:need(digest(op)==OP_PIN and digest(TAR)==TAR_PIN,'readonly input changed')
except BaseException as error:failure={'type':type(error).__name__,'prefix':str(error)[:512]}
ok=not failure and not attempts and all(c['result']=='PASS' for c in cases)
result={'state':'LINUX_STAGER_FS_PROTOCOL_PASS_NOT_MAIN_ADOPTION' if ok else 'LINUX_STAGER_FS_PROBE_FAILED_RETAINED','utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'operator':OP_PIN,'tar':TAR_PIN,'probe_sha256':sha(Path(__file__).read_bytes()),'cases':cases,'requested':len(REQUESTED),'passed':sum(c['result']=='PASS' for c in cases),'failed':sum(c['result']=='FAIL' for c in cases),'not_run':sum(c['result']=='NOT_RUN' for c in cases),'failure':failure,'forbidden_attempts':attempts,'fixture_moves':len(moves),'private_owned_fixture_root':str(ROOT),'elapsed_seconds_not_performance_proof':time.monotonic()-started,'limits':'Exact reviewed ctypes renameat2 is not syscall-audit covered; all its arguments are fenced by delegating wrapper. Not syscall-wide isolation or hard I/O/memory timeout. No Main/preflight/execute/guard/Git/child/network/Source/SDK or publication. No deletes/cleanup/rollback; source and fixtures retained. Runtime FLOOR/META_CAP unchanged; space checked on tmp only, not app.'}
raw=(json.dumps(result,sort_keys=True,indent=2)+'\n').encode();need(len(raw)<=CAP,'result metadata cap')
receipt=ROOT/'STAGER-LINUX-FS-PROBE-RESULT-01.json'
with receipt.open('xb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
if m is not None:m.sync_dir(ROOT)
print(json.dumps(result,sort_keys=True),flush=True)
raise SystemExit(0 if ok else 1)
