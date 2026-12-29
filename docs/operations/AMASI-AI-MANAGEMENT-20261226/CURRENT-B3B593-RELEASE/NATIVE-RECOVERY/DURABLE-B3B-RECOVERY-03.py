"""One separately authorized recovery. Import-safe stdlib capture; not release authority."""
from pathlib import Path
import argparse, ast, datetime, hashlib, json, os, re, selectors, shutil, stat, subprocess, sys, tempfile, time

CAP, FLOOR, JSON_MAX, CHUNK, SLOT = 16*1024**2, 24*1024**2, 2*1024**2, 65536, 65536
PREFIX = 'AMASI-AI-MANAGEMENT-20261226-root-B3B-NATIVE-RECOVERY-'
BASE = Path('/app/.release-preserved')
A, J, B = 'b0d0f8e57cbf71ea7f3e5a8204b8767d7eb2f182', '0c42a172cc85eda26e1781b50dbaebfd19d5176d', '3b593eebec4aa0a82a02992320ff2f053967c40b'
RG, CANDIDATE = 'rg5-aaa12e7b07837829e465e6ac0b8bbb4cef19bfcccd135a8474141e7cea5a286c', 'e30a67d96eb0eae266be8794c5e8e8527db3bee107603b2141011959ad440c21'
BOOT, OUTER = 'BOOTSTRAP-B0D0-B3B-01.py', 'OUTER-CAPTURE-B0D0-B3B-01.py'
PINS = {BOOT:(11653,'af2795fe68723e5810bc2896cf3af613e045cc7844142304dffe3c3e930d0c3c'), OUTER:(6158,'c36adff43a8713cb853c1768e5a6dd4d93f6996e61a3fa7b3a758f37f823939d'), 'linux_rehearsal.py':(24271,'7fcda9469348654201ceded2e8b6a5f2b682e3a685b497e4c101e0de92ae9457'), 'proof_check.py':(4331,'5303e40fce095078264d159557f9ed6fc912cb9f767c9aca03b7dcb6762e9429'), 'REVIEWED-ENTRYPOINTS.json':(5233,'b161ed24bb468da8977b28e3ad353b2c27adcf69f58a8977f8a1ac3f619046c8'), 'RUNTIME-FILES-MANIFEST.json':(541,'44ad6485eb4eb51ee82ce9878317edab7123fe9f301340b425a08d4677aeae77')}
TOP = {
 'outer':{BOOT,'OUTER-START.json','CHILD-PLANNED.json','CHILD-SPAWNED.json','RESULT.json','OUTER-ERROR.txt','bootstrap.stdout','bootstrap.stderr'},
 'launcher':{'BOOTSTRAP.py','INPUTS.json','PREFLIGHT.json','PREFLIGHT-COMMANDS.json','PREFLIGHT-REFUSAL.json','BOOTSTRAP-REFUSAL.json','LAUNCH.json','MONITOR-START.json','NATIVE-SPAWN.json','COMPLETION.json','exit','monitor.py','native.stdout','native.stderr','monitor.stdout','monitor.stderr',*PINS.keys()}-{BOOT,OUTER},
 'native':{'INPUTS.json','COMMANDS.json','MAIN-BEFORE.json','MAIN-AFTER.json','MAIN-OBSERVATIONS.json','SOURCE-TREES.json','RESULT.json','MANIFEST.json','OWNED-GIT-REMOVED.json','OWNED-GIT-RESTORED.json','linux_rehearsal.py','proof_check.py','REVIEWED-ENTRYPOINTS.json'},
}
OUTPUTS = {'outputs/release-intent-v5.json','outputs/build-meta.json','outputs/reproducible-build.json','outputs/backend-release-identity.json','generated-package-inputs.tar.gz'}
DYNAMIC = {'launcher':{'PREFLIGHT-COMMANDS.json'}, 'native':{'COMMANDS.json','MAIN-OBSERVATIONS.json'}}
sha = lambda raw: hashlib.sha256(raw).hexdigest()
now = lambda: datetime.datetime.now(datetime.timezone.utc).isoformat()
encode = lambda value: (json.dumps(value,sort_keys=True,indent=2)+'\n').encode()

def check(value, reason):
 if not value: raise RuntimeError(reason)

