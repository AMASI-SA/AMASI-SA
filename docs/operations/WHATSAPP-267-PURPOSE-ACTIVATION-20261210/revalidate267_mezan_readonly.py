#!/usr/bin/env python3
"""Observe the already published #267 Mezan release without a release lease.

This is a separately dated read-only observation, never another official
publication/verify attestation. The original guard and its two dependencies are
authenticated before their unchanged identity, health and frontend helpers run.
No prepare/prepublish/verify/abort lifecycle function is called. Only a fresh
private output directory is written; the existing operation mutex is opened
without creation and held throughout all three rounds.

Run with an isolated interpreter: python -I -B THIS_FILE
  --observe-current-release --output-directory PRIVATE_ROOT/revalidation-267-NAME
"""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import types


SCHEMA = "amasi267_mezan_readonly_revalidation_v1"
ORIGIN = "https://mezansalla.com"
SOURCE = "63fc1ab62ca7dbb553ef0c822673f09e178fcfb1"
BASE = "fbfc103ef6a8941af4ef0ffa6b2dad545941a24f"
DEPLOYMENT = "3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10"
BRANCH = "hotfix/prod-snap-meta-final"
RELEASE = "rg5-d48095bcf406ac7f11d6238ab163295e9307a637ffd5a5aacc5c99a74f20768f"
TREE = "da4a2a3bcd09b40776461ffde38987db711fe9ad679dc7978bd4dd8c4a90b652"
GUARD_SHA = "4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a"
PUBLICATION_SHA = "974e16352ee2d81fb95625889e6303a35a9c00e45dd40384d5497e6094944a65"
STDOUT_SHA = "95d48d3e55a7406281e39c6df6de2278a5508791bc5f118f7359430ca59af484"
IDENTITY_SHA = "5cae5cd21d515cffa3028179988d50df6d5a2c1200bda12eee927d327f18a221"
PREPARED = "2026-12-10T00:43:47.450396+00:00"
ORIGINAL_STARTED = "2026-12-10T01:04:19.099733+00:00"
ORIGINAL_COMPLETED = "2026-12-10T01:16:34.961114+00:00"
ORIGINAL_BOOT = "2026-12-10T01:01:18.644243+00:00"
REPO = Path("/app")
PRIVATE_ROOT = Path("/root/amasi267-purpose-transfer-e478f145")
ORIGINAL_DIRECTORY = PRIVATE_ROOT / "publication-preflight-v1/official-verify-v1"
MUTEX = REPO / ".git/.mezan-production-release.lock.operation.lock"
LEASE = REPO / ".git/mezan-production-release.lock"
EXPECTED_UID = 0
PINS = {
    "scripts/production_release_guard.py": GUARD_SHA,
    "backend/frontend_build_identity.py":
        "7896dfa2c9b4fea8c426b47c5b75e331380c0a4a3f947028aa4f5afa101f9d87",
    "backend/release_protocol_v5.py":
        "1961ac18a5363ec425ceec4f98f96f611d378b09e19380d4756bd6776987d8ef",
    "backend/release_identity.json": IDENTITY_SHA,
}
SOURCE_INPUTS = tuple(PINS) + (
    "release/release-intent-v5.json", "frontend/build/build-meta.json",
)
ORIGINAL_PUBLICATION = {
    "schema": "amasi267_mezan_purpose_publication_v1", "origin": ORIGIN,
    "mezan_source_sha": SOURCE, "mezan_deployment_sha": DEPLOYMENT,
    "release_id": RELEASE, "prepared_at": PREPARED,
    "verified_at": ORIGINAL_COMPLETED,
    "boot_started_at_observations": [ORIGINAL_BOOT],
    "official_verified": True, "official_checks": 3, "guard_inactive": True,
    "platform_version": "4de8ad0",
    "platform_deployment_id": "89ccc0e2-fe3c-5319-b6f3-63daa2354e25",
    "owner_capability_verified": True,
    "owner_capability_observed_at": "2026-12-10T01:18:19+00:00",
}


class ObservationBlocked(RuntimeError):
    """Only a fixed, nonsecret diagnostic code may leave this process."""


