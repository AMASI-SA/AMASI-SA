"""Data custody only: fixed existing relocation originals; no subject reexecution.

Based on the prior POSIX CAPTURE.py's typed ZIP/manifest/readback pattern.
No target/parent/guard/Git/SDK/import/cleanup action. Default inert.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path,PurePosixPath
import stat
import sys
import tempfile
import zipfile

OUTER=Path('/tmp/amasi-relocation-outer-0wjb4_1o')
PARENT=Path('/tmp/amasi-date-fns-relocation-parent-x9f3a8r4')
CARRIER=Path('/app/.release-preserved/AMASI-AI-MANAGEMENT-20261226-root-DATEFNS-COLD-0c12dcf38a5306b0b25957e2')
COPY=Path('/tmp/amasi-date-fns-preserved-yl3v755r/date-fns')
INPUT=Path('/tmp/amasi-relocation-input-hgqlvrcn')
OLD='/app/.release-preserved/AMASI-AI-MANAGEMENT-20261226-root-M8fc7/frontend/node_modules/date-fns'
DECISION='0c12dcf38a5306b0b25957e21bed4fe246d63d93505b0c061cd3524a8e0b7b49'
MARKER='RELOCATION-CONSUMED-'+DECISION+'.json'
J='0c42a172cc85eda26e1781b50dbaebfd19d5176d'
PROD='hotfix/prod-snap-meta-final'
MAX_ENTRIES,MAX_BYTES,MAX_FILE=8192,64<<20,8<<20
PINS={
 'RELOCATE-OLD-DATEFNS-01.py':(31116,'d70b629bcfc6cffe1328127315c755a4e2af67b647b5ff6d0f928f1a9c075880'),
 'ARCHIVE-COMMON-02.py':(20722,'8447747ccb95acb6bb73108f81aab98df5c38b340c4d83e82a14655280303e69'),
 'CAPTURE-RELOCATION-PARENT-01.py':(16076,'f1ca6228e69d99f276aa5cc564dcc57264e33d9f2e6b893e77a0af52c0b020dc'),
 'CAPTURE-RELOCATION-OUTER-02.py':(4419,'1955a22b7eaba407a7b165ec2e56aa89262a19061b44f1e0d3ea34f6ecdc4f36'),
 'RELOCATION-DECISION-01.json':(781,DECISION),
 'RELOCATION-UPLOAD-RECEIPT-01.json':(None,'c52f6c85225ae565f5ad4240b90c4d2f871cbb6a12be09396240f92fdec08fa8'),
 MARKER:(4573,'243beb8ece1b7b1728680c92801e627d7c3eeea68fc079def6140192c9c4ae17')}
MANIFEST_PIN=(1901705,'65b3db04c2f9547ebb46cdaf1484288479cbc07195406e003681da1b9223d63d')
TAR_SHA='f7ba510bb516f77a9e4b329af9b189d7b4ebe7e258bc3cf321dc6d4943fa96bd'
OUTER_NAMES={'','PROGRAM.py','PARENT-PROGRAM.py','ROOT-DECISION.json','CONSUMED.json','PID.json','stdout','stderr','EXIT.json'}
PARENT_NAMES={'','START.json','PROGRAM.py','ROOT-DECISION.json','PINS.json','FINAL-PINS.json','RESERVATION.json','CONSUMED.json','RESULT.json'}|{label+'.'+suffix for label in ['GATE-'+str(i).zfill(2) for i in range(1,6)]+['TARGET'] for suffix in ['stdout.raw','stderr.raw','START.json','PID.json','WAIT.json','RESULT.json']}
CARRIER_NAMES={'','JOURNAL.bin','ROOT-DECISION.json','ORIGINAL-MANIFEST.json','MAIN-BASELINE.json','RESTORE-LOCATOR.json','PROCESS-BEFORE.json','PROCESS-DETACHED.json','GATE-RECORDS.json','POST-GATE-RECORDS.json','RESULT.json'}

def need(value,message):
    if not value:raise RuntimeError(message)
def sha(raw):return hashlib.sha256(raw).hexdigest()
def stamp(s):return [s.st_dev,s.st_ino,s.st_uid,s.st_gid,s.st_mode,s.st_nlink,s.st_size,s.st_mtime_ns,s.st_ctime_ns]
def packed(value):return (json.dumps(value,sort_keys=True,indent=2)+'\n').encode()

def directory(path):
    need(path.is_absolute() and '..' not in path.parts,'unsafe absolute root')
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NOATIME
    fd=os.open('/',flags)
    try:
        for part in path.parts[1:]:
            child=os.open(part,flags,dir_fd=fd);os.close(fd);fd=child
            need(os.fstat(fd).st_uid==0,'unowned directory ancestor')
        return fd
    except BaseException:os.close(fd);raise

def attrs(fd):
    names=os.listxattr(fd);need(len(names)<=16,'xattr count');result={}
    for name in sorted(names):
        raw=os.getxattr(fd,name);need(len(raw)<=4096,'xattr bytes');result[name]=base64.b64encode(raw).decode()
    return result

def relative(path):
    p=PurePosixPath(path)
    need(path=='' or not p.is_absolute() and '\\' not in path and all(v not in {'.','..',''} for v in p.parts) and str(p)==path,'unsafe relative name')
    need(len(path.encode())<=1024 and len(p.parts)<=32,'relative path bound')

def inventory(tag,root,allowed,selected=False,retain=True):
    rows=[];bodies={};total=0;discovered=1
    rootfd=directory(root);device=os.fstat(rootfd).st_dev
    def add(fd,path,kind,observed):
        nonlocal total
        need(len(rows)<MAX_ENTRIES and observed.st_uid==0 and observed.st_dev==device and not observed.st_mode&0o7000,'entry owner/device/mode/count')
        before=stamp(observed);a=attrs(fd);raw=b''
        if kind=='file':
            need(stat.S_ISREG(observed.st_mode) and observed.st_nlink==1 and observed.st_size<=MAX_FILE,'regular file type/link/bound')
            parts=[];count=0
            while count<observed.st_size:
                chunk=os.read(fd,min(1<<20,observed.st_size-count));need(bool(chunk),'short original read');parts.append(chunk);count+=len(chunk)
            raw=b''.join(parts)
        need(stamp(os.fstat(fd))==before and attrs(fd)==a,'entry changed during original read')
        total+=len(raw);need(total<=MAX_BYTES,'scope byte cap')
        name=tag+('/'+path if path else '')
        rows.append({'path':name,'type':kind,'bytes':len(raw),'sha256':sha(raw),'stat':before,'xattrs_base64':a})
        if retain:bodies[name]=raw
    def visit(fd,path):
        nonlocal discovered
        relative(path);need(path in allowed,'unexpected original name: '+tag+'/'+path)
        before=os.fstat(fd);need(stat.S_ISDIR(before.st_mode),'directory type')
        a=attrs(fd);add(fd,path,'dir',before)
        if selected and path=='':names=sorted(allowed-{''})
        else:
            names=[]
            with os.scandir(fd) as listing:
                for entry in listing:
                    discovered+=1;need(discovered<=MAX_ENTRIES,'entry cap before sort');names.append(entry.name)
            names.sort()
        for name in names:
            need(name not in {'','.','..'} and '/' not in name and '\\' not in name and len(name.encode())<=255,'unsafe basename')
            rel=path+'/'+name if path else name;relative(rel);need(rel in allowed,'unexpected original name: '+tag+'/'+rel)
            before_child=os.stat(name,dir_fd=fd,follow_symlinks=False)
            if tag!='copy':need(stat.S_ISREG(before_child.st_mode),'expected flat original regular file')
            if stat.S_ISDIR(before_child.st_mode):
                child=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NOATIME,dir_fd=fd)
                try:need(stamp(os.fstat(child))==stamp(before_child),'directory replaced');visit(child,rel)
                finally:os.close(child)
            else:
                need(stat.S_ISREG(before_child.st_mode),'symlink/special entry refused')
                child=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NOATIME,dir_fd=fd)
                try:need(stamp(os.fstat(child))==stamp(before_child),'file replaced');add(child,rel,'file',before_child)
                finally:os.close(child)
        need(stamp(os.fstat(fd))==stamp(before) and attrs(fd)==a,'directory changed during capture')
    try:visit(rootfd,'')
    finally:os.close(rootfd)
    need({r['path'][len(tag):].lstrip('/') for r in rows}==allowed,'missing original names')
    return rows,bodies

def record_json(bodies,path):return json.loads(bodies[path])
def equal_pin(raw,pin):return (pin[0] is None or len(raw)==pin[0]) and sha(raw)==pin[1]

def closure(bodies,original):
    def obj(path):return record_json(bodies,path)
    decision=bodies['inputs/RELOCATION-DECISION-01.json'];need(equal_pin(decision,PINS['RELOCATION-DECISION-01.json']),'decision pin')
    for name,pin in PINS.items():need(equal_pin(bodies['inputs/'+name],pin),'fixed input pin: '+name)
    need(bodies['outer/PROGRAM.py']==bodies['inputs/CAPTURE-RELOCATION-OUTER-02.py'],'outer program original')
    for name in ['outer/PARENT-PROGRAM.py','parent/PROGRAM.py']:need(bodies[name]==bodies['inputs/CAPTURE-RELOCATION-PARENT-01.py'],'parent program original')
    for name in ['outer/ROOT-DECISION.json','parent/ROOT-DECISION.json','carrier/ROOT-DECISION.json']:need(bodies[name]==decision,'original decision bytes')
    op=str(INPUT/'RELOCATE-OLD-DATEFNS-01.py');par=str(INPUT/'CAPTURE-RELOCATION-PARENT-01.py');dec=str(INPUT/'RELOCATION-DECISION-01.json')
    target_argv=['python3','-B',op,'--relocate','--decision',dec,'--decision-sha',DECISION,'--backup-root','/tmp/amasi-old-date-fns-archive-3jekkjt8']
    outer_argv=['python3','-B',par,'--run','--decision-sha',DECISION]
    e=obj('outer/EXIT.json');need(e['parent_exit']==0 and e['timeout'] is False and e['error'] is None and e['pid']==obj('outer/PID.json')['pid'],'original outer wait')
    need(obj('outer/CONSUMED.json')['argv']==outer_argv,'outer consumed argv')
    p=obj('parent/RESULT.json');need(p['state']=='TARGET_OS_EXIT_OBSERVED_NOT_RELOCATION_ACCEPTANCE' and p['error'] is None and p['target_popen_attempted'] is True and p['target_capture_attempt_consumed'] is True,'original parent result')
    lines=[json.loads(line) for line in bodies['outer/stdout'].splitlines() if line.strip()]
    need(len(lines)==2 and lines[0]['parent_root']==str(PARENT) and lines[1]==p,'outer original stdout chain')
    need(bodies['parent/CONSUMED.json']==bodies['inputs/'+MARKER] and obj('parent/CONSUMED.json')['argv']==target_argv,'permanent decision marker exact bytes/argv')
    consumed=obj('parent/CONSUMED.json');pins=obj('parent/PINS.json');final_pins=obj('parent/FINAL-PINS.json')
    need(consumed['pins']==pins and consumed['parent_root']==str(PARENT) and consumed['decision_sha256']==DECISION and consumed['caller_sha256']==PINS['CAPTURE-RELOCATION-PARENT-01.py'][1],'consumed caller/pin binding')
    for name in ['RELOCATE-OLD-DATEFNS-01.py','ARCHIVE-COMMON-02.py']:
        for values in [pins['inputs'],final_pins['files']]:
            observed=values[str(INPUT/name)];need((observed['bytes'],observed['sha256'])==PINS[name],'original input pin record')
    for values in [pins,final_pins]:need(values['decision']['sha256']==DECISION and values['caller']['sha256']==PINS['CAPTURE-RELOCATION-PARENT-01.py'][1],'original final decision/caller pins')
    reservation=obj('parent/RESERVATION.json');need(reservation==p['decision_reservation'] and reservation['created_by_this_call'] is True and reservation['fsynced'] is True and reservation['path']==str(INPUT/MARKER) and reservation['sha256']==PINS[MARKER][1],'original decision reservation')
    gates=[['python3','-B','scripts/production_release_guard.py','status'],['git','branch','--show-current'],['git','rev-parse','HEAD'],['git','status','--porcelain','--untracked-files=no'],['git','ls-remote','--exit-code','origin','refs/heads/'+PROD]]
    parsed=[]
    for label,argv in [('GATE-'+str(i).zfill(2),v) for i,v in enumerate(gates,1)]+[('TARGET',target_argv)]:
        r=obj('parent/'+label+'.RESULT.json');w=obj('parent/'+label+'.WAIT.json');pid=obj('parent/'+label+'.PID.json')['pid']
        need(r['argv']==argv and r['cwd']=='/app' and r['exit_code']==0 and r['exception'] is None and r['direct_child_wait_completed'] is True and r['pid']==pid and w['pid']==pid and w['exit_code']==0,'original command wait/argv: '+label)
        for stream in ['stdout','stderr']:
            raw=bodies['parent/'+label+'.'+stream+'.raw'];s=r[stream]
            need(s['observed_prefix_bytes']==len(raw) and s['prefix_sha256']==sha(raw) and s['stable_during_read'] is True,'original command stream hash: '+label)
        start=obj('parent/'+label+'.START.json');need(start['argv']==argv and start['cwd']=='/app','original command start')
        if label=='TARGET':need(r==p['target'],'parent embedded target original')
        else:
            need(r==p['preflight'][len(parsed)],'parent embedded preflight original');parsed.append(bodies['parent/'+label+'.stdout.raw'])
    status=json.loads(parsed[0]);need(status.get('active') is False and status.get('incomplete_lease_directory',False) is False,'original inactive flag')
    need(parsed[1].decode().strip()==PROD and parsed[2].decode().strip()==J and parsed[3]==b'' and parsed[4].decode().splitlines()==[J+'\trefs/heads/'+PROD],'original Main/source gates')
    result=obj('carrier/RESULT.json');locator=obj('carrier/RESTORE-LOCATOR.json')
    need(result['state']=='OLD_EXPECTED_CACHE_RELOCATED_NOT_RELEASE_ACCEPTANCE' and result['removed_entries']==len(original) and result['carrier']==str(CARRIER) and result['preserved_tmp']==str(COPY) and result['publication_authority'] is False,'carrier original result')
    before_gates=obj('carrier/GATE-RECORDS.json');after_gates=obj('carrier/POST-GATE-RECORDS.json')
    need(len(before_gates)==18 and len(after_gates)==24 and after_gates[:18]==before_gates,'original four target gate batches')
    for gate in after_gates:
        need(gate.get('exit')==0 and 'exception' not in gate,'original target gate exit')
        for key in ['stdout','stderr']:
            stream=gate[key];raw=base64.b64decode(stream['base64'],validate=True)
            need(stream.get('truncated') is False and len(raw)==stream['bytes'] and sha(raw)==stream['sha256'],'original target gate raw prefix is incomplete')
    need(locator['original_source']==OLD and locator['quarantine']==str(CARRIER/'detached-date-fns') and locator['preserved_tmp']==str(COPY) and locator['D_backup_attestation']==json.loads(decision) and locator['original_manifest_sha256']==MANIFEST_PIN[1] and locator['tar_sha256']==TAR_SHA,'original restore locator')
    target_lines=[json.loads(line) for line in bodies['parent/TARGET.stdout.raw'].splitlines() if line.strip()]
    need(len(target_lines)==2 and target_lines[0]['state']=='PRESERVED_COPIES_READY_NOT_DETACHED' and target_lines[0]['carrier']==str(CARRIER) and target_lines[0]['preserved_tmp']==str(COPY) and target_lines[1]==result and bodies['parent/TARGET.stderr.raw']==b'','original target stdout/stderr chain')
    journal=bodies['carrier/JOURNAL.bin'];used=result['journal_used_bytes'];need(type(used)is int and 0<used<=len(journal)==result['journal_capacity'] and not any(journal[used:]),'journal original length/zero suffix')
    events=[json.loads(line) for line in journal[:used].splitlines()];ordered=[r for r in original if r['type']=='file']+sorted([r for r in original if r['type']=='dir'],key=lambda r:len(PurePosixPath(r['path']).parts),reverse=True)
    need(len(events)==1+2*len(original) and events[0]=={'phase':'BEFORE_DETACH','source_root_inode':original[0]['stat'][:2]},'journal initial/count')
    for index,row in enumerate(ordered):
        for offset,phase in enumerate(['BEFORE_UNLINK' if row['type']=='file' else 'BEFORE_RMDIR','REMOVED']):
            need(events[1+2*index+offset]=={'phase':phase,'path':row['path'],'type':row['type'],'expected_inode':row['stat'][:2]},'journal original expected-entry correlation')
    return {'original_direct_wait_exit_codes':{'outer_waited_parent':e['parent_exit'],'parent_waited_target':p['target']['exit_code']},'outer_own_OS_exit_separately_retained_in_this_packet':False,'retained_parent_gates':5,'retained_target_capture_records':1,'removed_entries_reported':result['removed_entries'],'journal_used_bytes':used,'journal_capacity':len(journal),'journal_records':len(events),'original_app_free_sample':result['free_bytes_observed_after'],'Main_stager_required_bytes':40079360,'sample_shortfall_bytes':max(0,40079360-result['free_bytes_observed_after']),'current_app_space_proved':False,'global_or_future_writer_settlement_proved':False,'relocation_or_release_acceptance':False}

class LimitedZip:
    """The prior CAPTURE budget pattern with seekable ZIP header rewrites."""
    def __init__(self,stream):self.stream=stream
    def write(self,raw):
        need(self.stream.tell()+len(raw)<=MAX_BYTES,'ZIP write byte cap')
        return self.stream.write(raw)
    def tell(self):return self.stream.tell()
    def seek(self,*args):return self.stream.seek(*args)
    def flush(self):return self.stream.flush()

def main(argv=None):
    parser=argparse.ArgumentParser();parser.add_argument('--export',action='store_true');args=parser.parse_args(argv)
    if not args.export:print('INERT_FIXED_ORIGINAL_DATA_CUSTODY_EXPORTER_NOT_AUTHORIZED');return 0
    need(sys.platform=='linux' and os.geteuid()==0 and not sys.flags.optimize and sys.dont_write_bytecode,'Linux UID0 unoptimized -B')
    rows=[];bodies={};scopes=[]
    def collect(tag,root,allowed,selected=False):
        found,data=inventory(tag,root,allowed,selected)
        rows.extend(found);bodies.update(data);scopes.append((tag,root,allowed,selected,found))
        need(len(rows)<MAX_ENTRIES and sum(r['bytes'] for r in rows)<=MAX_BYTES,'aggregate capture bound')
    for tag,root,allowed in [('outer',OUTER,OUTER_NAMES),('parent',PARENT,PARENT_NAMES),('carrier',CARRIER,CARRIER_NAMES)]:collect(tag,root,allowed)
    raw=bodies['carrier/ORIGINAL-MANIFEST.json'];need(equal_pin(raw,MANIFEST_PIN),'accepted original manifest pin')
    reference=json.loads(raw);original=reference['entries'];need(reference['source']==OLD and len(original)==5337,'exact original source cohort')
    expected={r['path']:r for r in original};need(len(expected)==5337 and '' in expected,'unique source paths')
    for path in expected:relative(path)
    collect('copy',COPY,set(expected));collect('inputs',INPUT,{''}|set(PINS),True)
    actual={r['path'][5:]:r for r in rows if r['path'].startswith('copy/')};actual['']=next(r for r in rows if r['path']=='copy')
    original_ids={tuple(r['stat'][:2]) for r in original};copy_ids={tuple(r['stat'][:2]) for r in actual.values()}
    need(len(copy_ids)==len(original) and not original_ids&copy_ids,'copy original inode alias/duplicate')
    for path,row in expected.items():
        a=actual[path];s,t=row['stat'],a['stat'];need(row['type']==a['type'] and [s[2],s[3],s[4],s[7]]==[t[2],t[3],t[4],t[7]] and a['xattrs_base64']=={},'preserved copy standard metadata/xattrs')
        if row['type']=='file':need(s[6]==a['bytes']==t[6] and row['sha256']==a['sha256'],'preserved copy body/size')
    summary=closure(bodies,original)
    selfpath=Path(__file__).absolute();need(selfpath.parent.parent==Path('/tmp'),'exporter must be in owned tmp input carrier')
    selfrows,selfdata=inventory('exporter',selfpath.parent,{'',selfpath.name},True)
    selfrow=next(r for r in selfrows if r['type']=='file');selfbody=selfdata['exporter/'+selfpath.name]
    selfrow=dict(selfrow,path='CAPTURE.py');rows.append(selfrow);bodies['CAPTURE.py']=selfbody
    need(len(rows)+1<=MAX_ENTRIES,'ZIP member cap')
    manifest=packed({'schema':1,'scope':'FIXED_ORIGINAL_DATA_CUSTODY_ONLY_NOT_RELOCATION_OR_RELEASE_ACCEPTANCE','roots':[{'tag':tag,'path':str(root),'policy':'selected exact input files only' if selected else 'complete exact expected tree'} for tag,root,allowed,selected,found in scopes],'files':rows,'source_manifest_sha256':MANIFEST_PIN[1],'preserved_copy_entries':len(actual),'directory_size_policy':'Actual directory size/nlink/dev/inode/ctime are recorded; only regular-file size is a cross-filesystem copy equality condition.','checks':summary,'no_target_parent_guard_Git_Source_SDK_execution':True,'no_live_Main_hash_or_global_writer_proof':True})
    need(len(manifest)<=8<<20 and sum(r['bytes'] for r in rows)+len(manifest)<=MAX_BYTES,'full payload+manifest 64MiB cap')
    need(os.statvfs('/tmp').f_bavail*os.statvfs('/tmp').f_frsize>=(MAX_BYTES+(8<<20)),'tmp export capacity')
    output=Path(tempfile.mkdtemp(prefix='amasi-relocation-actual-export-',dir='/tmp'));parent=directory(output.parent);os.fsync(parent);os.close(parent)
    output_fd=directory(output);need(stat.S_IMODE(os.fstat(output_fd).st_mode)==0o700,'private export output')
    path=output/'RELOCATION-ACTUAL-ORIGINAL-01.zip'
    print(json.dumps({'state':'DATA_EXPORT_STARTED_NOT_ACCEPTANCE','output_root':str(output)}),flush=True)
    fd=os.open(path.name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=output_fd)
    with os.fdopen(fd,'wb') as stream:
        with zipfile.ZipFile(LimitedZip(stream),'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as z:
            for row in rows:
                name=row['path']+('/' if row['type']=='dir' else '');i=zipfile.ZipInfo(name);i.create_system=3;i.external_attr=(row['stat'][4]<<16)|(0x10 if row['type']=='dir' else 0);i.compress_type=zipfile.ZIP_DEFLATED;z.writestr(i,bodies[row['path']]);need(stream.tell()<=MAX_BYTES,'ZIP byte cap')
            i=zipfile.ZipInfo('MANIFEST.json');i.create_system=3;i.external_attr=(stat.S_IFREG|0o600)<<16;i.compress_type=zipfile.ZIP_DEFLATED;z.writestr(i,manifest)
        stream.flush();os.fsync(stream.fileno())
        zip_stamp=stamp(os.fstat(stream.fileno()))
    need(zip_stamp[6]<=MAX_BYTES,'closed ZIP byte cap')
    fd=os.open(path.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NOATIME,dir_fd=output_fd);digest=hashlib.sha256()
    with os.fdopen(fd,'rb') as source:
        need(stamp(os.fstat(source.fileno()))==zip_stamp,'ZIP replaced before readback')
        with zipfile.ZipFile(source) as z:
            need(z.testzip() is None and len(z.infolist())==len(rows)+1 and len(set(z.namelist()))==len(rows)+1,'ZIP CRC/member closure')
            for row in rows:
                i=z.getinfo(row['path']+('/' if row['type']=='dir' else ''));raw=z.read(i);need(len(raw)==row['bytes'] and sha(raw)==row['sha256'] and i.create_system==3 and i.external_attr>>16==row['stat'][4],'all ZIP bytes/modes')
            need(z.read('MANIFEST.json')==manifest,'manifest exact readback')
        source.seek(0)
        for chunk in iter(lambda:source.read(1<<20),b''):digest.update(chunk)
        need(stamp(os.fstat(source.fileno()))==zip_stamp,'ZIP changed during full readback')
    for tag,root,allowed,selected,before in scopes:need(inventory(tag,root,allowed,selected,False)[0]==before,'full post source hash/stat/attrs/name closure')
    need(inventory('exporter',selfpath.parent,{'',selfpath.name},True,False)[0]==selfrows,'exporter source changed')
    result={'state':'FULL_ORIGINAL_DATA_CUSTODY_PACKAGED_NOT_RELOCATION_RELEASE_OR_MAIN_ACCEPTANCE','path':str(path),'bytes':zip_stamp[6],'sha256':digest.hexdigest(),'crc_members':len(rows)+1,'manifest_rows':len(rows),'manifest_sha256':sha(manifest),'exporter_sha256':sha(selfbody),'preserved_copy_entries':len(actual),'entry_types':{kind:sum(r['type']==kind for r in rows) for kind in ['file','dir']},'checks':summary,'full_pre_post_hash_stat_attrs_names_equal':True,'TAR20MB_repeated':False,'original_target_or_parent_or_guard_calls':0,'current_Main_hash_or_global_writer_or_release_proof':False}
    fd=os.open('RESULT.json',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=output_fd)
    with os.fdopen(fd,'wb') as stream:stream.write(packed(result));stream.flush();os.fsync(stream.fileno())
    os.fsync(output_fd);os.close(output_fd)
    print(json.dumps(result,sort_keys=True),flush=True);return 0

if __name__=='__main__':raise SystemExit(main())
