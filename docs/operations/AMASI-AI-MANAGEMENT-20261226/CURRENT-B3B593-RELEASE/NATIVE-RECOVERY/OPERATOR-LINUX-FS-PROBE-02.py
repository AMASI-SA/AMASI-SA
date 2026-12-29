"""Small owned Linux filesystem probe. Never calls controller launch/worker or Source."""
from pathlib import Path
import argparse,datetime,hashlib,importlib.util,json,os,re,shutil,sys,tempfile

PARENT=Path('/app/.release-preserved/AMASI-AI-MANAGEMENT-20261226-root-B3B-NATIVE-RECOVERY-INPUT-v69wa6s0')
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--controller',required=True)
parser.add_argument('--expected-sha256',required=True)
args=parser.parse_args()
assert os.name=='posix' and sys.platform=='linux' and not sys.flags.optimize and sys.version_info>=(3,11)
assert PARENT.resolve()==PARENT and PARENT.is_dir() and not PARENT.is_symlink()
target=Path(args.controller)
assert target.parent==PARENT and target.name=='DURABLE-B3B-RECOVERY-03.py' and not target.is_symlink()
raw=target.read_bytes();digest=hashlib.sha256(raw).hexdigest()
assert re.fullmatch('[a-f0-9]{64}',args.expected_sha256) and digest==args.expected_sha256
assert shutil.disk_usage(PARENT).free>=24*1024**2+65536
receipt=PARENT/'OPERATOR-LINUX-FS-PROBE-RESULT-02.json'
assert not receipt.exists()
attempts=[]
def audit(event,values):
 if event.startswith(('subprocess.','socket.','os.system','os.exec','os.spawn')):
  attempts.append(event);raise RuntimeError('Forbidden child/network operation in filesystem-only probe')
sys.addaudithook(audit)
spec=importlib.util.spec_from_file_location('operator_capture_fs_probe',target)
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
root=Path(tempfile.mkdtemp(prefix='amasi-b3b-operator-fs-probe-',dir='/tmp'))
assert root.resolve()==root and root.parent==Path('/tmp') and not root.is_symlink()
cases=[]
def case(name,fn):
 try:fn();cases.append({'name':name,'result':'PASS'})
 except BaseException as error:cases.append({'name':name,'result':'FAIL','type':type(error).__name__,'message':str(error)[:1000]})
def directory(name):
 p=root/name;p.mkdir();return p
def reject(fn,text):
 try:fn()
 except RuntimeError as error:
  assert text in str(error),(text,str(error));return
 raise AssertionError('Expected refusal absent')
def sync_directory():module.sync_directory(root)
case('real_linux_directory_fsync',sync_directory)
def regular_nofollow():
 p=directory('nofollow');(p/'file').write_bytes(b'original');(p/'link').symlink_to(p/'file')
 with module.regular(p,'file')[0] as stream:assert stream.read()==b'original'
 reject(lambda:module.regular(p,'link'),'symlink')
case('real_regular_open_and_symlink_refusal',regular_nofollow)
def cap_floor():
 p=directory('budget');b=module.Budget(p,cap=4,floor=0,free=lambda:100000)
 reject(lambda:b.append('cap',b'12345'),'RESOURCE_REFUSAL');assert not (p/'cap').exists()
 b=module.Budget(p,cap=100,floor=24,free=lambda:26)
 reject(lambda:b.append('floor',b'123'),'RESOURCE_REFUSAL');assert not (p/'floor').exists()
case('cap_and_floor_refuse_before_destination_write',cap_floor)
def atomic_peak():
 p=directory('peak');b=module.Budget(p,cap=9,floor=0,free=lambda:100000)
 b.put('snapshot',b'1234');reject(lambda:b.put('snapshot',b'123456',replace=True),'RESOURCE_REFUSAL')
 assert (p/'snapshot').read_bytes()==b'1234' and not (p/'snapshot.part').exists()
 b.put('snapshot',b'abcd',replace=True);assert (p/'snapshot').read_bytes()==b'abcd'
case('real_atomic_replace_and_peak_accounting',atomic_peak)
def escape_symlink():
 p=directory('escape');outside=directory('symlink-target');(p/'link').symlink_to(outside,target_is_directory=True)
 b=module.Budget(p,cap=1000,floor=0,free=lambda:100000)
 for name in ('../outside','/outside','x\\outside'):reject(lambda: b.append(name,b'bad'),'path escape')
 reject(lambda:b.append('link/file',b'bad'),'symlink');assert not (outside/'file').exists()
case('real_sink_symlink_and_path_escape_refusal',escape_symlink)
def prefixes():
 src=directory('source');sink=directory('sink');p=src/'stream';p.write_bytes(b'first')
 b=module.Budget(sink,cap=10000,floor=0,free=lambda:100000);seen={}
 module.stream_copy(src,'stream',b,'copy',seen)
 with p.open('ab') as stream:stream.write(b'-next')
 module.stream_copy(src,'stream',b,'copy',seen);assert (sink/'copy').read_bytes()==b'first-next'
 with p.open('r+b') as stream:stream.write(b'FIRST')
 reject(lambda:module.stream_copy(src,'stream',b,'copy',seen),'prefix rewrite')
 with p.open('r+b') as stream:stream.write(b'first')
 with (sink/'copy').open('r+b') as stream:stream.write(b'FIRST')
 reject(lambda:module.stream_copy(src,'stream',b,'copy',seen),'sink prefix tamper')
case('real_append_and_same_inode_source_sink_tamper_refusal',prefixes)
def status_slot():
 p=directory('status');b=module.Budget(p,cap=module.SLOT+100,floor=0,free=lambda:1000000)
 b.put('STATUS-SLOT.json',b' '*module.SLOT);before=b.used();b.status({'state':'UNIT_ONLY'})
 assert b.used()==before and json.loads((p/'STATUS-SLOT.json').read_bytes())['state']=='UNIT_ONLY'
case('real_bounded_reserved_status_update',status_slot)
result={'state':'OPERATOR_FS_PROBE_PASS_NOT_NATIVE_BUILD' if all(c['result']=='PASS' for c in cases) and not attempts else 'OPERATOR_FS_PROBE_FAILED_RETAINED',
 'observed_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'controller_sha256':digest,'controller_bytes':len(raw),
 'probe_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),'cases':cases,'forbidden_attempts':attempts,
 'private_owned_fixture_root':str(root),'limitations':'No controller launch/worker, child, network, Source, SDK, clone/build, lease or production action. Budget tests use small fixture-only caps and a free-space stub; runtime production CAP/FLOOR constants unchanged. Real Linux fsync/open/rename/symlink/stream behavior exercised.'}
with receipt.open('x',encoding='utf-8') as stream:json.dump(result,stream,indent=2);stream.write('\n');stream.flush();os.fsync(stream.fileno())
module.sync_directory(PARENT)
print(json.dumps(result),flush=True)
raise SystemExit(0 if result['state']=='OPERATOR_FS_PROBE_PASS_NOT_NATIVE_BUILD' else 1)