def require(condition, code):
    if not condition:
        raise ObservationBlocked(code)


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "DUPLICATE_JSON_FIELD")
            result[key] = value
        return result

    def invalid_constant(_):
        raise ObservationBlocked("NONFINITE_JSON_VALUE")

    value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                       parse_constant=invalid_constant)
    require(isinstance(value, dict), "JSON_OBJECT_REQUIRED")
    return value


def identity(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_uid,
            value.st_gid, value.st_nlink, value.st_size,
            value.st_mtime_ns, value.st_ctime_ns)


def directories_safe(path):
    require(path.is_absolute() and ".." not in path.parts,
            "ABSOLUTE_PATH_REQUIRED")
    for directory in (path, *path.parents):
        entry = directory.lstat()
        require(stat.S_ISDIR(entry.st_mode) and entry.st_uid == EXPECTED_UID
                and not stat.S_IMODE(entry.st_mode) & 0o022,
                "DIRECTORY_METADATA_REJECTED")


def read_plain(path, expected_sha=None, *, private=False, maximum=8_000_000):
    directories_safe(path.parent)
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_uid == EXPECTED_UID
            and before.st_nlink == 1 and not stat.S_IMODE(before.st_mode) & 0o022
            and (not private or stat.S_IMODE(before.st_mode) == 0o600)
            and 0 <= before.st_size <= maximum, "FILE_METADATA_REJECTED")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        require(identity(os.fstat(descriptor)) == identity(before), "FILE_RACE")
        with os.fdopen(os.dup(descriptor), "rb") as stream:
            raw = stream.read(maximum + 1)
        require(len(raw) == before.st_size
                and identity(os.fstat(descriptor)) == identity(before)
                and identity(path.lstat()) == identity(before), "FILE_CHANGED")
    finally:
        os.close(descriptor)
    digest = sha(raw)
    require(expected_sha is None or digest == expected_sha, "FILE_HASH_REJECTED")
    return raw, (identity(before), digest)


def guard_inactive():
    directories_safe(LEASE.parent)
    try:
        LEASE.lstat()
    except FileNotFoundError:
        return True
    raise ObservationBlocked("RELEASE_LEASE_PRESENT")


@contextlib.contextmanager
def existing_operation_mutex():
    directories_safe(MUTEX.parent)
    before = MUTEX.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_uid == EXPECTED_UID
            and before.st_nlink == 1 and before.st_size == 0
            and stat.S_IMODE(before.st_mode) == 0o600,
            "OPERATION_MUTEX_METADATA_REJECTED")
    descriptor = os.open(MUTEX, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    locked = False
    try:
        require(identity(os.fstat(descriptor)) == identity(before), "MUTEX_RACE")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ObservationBlocked("OPERATION_MUTEX_BUSY") from exc
        locked = True

        def unchanged():
            require(identity(os.fstat(descriptor)) == identity(before)
                    and identity(MUTEX.lstat()) == identity(before),
                    "OPERATION_MUTEX_CHANGED")

        unchanged()
        yield unchanged
        unchanged()
    finally:
        if locked:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def git(*arguments):
    result = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(REPO), *arguments],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=60, check=False)
    require(result.returncode == 0, "LOCAL_GIT_READ_FAILED")
    return result.stdout


def source_snapshot():
    require(git("rev-parse", "HEAD").strip() == DEPLOYMENT.encode(), "HEAD_CHANGED")
    require(git("branch", "--show-current").strip() == BRANCH.encode(),
            "BRANCH_CHANGED")
    require(not git("status", "--porcelain=v1", "--untracked-files=no",
                    "--ignore-submodules=none"), "TRACKED_SOURCE_DIRTY")
    files = {relative: read_plain(REPO / relative, PINS.get(relative))[1]
             for relative in SOURCE_INPUTS}
    files["untracked_inventory_sha256"] = sha(
        git("ls-files", "--others", "--exclude-standard", "-z"))
    return files