def rel(name):
 p=Path(name); check(name and not p.is_absolute() and '\\' not in name and '..' not in p.parts and p.as_posix()==name,'path escape'); return p

def identity(path):
 check(path.is_absolute() and path.resolve()==path,'redirected path')
 check(all(not p.is_symlink() for p in (path,*path.parents)),'symlink ancestry')
 s=path.lstat(); check(stat.S_ISDIR(s.st_mode) and s.st_uid==os.geteuid(),'directory owner/type'); return (s.st_dev,s.st_ino,s.st_uid)

def regular(root,name,limit=None):
 path=root/rel(name); check(all(not p.is_symlink() for p in (path,*path.parents)),'symlink input')
 check(path.resolve().is_relative_to(root.resolve()),'input escape')
 check(stat.S_ISREG(path.lstat().st_mode),'nonregular input')
 f=os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb')
 s=os.fstat(f.fileno())
 if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.geteuid() or (limit is not None and s.st_size>limit):
  f.close(); raise RuntimeError('nonregular input or original input exceeds explicit bound')
 return f,s

def body(root,name,limit=JSON_MAX):
 with regular(root,name,limit)[0] as f:
  before=os.fstat(f.fileno()); raw=f.read(); after=os.fstat(f.fileno())
  check((before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)==(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns),'changing snapshot')
 return raw

def sync_directory(path):
 fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
 try: os.fsync(fd)
 finally: os.close(fd)

def durable_dirs(path,before_write=lambda n:None):
 missing=[]; current=path
 while not current.exists():
  check(not current.is_symlink(),'new directory symlink'); missing.append(current); current=current.parent
 check(current.is_dir() and current.resolve()==current and not current.is_symlink(),'directory ancestor redirect')
 for directory in reversed(missing):
  before_write(4096); directory.mkdir(mode=0o700)
  sync_directory(directory.parent); sync_directory(directory)  # persist each new name and its own metadata

def optional_json(root,name):
 if not (root/name).exists(): return None
 try: return json.loads(body(root,name))
 except (json.JSONDecodeError,UnicodeDecodeError): return None  # provisional producer rewrite, never terminal proof
 except RuntimeError as error:
  if str(error)=='changing snapshot': return None
  raise

class Budget:
 def __init__(self,root,cap=CAP,floor=FLOOR,free=None):
  self.root,self.cap,self.floor=root,cap,floor; self.free=free or (lambda:shutil.disk_usage(root).free)
 def used(self):
  total=0
  for p in self.root.rglob('*'):
   check(not p.is_symlink(),'sink symlink');
   if p.is_file(): total+=p.stat().st_size
  return total
 def guard(self,n): check(self.used()+n<=self.cap and self.free()-n>=self.floor,'RESOURCE_REFUSAL cap/freefloor')
 def path(self,name):
  p=self.root/rel(name)
  for q in (self.root,p.parent,*p.parent.parents):
   check(not q.is_symlink(),'sink parent symlink')
  self.guard(0); durable_dirs(p.parent,self.guard)
  check(p.parent.resolve().is_relative_to(self.root) and not p.is_symlink(),'sink redirect'); return p
 def append(self,name,raw):
  p=self.path(name); self.guard(len(raw))
  with p.open('ab') as f: f.write(raw); f.flush(); os.fsync(f.fileno())
 def put(self,name,raw,replace=False):
  p=self.path(name); check(replace or not p.exists(),'existing immutable sink file')
  temp=p.with_name(p.name+'.part'); check(not temp.exists() and not temp.is_symlink(),'existing staging file')
  self.guard(len(raw))  # old body + full new staging peak, not net replacement size
  with temp.open('xb') as f:
   for offset in range(0,len(raw),CHUNK): self.guard(min(CHUNK,len(raw)-offset)); f.write(raw[offset:offset+CHUNK]); f.flush(); os.fsync(f.fileno())
  self.guard(0); os.replace(temp,p)
  sync_directory(p.parent)
 def status(self,value):
  raw=encode(value); check(len(raw)<=SLOT,'status slot full'); self.guard(0)
  with (self.root/'STATUS-SLOT.json').open('r+b') as f: f.write(raw+b' '*(SLOT-len(raw))); f.flush(); os.fsync(f.fileno())

