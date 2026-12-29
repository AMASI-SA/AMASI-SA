"""PREPARATION ONLY: real POSIX helper fixture, never the live operator entry/gates.

Bound to frozen operator bytes; binding grants no execution authority.
Root alone may authorize this separately reviewed fixture. No cleanup occurs.
"""
from pathlib import Path
import argparse
import errno
import hashlib
import importlib.util
import json
import os
import re
import stat
import sys
import tarfile
import tempfile
import time

OP_NAME='RELOCATE-OLD-DATEFNS-01.py'
OP_PIN=(31116,'d70b629bcfc6cffe1328127315c755a4e2af67b647b5ff6d0f928f1a9c075880')
COMMON_NAME='ARCHIVE-COMMON-02.py'
COMMON_PIN=(20722,'8447747ccb95acb6bb73108f81aab98df5c38b340c4d83e82a14655280303e69')
STAMP=1700000000123456789
ROOT=None
OP=None
A=None
ATTEMPTS=[]

class FixtureBoundaryError(RuntimeError):pass

def boundary(value,message):
    if not value:
        ATTEMPTS.append(message)
        raise FixtureBoundaryError('FIXTURE_BOUNDARY:'+message)

def need(value,message):
    if not value:raise RuntimeError(message)

def sha(data):return hashlib.sha256(data).hexdigest()

def ident(s):
    return [s.st_dev,s.st_ino,s.st_uid,s.st_gid,s.st_mode,s.st_nlink,s.st_size,s.st_mtime_ns,s.st_ctime_ns]

def real(path):
    path=Path(path)
    need(path.is_absolute() and path.resolve()==path and all(not p.is_symlink() for p in (path,*path.parents)),'redirected path')
    return path

def fdpath(fd):return Path(os.readlink('/proc/self/fd/'+str(fd)))

def fenced(path,fd=None):
    if isinstance(path,int):path=fdpath(path)
    else:
        path=Path(os.fsdecode(path))
        if not path.is_absolute():
            boundary(fd is not None and fd>=0,'relative mutation without owned dirfd')
            path=fdpath(fd)/path
    boundary('..' not in path.parts and not str(path).endswith(' (deleted)'),'mutation path traversal/deleted FD')
    path=path.resolve(strict=False)
    boundary(ROOT is not None and (path==ROOT or path.is_relative_to(ROOT)),'mutation outside exact fixture')
    return path

def audit(event,args):
    if event.startswith(('subprocess.','socket.','os.system','os.exec','os.spawn','os.fork')) or event in {'shutil.rmtree','os.chdir'}:
        boundary(False,event)
    if event=='import' and str(args[0]).split('.')[0] in {'mezan_mcp','snapchat_v2','motor','pymongo','dotenv','requests','httpx','salla_integration'}:
        boundary(False,'Source/SDK import')
    if event=='open':
        path,mode,flags=args
        if isinstance(path,(str,bytes,os.PathLike)) and str(os.fsdecode(path)).startswith('/app'):
            boundary(False,'real app read')
        if flags and flags&(os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND):
            dir_fd=None
            if not isinstance(path,int) and not Path(os.fsdecode(path)).is_absolute():
                frame=sys._getframe(1)
                exact_flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC
                boundary(OP is not None and frame.f_code is OP.restore_verified.__code__ and path==frame.f_locals.get('name') and flags==exact_flags,'unproved relative write-open')
                dir_fd=frame.f_locals.get('fd')
            fenced(path,dir_fd)
    if event in {'os.remove','os.rmdir'}:fenced(args[0],args[1])
    if event in {'os.rename','os.link'}:
        fenced(args[0],args[2]);fenced(args[1],args[3])
    if event=='os.symlink':fenced(args[1],args[2]);fenced(args[0])
    if event in {'os.mkdir','os.chmod'}:fenced(args[0],args[2] if len(args)>2 else None)
    if event=='os.chown':fenced(args[0],args[3] if len(args)>3 else None)
    if event=='os.utime':fenced(args[0],args[3] if len(args)>3 else None)
    if event in {'os.truncate','os.setxattr','os.removexattr'}:fenced(args[0])

