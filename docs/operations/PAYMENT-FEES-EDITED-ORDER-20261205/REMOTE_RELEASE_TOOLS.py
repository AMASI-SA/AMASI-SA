import os,sys,json,subprocess,hashlib,stat,time,re,shutil
from pathlib import Path
from datetime import datetime,timezone

ROOT=Path("/app")
SAVED=ROOT/".release-preserved/payment-fees-whatsapp-combined-20261206"
BRANCH="hotfix/prod-snap-meta-final"
BASE="fe74d6d391029636a54e374799a90f484dd17e57"
SOURCE="04440f3739e694bb08ca9ba70f168b791a73d124"
B_TREE="6d48b876c20ada07a485dca97baaca21a480b63c"
RUNTIME="rg5-f0d85d52aa5378173d4ed2238f57c1da978880faa5fa7062bbf0146538a7770c"
ACTOR="codex-payment-whatsapp-combined-20261206-01a2474b"
ENV=os.environ.copy();ENV["PYTHONDONTWRITEBYTECODE"]="1"
MODE=sys.argv[1];EXPECTED_M=sys.argv[2]
assert re.fullmatch(r"[0-9a-f]{40}",EXPECTED_M)

def stamp():return datetime.now(timezone.utc).isoformat()
def git(*args):return subprocess.check_output(["git",*args],cwd=ROOT,env=ENV,text=True).strip()
def save(name,data):
 p=SAVED/name;assert not p.exists(),"Existing result must be inspected before repeating: "+name
 with p.open("x") as f:os.chmod(p,0o600);json.dump(data,f,indent=2)
def run_guard(*args):
 p=subprocess.run(["python","scripts/production_release_guard.py",*args],cwd=ROOT,env=ENV,capture_output=True,text=True)
 if p.returncode:
  print("GUARD_REFUSED",p.stderr[-1400:],flush=True)
  raise SystemExit(p.returncode)
 return json.loads(p.stdout)
def inactive():
 s=run_guard("status");assert s.get("active") is False,"Another active lease blocks release work"
 return s
