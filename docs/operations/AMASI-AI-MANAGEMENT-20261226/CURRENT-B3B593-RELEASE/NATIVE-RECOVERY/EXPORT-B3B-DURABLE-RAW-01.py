"""Read only this owned sink; write one fresh /tmp ZIP. Raw custody, not acceptance."""
from pathlib import Path, PurePosixPath
from contextlib import contextmanager
import argparse, datetime, hashlib, json, os, shutil, stat, tempfile, zipfile

SINK=Path('/app/.release-preserved/AMASI-AI-MANAGEMENT-20261226-root-B3B-NATIVE-RECOVERY-RUN-88c00530e42f4628959368b80f959d0c')
CAP=16*1024**2
B='3b593eebec4aa0a82a02992320ff2f053967c40b'
CODE={'controller.py':(24934,'03fa7fcddca7b6c7a0cea41b83bafe397a61caaccccc0aa56da0706c4d674ede'),'BOOTSTRAP-B0D0-B3B-01.py':(11653,'af2795fe68723e5810bc2896cf3af613e045cc7844142304dffe3c3e930d0c3c'),'OUTER-CAPTURE-B0D0-B3B-01.py':(6158,'c36adff43a8713cb853c1768e5a6dd4d93f6996e61a3fa7b3a758f37f823939d')}
EXCLUDED={'repo','.git','cache','home','tmp','node_modules','owned-clone-git-backup'}

def check(value,reason):
 if not value:raise RuntimeError('UNVERIFIED_RAW_EXPORT: '+reason)

def safe_name(name):
 check(isinstance(name,str) and name and '\\' not in name and '\x00' not in name,'invalid relative path')
 p=PurePosixPath(name)
 check(not p.is_absolute() and p.parts and all(x not in {'.','..',*EXCLUDED} for x in p.parts) and p.as_posix()==name,'path escape/working directory')
 return p.parts

def stamp(s):return s.st_dev,s.st_ino,s.st_uid,s.st_mode,s.st_size,s.st_mtime_ns

def validate_stat(s,uid,directory=False):
 check(s.st_uid==uid and (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode)),'uid/type/symlink mismatch')

