import os,json,subprocess,time,hashlib
from pathlib import Path
from datetime import datetime,timezone

root=Path("/app")
saved=root/".release-preserved/payment-fees-whatsapp-combined-20261206"
expected_source="04440f3739e694bb08ca9ba70f168b791a73d124"
expected_id="rg5-f0d85d52aa5378173d4ed2238f57c1da978880faa5fa7062bbf0146538a7770c"
actor="codex-payment-whatsapp-combined-20261206-01a2474b"
env=os.environ.copy();env["PYTHONDONTWRITEBYTECODE"]="1"

def stamp():return datetime.now(timezone.utc).isoformat()
def save(name,data):
 p=saved/name;tmp=p.with_suffix(p.suffix+".new")
 with tmp.open("w") as f:os.chmod(tmp,0o600);json.dump(data,f,indent=2)
 os.replace(tmp,p)
def guard_status():
 p=subprocess.run(["python","scripts/production_release_guard.py","status"],cwd=root,env=env,text=True,capture_output=True)
 assert p.returncode==0,p.stderr[:500]
 return json.loads(p.stdout)

status=guard_status()
assert status.get("active") is True and status.get("actor")==actor
assert status.get("source_git_sha")==expected_source and status.get("release_id")==expected_id
prepared=json.loads((saved/"prepare.json").read_text())
assert prepared["deployment_git_sha"]==status["deployment_git_sha"]
out=saved/"verify-attempt-1.json";err=saved/"verify-attempt-1.stderr.txt"
assert not out.exists() and not err.exists(),"Existing official verification output; inspect before any repeat"
progress={"started_at":stamp(),"source_git_sha":expected_source,"deployment_git_sha":prepared["deployment_git_sha"],"release_id":expected_id,"state":"running"}
started=time.monotonic()
with out.open("xb") as stdout,err.open("xb") as stderr:
 os.chmod(out,0o600);os.chmod(err,0o600)
 proc=subprocess.Popen(["python","scripts/production_release_guard.py","verify","--url","https://mezansalla.com"],cwd=root,env=env,stdout=stdout,stderr=stderr)
 progress["pid"]=proc.pid;save("verify-running.json",progress)
 print("OFFICIAL_VERIFY_STARTED",json.dumps(progress),flush=True)
 while proc.poll() is None:
  try:proc.wait(timeout=30)
  except subprocess.TimeoutExpired:
   progress.update(elapsed_seconds=round(time.monotonic()-started,1),stdout_bytes=out.stat().st_size,stderr_bytes=err.stat().st_size)
   save("verify-running.json",progress)
   print("OFFICIAL_VERIFY_RUNNING",round(time.monotonic()-started,1),"seconds",flush=True)
progress.update(state="finished",exit_code=proc.returncode,finished_at=stamp(),elapsed_seconds=round(time.monotonic()-started,1));save("verify-running.json",progress)
if proc.returncode:
 save("verify-summary.json",progress)
 print("OFFICIAL_VERIFY_FAILED",json.dumps(progress),flush=True)
 print(err.read_text(errors="replace")[-1200:],flush=True)
 raise SystemExit(proc.returncode)
result=json.loads(out.read_text())
assert result["verified"] is True and result["checks"]==3
assert result["source_git_sha"]==expected_source and result["release_id"]==expected_id
assert result["deployment_git_sha"]==prepared["deployment_git_sha"]
summary={k:result[k] for k in ("verified","checks","source_git_sha","source_base_git_sha","deployment_git_sha","release_id","protocol_version","frontend_artifact_tree_sha256","boot_started_at_observations","backend_runtime_source","release_control_source")}
requests=result["frontend_checked_requests"]
summary.update(exit_code=0,verified_at=stamp(),verify_output_sha256=hashlib.sha256(out.read_bytes()).hexdigest(),frontend_requests_per_probe=len(requests) if isinstance(requests,list) else requests,official_checks_enforce_identity_critical_hashes_frontend_json_mime=True)
save("verify-summary.json",summary)
after=guard_status();save("post-verify-status.json",after)
summary["guard_active_after"]=after.get("active");save("verify-summary.json",summary)
assert after.get("active") is False,"Verification completed; inspect unexpected active lease without clearing it"
print("OFFICIAL_VERIFY_PASSED",json.dumps(summary),flush=True)