def authenticate_original(result_raw, stdout_raw, publication_raw=None):
    proof_bytes = canonical(ORIGINAL_PUBLICATION)
    require(sha(proof_bytes) == PUBLICATION_SHA, "EMBEDDED_PUBLICATION_REJECTED")
    if publication_raw is not None:
        require(publication_raw == proof_bytes, "ORIGINAL_PUBLICATION_REJECTED")
    require(sha(stdout_raw) == STDOUT_SHA, "ORIGINAL_OFFICIAL_STDOUT_REJECTED")
    official = strict_json(stdout_raw)
    result = strict_json(result_raw)
    expected_official = {
        "verified": True, "checks": 3, "source_git_sha": SOURCE,
        "git_sha": SOURCE, "source_base_git_sha": BASE,
        "deployment_git_sha": DEPLOYMENT, "release_id": RELEASE,
        "protocol_version": 5, "url": ORIGIN,
        "boot_started_at_observations": [ORIGINAL_BOOT],
        "frontend_artifact_tree_sha256": TREE,
    }
    for field, expected in expected_official.items():
        require(canonical(official.get(field)) == canonical(expected),
                "ORIGINAL_OFFICIAL_RESULT_REJECTED")
    requests = official.get("frontend_checked_requests")
    require(isinstance(requests, list) and len(requests) == 772
            and all(isinstance(item, str) for item in requests)
            and len(set(requests)) == 772, "ORIGINAL_FRONTEND_REQUESTS_REJECTED")
    expected_result = {
        "schema": "amasi267_official_mezan_verify_v1",
        "ok": True, "exit": 0, "guard_inactive": True, "verified": True,
        "checks": 3, "source_git_sha": SOURCE,
        "deployment_git_sha": DEPLOYMENT, "release_id": RELEASE,
        "prepared_at": PREPARED, "started_at": ORIGINAL_STARTED,
        "completed_at": ORIGINAL_COMPLETED, "stdout_sha256": STDOUT_SHA,
        "platform_version": ORIGINAL_PUBLICATION["platform_version"],
        "platform_deployment_id": ORIGINAL_PUBLICATION["platform_deployment_id"],
        "boot_started_at_observations": [ORIGINAL_BOOT],
        "frontend_artifact_tree_sha256": TREE,
        "frontend_checked_requests": requests,
    }
    require(set(result) == set(expected_result), "ORIGINAL_PRIVATE_RESULT_SCHEMA_REJECTED")
    for field, expected in expected_result.items():
        require(canonical(result.get(field)) == canonical(expected),
                "ORIGINAL_PRIVATE_RESULT_REJECTED")
    return official


def evidence_snapshot(publication_path=None):
    raw_result, result_state = read_plain(ORIGINAL_DIRECTORY / "result.json", private=True)
    raw_stdout, stdout_state = read_plain(ORIGINAL_DIRECTORY / "stdout.json",
                                         STDOUT_SHA, private=True)
    raw_publication = None
    publication_state = None
    if publication_path is not None:
        raw_publication, publication_state = read_plain(publication_path, PUBLICATION_SHA)
    official = authenticate_original(raw_result, raw_stdout, raw_publication)
    return {"result": result_state, "stdout": stdout_state,
            "publication": publication_state}, official


def load_authenticated_guard():
    # Compile already authenticated bytes. No import cache, bytecode writes,
    # source substitution, monkeypatching or guard lifecycle invocation.
    modules = (
        ("frontend_build_identity", "backend/frontend_build_identity.py"),
        ("release_protocol_v5", "backend/release_protocol_v5.py"),
        ("amasi267_frozen_guard", "scripts/production_release_guard.py"),
    )
    for name, relative in modules:
        require(name not in sys.modules, "DEPENDENCY_ALREADY_IMPORTED")
        raw, _ = read_plain(REPO / relative, PINS[relative])
        module = types.ModuleType(name)
        module.__file__ = str(REPO / relative)
        module.__package__ = ""
        sys.modules[name] = module
        exec(compile(raw, module.__file__, "exec"), module.__dict__)
    return sys.modules["amasi267_frozen_guard"]