def resources():
 result={'app_free':shutil.disk_usage('/app').free,'tmp_free':shutil.disk_usage('/tmp').free}
 for n in ('memory.max','memory.current','memory.peak','memory.events'):
  p=Path('/sys/fs/cgroup')/n
  if p.is_file(): result[n]=p.read_text()[:4096]
 return result  # observation only, no reset-cause/limit-change claim

def launch(args):
 check(os.name=='posix' and not sys.flags.optimize,'real POSIX/assertions required')
 inputs=Path(args.inputs); identity(inputs)
 gate_raw=body(inputs,args.gate); check(sha(gate_raw)==args.gate_sha256,'Root gate bytes')
 gate=json.loads(gate_raw); stamp=datetime.datetime.fromisoformat(gate['observed_utc'])
 check(stamp.tzinfo is not None and 0<=(datetime.datetime.now(datetime.timezone.utc)-stamp).total_seconds()<=120,'fresh Root gate required')
 check(gate['HEAD']==J and gate['branch']=='hotfix/prod-snap-meta-final' and gate['tracked_clean'] is True and gate['guard']['active'] is False and gate['guard'].get('incomplete_lease_directory',False) is False,'Root original gate unavailable')
 sink=Path(args.sink); check(sink.parent==BASE and sink.name.startswith(PREFIX) and not sink.exists(),'exclusive sink namespace')
 check(BASE.parent.resolve()==BASE.parent and not BASE.is_symlink(),'preserved parent redirect')
 check(shutil.disk_usage('/app').free>=CAP+FLOOR,'RESOURCE_REFUSAL initial40MiB admission')
 durable_dirs(BASE); durable_dirs(sink); identity(sink); b=Budget(sink)
 payload={name:body(inputs,name) for name in (BOOT,OUTER)}
 for name,raw in payload.items(): check((len(raw),sha(raw))==PINS[name],'immutable input hash')
 code=Path(__file__).read_bytes()
 b.put('START.json',encode({'state':'START_BEFORE_TMP_OR_CHILD','utc':now(),'A':A,'J':J,'B':B,'RG':RG,'candidate':CANDIDATE,'old_outcome':'LOST_UNKNOWN_NO_GLOBAL_SETTLEMENT_PROOF','inputs':str(inputs),'gate_sha256':sha(gate_raw),'controller_sha256':sha(code),'payload_pins':PINS,'resources':resources(),'cap':CAP,'floor':FLOOR,'scope':'distinct recovery only; no publication authority'}))
 b.put('ROOT-GATE.json',gate_raw); b.put('controller.py',code)
 for name,raw in payload.items(): b.put(name,raw)
 b.put('STATUS-SLOT.json',b' '*SLOT)
 b.status({'state':'ARMED_CONTROLLER_OUTCOME_UNKNOWN','utc':now(),'old_outcome':'LOST_UNKNOWN','native_settlement':'NOT_INFERRED'})
 for name in ('outer.stdout','outer.stderr'): b.put(name,b'')
 child=None
 try:
  child=subprocess.Popen([sys.executable,'-B',str(sink/'controller.py'),'--run',str(sink)],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True,start_new_session=True)
  b.put('LAUNCH.json',encode({'state':'DETACHED_CONTROLLER_LAUNCHED_NOT_NATIVE_ACCEPTANCE','pid':child.pid,'utc':now(),'sink':str(sink)}))
 except BaseException as error:
  if child is not None and child.poll() is None: child.kill(); child.wait(timeout=10)
  b.status({'state':'LAUNCH_INCOMPLETE','error':repr(error),'detached_native_settlement':'NOT_INFERRED'}); raise
 try: print(json.dumps({'state':'LAUNCH_ONLY','sink':str(sink),'controller_pid':child.pid}),flush=True)
 except BrokenPipeError: pass  # persisted LAUNCH, not terminal lifetime, controls the worker

