"""Deduplicated original GET acquisition and bounded ZIP mapping on D."""
from pathlib import Path,PurePosixPath
import datetime,hashlib,json,stat,subprocess,threading,time,zipfile
ROOT=Path(__file__).resolve().parent
REPO='AMASI-SA/AMASI-SA';HEAD='a9c275e24193614cf4c6c34c9aef347f4d32a3c9';TREE='b66bf67cec8e754d755ae6ff621172df418425e9';SOURCE_A='6323a799bcc342a6b681d1fd81355c8bbcc97e38'
GH=r'C:\Program Files\GitHub CLI\gh.exe'
LOCK=threading.Lock()
def sha(b):return hashlib.sha256(b).hexdigest()
def save(path,value):path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(value,indent=2,sort_keys=True)+'\n',encoding='utf-8')
def file_sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()
class Acquisition:
    def __init__(self):
        self.path=ROOT/'original-get';self.path.mkdir(exist_ok=True)
        self.registry_path=ROOT/'GET-REGISTRY.json'
        self.registry=json.loads(self.registry_path.read_text()) if self.registry_path.exists() else {}
    def get(self,endpoint,label,binary=False,missing_allowed=False,allow_local_escape_recovery=False):
        original_refusals=[]
        with LOCK:
            previous=self.registry.get(endpoint)
            if previous:
                if previous['exit']!=0:
                    oldpath=ROOT/previous['path'];olderr=oldpath.with_suffix(oldpath.suffix+'.stderr')
                    assert allow_local_escape_recovery and b'terminal escape sequences' in olderr.read_bytes(),(label,'previous refusal retained; no automatic retry')
                    original_refusals=[previous];label+='-local-escape-output-correction'
                else:
                    path=ROOT/previous['path'];assert path.stat().st_size==previous['bytes'] and file_sha(path)==previous['sha256']
                    return path
        path=self.path/(label+('.bin' if binary else '.json'));path.parent.mkdir(parents=True,exist_ok=True)
        assert not path.exists(),('capture label reused for another endpoint',label)
        err=path.with_suffix(path.suffix+'.stderr');argv=[GH,'api','--allow-escape-sequences','repos/'+REPO+'/'+endpoint]
        started=datetime.datetime.now(datetime.timezone.utc).isoformat();tick=time.monotonic()
        with path.open('wb') as out,err.open('wb') as stderr:
            p=subprocess.run(argv,stdout=out,stderr=stderr,timeout=180)
        row={'endpoint':endpoint,'argv':argv,'path':path.relative_to(ROOT).as_posix(),'exit':p.returncode,'bytes':path.stat().st_size,'sha256':file_sha(path),'stderr_sha256':file_sha(err),'started_utc':started,'elapsed_seconds':time.monotonic()-tick,'method':'Original GET; no dispatch/rerun/cancel/write'}
        if original_refusals:row['original_local_CLI_refusals']=original_refusals;row['recovery']='Only local GH output-escape permission corrected; original empty-output refusal retained; no CI retry or source change'
        with LOCK:self.registry[endpoint]=row;save(self.registry_path,self.registry)
        if p.returncode:
            if missing_allowed and any(x in err.read_bytes() for x in [b'HTTP 404',b'HTTP 410']):return None
            raise RuntimeError(label+' original GET refusal retained; no automatic retry')
        return path
    def json(self,endpoint,label):return json.loads(self.get(endpoint,label).read_bytes())
def zip_map(path,destination):
    rows=[]
    with zipfile.ZipFile(path) as z:
        names=[i.filename for i in z.infolist()]
        assert len(names)==len(set(names))==len({n.casefold() for n in names})
        assert sum(i.file_size for i in z.infolist())<=1024*1024*1024
        for item in z.infolist():
            rel=PurePosixPath(item.filename)
            assert not rel.is_absolute() and '..' not in rel.parts and '\\' not in item.filename and ':' not in item.filename
            assert not stat.S_ISLNK(item.external_attr>>16) and item.file_size<=256*1024*1024
            if item.is_dir():continue
            raw=z.read(item);target=destination/'mapped'/('{:05d}-{}.bin'.format(len(rows),sha(raw)[:12]));target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(raw)
            rows.append({'path':item.filename,'bytes':len(raw),'sha256':sha(raw),'CRC':item.CRC,'ZIP_mode':oct(item.external_attr>>16),'local_file':target.relative_to(ROOT).as_posix()})
        assert z.testzip() is None
    return rows
