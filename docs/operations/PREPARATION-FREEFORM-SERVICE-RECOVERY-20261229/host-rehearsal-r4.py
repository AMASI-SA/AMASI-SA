"""Actual-host rehearsal for immutable preparation release2659; never takes a lease."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

APP = Path("/app")
M = "5833fe673de4bb2f9c1fffe4e81664650e424f7e"
A = "e18c95340e02b2960cb4c3b8a00376388c57b311"
TREE = "31bcf8820f898da497c19f903c4ad83508238734"
RG = "rg5-22e92b01dc5f8d8e30638faef9cfd9e6e5869251a2a5677f86e9630df5c9eae8"
BASE = APP / ".release-preserved" / "PREPARATION-2659-R4-5833fe67"

def run(label, args, cwd=APP):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError(label + " failed with exit " + str(p.returncode))
    return p.stdout.strip()

def status():
    return json.loads(run("original guard status", [sys.executable, "-B", "scripts/production_release_guard.py", "status"]))

def write(name, value):
    (BASE / name).write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")

def stage(name):
    print(json.dumps({"stage": name, "at": datetime.datetime.now(datetime.timezone.utc).isoformat()}), flush=True)

before = status()
if before.get("active") is not False:
    raise RuntimeError("A foreign release lease is active; no rehearsal started")
if shutil.disk_usage("/tmp").free < 2 * 1024**3:
    raise RuntimeError("Insufficient disposable space for the clean rehearsal")
BASE.mkdir(parents=True, exist_ok=False)
write("status-before.json", before)
shutil.copyfile(__file__, BASE / "rehearse.py")
try:
    stage("clean_clone")
    repo = Path(tempfile.mkdtemp(prefix="preparation-2659-r4-")) / "repo"
    run("clean local clone", ["git", "clone", "--local", "--no-hardlinks", str(APP), str(repo)])
    remote = run("read existing origin", ["git", "remote", "get-url", "origin"])
    run("select existing origin", ["git", "remote", "set-url", "origin", remote], repo)
    try:
        run("fetch reviewed production", ["git", "fetch", "--no-tags", "origin", "hotfix/prod-snap-meta-final"], repo)
    finally:
        run("remove copied origin credential", ["git", "remote", "set-url", "origin", "https://github.com/AMASI-SA/AMASI-SA.git"], repo)
    if run("fresh origin SHA", ["git", "rev-parse", "origin/hotfix/prod-snap-meta-final"], repo) != M:
        raise RuntimeError("Production advanced; preserve the immutable pair and stop")
    run("checkout reviewed merge", ["git", "checkout", "--detach", M], repo)
    if run("reviewed tree", ["git", "rev-parse", "HEAD^{tree}"], repo) != TREE:
        raise RuntimeError("Reviewed merge tree mismatch")
    if run("clean clone status", ["git", "status", "--porcelain"], repo):
        raise RuntimeError("New clone is not clean")
    for path in ["frontend/node_modules", "frontend/build", "frontend/.release/reproducible-build.json", "backend/release_identity.json"]:
        if (repo / path).exists():
            raise RuntimeError("Generated input unexpectedly exists: " + path)
    write("input.json", {"source_A": A, "deployment_M": M, "tree": TREE, "runtime": RG, "rehearsal_repo": str(repo)})
    env = os.environ.copy()
    for key in ["GITHUB_ACTIONS", "GITHUB_SHA", "GITHUB_WORKSPACE"]:
        env.pop(key, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["REACT_APP_BACKEND_URL"] = "https://mezansalla.com"
    write("host-versions.json", {"node": run("host node version", ["node", "--version"]), "yarn": run("host yarn version", ["yarn", "--version"])})
    stage("configured_yarn_build")
    with (BASE / "adapter-build.log").open("w", encoding="utf-8") as log:
        p = subprocess.run(["yarn", "build"], cwd=repo / "frontend", env=env, stdout=log, stderr=subprocess.STDOUT, timeout=1800)
    if p.returncode:
        raise RuntimeError("Configured adapter failed with exit " + str(p.returncode))
    identity = json.loads((repo / "backend/release_identity.json").read_text(encoding="utf-8"))
    intent = json.loads((repo / "release/release-intent-v5.json").read_text(encoding="utf-8"))
    if identity != intent["runtime_identity"] or identity["source_git_sha"] != A or identity["release_id"] != RG:
        raise RuntimeError("Materialized identity differs from the frozen intent")
    stage("verify_frontend_and_packages")
    for name, args in [
        ("verify-frontend.log", [sys.executable, "-B", "scripts/verify_frontend_build.py", "--expected-git-sha", A, "--reviewed-intent-v5"]),
        ("package-boundary.json", [sys.executable, "-B", "scripts/emergent_deployment_adapter.py", "verify-packages"]),
    ]:
        with (BASE / name).open("w", encoding="utf-8") as log:
            p = subprocess.run(args, cwd=repo, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=180)
        if p.returncode:
            raise RuntimeError(name + " failed with exit " + str(p.returncode))
    after = status()
    write("status-after.json", after)
    receipt = {"success": True, "adapter_exit": 0, "source_A": A, "deployment_M": M, "tree": TREE, "runtime": RG, "rehearsal_repo": str(repo), "guard_after_active": after.get("active"), "helper_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), "adapter_log_sha256": hashlib.sha256((BASE / "adapter-build.log").read_bytes()).hexdigest(), "actual_app_source_advanced": False, "lease_prepared": False, "published": False}
    write("rehearsal-receipt.json", receipt)
    stage("rehearsal_complete")
    print(json.dumps(receipt), flush=True)
except Exception as exc:
    write("rehearsal-failure.json", {"success": False, "error_type": type(exc).__name__, "error": str(exc), "no_lease_prepared": True})
    stage("rehearsal_failed")
    raise
