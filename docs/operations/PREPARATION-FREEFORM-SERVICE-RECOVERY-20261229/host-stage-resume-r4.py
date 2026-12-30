"""Resume only the owned partial copy after disk-full; preserve all prior outputs."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

APP = Path("/app")
BASE = APP / ".release-preserved" / "PREPARATION-2659-R4-5833fe67"
M = "5833fe673de4bb2f9c1fffe4e81664650e424f7e"
J = "8657995ec31d4a88ffa5ecc6c1547c5a2611be5d"
A = "e18c95340e02b2960cb4c3b8a00376388c57b311"
TREE = "31bcf8820f898da497c19f903c4ad83508238734"
RG = "rg5-22e92b01dc5f8d8e30638faef9cfd9e6e5869251a2a5677f86e9630df5c9eae8"

def run(label, args, cwd=APP):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError(label + " failed with exit " + str(p.returncode))
    return p.stdout.strip()

def status():
    return json.loads(run("original guard status", [sys.executable, "-B", "scripts/production_release_guard.py", "status"]))

def save(name, value):
    (BASE / name).write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")

if status().get("active") is not False:
    raise RuntimeError("Active foreign lease; no staging")
if (BASE / "stage-receipt.json").exists():
    raise RuntimeError("Stage receipt already exists; inspect instead of repeating")
r = json.loads((BASE / "rehearsal-receipt.json").read_text(encoding="utf-8"))
if not r["success"] or r["deployment_M"] != M or r["source_A"] != A or r["runtime"] != RG:
    raise RuntimeError("Wrong rehearsal receipt")
repo = Path(r["rehearsal_repo"])
if repo.is_symlink() or repo.parent.parent != Path("/tmp") or not repo.parent.name.startswith("preparation-2659-r4-"):
    raise RuntimeError("Unexpected rehearsal path")
if run("rehearsal HEAD", ["git", "rev-parse", "HEAD"], repo) != M or run("rehearsal tree", ["git", "rev-parse", "HEAD^{tree}"], repo) != TREE:
    raise RuntimeError("Rehearsal source changed")
if run("App tracked status", ["git", "status", "--porcelain", "--untracked-files=no"]):
    raise RuntimeError("Preserve unrelated tracked changes; staging stopped")
if run("App branch", ["git", "branch", "--show-current"]) != "hotfix/prod-snap-meta-final":
    raise RuntimeError("Unexpected App branch")
before = run("App HEAD", ["git", "rev-parse", "HEAD"])
if before != J:
    raise RuntimeError("Unexpected App HEAD; no fast-forward")
run("fresh production", ["git", "fetch", "origin", "hotfix/prod-snap-meta-final"])
if run("fresh production SHA", ["git", "rev-parse", "origin/hotfix/prod-snap-meta-final"]) != M:
    raise RuntimeError("Production advanced; no staging")
new = BASE / "staged-output"
old = BASE / "previous-output"
new.mkdir(exist_ok=True)
old.mkdir(exist_ok=True)
if new.resolve() != new or old.resolve() != old or any(old.iterdir()):
    raise RuntimeError("Unexpected preserved output state; no resume")
if any(p.is_symlink() for p in new.rglob("*")):
    raise RuntimeError("Unexpected symlink in owned partial output")
with (BASE / "resume-source-verify.log").open("w", encoding="utf-8") as log:
    verified = subprocess.run([sys.executable, "-B", "scripts/verify_frontend_build.py", "--expected-git-sha", A, "--reviewed-intent-v5"], cwd=repo, stdout=log, stderr=subprocess.STDOUT)
if verified.returncode:
    raise RuntimeError("Preserved rehearsal output failed original verification")
paths = [
    ("frontend/build", "frontend-build", True),
    ("frontend/.release/reproducible-build.json", "frontend-proof.json", False),
    ("backend/release_identity.json", "backend-identity.json", False),
]
for relative, name, directory in paths:
    src = repo / relative
    dst = APP / relative
    if src.is_symlink() or dst.is_symlink():
        raise RuntimeError("Symlink output requires inspection: " + relative)
    if directory:
        shutil.copytree(src, new / name, dirs_exist_ok=True)
    else:
        shutil.copyfile(src, new / name)
if status().get("active") is not False:
    raise RuntimeError("A lease appeared; preserve staged output and stop")
save("stage-status-before.json", status())
shutil.copyfile(__file__, BASE / "stage-host-resumed.py")
run("clean production fast-forward", ["git", "merge", "--ff-only", M])
if run("exact staged HEAD", ["git", "rev-parse", "HEAD"]) != M or run("exact staged tree", ["git", "rev-parse", "HEAD^{tree}"]) != TREE:
    raise RuntimeError("Fast-forward proof mismatch")
preserved = []
for relative, name, directory in paths:
    dst = APP / relative
    if dst.exists():
        os.rename(dst, old / name)
        preserved.append(relative)
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.rename(new / name, dst)
with (BASE / "App-verify-frontend.log").open("w", encoding="utf-8") as log:
    p = subprocess.run([sys.executable, "-B", "scripts/verify_frontend_build.py", "--expected-git-sha", A, "--reviewed-intent-v5"], cwd=APP, stdout=log, stderr=subprocess.STDOUT)
if p.returncode:
    raise RuntimeError("Staged App frontend verification failed")
intent = json.loads((APP / "release/release-intent-v5.json").read_text(encoding="utf-8"))
identity = json.loads((APP / "backend/release_identity.json").read_text(encoding="utf-8"))
if identity != intent["runtime_identity"] or identity["source_git_sha"] != A or identity["release_id"] != RG:
    raise RuntimeError("Staged identity mismatch")
if run("final tracked clean", ["git", "status", "--porcelain", "--untracked-files=no"]):
    raise RuntimeError("Tracked changes appeared during staging")
after = status()
save("stage-status-after.json", after)
receipt = {"success": True, "recovered_after_disk_full": True, "source_A": A, "deployment_M": M, "tree": TREE, "runtime": RG, "previous_HEAD": before, "previous_outputs_preserved": preserved, "tracked_clean": True, "guard_after_active": after.get("active"), "lease_prepared": False, "published": False, "recorded_at": datetime.datetime.now(datetime.timezone.utc).isoformat()}
save("stage-receipt.json", receipt)
print(json.dumps(receipt), flush=True)