def stream_copy(src,name,b,dest,seen):
 f,s=regular(src,name)
 with f:
  key=(s.st_dev,s.st_ino,s.st_uid); prior=seen.get(dest)
  offset=prior['bytes'] if prior else 0
  check(prior is None or (prior['source_id']==list(key) and prior['mode']==format(s.st_mode,'06o')),'replaced original stream or mode')
  check(s.st_size>=offset,'truncated original stream')
  target=b.root/dest; check(not target.exists() or target.stat().st_size==offset,'sink prefix changed')
  h=hashlib.sha256(); remaining=offset
  while remaining:
   raw=f.read(min(CHUNK,remaining)); check(raw,'source prefix shortened'); h.update(raw); remaining-=len(raw)
  if prior:
   check(h.hexdigest()==prior['sha256'],'same-inode original prefix rewrite')
   check(sha(body(b.root,dest,CAP))==prior['sha256'] and format(target.stat().st_mode,'06o')==prior['sink_mode'],'captured sink prefix tamper')
  if not target.exists(): b.put(dest,b'')
  while offset<s.st_size:
   raw=f.read(min(CHUNK,s.st_size-offset)); check(raw,'source stream shortened'); b.append(dest,raw); h.update(raw); offset+=len(raw)
  check((os.fstat(f.fileno()).st_dev,os.fstat(f.fileno()).st_ino)==key[:2],'stream inode changed')
 seen[dest]={'source_id':list(key),'bytes':offset,'sha256':h.hexdigest(),'mode':format(s.st_mode,'06o'),'sink_mode':format(target.stat().st_mode,'06o'),'kind':'original-prefix-not-terminal'}

def control_pin(label,name,bootstrap):
 key=BOOT if (label=='launcher' and name=='BOOTSTRAP.py') or (label=='outer' and name==BOOT) else name
 if key in PINS: return PINS[key]
 if label=='launcher' and name=='monitor.py':
  values=[n.value.value for n in ast.walk(ast.parse(bootstrap)) if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='monitor' for t in n.targets) and isinstance(n.value,ast.Constant)]
  check(len(values)==1 and isinstance(values[0],str),'pinned Bootstrap monitor definition'); raw=values[0].encode(); return len(raw),sha(raw)
 return None

def snapshot(src,name,b,dest,seen,final=False,label='native'):
 if label=='launcher' and name=='exit':
  if not final: return  # open('x') precedes write/close; zero bytes are not an immutable terminal
  completion=optional_json(src,'COMPLETION.json')
  check(completion and completion.get('native_settled') is True and type(completion.get('exit_code')) is int,'terminal exit requires valid COMPLETION')
 limit=CAP if final else JSON_MAX
 try: raw=body(src,name,limit)
 except RuntimeError as error:
  if str(error)=='changing snapshot' and not final: return
  raise
 digest=sha(raw)
 if label=='launcher' and name=='exit': check(raw==(str(completion['exit_code'])+'\n').encode(),'terminal exit text mismatch')
 pin=control_pin(label,name,body(b.root,BOOT) if label=='launcher' and name=='monitor.py' else b'')
 if pin is not None:
  if not final and len(raw)<pin[0]: return  # not yet a captured/verified immutable file
  check((len(raw),digest)==pin,'actual immutable helper/control PIN mismatch')
 immutable=name not in DYNAMIC.get(label,set())
 if immutable and name.endswith('.json'):
  try: json.loads(raw)
  except (ValueError,UnicodeDecodeError):
   if not final: return  # producer write has not produced a complete immutable record
   raise
 source_id=[(src/name).stat().st_dev,(src/name).stat().st_ino,(src/name).stat().st_uid]
 if dest in seen: check(sha(body(b.root,dest,CAP))==seen[dest]['sha256'],'captured snapshot tamper')
 if immutable and dest in seen: check(digest==seen[dest]['sha256'] and source_id==seen[dest]['source_id'],'immutable original control changed')
 if seen.get(dest,{}).get('sha256')!=digest: b.put(dest,raw,replace=(b.root/dest).exists())
 seen[dest]={'bytes':len(raw),'sha256':digest,'source_id':source_id,'mode':format((src/name).stat().st_mode,'06o'),'immutable':immutable,'kind':'final-original-copy' if final else ('immutable-original-copy' if immutable else 'provisional-original-snapshot')}

