"""Linux Emergent operator: canonical checkout + governed adapter, never a lease.

Run only after exact-B checks/review and normal protected merge. Stops on an
active/busy guard, tracked changes, a different canonical head or intent/tree.
No reset/clean, other lease mutation, publish, order or provider operation.
Git network diagnostics are captured and never printed with credential URLs.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

# Match the reviewed CI environment, including Python children started by
# Node/Yarn. Operator/status imports must never become package inputs.
sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

APP = Path("/app")
BRANCH = "hotfix/prod-snap-meta-final"
SOURCE = "d94d6a4ec238696b2d9e4124669e0ac2541786bd"
INTENT = "7ae09ee5884b3e4065fc4d5b1fee936e24c508c0"
INTENT_HASH = "3d9a965d10be751a55ab42a548c0b32fc494fecb0684a8e8aacc947c389c1e00"
RELEASE = "rg5-a938fc7776e0ac29e8bd234a4765a058828a42ed8729ddf9576de71cdec414a9"
META_HASH = "3192d7c3cf17db5b2b1676807e602d58ff3aa9ec02d4158aaa919845930c81bd"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deployment-sha", required=True)
    args = parser.parse_args()
    if re.fullmatch(r"[a-f0-9]{40}", args.deployment_sha) is None:
        raise SystemExit("REHEARSAL_REFUSED: deployment SHA format")
    if not APP.is_dir() or sys.platform != "linux":
        raise SystemExit("REHEARSAL_REFUSED: Linux /app required")
    report = {"deployment_git_sha": args.deployment_sha, "source_git_sha": SOURCE,
              "intent_git_sha": INTENT, "release_id": RELEASE,
              "lease_created": False, "published": False, "stage": "guard"}
    log_root = None

    def emit(stage, **values):
        report.update(stage=stage, **values)
        if log_root is not None:
            pending = log_root / "summary.json.pending"
            pending.write_text(json.dumps(report, indent=2) + "\n")
            pending.replace(log_root / "summary.json")
        print(json.dumps(report), flush=True)

    def git(*argv):
        result = subprocess.run(["git", *argv], cwd=APP, capture_output=True)
        if result.returncode:
            raise RuntimeError("git_operation_refused")
        return result.stdout

    try:
        status = subprocess.run([sys.executable, "-B", "scripts/production_release_guard.py", "status"],
                                cwd=APP, capture_output=True, timeout=35)
        if status.returncode or json.loads(status.stdout).get("active") is not False:
            emit("refused", reason="guard_not_inactive")
            return 3
        report["guard_before_active"] = False
        if git("status", "--porcelain", "--untracked-files=no").strip():
            emit("refused", reason="preserved_tracked_changes")
            return 3
        report["previous_head"] = git("rev-parse", "HEAD").decode().strip()
        report["previous_branch"] = git("branch", "--show-current").decode().strip()
        report["preserved_untracked_count"] = len(git("ls-files", "--others", "--exclude-standard").splitlines())
        emit("fetching_canonical")
        git("fetch", "--no-tags", "origin", BRANCH)
        canonical = git("rev-parse", "origin/" + BRANCH).decode().strip()
        if canonical != args.deployment_sha:
            emit("refused", reason="canonical_head_changed", canonical_git_sha=canonical)
            return 3
        git("merge-base", "--is-ancestor", SOURCE, canonical)
        changed = git("diff", "--name-only", SOURCE, canonical).decode().splitlines()
        if changed != ["release/release-intent-v5.json"]:
            emit("refused", reason="deployment_not_intent_only")
            return 3
        if git("rev-parse", canonical + "^{tree}") != git("rev-parse", INTENT + "^{tree}"):
            emit("refused", reason="canonical_tree_differs_from_reviewed_B")
            return 3
        blob = git("show", canonical + ":release/release-intent-v5.json")
        if hashlib.sha256(blob).hexdigest() != INTENT_HASH:
            emit("refused", reason="intent_bytes_changed")
            return 3
        if any(name in os.environ for name in ("GITHUB_ACTIONS", "GITHUB_SHA", "GITHUB_WORKSPACE")):
            emit("refused", reason="unexpected_GitHub_markers")
            return 3
        # Normal checkout/fast-forward preserves unrelated files; any collision
        # or divergence fails rather than resetting or cleaning the workspace.
        git("checkout", BRANCH)
        git("merge", "--ff-only", "origin/" + BRANCH)
        if git("rev-parse", "HEAD").decode().strip() != canonical:
            raise RuntimeError("checkout_head_mismatch")
        candidate_log_root = APP / ".release-preserved" / "SALLA-OPTIONS-READINESS-2149" / (
            "rehearsal-7ae-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
        if not candidate_log_root.resolve().is_relative_to(APP.resolve()):
            raise RuntimeError("evidence_path_escaped_app")
        candidate_log_root.mkdir(parents=True, exist_ok=False)
        log_root = candidate_log_root
        report["evidence_directory"] = str(log_root)
        # The first attempt identified exactly this ignored generated cache.
        # Preserve its bytes outside the governed package; never remove source
        # files, unknown contents, links or another task's material.
        cache = APP / "backend/__pycache__"
        if cache.exists() or cache.is_symlink():
            if (cache.is_symlink() or not cache.is_dir()
                    or not cache.resolve().is_relative_to(APP.resolve())):
                raise RuntimeError("cache_path_not_safe")
            files = sorted(cache.iterdir(), key=lambda path: path.name)
            if any(path.is_symlink() or not path.is_file() or path.suffix not in {".pyc", ".pyo"}
                   for path in files):
                raise RuntimeError("cache_contains_non_generated_files")
            relative = str(cache.relative_to(APP))
            if git("ls-files", "--", relative).strip():
                raise RuntimeError("cache_contains_tracked_files")
            ignored = subprocess.run(["git", "check-ignore", "-q", "--", relative],
                                     cwd=APP, capture_output=True)
            if ignored.returncode != 0:
                raise RuntimeError("cache_is_not_ignored")
            digest = hashlib.sha256()
            total = 0
            for path in files:
                data = path.read_bytes()
                total += len(data)
                digest.update(path.name.encode() + b"\0" + hashlib.sha256(data).digest())
            backup = log_root / "preserved-generated-bytecode/backend/__pycache__"
            if not backup.resolve().is_relative_to(log_root.resolve()) or backup.exists():
                raise RuntimeError("cache_backup_path_not_safe")
            backup.parent.mkdir(parents=True, exist_ok=True)
            cache.rename(backup)
            preserved = hashlib.sha256()
            for path in sorted(backup.iterdir(), key=lambda item: item.name):
                preserved.update(path.name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
            if preserved.hexdigest() != digest.hexdigest():
                raise RuntimeError("cache_changed_during_preservation")
            report["preserved_generated_bytecode"] = {
                "original": relative, "backup": str(backup), "files": len(files),
                "bytes": total, "tree_sha256": digest.hexdigest(), "deleted": False,
            }
        report["host_node"] = subprocess.check_output(["node", "--version"], text=True).strip()
        report["host_yarn"] = subprocess.check_output(["yarn", "--version"], text=True).strip()
        if report["host_yarn"] != "1.22.22":
            raise RuntimeError("unexpected_host_yarn")
        child_environment = dict(os.environ)
        child_environment["REACT_APP_BACKEND_URL"] = "https://mezansalla.com"
        emit("building_governed_adapter")
        log = log_root / "adapter.log"
        with log.open("wb") as output:
            build = subprocess.run(["yarn", "build"], cwd=APP / "frontend", env=child_environment,
                                   stdout=output, stderr=subprocess.STDOUT)
        report["adapter_exit_code"] = build.returncode
        report["adapter_log_bytes"] = log.stat().st_size
        report["adapter_log_sha256"] = hashlib.sha256(log.read_bytes()).hexdigest()
        if build.returncode:
            emit("failed", reason="governed_adapter_failed")
            return 2
        reviewed = json.loads(blob)
        actual = json.loads((APP / "backend/release_identity.json").read_bytes())
        if actual != reviewed["runtime_identity"] or actual.get("release_id") != RELEASE:
            raise RuntimeError("materialized_identity_mismatch")
        if hashlib.sha256((APP / "frontend/build/build-meta.json").read_bytes()).hexdigest() != META_HASH:
            raise RuntimeError("materialized_frontend_metadata_mismatch")
        if git("status", "--porcelain", "--untracked-files=no").strip():
            raise RuntimeError("tracked_source_changed_during_build")
        if git("rev-parse", "HEAD").decode().strip() != canonical:
            raise RuntimeError("head_changed_during_build")
        emit("passed", intent_bytes_match=True, runtime_identity_matches=True,
             frontend_metadata_matches=True, tracked_source_clean=True)
        return 0
    except subprocess.TimeoutExpired:
        emit("refused", reason="guard_operation_busy")
        return 3
    except Exception as error:
        # A fixed class/reason is enough to find the stage without leaking
        # subprocess output, provider/customer data or credential-bearing URLs.
        safe = str(error) if isinstance(error, RuntimeError) else type(error).__name__
        emit("failed", reason=safe)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
