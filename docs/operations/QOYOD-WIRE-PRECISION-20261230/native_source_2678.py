"""Build only2678 Source A and require the exact preserved CI candidate."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tempfile

SOURCE = "fa6bf890def54a8153855aa21a448586f6805b90"
BASE = "b3a5442b1bd5c7b1804ec22ac197799713f613d9"
BRANCH = "hotfix/prod-snap-meta-final"
SOURCE_BRANCH = "codex/qoyod-wire-on-2676-20261230"
EXPECTED_INTENT = "5cef558e0160abc015c291d55adfdaa486b9816f4c1705108534046b46645e3a"
EXPECTED_RELEASE = "rg5-fa6b3279d30764e615e0444dbbc800e2f752aec058cdb877cbec505d8e8f2f04"
REPOSITORY_URL = "https://github.com/AMASI-SA/AMASI-SA.git"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, type=Path)
    args = parser.parse_args()
    if not sys.dont_write_bytecode:
        raise RuntimeError("launch this helper with python -B")
    git_context = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                   "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                   "GIT_CEILING_DIRECTORIES", "GIT_NAMESPACE", "GIT_CONFIG",
                   "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT")
    if any(os.environ.get(k) for k in git_context) or any(
            k.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")) for k in os.environ):
        raise RuntimeError("inherited Git context could escape the private clone")
    repo = args.repo.resolve()
    shared = Path("/app").resolve()
    git_dir = repo / ".git"
    if (args.repo.is_symlink() or repo == shared or shared in repo.parents
            or git_dir.is_symlink() or not git_dir.is_dir()):
        raise RuntimeError("requires a separate private Git clone")
    top = Path(subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "--show-toplevel"], text=True).strip()).resolve()
    common = Path(subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        text=True).strip()).resolve()
    if (top != repo or common != git_dir
            or (git_dir / "objects/info/alternates").exists()):
        raise RuntimeError("clone must own its Git metadata and objects")
    origin = subprocess.check_output(
        ["git", "-C", str(repo), "remote", "get-url", "origin"], text=True).strip()
    if origin != REPOSITORY_URL:
        raise RuntimeError("private clone origin must be the approved GitHub repository")
    blocked = ("GITHUB_ACTIONS", "GITHUB_SHA", "GITHUB_WORKSPACE", "GITHUB_EVENT_NAME",
               "GITHUB_EVENT_PATH", "MEZAN_RELEASE_USE_REVIEWED_INTENT",
               "MEZAN_RELEASE_BOOTSTRAP_INTENT")
    if any(os.environ.get(name) for name in blocked):
        raise RuntimeError("unexpected inherited release/CI mode; do not override it")

    guard = subprocess.run(
        [sys.executable, "-B", "scripts/production_release_guard.py", "status"],
        cwd="/app", capture_output=True, check=True, timeout=60,
    )
    if json.loads(guard.stdout).get("active") is not False:
        raise RuntimeError("original shared guard is active; no rehearsal allowed")
    audit_parent = Path("/app/.release-preserved")
    if not audit_parent.is_dir() or audit_parent.is_symlink():
        raise RuntimeError("existing audit directory must be a real directory")
    audit = Path(tempfile.mkdtemp(prefix="QOYOD-WIRE-2678-AFA6-", dir=audit_parent))
    (audit / "original-status-before.json").write_bytes(guard.stdout)
    state = {"source_git_sha": SOURCE, "source_base_git_sha": BASE,
             "repo": str(repo), "audit": str(audit), "source_only": True,
             "lease_created": False, "publish_performed": False,
             "ci_digest_binding_confirmed": False,
             "intent_B_creation_allowed_by_this_helper": False,
             "started_at": datetime.now(timezone.utc).isoformat()}
    log = (audit / "native-source-build.log").open("wb")

    def terminate_owned(process: subprocess.Popen) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()

    def checkpoint(phase: str, **extra) -> None:
        state.update(phase=phase, **extra)
        target = audit / "state.json"
        temporary = audit / "state.json.new"
        temporary.write_text(json.dumps(state, sort_keys=True, indent=2) + "\n")
        temporary.replace(target)
        print(json.dumps({"phase": phase, "audit": str(audit)}, sort_keys=True), flush=True)

    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["REACT_APP_BACKEND_URL"] = "https://mezansalla.com"

    def run(argv: list[str], *, phase: str, timeout: int = 300, env=None,
            capture: bool = False) -> bytes:
        checkpoint(phase)
        log.write(("COMMAND " + shlex.join(argv) + "\n").encode())
        log.flush()
        process = subprocess.Popen(argv, cwd=repo, env=env or environment,
                                   stdout=subprocess.PIPE if capture else log,
                                   stderr=log, start_new_session=True)
        try:
            output, _ = process.communicate(timeout=timeout)
        except BaseException:
            terminate_owned(process)
            raise
        if process.returncode:
            terminate_owned(process)
            raise subprocess.CalledProcessError(process.returncode, argv, output=output)
        if capture:
            log.write(output)
            log.flush()
            return output
        return b""

    try:
        run(["git", "fetch", "--no-tags", "origin",
             f"refs/heads/{SOURCE_BRANCH}:refs/remotes/origin/{SOURCE_BRANCH}",
             f"refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}"], phase="fetch", timeout=300)
        if run(["git", "rev-parse", f"origin/{BRANCH}"], phase="check-current-base",
               capture=True).decode().strip() != BASE:
            raise RuntimeError("canonical Production advanced; candidate must be rebuilt")
        run(["git", "checkout", "--detach", SOURCE], phase="checkout-source")
        run(["git", "merge-base", "--is-ancestor", BASE, SOURCE], phase="check-ancestry")
        for phase in ("check-clean-before",):
            if run(["git", "status", "--porcelain", "--untracked-files=all"],
                   phase=phase, capture=True).strip():
                raise RuntimeError("private source worktree is dirty")
        run([sys.executable, "-B", "scripts/frontend_release_toolchain.py", "ensure"],
            phase="ensure-original-toolchain", timeout=600)
        run([sys.executable, "-B", "scripts/frontend_release_toolchain.py", "exec", "--",
             "yarn", "--cwd", "frontend", "install", "--frozen-lockfile", "--non-interactive"],
            phase="frozen-install", timeout=900)
        bootstrap = environment.copy()
        # Original Source-A interface used by the repository's readiness CI.
        # It applies to this source build only, never the B deployment adapter.
        bootstrap["MEZAN_RELEASE_BOOTSTRAP_INTENT"] = "1"
        run([sys.executable, "-B", "scripts/frontend_release_toolchain.py", "exec", "--",
             "yarn", "--cwd", "frontend", "build:release"],
            phase="two-clean-source-builds", timeout=900, env=bootstrap)
        run([sys.executable, "-B", "scripts/verify_frontend_build.py",
             "--expected-git-sha", SOURCE], phase="verify-source-artifact", timeout=180)
        candidate = audit / "release-intent-v5.json"
        run([sys.executable, "-B", "scripts/emergent_deployment_adapter.py", "freeze-intent",
             "--source-git-sha", SOURCE, "--source-base-git-sha", BASE,
             "--branch", BRANCH, "--output", str(candidate)], phase="freeze-source-intent", timeout=180)
        sys.path.insert(0, str(repo))
        sys.path.insert(0, str(repo / "backend"))
        from scripts.emergent_deployment_adapter import load_candidate_release_intent
        intent = load_candidate_release_intent(candidate, source_git_sha=SOURCE,
                                               source_base_git_sha=BASE)
        digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
        if digest != EXPECTED_INTENT or intent["runtime_identity"]["release_id"] != EXPECTED_RELEASE:
            raise RuntimeError("native candidate differs from preserved CI candidate")
        if run(["git", "status", "--porcelain", "--untracked-files=all"],
               phase="check-clean-after", capture=True).strip():
            raise RuntimeError("governed build changed the source worktree")
        log.flush()
        # ORIGINAL native candidate validation and actual CI byte/RG binding.
        # Terminal source checks remain required before creating B; this helper
        # never creates B, a lease, publication approval or a deployment.
        checkpoint("complete", success=True, native_candidate_validated=True,
                   ci_digest_binding_confirmed=True, intent_sha256=digest,
                   release_id=intent["runtime_identity"]["release_id"],
                   frontend_artifact_tree_sha256=intent["frontend_build"]["artifact_tree_sha256"],
                   log_sha256=hashlib.sha256((audit / "native-source-build.log").read_bytes()).hexdigest(),
                   finished_at=datetime.now(timezone.utc).isoformat())
    except BaseException as exc:
        checkpoint("failed", success=False, error_type=type(exc).__name__,
                   error=str(exc)[:500], finished_at=datetime.now(timezone.utc).isoformat())
        raise
    finally:
        log.close()


if __name__ == "__main__":
    main()
