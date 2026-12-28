from pathlib import Path
import json,subprocess,os,datetime,platform,shutil,hashlib,urllib.request
J="8b5569ae2e08ea9294215f5b9b6843aee44ed5a8"
owner=Path("/tmp/mezan-2604-8b5569ae-prod")
prior_base="https://raw.githubusercontent.com/AMASI-SA/AMASI-SA/f466f13f826e9cec143fd6e9e0a90007dcb99edf/docs/operations/AMASI-AI-MANAGEMENT-20261226/B3-FCA5-NATIVE-LAUNCH-INPUTS/"
with urllib.request.urlopen(prior_base+"PREFLIGHT-UI-OBSERVATION.json",timeout=30) as response: prior_raw=response.read(4097)
assert len(prior_raw)==847 and hashlib.sha256(prior_raw).hexdigest()=="9d262cd84f857b81fb8a57c8741654edbbbc8f140c3f95269e35c62e4d4c30d8"
prior=json.loads(prior_raw)
assert prior["owner_verify_exit"]==0 and prior["owner_verified"] is True and prior["owner_checks"]==3 and prior["HEAD"]==J
qualification={"prior_owner_evidence":"Previously read original receipts through Code at 01:45 UTC, preserved only as pinned UI observation f466 and owner GitHub comment 8135750308; not raw original verify bytes.","owner_receipts_now_present":{name:(owner/name).exists() for name in ["verify.json","verify.exit","verify.err","status_after_verify.json"]},"temporary_root_reset_observed":True,"no_original_verify_repeated_or_receipts_reconstructed":True,"prepared_strict_owner_raw_wrapper_not_executed":True,"scope":"Isolated tmp rehearsal only; no lease, main update, publication or live acceptance."}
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
preflight={"observed_utc":datetime.datetime.now(datetime.timezone.utc).isoformat(),"head":head,"branch":branch,"tracked_status":tracked,"guard_status":status,"prior_owner_proof":"PINNED_UI_OBSERVATION_ONLY_NOT_RAW_RECEIPT","node":run(["node","--version"]).strip(),"yarn":run(["yarn","--version"]).strip(),"system":platform.system(),"machine":platform.machine(),"tmp_free":shutil.disk_usage("/tmp").free,"app_free":shutil.disk_usage("/app").free,"no_env_clear_or_injection":True}
url="https://raw.githubusercontent.com/AMASI-SA/AMASI-SA/f466f13f826e9cec143fd6e9e0a90007dcb99edf/docs/operations/AMASI-AI-MANAGEMENT-20261226/B3-FCA5-NATIVE-LAUNCH-INPUTS/launch_isolated_native_fca5.py"
with urllib.request.urlopen(url,timeout=30) as response: bootstrap=response.read(65537)
assert len(bootstrap)==3234 and hashlib.sha256(bootstrap).hexdigest()=="87fdb7cb56a2ff4bdd721c27daf4280211035cdcba464935c05ed2c000afb7aa"
exec(compile(bootstrap,"launch_isolated_native_fca5.py","exec"),globals())
(d/"BOOTSTRAP.py").write_bytes(bootstrap)
(d/"PREFLIGHT.json").write_text(json.dumps(preflight,indent=2)+chr(10))
(d/"PRIOR-UI-OBSERVATION.json").write_bytes(prior_raw)
(d/"OWNER-RECEIPTS-QUALIFICATION.json").write_text(json.dumps(qualification,indent=2)+chr(10))
print("B3_EXACT_LAUNCHER",d,"MONITOR",child.pid,flush=True)
