from pathlib import Path
import json,subprocess,os,datetime,platform,shutil,hashlib,urllib.request
J="8b5569ae2e08ea9294215f5b9b6843aee44ed5a8"
owner=Path("/tmp/mezan-2604-8b5569ae-prod")
expected_owner={"verify.exit":(2,"9a271f2a916b0b6ee6cecb2426f0b3206ef074578be55d9bc94f6f3fe3ab86aa"),"verify.err":(0,"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),"verify.json":(44122,"cf2810412a10153109f25a8beab0bcb7c5ca015c77628d9cbcf015b60bf4bca6"),"status_after_verify.json":(22,"595219792dd54a38a8ace80a6a7fc33b928ea74f0dd1bdfac6a2b708dbe0dd1e")}
owner_raw={}
for name,(size,digest) in expected_owner.items():
 raw=(owner/name).read_bytes();assert len(raw)==size and hashlib.sha256(raw).hexdigest()==digest,name;owner_raw[name]=raw
assert owner_raw["verify.exit"].strip()==b"0" and owner_raw["verify.err"]==b""
v=json.loads(owner_raw["verify.json"])
assert v["verified"] is True and v["checks"]==3 and v["deployment_git_sha"]==J
assert json.loads(owner_raw["status_after_verify.json"])=={"active":False}
env=dict(os.environ);env["PYTHONDONTWRITEBYTECODE"]="1"
def run(argv):
 z=subprocess.run(argv,cwd="/app",env=env,capture_output=True,text=True,timeout=45)
 assert z.returncode==0,(argv,z.returncode,z.stderr[:500])
 return z.stdout
head=run(["git","rev-parse","HEAD"]).strip()
branch=run(["git","branch","--show-current"]).strip()
tracked=run(["git","status","--porcelain","--untracked-files=no"])
status=json.loads(run(["python3","-B","scripts/production_release_guard.py","status"]))
assert head==J and branch=="hotfix/prod-snap-meta-final" and tracked=="" and status=={"active":False}
existing=list(Path("/tmp").glob("amasi-b3fca5-launch-*"))
assert not existing,[(str(p), (p/"LAUNCH.json").is_file()) for p in existing]
preflight={"observed_utc":datetime.datetime.now(datetime.timezone.utc).isoformat(),"head":head,"branch":branch,"tracked_status":tracked,"guard_status":status,"owner_verified":True,"owner_checks":3,"owner_release_id":v["release_id"],"node":run(["node","--version"]).strip(),"yarn":run(["yarn","--version"]).strip(),"system":platform.system(),"machine":platform.machine(),"tmp_free":shutil.disk_usage("/tmp").free,"app_free":shutil.disk_usage("/app").free,"no_env_clear_or_injection":True}
url="https://raw.githubusercontent.com/AMASI-SA/AMASI-SA/f466f13f826e9cec143fd6e9e0a90007dcb99edf/docs/operations/AMASI-AI-MANAGEMENT-20261226/B3-FCA5-NATIVE-LAUNCH-INPUTS/launch_isolated_native_fca5.py"
with urllib.request.urlopen(url,timeout=30) as response: bootstrap=response.read(65537)
assert len(bootstrap)==3234 and hashlib.sha256(bootstrap).hexdigest()=="87fdb7cb56a2ff4bdd721c27daf4280211035cdcba464935c05ed2c000afb7aa"
exec(compile(bootstrap,"launch_isolated_native_fca5.py","exec"),globals())
(d/"BOOTSTRAP.py").write_bytes(bootstrap)
(d/"PREFLIGHT.json").write_text(json.dumps(preflight,indent=2)+chr(10))
for name,raw in owner_raw.items():(d/("OWNER-"+name)).write_bytes(raw)
print("B3_EXACT_LAUNCHER",d,"MONITOR",child.pid,flush=True)