def accepted_identity(guard):
    reviewed = guard._read_reviewed_runtime_identity()
    runtime = guard._read_runtime_identity()
    require(guard.exact_json_equal(reviewed, runtime), "RUNTIME_INTENT_MISMATCH")
    for field, expected in {
        "source_git_sha": SOURCE, "source_base_git_sha": BASE,
        "branch": BRANCH, "release_id": RELEASE, "protocol_version": 5,
    }.items():
        require(guard.exact_json_equal(reviewed.get(field), expected),
                "ACCEPTED_IDENTITY_REJECTED")
    require(reviewed["frontend_build"].get("artifact_tree_sha256") == TREE,
            "ACCEPTED_FRONTEND_REJECTED")
    guard._assert_reviewed_source_relation(source_base_git_sha=BASE,
                                          source_git_sha=SOURCE,
                                          deployment_git_sha=DEPLOYMENT)
    guard._assert_local_identity_binding(reviewed, expected_git_sha=SOURCE)
    return reviewed


def expected_health(guard, accepted):
    backend, control = guard._runtime_source_summaries(accepted)
    return {
        "identity_kind": accepted["kind"],
        "identity_schema_version": accepted["schema_version"],
        **{field: accepted[field] for field in (
            "release_id", "source_git_sha", "source_base_git_sha", "branch",
            "protocol_version", "critical_file_hashes", "frontend_build",
            "frontend_reproducibility")},
        "backend_runtime_source": backend, "release_control_source": control,
    }


def check_health(guard, payload, expected):
    require(isinstance(payload, dict) and payload.get("ok") is True,
            "PRODUCTION_HEALTH_REJECTED")
    release = payload.get("release")
    require(isinstance(release, dict), "PRODUCTION_RELEASE_ABSENT")
    require(all(release.get(field) is True for field in (
        "verified_identity_available", "backend_runtime_source_verified",
        "release_control_source_bound", "critical_file_hashes_match",
        "frontend_build_verified")), "PRODUCTION_VERIFICATION_FLAGS_REJECTED")
    require(release.get("source_git_sha") == SOURCE
            and release.get("git_sha") == SOURCE, "PRODUCTION_SOURCE_REJECTED")
    require(all(guard.exact_json_equal(release.get(field), value)
                for field, value in expected.items()), "PRODUCTION_IDENTITY_REJECTED")
    boot, parsed_boot = guard._aware_timestamp(release.get("boot_started_at"),
                                               "production boot identity")
    _, prepared = guard._aware_timestamp(PREPARED, "original prepared identity")
    now = guard._utc_datetime()
    require(prepared - timedelta(minutes=5) <= parsed_boot <= now + timedelta(minutes=5),
            "PRODUCTION_BOOT_REJECTED")
    return boot


def new_report(started_at):
    return {
        "schema": SCHEMA, "original_publication_sha256": PUBLICATION_SHA,
        "original_official_stdout_sha256": STDOUT_SHA, "source_sha": SOURCE,
        "deployment_sha": DEPLOYMENT, "release_id": RELEASE,
        "prepared_at": PREPARED, "started_at": started_at, "completed_at": None,
        "boot_started_at_observations": [], "frontend_artifact_tree_sha256": TREE,
        "frontend_checked_requests_per_round": [], "guard_inactive_before": False,
        "guard_inactive_after": False, "guard_source_sha256": GUARD_SHA,
        "read_only": True, "configuration_changed": False,
        "publication_performed": False, "activation_performed": False, "ok": False,
    }


def rounds(guard, accepted, report, unchanged, progress):
    expected = expected_health(guard, accepted)
    origin = guard._validated_production_origin(ORIGIN)
    for index in range(3):
        unchanged()
        progress("AMASI267_READ_ONLY_ROUND_%d_STARTED" % (index + 1))
        boot = check_health(guard, guard._health_payload(origin), expected)
        frontend = guard._verify_public_frontend(origin, accepted["frontend_build"])
        requests = frontend.get("checked_requests")
        require(frontend.get("artifact_tree_sha256") == TREE,
                "FRONTEND_TREE_REJECTED")
        require(isinstance(requests, list) and len(requests) == 772
                and all(isinstance(item, str) for item in requests)
                and len(set(requests)) == 772, "FRONTEND_REQUEST_COUNT_REJECTED")
        unchanged()
        report["boot_started_at_observations"] = sorted(set(
            report["boot_started_at_observations"] + [boot]))
        report["frontend_checked_requests_per_round"].append(len(requests))
        progress("AMASI267_READ_ONLY_ROUND_%d_PASS_772_REQUESTS" % (index + 1))
        if index < 2:
            time.sleep(2)