@contextmanager
def opened(rootfd,name,uid):
 parts=safe_name(name);dirs=[os.dup(rootfd)];fd=None;stream=None
 try:
  for part in parts[:-1]:
   d=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=dirs[-1]);dirs.append(d);validate_stat(os.fstat(d),uid,True)
  fd=os.open(parts[-1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=dirs[-1]);validate_stat(os.fstat(fd),uid)
  stream=os.fdopen(fd,'rb');fd=None;yield stream
 finally:
  if stream is not None:stream.close()
  if fd is not None:os.close(fd)
  for d in reversed(dirs):os.close(d)

def fingerprint(stream,writer=None):
 before=os.fstat(stream.fileno());h=hashlib.sha256();size=0
 for chunk in iter(lambda:stream.read(65536),b''):
  h.update(chunk);size+=len(chunk)
  if writer is not None:writer.write(chunk)
 check(stamp(before)==stamp(os.fstat(stream.fileno())) and size==before.st_size,'source changed during read')
 return {'bytes':size,'sha256':h.hexdigest(),'mode':format(before.st_mode,'06o'),'identity':list(stamp(before))}

def inventory(rootfd,uid):
 rows={}
 def walk(fd,prefix=''):
  for entry in sorted(os.scandir(fd),key=lambda x:x.name):
   name=prefix+entry.name;safe_name(name);s=entry.stat(follow_symlinks=False)
   if stat.S_ISDIR(s.st_mode):
    validate_stat(s,uid,True);child=os.open(entry.name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
    try:validate_stat(os.fstat(child),uid,True);check(stamp(os.fstat(child))[:4]==stamp(s)[:4],'directory replaced');walk(child,name+'/')
    finally:os.close(child)
   else:
    validate_stat(s,uid)
    with opened(rootfd,name,uid) as stream:rows[name]=fingerprint(stream)
    check(rows[name]['identity']==list(stamp(s)),'file replaced while inventoried')
   check(len(rows)<=8192 and sum(x['bytes'] for x in rows.values())<=CAP,'sink exceeds declared bound')
 walk(rootfd);return rows

def json_body(fd,name,uid,optional=False):
 try:
  with opened(fd,name,uid) as stream:
   check(os.fstat(stream.fileno()).st_size<=CAP,'JSON bound');return json.loads(stream.read())
 except (FileNotFoundError,json.JSONDecodeError,UnicodeDecodeError):
  if optional:return None
  raise

def zip_info(name,mode):
 info=zipfile.ZipInfo(name);info.create_system=3;info.external_attr=(int(mode,8)&0xffff)<<16;info.compress_type=zipfile.ZIP_DEFLATED;return info

def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--allow-unknown',action='store_true');args=p.parse_args()
 check(os.name=='posix' and hasattr(os,'O_NOFOLLOW'),'real POSIX nofollow export required')
 check(SINK.resolve()==SINK and all(not x.is_symlink() for x in (SINK,*SINK.parents)),'sink ancestry redirected')
 uid=os.geteuid();rootfd=os.open(SINK,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
 try:
  anchor=os.fstat(rootfd);validate_stat(anchor,uid,True);rows=inventory(rootfd,uid)
  status=json_body(rootfd,'STATUS-SLOT.json',uid,True);start=json_body(rootfd,'START.json',uid,True)
  state=status.get('state') if isinstance(status,dict) else 'UNREADABLE_PARTIAL_STATUS'
  terminal=state in {'SETTLED_RAW_CLOSURE_NOT_ACCEPTANCE','SETTLED_FAILED_RAW_NOT_PASS'}
  check(terminal or args.allow_unknown,'unknown/partial outcome requires explicit --allow-unknown')
  if start is not None:check(start['B']==B and start['controller_sha256']==CODE['controller.py'][1],'START binding mismatch')
  missing=[n for n in ('START.json','STATUS-SLOT.json','MIRROR-INDEX.json','FINAL-INDEX.json',*CODE) if n not in rows]
  for name,pin in CODE.items():
   if name in rows:check((rows[name]['bytes'],rows[name]['sha256'])==pin,'captured program hash mismatch')
  final=json_body(rootfd,'FINAL-INDEX.json',uid,True)
  if terminal:
   check(not missing and isinstance(final,dict) and final['state']==state,'closed status/index/control mismatch')
   for name,row in final['files'].items():
    check(name in rows and (rows[name]['bytes'],rows[name]['sha256'])==(row['bytes'],row['sha256']),'final mirror-index byte closure mismatch')
   original=json_body(rootfd,'mirrors/native/MANIFEST.json',uid)
   for row in original['files']:
    name='mirrors/native/'+row['path'];safe_name(name)
    check(name in rows and (rows[name]['bytes'],rows[name]['sha256'])==(row['bytes'],row['sha256']),'original helper MANIFEST closure mismatch')
   if state=='SETTLED_RAW_CLOSURE_NOT_ACCEPTANCE':
    for name in ('generated-package-inputs.tar.gz','outputs/release-intent-v5.json','outputs/build-meta.json','outputs/reproducible-build.json','outputs/backend-release-identity.json'):
     check('mirrors/native/'+name in rows,'successful raw closure missing TAR/selected output')
  summary={'scope':'RAW_CUSTODY_ONLY_NOT_NATIVE_OR_PUBLICATION_ACCEPTANCE','sink':str(SINK),'observed_status':status,'START':start,'classification':'TERMINAL_RAW_RECORDS' if terminal else 'EXPLICIT_UNKNOWN_PARTIAL_RAW','missing_closed_controls':missing,'old_native1':'LOST_UNKNOWN_NO_GLOBAL_SETTLEMENT_INFERENCE','preserved':'All regular sink files, including original STATUS-SLOT/MIRROR-INDEX/FINAL-INDEX and any retained .part files; no source deletion or cleanup.','read_consistency':'nofollow dirfd anchors, uid/type, per-read stamps/hash and whole source re-inventory; not an atomic filesystem/process-death guarantee.','privacy':'Original private control/log bytes retained; no environment/provider/financial reads. Privacy review before public mirroring.'}
  summary_raw=(json.dumps(summary,indent=2)+'\n').encode();file_rows=[{'path':'sink/'+name,**row} for name,row in sorted(rows.items())]
  file_rows.append({'path':'export/RAW-SUMMARY.json','bytes':len(summary_raw),'sha256':hashlib.sha256(summary_raw).hexdigest(),'mode':'100644','derived':True})
  manifest_raw=(json.dumps({'scope':summary['scope'],'files':file_rows,'manifest_self_row_omitted':True},indent=2)+'\n').encode()
  check(shutil.disk_usage('/tmp').free>sum(r['bytes'] for r in rows.values())+2*1024**2,'temporary export free space')
  destination=Path(tempfile.mkdtemp(prefix='amasi-b3b-durable-raw-',dir='/tmp'))/'NATIVE-B3B-DURABLE-RAW-01.zip'
  with zipfile.ZipFile(destination,'x',zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
   for name,row in sorted(rows.items()):
    with opened(rootfd,name,uid) as source,archive.open(zip_info('sink/'+name,row['mode']),'w') as target:
     check(fingerprint(source,target)==row,'source changed since inventory')
   archive.writestr(zip_info('export/RAW-SUMMARY.json','100644'),summary_raw)
   archive.writestr(zip_info('CAPTURE-MANIFEST.json','100644'),manifest_raw)
  check(inventory(rootfd,uid)==rows and stamp(SINK.lstat())[:4]==stamp(anchor)[:4],'sink changed during export')
  with zipfile.ZipFile(destination) as archive:
   check(archive.testzip() is None and len(archive.namelist())==len(set(archive.namelist()))==len(file_rows)+1,'ZIP CRC/namespace closure')
   for row in file_rows:
    h=hashlib.sha256();size=0
    with archive.open(row['path']) as stream:
     for chunk in iter(lambda:stream.read(65536),b''):h.update(chunk);size+=len(chunk)
    check((size,h.hexdigest())==(row['bytes'],row['sha256']) and ((archive.getinfo(row['path']).external_attr>>16)&0xffff)==int(row['mode'],8),'ZIP member bytes/mode mismatch')
   check(archive.read('CAPTURE-MANIFEST.json')==manifest_raw,'ZIP manifest mismatch')
  with destination.open('rb') as stream:result=fingerprint(stream)
  print(json.dumps({'state':'RAW_EXPORT_COMPLETE_NOT_ACCEPTANCE','path':str(destination),**result,'members':len(file_rows)+1,'manifest_sha256':hashlib.sha256(manifest_raw).hexdigest(),'original_state':state,'unknown':not terminal}),flush=True)
 finally:os.close(rootfd)

if __name__=='__main__':main()