def target_profile(frame,event,arg):
    if event!='call':return
    filename=Path(frame.f_code.co_filename)
    if filename not in INPUT_FILES:return
    name=frame.f_code.co_name
    if name in {'main','gates','preflight','execute','inventory'}:
        boundary(False,'forbidden target entry:'+name)
    if name=='rename_noreplace':
        for key in ('old_fd','new_fd'):fenced(frame.f_locals[key])
        for key in ('old_name','new_name'):
            value=frame.f_locals[key]
            boundary(isinstance(value,str) and value not in {'','.','..'} and '/' not in value and '\\' not in value,'unsafe rename basename')
    if name in {'remove_expected','return_if_untouched'}:fenced(frame.f_locals['original_parent_fd'])
    if name in {'directory_open','pinned_file'}:
        path=frame.f_locals.get('path')
        if path is not None:
            path=Path(path)
            boundary(path in {Path('/'),Path('/tmp'),INPUT_PARENT} or path==ROOT or path.is_relative_to(ROOT),'helper realpath denied')
    for key in ('root','destination','quarantine','original_parent_path','tar_path'):
        value=frame.f_locals.get(key)
        if isinstance(value,(Path,str)) and value:
            path=Path(value)
            boundary(path==ROOT or path.is_relative_to(ROOT),'helper path outside fixture')
    # Only explicitly named path/FD arguments are checked; no locals are serialized.

def mkdir(path):
    fenced(path);path.mkdir(mode=0o700,parents=True,exist_ok=False);return path

def write(path,data):
    fenced(path)
    with path.open('xb') as f:f.write(data);f.flush();os.fsync(f.fileno())

def tree(path):
    rows=[]
    def visit(p,relative):
        s=p.lstat();need(s.st_uid==os.geteuid() and not p.is_symlink(),'fixture type/owner')
        need(stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode),'fixture special type')
        row={'path':relative,'type':'dir' if p.is_dir() else 'file','stat':ident(s),'allocated':s.st_blocks*512}
        if p.is_file():row['sha256']=sha(p.read_bytes())
        rows.append(row)
        if p.is_dir():
            for child in sorted(p.iterdir()):visit(child,relative+'/'+child.name if relative else child.name)
    visit(path,'');return rows

def seed(case,one_file=False):
    parent=mkdir(case/'original-parent');source=mkdir(parent/'date-fns')
    write(source/'00-first.bin',b'own synthetic relocation fixture\x00\x01')
    if not one_file:
        mkdir(source/'nested');mkdir(source/'nested/deeper')
        write(source/'nested/data.bin',bytes(range(256))*4)
        write(source/'nested/deeper/note.txt','owned UTF8 fixture\n'.encode())
        write(source/'zero.dat',b'')
    for p in sorted([source,*source.rglob('*')],key=lambda p:len(p.parts),reverse=True):
        os.chmod(p,0o750 if p.is_dir() else 0o640)
        os.utime(p,ns=(STAMP,STAMP),follow_symlinks=False)
    return source,tree(source)

def archive(path,source,rows):
    with tarfile.open(path,'x',format=tarfile.PAX_FORMAT) as tar:
        for row in rows:
            s=row['stat'];info=tarfile.TarInfo('date-fns'+('/'+row['path'] if row['path'] else ''))
            info.uid,info.gid,info.mode=s[2],s[3],stat.S_IMODE(s[4]);info.mtime=s[7]//10**9
            info.pax_headers={'mtime':str(info.mtime)+'.'+str(s[7]%10**9).zfill(9)}
            if row['type']=='dir':info.type=tarfile.DIRTYPE;info.size=0;tar.addfile(info)
            else:
                info.size=s[6]
                with (source/row['path']).open('rb') as f:tar.addfile(info,f)
    with path.open('rb') as f:os.fsync(f.fileno())

def verify_independent(copy,rows):
    actual=tree(copy);expected={r['path']:r for r in rows};observed={r['path']:r for r in actual}
    need(set(expected)==set(observed),'copy set differs')
    for name,row in expected.items():
        a=observed[name];s,t=row['stat'],a['stat']
        need(row['type']==a['type'] and (s[2],s[3],s[4],s[7])==(t[2],t[3],t[4],t[7]),'copy standard metadata differs')
        if row['type']=='file':need(s[6]==t[6] and row['sha256']==a['sha256'],'copy body differs')
    need(not {tuple(r['stat'][:2]) for r in rows}&{tuple(r['stat'][:2]) for r in actual},'copy reused original inode')
    return {'entries':len(actual),'bytes':sum(r['stat'][6] for r in actual if r['type']=='file')}