def create_output(directory):
    require(directory.parent == PRIVATE_ROOT
            and re.fullmatch(r"revalidation-267-[A-Za-z0-9_-]{1,80}", directory.name),
            "OUTPUT_DIRECTORY_REJECTED")
    directories_safe(PRIVATE_ROOT)
    require(stat.S_IMODE(PRIVATE_ROOT.lstat().st_mode) == 0o700,
            "PRIVATE_ROOT_MODE_REJECTED")
    directory.mkdir(mode=0o700)
    directories_safe(directory)
    require(stat.S_IMODE(directory.lstat().st_mode) == 0o700,
            "OUTPUT_MODE_REJECTED")


def write_private(path, raw):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(os.dup(descriptor), "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(descriptor)


def observe(directory, publication_path=None, progress=lambda line: print(line, flush=True)):
    report = new_report(datetime.now(timezone.utc).isoformat())
    created = False
    error = None
    try:
        require(os.geteuid() == EXPECTED_UID, "ROOT_REQUIRED")
        with existing_operation_mutex() as mutex_unchanged:
            report["guard_inactive_before"] = guard_inactive()
            baseline_source = source_snapshot()
            baseline_evidence, _ = evidence_snapshot(publication_path)
            guard = load_authenticated_guard()
            accepted = accepted_identity(guard)

            def unchanged():
                mutex_unchanged()
                guard_inactive()
                require(source_snapshot() == baseline_source, "ACCEPTED_SOURCE_CHANGED")
                require(evidence_snapshot(publication_path)[0] == baseline_evidence,
                        "ORIGINAL_EVIDENCE_CHANGED")

            unchanged()
            create_output(directory)
            created = True
            progress("AMASI267_ORIGINAL_ATTESTATION_AND_SOURCE_AUTHENTICATED")
            rounds(guard, accepted, report, unchanged, progress)
            require(guard.exact_json_equal(accepted_identity(guard), accepted),
                    "ACCEPTED_IDENTITY_CHANGED")
            unchanged()
            report["guard_inactive_after"] = guard_inactive()
            report["completed_at"] = datetime.now(timezone.utc).isoformat()
            started = datetime.fromisoformat(report["started_at"])
            completed = datetime.fromisoformat(report["completed_at"])
            require(timedelta(0) <= completed - started <= timedelta(hours=6),
                    "OBSERVATION_CLOCK_REJECTED")
            report["ok"] = True
            write_private(directory / "result.json", canonical(report))
    except Exception as exc:
        report["ok"] = False
        report["completed_at"] = datetime.now(timezone.utc).isoformat()
        error = str(exc) if isinstance(exc, ObservationBlocked) else "READ_ONLY_OBSERVATION_FAILED"
        if created:
            try:
                write_private(directory / "failure.json", canonical(report))
                write_private(directory / "error-code.txt", (error + "\n").encode("ascii"))
            except Exception:
                error = "READ_ONLY_EVIDENCE_WRITE_FAILED"
    if error is not None:
        print(error, file=sys.stderr, flush=True)
    progress(canonical(report).decode("ascii").rstrip("\n"))
    return 0 if report["ok"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observe-current-release", action="store_true", required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--original-publication", type=Path)
    arguments = parser.parse_args()
    if not sys.flags.isolated or not sys.dont_write_bytecode:
        print("ISOLATED_NO_BYTECODE_INTERPRETER_REQUIRED", file=sys.stderr)
        return 1
    # Process-local Git behavior only; no application environment file is read
    # or written. This also covers the frozen guard's internal read-only Git.
    os.environ["GIT_OPTIONAL_LOCKS"] = "0"
    return observe(arguments.output_directory, arguments.original_publication)


if __name__ == "__main__":
    raise SystemExit(main())