def expected_native_argv(launcher,preflight):
 check(preflight['HEAD']==J and preflight['branch']=='hotfix/prod-snap-meta-final' and preflight['tracked_clean'] is True and preflight['fresh_origin_production']==J,'actual preflight source binding')
 check(preflight['original_guard']['active'] is False and preflight['original_guard'].get('incomplete_lease_directory',False) is False,'actual preflight inactive guard')
 check(preflight['platform']=='Linux' and preflight['host_node'] in {'20.20.2','24.19.0'} and preflight['host_yarn']=='1.22.22','actual measured preflight Host binding')
 return [sys.executable,'-B',str(launcher/'linux_rehearsal.py'),'--source-sha',A,'--source-base-sha',J,'--deployment-sha',B,'--runtime-release-id',RG,'--candidate-intent-sha256',CANDIDATE,'--expected-host-node',preflight['host_node']]

def launcher_binding(launcher):
 preflight=optional_json(launcher,'PREFLIGHT.json'); inputs=optional_json(launcher,'INPUTS.json')
 if not preflight or not inputs: return None
 expected=expected_native_argv(launcher,preflight); check(inputs['argv']==expected,'original native argv differs from fixed approved argv'); return expected

def pointers(raw,key):
 for line in raw.splitlines():
  try: obj=json.loads(line)
  except (ValueError,UnicodeDecodeError): continue
  if isinstance(obj,dict) and isinstance(obj.get(key),str): yield obj[key]