def exact_source(*,fetch):
 assert git("branch","--show-current")==BRANCH
 assert not git("status","--porcelain","--untracked-files=no")
 if fetch:subprocess.run(["git","fetch","origin",BRANCH],cwd=ROOT,env=ENV,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
 assert git("rev-parse","HEAD")==git("rev-parse","origin/"+BRANCH)==EXPECTED_M
 assert git("rev-parse","HEAD^{tree}")==B_TREE
 intent=json.loads((ROOT/"release/release-intent-v5.json").read_text())
 assert intent["source_git_sha"]==SOURCE and intent["runtime_identity"]["release_id"]==RUNTIME
 return intent

def untracked_snapshot():
 paths=subprocess.check_output(["git","ls-files","--others","--exclude-standard","-z"],cwd=ROOT,env=ENV).decode().split("\0")
 rows=[]
 for relative in sorted(x for x in paths if x):
  if relative.startswith((".worktrees/",".release-preserved/payment-fees-whatsapp-combined-20261206/")):continue
  p=ROOT/relative;info=p.lstat();row={"path":relative,"mode":info.st_mode,"bytes":info.st_size,"mtime_ns":info.st_mtime_ns}
  if p.name.startswith(".env"):
   row["environment_file_metadata_only"]=True
  elif stat.S_ISLNK(info.st_mode):row["symlink_target"]=os.readlink(p)
  elif stat.S_ISREG(info.st_mode):
   with p.open("rb") as f:row["sha256"]=hashlib.file_digest(f,"sha256").hexdigest()
  else:row["special_file_metadata_only"]=True
  rows.append(row)
 return rows

if MODE=="update":
 initial=inactive();assert git("branch","--show-current")==BRANCH
 assert git("rev-parse","HEAD")==BASE and not git("status","--porcelain","--untracked-files=no")
 subprocess.run(["git","fetch","origin",BRANCH],cwd=ROOT,env=ENV,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
 assert git("rev-parse","origin/"+BRANCH)==EXPECTED_M
 assert git("rev-parse",EXPECTED_M+"^{tree}")==B_TREE
 before=untracked_snapshot();save("untracked-before-source-update.json",before)
 subprocess.run(["git","merge","--ff-only","origin/"+BRANCH],cwd=ROOT,env=ENV,check=True,stdout=subprocess.DEVNULL)
 intent=exact_source(fetch=False);after=untracked_snapshot()
 assert before==after,"Untracked files changed; inspect without restoring or deleting them"
 r={"finished_at":stamp(),"mode":MODE,"guard_active_initial":False,"previous_HEAD":BASE,"deployment_git_sha":EXPECTED_M,"source_git_sha":SOURCE,"tree":B_TREE,"tracked_clean":True,"untracked_records_preserved":len(before),"untracked_manifest_sha256":hashlib.sha256(json.dumps(before,sort_keys=True,separators=(",",":")).encode()).hexdigest(),"snapshot_exclusions":"Active/historical .worktrees and this release evidence directory; no command changes either. Ignored generated adapter outputs are separately governed.","environment_values_opened_or_hashed":False}
 save("source-update.json",r);print("SOURCE_UPDATE_PASSED",json.dumps(r),flush=True)
elif MODE=="adapter":
 inactive();intent=exact_source(fetch=True);log=SAVED/"actual-adapter.log";result=SAVED/"actual-adapter-result.json"
 assert not log.exists() and not result.exists()
 started=stamp();ENV["REACT_APP_BACKEND_URL"]="https://mezansalla.com";ENV.pop("MEZAN_RELEASE_BOOTSTRAP_INTENT",None)
 print("COMBINED_ACTUAL_ADAPTER_STARTED",started,flush=True)
 with log.open("x") as f:
  os.chmod(log,0o600);p=subprocess.run(["yarn","build"],cwd=ROOT/"frontend",env=ENV,stdout=f,stderr=subprocess.STDOUT)
 r={"started_at":started,"finished_at":stamp(),"exit_code":p.returncode,"source_git_sha":SOURCE,"deployment_git_sha":EXPECTED_M,"release_id":RUNTIME,"log":str(log),"app_free_bytes_after":shutil.disk_usage(ROOT).free,"guard_active_initial":False}
 if p.returncode==0:
  identity=json.loads((ROOT/"backend/release_identity.json").read_text());assert identity==intent["runtime_identity"]
  exact_source(fetch=False);r.update(status="passed",exact_reviewed_runtime_identity_equal=True,frontend_artifact_tree_sha256=identity["frontend_build"]["artifact_tree_sha256"],proof_sha256=identity["frontend_reproducibility"]["proof_file"]["sha256"])
 else:r["status"]="failed"
 save("actual-adapter-result.json",r);print("COMBINED_ACTUAL_ADAPTER_RESULT",json.dumps(r),flush=True)
 if p.returncode:
  print("ADAPTER_LOG_TAIL",flush=True)
  for line in log.read_text(errors="replace").splitlines()[-18:]:print(line[:250],flush=True)
 raise SystemExit(p.returncode)
elif MODE=="prepare":
 inactive();exact_source(fetch=True)
 r=json.loads((SAVED/"actual-adapter-result.json").read_text())
 assert r["status"]=="passed" and r["deployment_git_sha"]==EXPECTED_M and r["release_id"]==RUNTIME
 assert not (SAVED/"prepare.json").exists()
 p=run_guard("prepare","--actor",ACTOR);save("prepare.json",p)
 assert p["source_git_sha"]==SOURCE and p["deployment_git_sha"]==EXPECTED_M and p["release_id"]==RUNTIME and p["actor"]==ACTOR
 r={k:p[k] for k in ("source_git_sha","deployment_git_sha","release_id","actor","prepared_at","protocol_version")};r["command_exit_code"]=0
 save("prepare-summary.json",r);print("COMBINED_PREPARE_PASSED",json.dumps(r),flush=True)
elif MODE=="prepublish":
 phase=sys.argv[3];assert re.fullmatch(r"[a-z0-9-]{1,50}",phase)
 lease=run_guard("status");assert lease.get("active") is True and lease.get("actor")==ACTOR
 assert lease.get("deployment_git_sha")==EXPECTED_M and lease.get("release_id")==RUNTIME
 assert not (SAVED/("prepublish-"+phase+".json")).exists()
 p=run_guard("prepublish");save("prepublish-"+phase+".json",p)
 assert p["source_git_sha"]==SOURCE and p["deployment_git_sha"]==EXPECTED_M and p["release_id"]==RUNTIME
 r={k:p[k] for k in ("source_git_sha","deployment_git_sha","release_id","protocol_version")};r.update(actor=lease["actor"],prepared_at=lease["prepared_at"],ready_to_publish=p["ready_to_publish"],command_exit_code=0,phase=phase,checked_at=stamp())
 save("prepublish-"+phase+"-summary.json",r);print("COMBINED_PREPUBLISH_PASSED",json.dumps(r),flush=True)
else:raise ValueError("Unsupported release helper mode")