class Journal:
    def __init__(self,case,progress,fail_after=None):
        self.path=case/'fixture-journal.jsonl';self.progress=progress;self.fail_after=fail_after;self.events=[]
        write(self.path,b'')
    def __call__(self,record):
        raw=(json.dumps(record,sort_keys=True)+'\n').encode();need(self.path.stat().st_size+len(raw)<=65536,'fixture journal cap')
        with self.path.open('ab') as f:f.write(raw);f.flush();os.fsync(f.fileno())
        self.events.append(json.loads(raw))
        if self.fail_after is not None and self.progress['removed']>=self.fail_after:raise RuntimeError('INJECTED_FIXTURE_JOURNAL_FAILURE')

def prepared(name,one_file=False):
    case=mkdir(ROOT/name);source,rows=seed(case,one_file);tar=case/'fixture.tar';archive(tar,source,rows)
    need(len(rows)<=16 and sum(r['stat'][6] for r in rows if r['type']=='file')<=4096 and tar.stat().st_size<=65536,'synthetic input bound')
    copy=case/'preserved-copy';OP.restore_verified(A,tar,rows,copy);OP.verify_copy(A,copy,rows);verify_independent(copy,rows)
    carrier=mkdir(case/'carrier');return case,source,rows,copy,carrier

def detached(source,carrier,rows):
    old=os.open(source.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    new=os.open(carrier,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:OP.rename_noreplace(old,source.name,new,'quarantine')
    finally:os.close(new)
    quarantine=carrier/'quarantine';OP.same_detached(A,tree(quarantine),rows)
    return old,quarantine

def remove(source,quarantine,rows,fd,journal,progress):
    return OP.remove_expected(A,quarantine,rows,fd,source.name,journal,progress,original_parent_path=source.parent)

def refusal(fn,message):
    try:fn()
    except FixtureBoundaryError:raise
    except RuntimeError as error:
        need(message in str(error),'wrong target refusal: '+str(error));return
    raise RuntimeError('expected refusal absent')

def complete_roundtrip():
    case,source,rows,copy,carrier=prepared('P01');fd,q=detached(source,carrier,rows);progress={'removed':0};journal=Journal(case,progress)
    try:remove(source,q,rows,fd,journal,progress)
    finally:os.close(fd)
    need(not q.exists() and not source.exists() and progress['removed']==len(rows),'complete removal/accounting differs')
    return {**verify_independent(copy,rows),'removed':progress['removed'],'journal_records':len(journal.events),'dirs_own_mutations_exercised':True}

def occupied():
    case,source,rows,copy,carrier=prepared('P02');dest=mkdir(carrier/'occupied');write(dest/'keep',b'keep')
    oldfd=os.open(source.parent,os.O_RDONLY|os.O_DIRECTORY);newfd=os.open(carrier,os.O_RDONLY|os.O_DIRECTORY)
    before=tree(source);other=tree(dest)
    try:
        try:OP.rename_noreplace(oldfd,source.name,newfd,dest.name)
        except OSError as e:need(e.errno==errno.EEXIST,'unexpected NOREPLACE error')
        else:raise RuntimeError('occupied destination overwritten')
    finally:os.close(oldfd);os.close(newfd)
    need(tree(source)==before and tree(dest)==other,'occupied operation changed originals');return {'EEXIST':True}

def reappeared():
    case,source,rows,copy,carrier=prepared('P03');fd,q=detached(source,carrier,rows);mkdir(source);write(source/'foreign',b'never touch replacement')
    replacement=tree(source);before=tree(q);progress={'removed':0};journal=Journal(case,progress)
    try:refusal(lambda:remove(source,q,rows,fd,journal,progress),'original name reappeared')
    finally:os.close(fd)
    need(progress['removed']==0 and tree(q)==before and tree(source)==replacement,'reappearance touched data');return {'replacement_retained':True,'removed':0}

def parent_replaced():
    case,source,rows,copy,carrier=prepared('P04');fd,q=detached(source,carrier,rows);before=tree(q)
    os.rename(source.parent,case/'moved-original-parent');mkdir(source.parent);write(source.parent/'foreign',b'new parent')
    replacement=tree(source.parent);progress={'removed':0};journal=Journal(case,progress)
    try:refusal(lambda:remove(source,q,rows,fd,journal,progress),'original parent identity changed')
    finally:os.close(fd)
    need(progress['removed']==0 and tree(q)==before and tree(source.parent)==replacement,'parent replacement touched');return {'parent_identity_refused':True}

def mutated():
    case,source,rows,copy,carrier=prepared('P05',True);fd,q=detached(source,carrier,rows)
    with (q/'00-first.bin').open('ab') as f:f.write(b'+changed');f.flush();os.fsync(f.fileno())
    changed=tree(q);progress={'removed':0};journal=Journal(case,progress)
    try:refusal(lambda:remove(source,q,rows,fd,journal,progress),'file changed before removal')
    finally:os.close(fd)
    need(progress['removed']==0 and tree(q)==changed and not source.exists(),'changed file removed or rolled back');return {'mutation_retained':True}

def links():
    case,source,rows,copy,carrier=prepared('P06',True)
    left=mkdir(case/'alias-left');right=mkdir(case/'alias-right');write(left/'body',b'own shared-inode sample');os.link(left/'body',right/'body')
    refusal(lambda:A.no_alias(tree(left),tree(right)),'old/current Main inode alias')
    fd,q=detached(source,carrier,rows);sentinel=case/'sentinel';write(sentinel,b'untouched')
    os.unlink(q/'00-first.bin');os.symlink(sentinel,q/'00-first.bin');progress={'removed':0};journal=Journal(case,progress)
    try:refusal(lambda:remove(source,q,rows,fd,journal,progress),'file changed before removal')
    finally:os.close(fd)
    need(progress['removed']==0 and (q/'00-first.bin').is_symlink() and sentinel.read_bytes()==b'untouched','followed or removed changed link');return {'alias_and_nofollow_refused':True}

def attributes():
    case,source,rows,copy,carrier=prepared('P07',True);fd=os.open(source/'00-first.bin',os.O_RDONLY|os.O_NOFOLLOW)
    try:
        os.setxattr(fd,'user.amasi_fixture',b'owned-test')
        need(os.listxattr(fd),'xattr creation failed');refusal(lambda:OP.empty_xattrs(fd),'unarchived xattr/ACL/security metadata')
    finally:os.close(fd)
    updated=tree(source);refusal(lambda:OP.check_attrs(A,source,updated),'unarchived xattr/ACL/security metadata');return {'real_user_xattr_refused':True}

def extra_restore():
    case,source,rows,copy,carrier=prepared('P08');write(copy/'unexpected',b'extra');refusal(lambda:OP.verify_copy(A,copy,rows),'copy extra/missing entry')
    need((copy/'unexpected').read_bytes()==b'extra' and source.exists(),'extraentry cleanup occurred');return {'extra_entry_refused_retained':True}

def partial():
    case,source,rows,copy,carrier=prepared('P09');fd,q=detached(source,carrier,rows);progress={'removed':0};journal=Journal(case,progress,1)
    try:
        initial=ident(q.lstat())
        refusal(lambda:OP.return_if_untouched(A,q,fd,source.name,initial,progress,original_parent_path=source.parent,removal_started=True),'partial/unknown quarantine must not auto-return')
        need(progress['removed']==0 and not source.exists() and q.exists(),'entered zero-progress state returned')
        try:remove(source,q,rows,fd,journal,progress)
        except RuntimeError as e:need('INJECTED_FIXTURE_JOURNAL_FAILURE' in str(e),'wrong injected boundary')
        else:raise RuntimeError('journal failure was swallowed')
        refusal(lambda:OP.return_if_untouched(A,q,fd,source.name,initial,progress,original_parent_path=source.parent),'partial/unknown quarantine must not auto-return')
    finally:os.close(fd)
    need(progress['removed']==1 and q.exists() and not source.exists(),'partial accounted incorrectly or autorolled back')
    need(len(tree(q))==len(rows)-1,'partial quarantine lost unexpected entries');verify_independent(copy,rows)
    return {'removed_before_failure':1,'partial_retained':True,'entered_zero_progress_return_refused':True,'positive_progress_return_refused':True,'no_auto_rollback':True}

CASES=[complete_roundtrip,occupied,reappeared,parent_replaced,mutated,links,attributes,extra_restore,partial]

def run_probe(argv=None):
    global ROOT,OP,A,INPUT_PARENT,INPUT_FILES
    parser=argparse.ArgumentParser();parser.add_argument('--run',action='store_true');parser.add_argument('--operator',type=Path);args=parser.parse_args(argv)
    if not args.run:
        print(json.dumps({'state':'PREPARED_NOT_AUTHORIZED_NOT_RUN','cases':len(CASES),'operator_pin':OP_PIN,'Root_separate_review_and_RUN_required':True}));return 0
    need(not sys.flags.optimize and sys.dont_write_bytecode and sys.platform=='linux' and os.geteuid()==0,'Linux UID0 -B/nonoptimized required')
    need(isinstance(OP_PIN[0],int) and re.fullmatch('[0-9a-f]{64}',OP_PIN[1]),'operator still unbound; no execution')
    op=real(args.operator);INPUT_PARENT=real(op.parent);common=real(INPUT_PARENT/COMMON_NAME)
    need(op.name==OP_NAME and INPUT_PARENT.parent==Path('/tmp'),'only owned tmp input carrier')
    parent_stat=INPUT_PARENT.lstat()
    need(stat.S_ISDIR(parent_stat.st_mode) and parent_stat.st_uid==0 and (stat.S_IMODE(parent_stat.st_mode)&0o022)==0,'input carrier ownership/mode')
    for p,pin in [(op,OP_PIN),(common,COMMON_PIN)]:
        s=p.lstat();need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and (s.st_size,sha(p.read_bytes()))==pin,'input pin/owner/type')
    ROOT=Path(tempfile.mkdtemp(prefix='amasi-relocation-posix-fixture-',dir='/tmp'));real(ROOT)
    need(ROOT.stat().st_uid==0 and stat.S_IMODE(ROOT.stat().st_mode)==0o700,'fixture ownership')
    INPUT_FILES={op,common};sys.addaudithook(audit);prior=sys.getprofile();need(prior is None,'preexisting profile refused');sys.setprofile(target_profile)
    cases=[];failure=None;started=time.monotonic()
    try:
        spec=importlib.util.spec_from_file_location('fixture_relocation_operator',op);OP=importlib.util.module_from_spec(spec);spec.loader.exec_module(OP)
        A=OP.load_common();need(Path(A.__file__).resolve()==common,'companion origin')
        for fn in CASES:
            try:cases.append({'case':fn.__name__,'state':'PASS','details':fn()})
            except BaseException as e:
                cases.append({'case':fn.__name__,'state':'FAIL','type':type(e).__name__,'message':str(e)[:2048]});failure=type(e).__name__;break
    except BaseException as e:failure=type(e).__name__+':'+str(e)[:2048]
    finally:sys.setprofile(prior)
    for fn in CASES[len(cases):]:cases.append({'case':fn.__name__,'state':'NOT_RUN'})
    ok=failure is None and not ATTEMPTS and all(c['state']=='PASS' for c in cases)
    result={'state':'FIXTURE_ONLY_PASS_NOT_LIVE_RELOCATION' if ok else 'FIXTURE_FAILED_RETAINED','cases':cases,'failure':failure,'forbidden_attempts':ATTEMPTS,'root':str(ROOT),'operator_pin':OP_PIN,'common_pin':COMMON_PIN,'profile_restored':sys.getprofile() is prior,'elapsed_not_performance_proof':time.monotonic()-started,'limits':'Actual helper FS syscalls on owned synthetic tmp only. No live/main/gates/no-writer/rootappspace/cross-device/production permission. Python audit does not cover ctypes syscall-wide; target exact pinned function arguments/static review remain required. No cleanup.'}
    raw=(json.dumps(result,indent=2,sort_keys=True)+'\n').encode();need(len(raw)<262144,'result cap')
    write(ROOT/'RESULT.json',raw);fd=os.open(ROOT,os.O_RDONLY|os.O_DIRECTORY);os.fsync(fd);os.close(fd)
    print(json.dumps(result,sort_keys=True));return 0 if ok else 1

if __name__=='__main__':
    raise SystemExit(run_probe())
