"""Rehearse the original B adapter in a new private clone; never deploy."""
from __future__ import annotations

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


SOURCE = "1773c09ad309a419bccd38971ca4d4908485f438"
BASE = "84ca1ddebde82cb04aa2b4f11d9303d18f052953"
INTENT_COMMIT = "d7f595cd46064027914a5b1c0397b37dc5cd27a1"
INTENT_SHA256 = "5110463232582f88f4e87f54f893f509ca01a67295facc5d684c0b6ccde75033"
RELEASE = "rg5-968d1fb4529a1c39647d7b91c2a15cc30dd8f0883a884b8238c5989f2f90b483"
BRANCH = "hotfix/prod-snap-meta-final"
TASK_BRANCH = "codex/qoyod-wire-precision-20261230"
ORIGIN = "https://github.com/AMASI-SA/AMASI-SA.git"


def main() -> None:
    if not sys.dont_write_bytecode:
        raise RuntimeError("launch with python -B")
    forbidden = ("GITHUB_ACTIONS", "GITHUB_SHA", "GITHUB_WORKSPACE",
                 "GITHUB_EVENT_NAME", "GITHUB_EVENT_PATH",
                 "MEZAN_RELEASE_USE_REVIEWED_INTENT", "MEZAN_RELEASE_BOOTSTRAP_INTENT")
    if any(os.environ.get(k) for k in forbidden):
        raise RuntimeError("unexpected inherited release or CI mode")
    git_context = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                   "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                   "GIT_CEILING_DIRECTORIES", "GIT_NAMESPACE", "GIT_CONFIG",
                   "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT")
    if any(os.environ.get(k) for k in git_context) or any(
            k.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")) for k in os.environ):
        raise RuntimeError("inherited Git context could escape the private clone")
    env = os.environ.copy()
    env.update(GIT_TERMINAL_PROMPT="0", PYTHONDONTWRITEBYTECODE="1",
               REACT_APP_BACKEND_URL="https://mezansalla.com")
    guard = subprocess.check_output(
        [sys.executable, "-B", "/app/scripts/production_release_guard.py", "status"],
        cwd="/app", env=env, timeout=60)
    if json.loads(guard).get("active") is not False:
        raise RuntimeError("original shared guard active; do not rehearse")
    parent = Path("/app/.release-preserved")
    if not parent.is_dir() or parent.is_symlink():
        raise RuntimeError("existing audit parent must be a real directory")
    audit = Path(tempfile.mkdtemp(prefix="QOYOD-WIRE-2675-Bd7f5-", dir=parent))
    (audit / "original-status-before.json").write_bytes(guard)
    root = Path(tempfile.mkdtemp(prefix="qoyod2675-intent-"))
    repo = root / "repo"
    retained_git = root / "retained-git"
    state = {"source_git_sha": SOURCE, "source_base_git_sha": BASE,
             "deployment_git_sha": INTENT_COMMIT, "audit": str(audit),
             "repo": str(repo), "lease_created": False, "publish_performed": False,
             "started_at": datetime.now(timezone.utc).isoformat()}
    log_path = audit / "native-intent-rehearsal.log"
    log = log_path.open("wb")

    def terminate_owned(proc: subprocess.Popen) -> None:
        # The PGID belongs to the session created by this exact step. Kill any
        # descendants even when their leader has already exited after SIGTERM.
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()

    def checkpoint(phase: str, **extra) -> None:
        state.update(phase=phase, **extra)
        temporary = audit / "state.json.new"
        temporary.write_text(json.dumps(state, sort_keys=True, indent=2) + "\n")
        temporary.replace(audit / "state.json")
        print(json.dumps({"phase": phase, "audit": str(audit)}), flush=True)

    def run(argv: list[str], *, phase: str, timeout: int = 300,
            cwd: Path | None = None, capture: bool = False) -> bytes:
        checkpoint(phase)
        log.write(("COMMAND " + shlex.join(argv) + "\n").encode())
        log.flush()
        proc = subprocess.Popen(argv, cwd=cwd or root, env=env,
                                stdout=subprocess.PIPE if capture else log,
                                stderr=log, start_new_session=True)
        try:
            out, _ = proc.communicate(timeout=timeout)
        except BaseException:
            terminate_owned(proc)
            raise
        if proc.returncode:
            terminate_owned(proc)
            raise subprocess.CalledProcessError(proc.returncode, argv)
        if capture:
            log.write(out)
            log.flush()
            return out
        return b""

    def git(*args: str, phase: str) -> str:
        return run(["git", "-C", str(repo), *args], phase=phase,
                   capture=True).decode().strip()

    try:
        run(["git", "clone", "--no-checkout", "--no-local", "/app", str(repo)],
            phase="clone-independent-inputs")
        git("remote", "set-url", "origin", ORIGIN, phase="set-private-origin")
        if (repo.resolve() == Path("/app").resolve()
                or Path("/app").resolve() in repo.resolve().parents
                or (repo / ".git").is_symlink()
                or not (repo / ".git").is_dir()
                or (repo / ".git/objects/info/alternates").exists()):
            raise RuntimeError("private clone boundary invalid")
        common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir",
                          phase="check-owned-git")).resolve()
        if common != repo / ".git":
            raise RuntimeError("private clone must own Git metadata")
        if Path(git("rev-parse", "--show-toplevel", phase="check-private-top")).resolve() != repo:
            raise RuntimeError("Git working tree escaped the private clone")
        if git("remote", "get-url", "origin", phase="check-origin") != ORIGIN:
            raise RuntimeError("unexpected private origin")
        git("fetch", "--no-tags", "origin",
            f"refs/heads/{TASK_BRANCH}:refs/remotes/origin/{TASK_BRANCH}",
            f"refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}", phase="fetch-exact-b")
        if git("rev-parse", f"origin/{BRANCH}", phase="check-base") != BASE:
            raise RuntimeError("Production advanced; rebuild candidate")
        if git("rev-parse", f"origin/{TASK_BRANCH}", phase="check-b") != INTENT_COMMIT:
            raise RuntimeError("task branch no longer exact B")
        git("checkout", "--detach", INTENT_COMMIT, phase="checkout-b")
        git("merge-base", "--is-ancestor", BASE, SOURCE, phase="check-j-a")
        git("merge-base", "--is-ancestor", SOURCE, INTENT_COMMIT, phase="check-a-b")
        if git("diff", "--name-only", SOURCE, INTENT_COMMIT, phase="check-intent-only") != "release/release-intent-v5.json":
            raise RuntimeError("A-to-B must change intent only")
        if hashlib.sha256((repo / "release/release-intent-v5.json").read_bytes()).hexdigest() != INTENT_SHA256:
            raise RuntimeError("B intent bytes changed")
        if git("status", "--porcelain", "--untracked-files=all", phase="check-clean-before"):
            raise RuntimeError("private B checkout dirty")
        for relative in ("backend/release_identity.json", "frontend/build",
                         "frontend/.release/reproducible-build.json", "frontend/node_modules"):
            if (repo / relative).exists() or (repo / relative).is_symlink():
                raise RuntimeError("fresh clone contains generated release input")
        run([sys.executable, "-B", "-c", "import sys; sys.path[:0]=['backend','.']; from scripts.emergent_deployment_adapter import load_release_intent,verify_release_intent_git; verify_release_intent_git(load_release_intent())"],
            cwd=repo, phase="original-intent-and-git-validation")
        host_node = run(["node", "--version"], phase="host-node", capture=True).strip()
        # Both exact outer-host versions already pass this B's original CI
        # matrix. The adapter still pins its governed builder to Node22.23.2.
        if host_node not in (b"v20.20.2", b"v24.19.0"):
            raise RuntimeError("unexpected native host Node")
        state["observed_host_node"] = host_node.decode()
        if run(["yarn", "--version"], phase="host-yarn", capture=True).strip() != b"1.22.22":
            raise RuntimeError("unexpected native host Yarn")
        run([sys.executable, "-B", "../scripts/emergent_deployment_adapter.py", "evidence"],
            cwd=repo / "frontend", phase="sanitized-original-host-evidence")
        run(["yarn", "install", "--frozen-lockfile", "--non-interactive"],
            cwd=repo / "frontend", phase="outer-host-frozen-install", timeout=900)
        sentinel = repo / "frontend/node_modules/.host-install-sentinel"
        sentinel.write_text("host-install-must-not-be-reused\n")
        (repo / ".git").rename(retained_git)
        run(["yarn", "build"], cwd=repo / "frontend",
            phase="original-ordinary-adapter-without-git", timeout=1200)
        if sentinel.exists():
            raise RuntimeError("adapter reused outer host installation")
        run([sys.executable, "-B", "scripts/verify_frontend_build.py",
             "--expected-git-sha", SOURCE, "--reviewed-intent-v5"],
            cwd=repo, phase="original-reviewed-frontend-verification", timeout=180)
        run([sys.executable, "-B", "scripts/emergent_deployment_adapter.py", "verify-packages"],
            cwd=repo, phase="original-package-boundary-verification", timeout=300)
        intent = json.loads((repo / "release/release-intent-v5.json").read_bytes())
        identity = json.loads((repo / "backend/release_identity.json").read_bytes())
        if identity != intent["runtime_identity"] or identity["release_id"] != RELEASE:
            raise RuntimeError("generated identity differs from reviewed B")
        retained_git.rename(repo / ".git")
        if git("status", "--porcelain", "--untracked-files=all", phase="check-clean-after"):
            raise RuntimeError("adapter changed private tracked checkout")
        if git("ls-files", "--", "backend/release_identity.json", "frontend/build", "frontend/.release",
               phase="check-generated-untracked"):
            raise RuntimeError("generated release outputs tracked")
        log.flush()
        checkpoint("complete", success=True, intent_sha256=INTENT_SHA256,
                   release_id=RELEASE, log_sha256=hashlib.sha256(log_path.read_bytes()).hexdigest(),
                   finished_at=datetime.now(timezone.utc).isoformat())
    except BaseException as exc:
        checkpoint("failed", success=False, error_type=type(exc).__name__,
                   error=str(exc)[:500], finished_at=datetime.now(timezone.utc).isoformat())
        raise
    finally:
        if retained_git.exists() and not (repo / ".git").exists():
            retained_git.rename(repo / ".git")
        log.close()


if __name__ == "__main__":
    main()
