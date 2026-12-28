#!/usr/bin/env python3
"""Not executed by the author. Root-only future real-Linux B rehearsal.

No lease, publish, server, Preview, application startup or /app source changes.
Original /app guard status may create its .git operation-lock metadata file.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ORIGIN = "https://mezansalla.com"
REPOSITORY = "https://github.com/AMASI-SA/AMASI-SA.git"
BRANCH = "hotfix/prod-snap-meta-final"
MAIN = Path("/app")
INTENT = "release/release-intent-v5.json"
TOTAL_SECONDS, POLL_SECONDS = 2700, 10
HOST_ENV_ALLOWLIST = (
    "CI", "ALL_PROXY", "HTTPS_PROXY", "HTTP_PROXY", "LANG", "LC_ALL", "NO_PROXY", "PATH",
    "SSL_CERT_DIR", "SSL_CERT_FILE", "TEMP", "TMP", "TMPDIR", "TZ", "XDG_CACHE_HOME",
    "all_proxy", "https_proxy", "http_proxy", "no_proxy",
)

class Refusal(RuntimeError):
    pass

def require(condition, message):
    if not condition:
        raise Refusal(message)

def utc():
    return datetime.now(timezone.utc).isoformat()

def record(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return {"bytes": path.stat().st_size, "sha256": h.hexdigest()}

def save(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")

def environment_check():
    require(platform.system() == "Linux" and os.name == "posix", "real Linux/POSIX required")
    require(platform.machine() in {"x86_64", "aarch64"}, "unsupported native architecture")
    require(sys.version_info >= (3, 11), "native Python >=3.11 required")
    import fcntl  # Actual native module, never Windows emulation.
    require(hasattr(fcntl, "flock"), "native flock unavailable")
    # Native local commands may retain GIT_ASKPASS/PYTHONSTARTUP; child inheritance stays allowlisted.
    unexpected = sorted(k for k in os.environ if k.startswith(("GITHUB_", "GIT_CONFIG", "YARN_", "NPM_CONFIG_", "npm_config_", "COREPACK_")))
    unexpected += sorted(k for k in (
        "GITLAB_CI", "BUILDKITE", "JENKINS_URL", "TF_BUILD", "GIT_DIR",
        "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE",
        "GIT_SSH_COMMAND", "SSH_ASKPASS", "GIT_TEMPLATE_DIR", "GIT_EXEC_PATH", "PYTHONPATH",
        "PYTHONHOME", "NODE_OPTIONS", "NODE_PATH",
        "NODE_ENV",
    ) if k in os.environ)
    require(not unexpected, "unexpected environment keys; do not clear: " + ",".join(unexpected))
    require(os.environ.get("REACT_APP_BACKEND_URL", ORIGIN) == ORIGIN, "inherited origin mismatch")
    path = os.environ.get("PATH", "")
    require(path and all(p not in {"", "."} for p in path.split(os.pathsep)), "unsafe PATH entry")
    python3 = shutil.which("python3")
    require(python3 and Path(python3).resolve() == Path(sys.executable).resolve(),
            "build-entry python3 must match actual runner interpreter")
    require(MAIN.is_dir() and MAIN.resolve() == MAIN and not MAIN.is_symlink(), "unexpected /app path")
    require((MAIN / ".git").is_dir() and not (MAIN / ".git").is_symlink(), "unexpected /app/.git")

class Rehearsal:
    def __init__(self, source, base, deployment, runtime_id, intent_sha256, host_node):
        self.source, self.base = source, base
        self.runtime_id, self.intent_sha256 = runtime_id, intent_sha256
        self.deployment, self.host_node = deployment, host_node
        self.started = time.monotonic()
        self.root = Path(tempfile.mkdtemp(prefix="amasi-v5-linux-rehearsal-", dir="/tmp")).resolve()
        require(MAIN not in self.root.parents and self.root.parent == Path("/tmp").resolve(), "unsafe owned root")
        self.repo, self.backup = self.root / "repo", self.root / "owned-clone-git-backup"
        for name in ("logs", "tmp", "home", "cache", "outputs"):
            (self.root / name).mkdir()
        self.commands, self.observations = [], []
        self.before = self.after = self.failure = None
        self.drift = self.git_removed = False
        self.result = "NOT_RUN"
        self.main_env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        # Same host-variable allowlist as the original adapter, also for outer
        # dependency lifecycle scripts. Do not forward unrelated live secrets.
        # environment_check already refused every GitHub marker before this;
        # no existing marker is cleared to change the dispatcher's reality.
        self.env = {key: os.environ[key] for key in HOST_ENV_ALLOWLIST if key in os.environ}
        self.env["PYTHONDONTWRITEBYTECODE"] = "1"
        self.env.update({
            "REACT_APP_BACKEND_URL": ORIGIN, "HOME": str(self.root / "home"),
            "TMPDIR": str(self.root / "tmp"), "TMP": str(self.root / "tmp"), "TEMP": str(self.root / "tmp"),
            "XDG_CACHE_HOME": str(self.root / "cache"), "COREPACK_HOME": str(self.root / "cache/corepack"),
            "YARN_CACHE_FOLDER": str(self.root / "cache/host-yarn"),
            "npm_config_cache": str(self.root / "cache/host-npm"), "GIT_TERMINAL_PROMPT": "0",
        })
        helpers = Path(__file__).resolve().parent
        require((helpers / "proof_check.py").is_file(), "reviewed proof helper missing")
        self.reviewed_entrypoints = json.loads((helpers / "REVIEWED-ENTRYPOINTS.json").read_text(encoding="utf-8"))
        for name in ("linux_rehearsal.py", "proof_check.py", "REVIEWED-ENTRYPOINTS.json"):
            shutil.copyfile(helpers / name, self.root / name)
        save(self.root / "INPUTS.json", {
            "A": self.source, "J": self.base, "B": deployment, "RG": self.runtime_id,
            "intent_sha256": self.intent_sha256,
            "public_repository": REPOSITORY, "public_origin": ORIGIN, "expected_host_node": host_node,
            "host_yarn": "1.22.22", "governed_node": "22.23.2", "governed_yarn": "1.22.22",
            "python": platform.python_version(), "python_executable": sys.executable,
            "platform": platform.system(), "architecture": platform.machine(),
            "github_marker_keys_present": [], "ci_key_present": "CI" in os.environ,
            "total_timeout_seconds": TOTAL_SECONDS, "poll_seconds": POLL_SECONDS,
            "main": str(MAIN), "owned_root": str(self.root), "not_publication_authority": True,
        })
        print(json.dumps({"owned_evidence_root": str(self.root), "B": deployment}), flush=True)

    def command(self, label, argv, cwd, *, timeout=30, watch=False, env=None, allowed=(0,)):
        if watch:
            require(time.monotonic() - self.started < TOTAL_SECONDS, "shared build deadline exhausted")
        index = len(self.commands) + 1
        stem = f"{index:04d}-{label}"
        outpath, errpath = self.root / "logs" / (stem + ".stdout"), self.root / "logs" / (stem + ".stderr")
        row = {"index": index, "label": label, "argv": argv, "cwd": str(cwd), "started_utc": utc(),
               "timeout_seconds": timeout, "stdout": str(outpath.relative_to(self.root)),
               "stderr": str(errpath.relative_to(self.root)), "exit": None}
        self.commands.append(row)
        save(self.root / "COMMANDS.json", self.commands)
        process, stopped = None, None
        try:
            with outpath.open("wb") as out, errpath.open("wb") as err:
                process = subprocess.Popen(argv, cwd=cwd, env=env or self.env, stdout=out, stderr=err,
                                           start_new_session=True)
                row["owned_process_group"] = process.pid
                began, next_poll = time.monotonic(), time.monotonic() + POLL_SECONDS
                while process.poll() is None:
                    now = time.monotonic()
                    if now - began > timeout or (watch and now - self.started > TOTAL_SECONDS):
                        stopped = "owned_command_timeout"
                        raise Refusal(stopped + ": " + label)
                    if watch and now >= next_poll:
                        self.snapshot("during-" + label)
                        next_poll = time.monotonic() + POLL_SECONDS
                    time.sleep(0.2)
                row["exit"] = process.returncode
                require(process.returncode in allowed, f"{label} exited {process.returncode}; raw failure retained")
        except BaseException:
            if process is not None and process.poll() is None:
                stopped = stopped or "owned_command_stopped_after_refusal_or_interrupt"
                os.killpg(process.pid, signal.SIGTERM)  # Only our new-session group.
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=10)
                row["exit"] = process.returncode
            raise
        finally:
            row.update(ended_utc=utc(), stop_reason=stopped)
            for name, path in (("stdout", outpath), ("stderr", errpath)):
                if path.is_file():
                    row[name + "_record"] = record(path)
            save(self.root / "COMMANDS.json", self.commands)
        if watch:
            self.snapshot("after-" + label)
        # Full raw bytes are archived; bounded parsing never turns large nonempty output into empty.
        with outpath.open("rb") as stream:
            return stream.read(2 * 1024 * 1024)

    def snapshot(self, label, *, enforce=True):
        state = {"label": label, "utc": utc(), "acceptable": False}
        try:
            def git(*args):
                return self.command("main-" + label + "-git", ["git", "--no-optional-locks", *args],
                                    MAIN, env=self.main_env).decode("utf-8").strip()
            state["head_before"] = git("rev-parse", "HEAD")
            state["branch"] = git("symbolic-ref", "--short", "HEAD")
            state["tree"] = git("rev-parse", "HEAD^{tree}")
            state["tracked_status_before"] = git("status", "--porcelain=v1", "--untracked-files=no")
            require(state["head_before"] == self.base and state["branch"] == BRANCH
                    and state["tracked_status_before"] == "", "unexpected main source; do not execute its guard")
            self.check_entrypoints(MAIN, "main_guard_import_paths")
            raw = self.command("main-" + label + "-original-status",
                               [sys.executable, "scripts/production_release_guard.py", "status"], MAIN, env=self.main_env)
            state["guard"] = json.loads(raw)
            state["head_after"] = git("rev-parse", "HEAD")
            state["tracked_status_after"] = git("status", "--porcelain=v1", "--untracked-files=no")
            guard = state["guard"]
            state["acceptable"] = (state["head_before"] == self.base == state["head_after"]
                and state["branch"] == BRANCH
                and state["tracked_status_before"] == state["tracked_status_after"] == ""
                and isinstance(guard, dict) and guard.get("active") is False
                and guard.get("incomplete_lease_directory", False) is False)
        except Exception as exc:
            state["error"] = f"{type(exc).__name__}: {exc}"
        self.observations.append(state)
        save(self.root / "MAIN-OBSERVATIONS.json", self.observations)
        if not state["acceptable"]:
            self.drift = True
            if enforce:
                raise Refusal("main state/lease changed or check unavailable; stop owned work, no abort")
        return state

    def git(self, label, *args, allowed=(0,)):
        return self.command(label, ["git", *args], self.repo, allowed=allowed, watch=True)

    def check_entrypoints(self, root, section):
        for item in self.reviewed_entrypoints[section]:
            relative = item["path"]
            target = root / relative
            require(target.resolve().is_relative_to(root.resolve()) and not target.is_symlink(),
                    "entrypoint path is redirected: " + relative)
            require(target.is_file() and record(target)["sha256"] == item["sha256"],
                    "entrypoint differs from reviewed import/startup audit; stop for fresh review: " + relative)

    def restore_git(self):
        if self.git_removed:
            require(self.backup.is_dir() and not self.backup.is_symlink(), "owned Git backup changed")
            require(not (self.repo / ".git").exists(), "refuse overwriting unexpected own clone .git")
            self.backup.rename(self.repo / ".git")
            self.git_removed = False
            save(self.root / "OWNED-GIT-RESTORED.json", {"utc": utc(), "restored": True})

    def run(self):
        self.before = self.snapshot("before-clone", enforce=False)
        save(self.root / "MAIN-BEFORE.json", self.before)
        require(self.before["acceptable"], "initial main state/lease unavailable or different; no clone created")
        # No main fetch/pull/reset. Public clone uses a neutral, owned HOME.
        self.command("public-clone", ["git", "-c", "credential.helper=", "-c", "core.askPass=", "clone",
                     "--no-checkout", "--no-hardlinks", REPOSITORY, str(self.repo)], self.root, timeout=300, watch=True)
        self.git("B-object", "cat-file", "-e", self.deployment + "^{commit}")
        self.git("checkout-owned-B", "checkout", "--detach", self.deployment)
        require(self.git("clean-clone", "status", "--porcelain=v1") == b"", "clone not clean")
        self.git("J-object", "cat-file", "-e", self.base + "^{commit}")
        self.git("A-object", "cat-file", "-e", self.source + "^{commit}")
        self.git("J-ancestor-A", "merge-base", "--is-ancestor", self.base, self.source)
        self.git("A-ancestor-B", "merge-base", "--is-ancestor", self.source, self.deployment)
        self.git("nonempty-J-A", "diff", "--quiet", self.base, self.source, allowed=(1,))
        require(self.git("no-intent-history-J-A", "rev-list", "--full-history", self.base + ".." + self.source, "--", INTENT).strip() == b"",
                "intent changed in J..A full history")
        self.git("unchanged-J-A-intent", "diff", "--quiet", self.base, self.source, "--", INTENT)
        self.git("A-B-intent-only", "diff", "--quiet", self.source, self.deployment, "--", ".", ":(exclude)" + INTENT)
        self.git("nonempty-A-B-intent", "diff", "--quiet", self.source, self.deployment, "--", INTENT, allowed=(1,))
        require(record(self.repo / INTENT)["sha256"] == self.intent_sha256,
                "B intent bytes differ from the explicit reviewed candidate; stop for review")
        intent = json.loads((self.repo / INTENT).read_text(encoding="utf-8"))
        require(intent["source_git_sha"] == self.source and intent["source_base_git_sha"] == self.base
                and intent["runtime_identity"]["release_id"] == self.runtime_id, "intent A/J/RG mismatch")
        self.check_entrypoints(self.repo, "clone_build_import_paths")
        self.command("original-intent-validator", [sys.executable, "-c",
                     "from scripts.emergent_deployment_adapter import load_release_intent, verify_release_intent_git; "
                     "verify_release_intent_git(load_release_intent())"], self.repo,
                     env={**self.env, "PYTHONPATH": "backend:."}, timeout=180, watch=True)
        native = json.loads(self.command("real-host-node", ["node", "-p",
                            "JSON.stringify({version:process.versions.node,platform:process.platform,arch:process.arch,execPath:process.execPath})"],
                            self.repo, watch=True))
        require(native["version"] == self.host_node and native["platform"] == "linux"
                and native["arch"] == {"x86_64": "x64", "aarch64": "arm64"}[platform.machine()],
                "actual Host Node/version/native architecture mismatch")
        require(self.command("real-host-yarn", ["yarn", "--version"], self.repo, watch=True).strip() == b"1.22.22",
                "preexisting Host Yarn 1.22.22 required; no host installation/enable")
        for relative in ("backend/release_identity.json", "frontend/build",
                         "frontend/.release/reproducible-build.json", "frontend/node_modules"):
            target = self.repo / relative
            require(not target.exists() and not target.is_symlink(), "generated input present: " + relative)
        front = self.repo / "frontend"
        self.command("original-adapter-evidence", [sys.executable, "../scripts/emergent_deployment_adapter.py", "evidence"],
                     front, watch=True)
        self.command("host-frozen-install", ["yarn", "install", "--frozen-lockfile", "--non-interactive"],
                     front, timeout=900, watch=True)
        sentinel = front / "node_modules/.host-install-sentinel"
        require(sentinel.parent.is_dir() and not sentinel.parent.is_symlink(), "unsafe/missing own node_modules")
        sentinel.write_text("host-install-must-not-be-reused\n", encoding="utf-8")
        require((self.repo / ".git").is_dir() and not (self.repo / ".git").is_symlink(), "unsafe own .git")
        (self.repo / ".git").rename(self.backup)
        self.git_removed = True
        save(self.root / "OWNED-GIT-REMOVED.json", {"utc": utc(), "gitless": True})
        # Never env -u, marker deletion, or direct build:release bypass.
        self.command("actual-emergent-yarn-build", ["yarn", "build"], front, timeout=1800, watch=True)
        require(not sentinel.exists(), "adapter reused outer host dependencies")
        for relative in ("frontend/build/index.html", "frontend/build/build-meta.json",
                         "frontend/.release/reproducible-build.json", "backend/release_identity.json"):
            require((self.repo / relative).is_file() and (self.repo / relative).stat().st_size > 0,
                    "governed output absent: " + relative)
        self.command("original-verify-frontend", [sys.executable, "scripts/verify_frontend_build.py",
                     "--expected-git-sha", self.source, "--reviewed-intent-v5"], self.repo, timeout=300, watch=True)
        self.command("original-verify-packages", [sys.executable, "scripts/emergent_deployment_adapter.py", "verify-packages"],
                     self.repo, timeout=300, watch=True)
        self.command("original-CI-identity-assertions", [sys.executable, str(self.root / "proof_check.py"), str(self.repo),
                     "--source-sha", self.source, "--source-base-sha", self.base, "--runtime-release-id", self.runtime_id],
                     self.repo, timeout=180, watch=True)
        self.restore_git()
        require(self.git("post-build-clean", "status", "--porcelain=v1") == b"", "clone source state changed")
        require(self.git("generated-untracked", "ls-files", "--", "backend/release_identity.json", "frontend/build", "frontend/.release") == b"",
                "generated output is tracked")
        require(self.git("post-build-B", "rev-parse", "HEAD").strip().decode() == self.deployment, "own clone HEAD changed")
        save(self.root / "SOURCE-TREES.json", {key: self.git("tree-" + key, "rev-parse", sha + "^{tree}").strip().decode()
                                             for key, sha in (("J", self.base), ("A", self.source), ("B", self.deployment))})
        for source, name in ((INTENT, "release-intent-v5.json"), ("frontend/build/build-meta.json", "build-meta.json"),
                             ("frontend/.release/reproducible-build.json", "reproducible-build.json"),
                             ("backend/release_identity.json", "backend-release-identity.json")):
            shutil.copyfile(self.repo / source, self.root / "outputs" / name)
        self.command("archive-CI-generated-outputs", ["tar", "-czf", str(self.root / "generated-package-inputs.tar.gz"),
                     "-C", str(self.repo), "frontend/build", "frontend/.release/reproducible-build.json",
                     "backend/release_identity.json", INTENT], self.root, timeout=180, watch=True)
        self.result = "ISOLATED_LINUX_BUILD_PACKAGE_REHEARSAL_PASSED_NOT_DEPLOYMENT"

    def finish(self):
        try:
            self.restore_git()
        except Exception as exc:
            self.failure = (self.failure or "") + "; owned Git restore: " + str(exc)
            self.result = "FAILED_RETAINED"
        self.after = self.snapshot("final-main-after", enforce=False)
        save(self.root / "MAIN-AFTER.json", self.after)
        if self.drift or not self.after["acceptable"]:
            self.result = "REFUSED_MAIN_STATE_OR_LEASE_CHANGED_NO_ABORT"
        save(self.root / "RESULT.json", {
            "result": self.result, "failure": self.failure, "finished_utc": utc(),
            "A": self.source, "J": self.base, "B": self.deployment, "RG": self.runtime_id,
            "observed_main_state_acceptable": not self.drift,
            "main_untracked_not_enumerated_or_modified": True,
            "original_status_operation_lock_side_effect_disclosed": True,
            "monitor_is_observation_not_lease_or_atomic_fence": True,
            "preview_http_runtime_acceptance": "NOT_RUN_BY_EXPLICIT_SCOPE",
            "financial_provider_model_calls": False, "lease_publish_operations": False,
            "wrapper_performed_no_cleanup": True,
        })
        files = [p for sub in ("logs", "outputs") for p in (self.root / sub).iterdir() if p.is_file()]
        files += [p for p in self.root.iterdir() if p.is_file() and p.name != "MANIFEST.json"]
        save(self.root / "MANIFEST.json", {
            "owned_root": str(self.root),
            "files": [{"path": str(p.relative_to(self.root)), **record(p)} for p in sorted(files)],
            "excluded_working_directories": ["repo", "cache", "home", "tmp", "owned-clone-git-backup"],
            "full_raw_logs_retained": True,
            "runner_main_write_surface": ["original guard status operation-lock metadata only"],
            "observed_main_state_is_reported_separately_not_assumed_unchanged": True,
        })
        print(json.dumps({"result": self.result, "evidence_root": str(self.root),
                          "manifest": record(self.root / "MANIFEST.json")}), flush=True)
        return self.result == "ISOLATED_LINUX_BUILD_PACKAGE_REHEARSAL_PASSED_NOT_DEPLOYMENT"

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--source-base-sha", required=True)
    parser.add_argument("--deployment-sha", required=True)
    parser.add_argument("--runtime-release-id", required=True)
    parser.add_argument("--candidate-intent-sha256", required=True)
    parser.add_argument("--expected-host-node", required=True, choices=("20.20.2", "24.19.0"))
    args = parser.parse_args()
    pins = (args.source_sha, args.source_base_sha, args.deployment_sha)
    require(all(re.fullmatch("[0-9a-f]{40}", x) for x in pins) and len(set(pins)) == 3,
            "A/J/B must be distinct exact lowercase full40hex")
    require(bool(re.fullmatch("rg5-[0-9a-f]{64}", args.runtime_release_id)), "exact rg5 runtime identity required")
    require(bool(re.fullmatch("[0-9a-f]{64}", args.candidate_intent_sha256)), "exact candidate SHA256 required")
    environment_check()
    rehearsal = Rehearsal(args.source_sha, args.source_base_sha, args.deployment_sha,
                          args.runtime_release_id, args.candidate_intent_sha256, args.expected_host_node)
    def interrupted(signum, frame):
        raise Refusal("runner received signal " + str(signum))
    signal.signal(signal.SIGTERM, interrupted)
    try:
        rehearsal.run()
    except BaseException as exc:
        rehearsal.result, rehearsal.failure = "FAILED_RETAINED", f"{type(exc).__name__}: {exc}"
    return 0 if rehearsal.finish() else 1

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Refusal as exc:
        print(json.dumps({"result": "REFUSED_BEFORE_EXECUTION", "reason": str(exc)}), file=sys.stderr)
        raise SystemExit(2)
