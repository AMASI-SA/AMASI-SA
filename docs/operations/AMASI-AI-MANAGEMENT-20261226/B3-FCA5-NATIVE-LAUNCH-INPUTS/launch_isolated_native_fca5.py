from pathlib import Path
import tempfile,urllib.request,json,hashlib,subprocess,sys,datetime
source="08f8f8622b8ec73d110f536ed43cb7471b02ea52"
base="https://raw.githubusercontent.com/AMASI-SA/AMASI-SA/"+source+"/docs/operations/AMASI-AI-MANAGEMENT-20261226/B5887-NATIVE-CODE-ENV-RUNNER/"
expected={"RUNTIME-FILES-MANIFEST.json":(766,"9d13877a713bd75d7c4925246bcd056b2e4ed0fa4350ebceb6ea2083cca07a03"),"linux_rehearsal.py":(24271,"7fcda9469348654201ceded2e8b6a5f2b682e3a685b497e4c101e0de92ae9457"),"proof_check.py":(4331,"5303e40fce095078264d159557f9ed6fc912cb9f767c9aca03b7dcb6762e9429"),"REVIEWED-ENTRYPOINTS.json":(5345,"0ac293f89e2f75f189fc7403bce8496153e9985bb48d1ed1839bcdaa83566efb")}
d=Path(tempfile.mkdtemp(prefix="amasi-b3fca5-launch-",dir="/tmp")).resolve()
assert d.parent==Path("/tmp").resolve()
for name,(size,digest) in expected.items():
 with urllib.request.urlopen(base+name,timeout=30) as response: raw=response.read(65537)
 assert len(raw)==size and hashlib.sha256(raw).hexdigest()==digest,name
 (d/name).write_bytes(raw)
manifest=json.loads((d/"RUNTIME-FILES-MANIFEST.json").read_bytes())
by_path={row["path"]:row for row in manifest["files"]}
for name in set(expected)-{"RUNTIME-FILES-MANIFEST.json"}:
 row=by_path[name];assert (row["bytes"],row["sha256"])==expected[name]
argv=[sys.executable,"-B",str(d/"linux_rehearsal.py"),"--source-sha","e460a10f014370d74519b512d5fa9bdb356e8c12","--source-base-sha","8b5569ae2e08ea9294215f5b9b6843aee44ed5a8","--deployment-sha","fca5c691189f9c5e70117a56cd1122a1452320dd","--runtime-release-id","rg5-6110c624e84245b116a4c4950eb128e6ae5ac012cffa480220561cb4c8ccd124","--candidate-intent-sha256","b7d61e8f66353444c5081b394f0ef65a3efa1c28dddd51862c7af0769754f460","--expected-host-node","24.19.0"]
(d/"INPUTS.json").write_text(json.dumps({"argv":argv,"source":source,"downloaded_files":expected},indent=2)+chr(10))
monitor="""from pathlib import Path
import subprocess,json,datetime,os,hashlib
p=Path(__file__).resolve().parent
argv=json.loads((p/'INPUTS.json').read_text())['argv']
with (p/'native.stdout').open('wb') as out,(p/'native.stderr').open('wb') as err:
 result=subprocess.run(argv,cwd='/app',stdout=out,stderr=err)
(p/'exit').write_text(str(result.returncode)+chr(10))
receipt={'exit_code':result.returncode,'monitor_pid':os.getpid(),'finished_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),'argv':argv}
for name in ['native.stdout','native.stderr']:
 raw=(p/name).read_bytes();receipt[name]={'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}
(p/'COMPLETION.json').write_text(json.dumps(receipt,indent=2)+chr(10))
"""
import ast
ast.parse(monitor)
(d/"monitor.py").write_text(monitor)
with (d/"monitor.stdout").open("wb") as out,(d/"monitor.stderr").open("wb") as err:
 child=subprocess.Popen([sys.executable,"-B",str(d/"monitor.py")],cwd="/app",stdout=out,stderr=err,start_new_session=True)
receipt={"state":"LAUNCHED_NOT_ACCEPTED","launcher":str(d),"monitor_pid":child.pid,"started_utc":datetime.datetime.now(datetime.timezone.utc).isoformat(),"argv":argv,"verified_downloads":expected,"no_lease_prepare_publish_or_main_mutation":True}
(d/"LAUNCH.json").write_text(json.dumps(receipt,indent=2)+chr(10))
print(json.dumps(receipt),flush=True)