def worker(sink):
 b=Budget(sink); trusted=False; child=None; sel=None; seen={}; roots={}; ids={}; state='INCOMPLETE_SETUP_UNKNOWN'; error=None; native_result=None
 def bind(label,value,prefix,proof_name,proof_check):
  path=Path(value); check(path.parent==Path('/tmp') and path.name.startswith(prefix),'unexpected discovered root')
  ident=identity(path)
  if label in roots: check(path==roots[label] and ident==ids[label],'root identity replacement')
  if not (path/proof_name).is_file(): return
  proof=body(path,proof_name)
  if proof_name.endswith('.json'):
   try: json.loads(proof)
   except (ValueError,UnicodeDecodeError): return
  check(proof_check(proof),'discovered root proof mismatch'); roots[label]=path; ids[label]=ident
 def mirror(label,path,final=False):
  check(identity(path)==ids[label],'root directory changed')
  names=set(TOP[label])
  journal=optional_json(path,'COMMANDS.json' if label=='native' else 'PREFLIGHT-COMMANDS.json') if label!='outer' else None
  if journal:
   for row in journal:
    for stream in ('stdout','stderr'):
     name=row[stream] if isinstance(row[stream],str) else row[stream]['path']; rel(name)
     check((label=='native' and name.startswith('logs/') and len(Path(name).parts)==2) or (label=='launcher' and len(Path(name).parts)==1 and re.fullmatch(r'preflight-\d+-[a-z0-9-]+\.(stdout|stderr)',name)),'untrusted journal stream path'); names.add(name)
  if final and label=='native':
   manifest=optional_json(path,'MANIFEST.json'); check(manifest and manifest['owned_root']==str(path),'terminal MANIFEST missing')
   for row in manifest['files']:
    name=row['path']; rel(name)
    check(name in TOP['native'] or name in OUTPUTS or (name.startswith('logs/') and len(Path(name).parts)==2),'unapproved terminal manifest path'); names.add(name)
  for name in sorted(names):
   if not (path/name).exists(): continue
   dest='mirrors/'+label+'/'+name
   if name.endswith(('.stdout','.stderr')) or name=='OUTER-ERROR.txt': stream_copy(path,name,b,dest,seen)
   else: snapshot(path,name,b,dest,seen,final,label)
  if final and label=='native':
   for row in manifest['files']:
    raw=body(b.root,'mirrors/native/'+row['path'],CAP); check((len(raw),sha(raw))==(row['bytes'],row['sha256']),'final original manifest closure mismatch')
 try:
  check(os.name=='posix' and not sys.flags.optimize,'POSIX/assertions required'); identity(sink); trusted=True
  start=optional_json(sink,'START.json'); check(start and start['B']==B,'START identity')
  end=time.monotonic()+10
  while not (sink/'LAUNCH.json').exists() and time.monotonic()<end: time.sleep(.1)
  launch_record=optional_json(sink,'LAUNCH.json'); check(launch_record and launch_record['pid']==os.getpid(),'held controller launch handshake')
  b.put('RUN-CONSUMED.json',encode({'pid':os.getpid(),'utc':now()})); sel=selectors.DefaultSelector(); state='RUNNING_PARTIAL'
  for name in (BOOT,OUTER): check((len(body(sink,name)),sha(body(sink,name)))==PINS[name],'persisted payload mismatch')
  carrier=Path(tempfile.mkdtemp(prefix='amasi-b0d0-b3b-bootstrap-',dir='/tmp')); identity(carrier)
  for name in (BOOT,OUTER):
   with (carrier/name).open('xb') as f: f.write(body(sink,name)); f.flush(); os.fsync(f.fileno())
  b.put('CARRIER.json',encode({'path':str(carrier),'utc':now(),'payload_pins':{n:PINS[n] for n in (BOOT,OUTER)}}))
  argv=[sys.executable,'-B',str(carrier/OUTER),'--bootstrap',str(carrier/BOOT)]
  b.put('OUTER-PLANNED.json',encode({'argv':argv,'utc':now()}))
  child=subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,close_fds=True)
  b.put('OUTER-SPAWNED.json',encode({'pid':child.pid,'utc':now(),'argv':argv}))
  for pipe,name in ((child.stdout,'outer.stdout'),(child.stderr,'outer.stderr')): os.set_blocking(pipe.fileno(),False); sel.register(pipe,selectors.EVENT_READ,name)
  began=time.monotonic(); next_mirror=0
  while True:
   check(time.monotonic()-began<3300,'wrapper deadline3300s; native settlement not inferred')
   for key,_ in sel.select(.25):
    raw=os.read(key.fd,CHUNK)
    if raw: b.append(key.data,raw)
    else: sel.unregister(key.fileobj); key.fileobj.close()
   if time.monotonic()<next_mirror: continue
   next_mirror=time.monotonic()+2
   for value in pointers(body(sink,'outer.stdout'),'root'):
    bind('outer',value,'amasi-b0d0-b3b-outer-','OUTER-START.json',lambda raw:json.loads(raw)['expected_bootstrap']['sha256']==PINS[BOOT][1])
   if 'outer' in roots and (roots['outer']/'bootstrap.stdout').exists():
    for value in pointers(body(roots['outer'],'bootstrap.stdout'),'launcher'): bind('launcher',value,'amasi-b0d0-b3b-launch-','BOOTSTRAP.py',lambda raw:(len(raw),sha(raw))==PINS[BOOT])
   if 'launcher' in roots and (roots['launcher']/'native.stdout').exists():
    check(launcher_binding(roots['launcher']) is not None,'native root appeared without approved launcher inputs')
    for value in pointers(body(roots['launcher'],'native.stdout'),'owned_evidence_root'): bind('native',value,'amasi-v5-linux-rehearsal-','INPUTS.json',lambda raw:all(json.loads(raw)[k]==v for k,v in (('A',A),('J',J),('B',B),('RG',RG),('intent_sha256',CANDIDATE))))
   for label,path in roots.items(): mirror(label,path)
   b.put('MIRROR-INDEX.json',encode({'roots':{k:str(v) for k,v in roots.items()},'root_ids':ids,'files':seen,'scope':'provisional originals/prefixes, not native acceptance'}),replace=True)
   b.status({'state':state,'utc':now(),'controller_pid':os.getpid(),'outer_pid':child.pid,'outer_exit':child.poll(),'roots':{k:str(v) for k,v in roots.items()},'resources':resources(),'old_outcome':'LOST_UNKNOWN','native_settlement':'NOT_INFERRED'})
   if child.poll() is not None and child.returncode!=0: raise RuntimeError('held outer nonzero; originals retained')
   if 'launcher' not in roots or 'native' not in roots: continue
   completion=optional_json(roots['launcher'],'COMPLETION.json'); native_result=optional_json(roots['native'],'RESULT.json')
   if not completion or not native_result: continue
   if child.poll()!=0 or sel.get_map(): continue  # held outer return0 AND both original pipes EOF
   check(completion.get('native_settled') is True,'monitor outcome unknown, no settlement claim')
   check(type(completion['native_exit_code']) is int and int(body(roots['launcher'],'exit'))==completion['exit_code'],'terminal return receipt mismatch')
   li=optional_json(roots['launcher'],'INPUTS.json'); la=optional_json(roots['launcher'],'LAUNCH.json'); sp=optional_json(roots['launcher'],'NATIVE-SPAWN.json')
   check(li and la and sp and completion['argv']==li['argv']==la['argv']==sp['argv'],'terminal argv mismatch')
   check(completion['argv']==expected_native_argv(roots['launcher'],optional_json(roots['launcher'],'PREFLIGHT.json')),'terminal fixed approved argv mismatch')
   check(completion['monitor_pid']==la['monitor_pid']==sp['monitor_pid'] and completion['native_pid']==sp['native_pid'],'terminal PID receipts mismatch')
   check(all(native_result[k]==v for k,v in (('A',A),('J',J),('B',B),('RG',RG))),'terminal native identity mismatch')
   for label,path in roots.items(): mirror(label,path,True)
   for label,names in (('outer',TOP['outer']-{'OUTER-ERROR.txt'}),('launcher',TOP['launcher']-{'PREFLIGHT-REFUSAL.json','BOOTSTRAP-REFUSAL.json'})):
    check(all(('mirrors/'+label+'/'+name) in seen for name in names),'terminal required controls incomplete')
   outer_result=optional_json(roots['outer'],'RESULT.json')
   check(outer_result and outer_result['bootstrap_settled'] is True and outer_result['bootstrap_exit_code']==outer_result['outer_exit_code']==0 and outer_result['failure'] is None and not outer_result['cleanup_errors'],'original outer result incomplete')
   for name in ('bootstrap.stdout','bootstrap.stderr'):
    raw=body(sink,'mirrors/outer/'+name,CAP); check((len(raw),sha(raw))==(outer_result[name]['bytes'],outer_result[name]['sha256']),'terminal bootstrap stream receipt mismatch')
   for name in ('native.stdout','native.stderr'):
    raw=body(sink,'mirrors/launcher/'+name,CAP); check((len(raw),sha(raw))==(completion[name]['bytes'],completion[name]['sha256']),'terminal native stream receipt mismatch')
   success=native_result['result']=='ISOLATED_LINUX_BUILD_PACKAGE_REHEARSAL_PASSED_NOT_DEPLOYMENT' and completion['native_exit_code']==0 and completion['failure'] is None
   if success: check(all(('mirrors/native/'+name) in seen for name in OUTPUTS),'final package/TAR/4outputs closure missing')
   state='SETTLED_RAW_CLOSURE_NOT_ACCEPTANCE' if success else 'SETTLED_FAILED_RAW_NOT_PASS'
   b.put('FINAL-INDEX.json',encode({'files':seen,'native_result':native_result,'completion':completion,'state':state})); break
 except BaseException as exc:
  error={'type':type(exc).__name__,'message':str(exc)}; state='INCOMPLETE_PARTIAL_UNKNOWN'
 finally:
  cleanup=None
  if child is not None:
   try:
    if child.poll() is None: child.kill()
    child.wait(timeout=10)
   except BaseException as exc: cleanup=repr(exc)
  if sel is not None: sel.close()
  try:
   if trusted: b.status({'state':state,'utc':now(),'error':error,'owned_direct_outer_cleanup':cleanup,'native_result_if_observed':native_result,'detached_native_global_settlement':'NOT_INFERRED','old_outcome':'LOST_UNKNOWN','no_retry_or_publication_authority':True})
  except BaseException: pass  # fatal storage leaves last flushed PARTIAL record, never success
 return 0 if state=='SETTLED_RAW_CLOSURE_NOT_ACCEPTANCE' else 1

def main():
 p=argparse.ArgumentParser(description=__doc__); p.add_argument('--run'); p.add_argument('--launch',action='store_true'); p.add_argument('--inputs'); p.add_argument('--sink'); p.add_argument('--gate'); p.add_argument('--gate-sha256'); a=p.parse_args()
 if a.run: return worker(Path(a.run))
 check(a.launch and all((a.inputs,a.sink,a.gate,a.gate_sha256)),'explicit launch bindings required'); launch(a); return 0

if __name__=='__main__': raise SystemExit(main())
