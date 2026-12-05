#!/usr/bin/env python3
"""Exact reviewed B handoff for the independent inventory and finance-size #2316.

Run from an authorized /app terminal only when ready to publish.
First require every exact-B check and an inactive guard; rehearse outside /app.
Then normal PR merge (not squash/rebase), verify tree and both parents, fast
forward a clean /app, preserve its prior generated outputs, and prepare +
prepublish using the existing release guard. Never clicks Publish or verifies
a deployment prematurely. Does not access DB, tokens or financial data.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

REPO = "AMASI-SA/AMASI-SA"
APP = Path("/app")
PR = "2316"
BASE = "15fd9e0925c45a1895fb0b4a7d5e72fd08ac9c7a"
A = "f0bc2f53e154b5c5f984da72e31dc60a868ceaf1"
B = "683a76a648dc62915528e22f74ff997b8c619bf0"
TREE = "ccc1e0b60819b23c1eba386ef4966f485ad2463e"
RELEASE = "rg5-d7e45ad5372e4d81aa3fb968009bd0219928d4e613e91a9a269e8269ae105f71"
BRANCH = "codex/finance-mcp-inventory-groups-20261205"
PROD = "hotfix/prod-snap-meta-final"
ACTOR = "codex-finance-mcp-2316"
INTENT = "release/release-intent-v5.json"
INTENT_SHA256 = "98196e09da93cbc3346fb5ecc11243f0f14083fcb8a3f73d5b97dc3ca1edd91c"
GENERATED = ("frontend/build", "frontend/.release/reproducible-build.json",
             "backend/release_identity.json")
REQUIRED = {
    "Backend preflight", "Frontend build", "google-read-write-boundary",
    "read-only-boundary", "Operational Balance Backend",
    "Stock eligibility, reservation and consumption on isolated Mongo",
    "G47 real Mongo purchase, payment, opening and component lifecycle",
    "Emergent Host Node 20.20.2 clean-clone adapter rehearsal",
    "Emergent Host Node 24.19.0 clean-clone adapter rehearsal",
}
ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "PYTHONDONTWRITEBYTECODE": "1",
       "REACT_APP_BACKEND_URL": "https://mezansalla.com"}
for key in ("GITHUB_ACTIONS", "GITHUB_SHA", "GITHUB_WORKSPACE",
            "GIT_ASKPASS", "SSH_ASKPASS", "VSCODE_GIT_IPC_HANDLE",
            "VSCODE_GIT_ASKPASS_NODE", "VSCODE_GIT_ASKPASS_MAIN"):
    ENV.pop(key, None)


def require(ok, reason):
    if not ok:
        sys.exit(reason)


def run(args, *, cwd=APP, code="COMMAND_FAILED", log=None):
    kw = {"cwd": cwd, "env": ENV, "text": True, "check": False}
    if log:
        with open(log, "w", encoding="utf-8") as stream:
            p = subprocess.run(args, stdout=stream, stderr=subprocess.STDOUT, **kw)
        require(p.returncode == 0, code + " LOG=" + str(log))
        return ""
    p = subprocess.run(args, capture_output=True, **kw)
    require(p.returncode == 0, code)
    return p.stdout.strip()


def git(*args, cwd=APP):
    return run(["git", *args], cwd=cwd, code="GIT_COMMAND_FAILED")


def remote_git(*args, cwd=APP):
    return run(["git", "-c", "credential.helper=", "-c",
                "credential.helper=!gh auth git-credential", *args],
               cwd=cwd, code="GIT_REMOTE_OPERATION_FAILED")


def api(path):
    return json.loads(run(["gh", "api", "repos/" + REPO + "/" + path],
                          code="GITHUB_API_FAILED"))


def head(branch):
    return api("git/ref/heads/" + branch)["object"]["sha"]


def guard(action, *args):
    return json.loads(run([sys.executable, "-B", "scripts/production_release_guard.py",
                          action, *args], code="RELEASE_GUARD_" + action.upper() + "_FAILED"))


def inactive():
    status = guard("status")
    require(status.get("active") is False and not status.get("incomplete_lease_directory"),
            "GUARD_ACTIVE_OR_INCOMPLETE")


def workspace_clean(expected):
    require(git("branch", "--show-current") == PROD, "WRONG_LOCAL_BRANCH")
    require(git("rev-parse", "HEAD") == expected, "LOCAL_HEAD_NOT_EXPECTED")
    require(not git("status", "--porcelain", "--untracked-files=no"), "LOCAL_TRACKED_CHANGES")


def check_B():
    pr = api("pulls/" + PR)
    require(pr["state"] == "open" and not pr["merged"]
            and pr["head"]["sha"] == B and pr["head"]["ref"] == BRANCH
            and pr["base"]["sha"] == BASE and pr["base"]["ref"] == PROD,
            "PR_OR_BASE_CHANGED")
    require(head(PROD) == BASE and head(BRANCH) == B, "REMOTE_REF_CHANGED")
    c = api("git/commits/" + B)
    require(c["tree"]["sha"] == TREE and [p["sha"] for p in c["parents"]] == [A],
            "EXACT_B_CHANGED")
    rows = api("commits/" + B + "/check-runs?per_page=100")
    checks = rows["check_runs"]
    require(rows["total_count"] == len(checks) and len(checks) >= len(REQUIRED), "CHECKS_INCOMPLETE")
    pending = [c["name"] for c in checks if c["status"] != "completed"]
    failed = [c["name"] for c in checks if c["status"] == "completed"
              and c["conclusion"] not in ("success", "neutral", "skipped")]
    if pending or failed:
        print(json.dumps({"reviewed_B_ready": False, "pending": pending, "failed": failed}))
        sys.exit(2)
    require(REQUIRED <= {c["name"] for c in checks if c["conclusion"] == "success"},
            "MANDATORY_CHECK_NOT_SUCCESS")
    return pr


def assert_reviewed_checkout(root):
    require(git("rev-parse", "HEAD", cwd=root) == B, "REHEARSAL_SHA_MISMATCH")
    require(git("rev-parse", "HEAD^{tree}", cwd=root) == TREE, "REHEARSAL_TREE_MISMATCH")
    require(git("rev-parse", "HEAD^", cwd=root) == A, "REHEARSAL_PARENT_MISMATCH")
    require(git("rev-parse", "HEAD^^", cwd=root) == BASE, "REHEARSAL_BASE_MISMATCH")
    require(git("diff", "--name-only", A, B, cwd=root) == INTENT, "REHEARSAL_INTENT_DIFF")
    require(hashlib.sha256((root / INTENT).read_bytes()).hexdigest() == INTENT_SHA256,
            "REHEARSAL_INTENT_HASH")
    require(not git("status", "--porcelain", cwd=root), "REHEARSAL_DIRTY")


def verify_outputs(root):
    meta = json.loads((root / INTENT).read_text(encoding="utf-8"))
    identity = json.loads((root / "backend/release_identity.json").read_text(encoding="utf-8"))
    require(meta["source_git_sha"] == A and meta["source_base_git_sha"] == BASE
            and identity == meta["runtime_identity"] and identity["release_id"] == RELEASE,
            "OUTPUT_IDENTITY_MISMATCH")
    run([sys.executable, "-B", "scripts/verify_frontend_build.py",
         "--expected-git-sha", A, "--reviewed-intent-v5"], cwd=root,
        code="OUTPUT_VERIFICATION_FAILED")


def rehearse(root, scratch):
    remote_git("clone", "--depth=3", "--single-branch", "--branch", BRANCH,
               "--no-checkout", "https://github.com/" + REPO + ".git", str(root),
               cwd=scratch)
    git("checkout", "--detach", B, cwd=root)
    assert_reviewed_checkout(root)
    require(run(["yarn", "--version"], cwd=root) == "1.22.22", "HOST_YARN_VERSION_MISMATCH")
    for p in GENERATED:
        require(not (root / p).exists(), "REHEARSAL_INHERITED_OUTPUT")
    # Mirror reviewed CI: no Git metadata during adapter materialization.
    dotgit = scratch / "rehearsal.git"
    (root / ".git").rename(dotgit)
    try:
        run(["yarn", "build"], cwd=root / "frontend",
            log=scratch / "adapter-build.log", code="LOCAL_ADAPTER_REHEARSAL_FAILED")
        verify_outputs(root)
        run([sys.executable, "-B", "scripts/emergent_deployment_adapter.py",
             "verify-packages"], cwd=root, code="PACKAGE_BOUNDARY_FAILED",
            log=scratch / "package-boundary.log")
    finally:
        dotgit.rename(root / ".git")
    assert_reviewed_checkout(root)
    print("LOCAL_CLEAN_ADAPTER_REHEARSAL_PASS", flush=True)


def merge():
    inactive()
    workspace_clean(BASE)
    pr = check_B()
    if pr["draft"]:
        run(["gh", "pr", "ready", PR, "--repo", REPO], code="PR_READY_FAILED")
    inactive()
    require(head(PROD) == BASE and head(BRANCH) == B, "REMOTE_REF_CHANGED_BEFORE_MERGE")
    run(["gh", "pr", "merge", PR, "--repo", REPO, "--merge",
         "--match-head-commit", B], code="GITHUB_MERGE_FAILED")
    merged = api("pulls/" + PR)
    require(merged["merged"], "PR_NOT_MERGED")
    m = merged["merge_commit_sha"]
    c = api("git/commits/" + m)
    require(c["tree"]["sha"] == TREE and [p["sha"] for p in c["parents"]] == [BASE, B],
            "MERGE_TREE_OR_ANCESTRY_MISMATCH_STOP_NO_DEPLOY")
    require(head(PROD) == m, "PRODUCTION_ADVANCED_STOP_NO_DEPLOY")
    print("MERGED_EXACT_TREE=" + m, flush=True)
    return m


def stage(root, m):
    inactive()
    workspace_clean(BASE)
    remote_git("fetch", "origin", PROD)
    require(git("rev-parse", "origin/" + PROD) == m, "REMOTE_CHANGED_STOP_NO_DEPLOY")
    git("merge", "--ff-only", m)
    workspace_clean(m)
    require(git("rev-parse", "HEAD^{tree}") == TREE, "LOCAL_TREE_MISMATCH")
    require(head(PROD) == m, "PRODUCTION_ADVANCED_STOP_NO_DEPLOY")
    inactive()
    # Preserve previous ignored release outputs. Never delete unrelated files.
    backup = Path(tempfile.mkdtemp(prefix="mezan-2316-prior-outputs-"))
    print("PRIOR_OUTPUT_BACKUP=" + str(backup), flush=True)
    moved = []
    added = []
    try:
        for path in GENERATED:
            src, dst, old = root / path, APP / path, backup / path
            require(src.exists() and not src.is_symlink(), "GENERATED_OUTPUT_MISSING")
            require(not git("ls-files", "--", path), "GENERATED_OUTPUT_TRACKED")
            if dst.exists() or dst.is_symlink():
                old.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), str(old))
                moved.append((old, dst))
            dst.parent.mkdir(parents=True, exist_ok=True)
            added.append(dst)
            if src.is_dir():
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
        verify_outputs(APP)
    except BaseException:
        for dst in reversed(added):
            if dst.is_dir() and not dst.is_symlink():
                shutil.rmtree(dst)
            elif dst.exists() or dst.is_symlink():
                dst.unlink()
        for old, dst in reversed(moved):
            shutil.move(str(old), str(dst))
        raise
    print("EXACT_GENERATED_OUTPUTS_VERIFIED", flush=True)


def main():
    check_B()
    inactive()
    workspace_clean(BASE)
    print("REVIEWED_B_CHECKS_PASS", flush=True)
    scratch = Path(tempfile.mkdtemp(prefix="mezan-2316-rehearsal-"))
    print("ISOLATED_REHEARSAL=" + str(scratch), flush=True)
    root = scratch / "repo"
    try:
        rehearse(root, scratch)
        m = merge()
        stage(root, m)
        inactive()
        require(head(PROD) == m, "PRODUCTION_ADVANCED_STOP_NO_DEPLOY")
        prepared = guard("prepare", "--actor", ACTOR)
        require(prepared.get("source_git_sha") == A
                and prepared.get("deployment_git_sha") == m
                and prepared.get("release_id") == RELEASE, "PREPARE_IDENTITY_MISMATCH")
        ready = guard("prepublish")
        require(ready.get("ready_to_publish") is True and ready.get("source_git_sha") == A
                and ready.get("deployment_git_sha") == m and ready.get("release_id") == RELEASE,
                "PREPUBLISH_IDENTITY_MISMATCH")
        print("READY_TO_PUBLISH_2316", flush=True)
        print("DEPLOYMENT_SHA=" + m, flush=True)
        print("RELEASE_ID=" + RELEASE, flush=True)
        print("PUBLISH_NOT_CLICKED", flush=True)
    except BaseException:
        print("STOPPED_NO_PUBLISH; retained isolated rehearsal: " + str(scratch), flush=True)
        raise
    else:
        shutil.rmtree(scratch)


if __name__ == "__main__":
    main()
