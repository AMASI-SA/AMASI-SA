#!/usr/bin/env python3
"""Evidence-only, two-step recovery for the two observed generated cache files.

This is not a release script and must never be deployed. The CLI is fixed to
the reviewed /app checkout. It does not build, acquire a release lease, publish,
or change source configuration. Run with PYTHONDONTWRITEBYTECODE=1 python3 -B.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile


APP = Path("/app")
CACHE_RELATIVE = "backend/__pycache__"
EXPECTED_HEAD = "d0ba4565b3e2244de9d92ccf15bcfb77f3c00eaf"
EXPECTED_TREE = "763e8735285d572f0480c724824914e6e6cd6a56"
EXPECTED_BRANCH = "hotfix/prod-snap-meta-final"
BACKUP_PARENT = Path("/tmp")
MAX_FILE_BYTES = 8 * 1024 * 1024
STAT_FIELDS = ("st_dev", "st_ino", "st_mode", "st_uid", "st_gid", "st_nlink",
               "st_size", "st_mtime_ns", "st_ctime_ns")


class Refused(RuntimeError):
    pass


def require(condition: bool, code: str) -> None:
    if not condition:
        raise Refused(code)


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True).encode("ascii")


def fingerprint(info: os.stat_result) -> dict:
    # Reading can change atime. It is retained privately, but excluded from
    # the inventory identity so the inventory itself does not stale its token.
    return {key.removeprefix("st_"): getattr(info, key) for key in STAT_FIELDS}


def real_directory(path: Path) -> os.stat_result:
    require(path.is_absolute(), "NONABSOLUTE_PATH")
    cursor = Path(path.anchor)
    for part in path.parts[1:]:
        cursor /= part
        info = cursor.lstat()
        require(stat.S_ISDIR(info.st_mode), "DIRECTORY_OR_SYMLINK_REFUSED")
    return path.lstat()


def run_checked(argv: list[str]) -> bytes:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    result = subprocess.run(argv, cwd=APP, env=env, capture_output=True,
                            timeout=30, check=False)
    require(result.returncode == 0, "READONLY_COMMAND_FAILED")
    return result.stdout


def git(*args: str) -> bytes:
    return run_checked(["git", "--no-optional-locks", "-C", str(APP), *args])


def verify_repository() -> None:
    real_directory(APP)
    real_directory(APP / "backend")
    real_directory(APP / ".git")
    require(git("rev-parse", "--show-toplevel").strip() == os.fsencode(APP),
            "WRONG_REPOSITORY")
    require(git("rev-parse", "HEAD").strip().decode("ascii") == EXPECTED_HEAD,
            "HEAD_CHANGED")
    require(git("rev-parse", "HEAD^{tree}").strip().decode("ascii") == EXPECTED_TREE,
            "TREE_CHANGED")
    require(git("symbolic-ref", "--short", "HEAD").strip().decode("ascii")
            == EXPECTED_BRANCH, "BRANCH_CHANGED")
    require(not git("status", "--porcelain=v1", "--untracked-files=no"),
            "TRACKED_WORKTREE_CHANGED")
    require(not git("ls-files", "-z", "--", CACHE_RELATIVE),
            "CACHE_CONTAINS_TRACKED_FILES")


@contextmanager
def inactive_release_context():
    require(sys.dont_write_bytecode and
            os.environ.get("PYTHONDONTWRITEBYTECODE") == "1",
            "BYTECODE_WRITES_NOT_DISABLED")
    verify_repository()
    lock_path = APP / ".git/.mezan-production-release.lock.operation.lock"
    # A previous official status check has already created this coordination
    # file. Refuse an absent lock rather than create anything during inventory.
    lock_info = lock_path.lstat()
    require(stat.S_ISREG(lock_info.st_mode), "GUARD_LOCK_NOT_REGULAR")
    status = json.loads(run_checked([
        sys.executable, "-B", "scripts/production_release_guard.py", "status"
    ]))
    require(isinstance(status, dict) and status.get("active") is False
            and not status.get("incomplete_lease_directory"),
            "RELEASE_GUARD_NOT_INACTIVE")
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_NOFOLLOW)
    try:
        held_info = os.fstat(lock_fd)
        require(stat.S_ISREG(held_info.st_mode) and
                (held_info.st_dev, held_info.st_ino) ==
                (lock_info.st_dev, lock_info.st_ino), "GUARD_LOCK_CHANGED")
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Refused("RELEASE_OPERATION_BUSY") from exc
        current_lock = lock_path.lstat()
        require((current_lock.st_dev, current_lock.st_ino) ==
                (held_info.st_dev, held_info.st_ino), "GUARD_LOCK_CHANGED")
        # Serialize with the unchanged official guard, then close the race
        # between its status subprocess and our acquisition of the same lock.
        require(not os.path.lexists(APP / ".git/mezan-production-release.lock"),
                "RELEASE_LEASE_DIRECTORY_PRESENT")
        verify_repository()
        yield
    finally:
        os.close(lock_fd)


def read_member(directory_fd: int, name: str) -> dict:
    require(re.fullmatch(r"[A-Za-z0-9_.-]+\.(?:pyc|pyo)", name) is not None,
            "CACHE_NAME_REFUSED")
    before = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1,
            "CACHE_MEMBER_NOT_SINGLE_REGULAR_FILE")
    require(0 <= before.st_size <= MAX_FILE_BYTES, "CACHE_MEMBER_TOO_LARGE")
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
    try:
        require(fingerprint(os.fstat(fd)) == fingerprint(before),
                "CACHE_CHANGED_WHILE_OPENING")
        # Do not silently lose ACLs or other extended metadata in the backup.
        require(not os.listxattr(fd), "CACHE_EXTENDED_METADATA_PRESENT")
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, MAX_FILE_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            require(total <= MAX_FILE_BYTES, "CACHE_MEMBER_TOO_LARGE")
        data = b"".join(chunks)
        require(len(data) == before.st_size and
                fingerprint(os.fstat(fd)) == fingerprint(before),
                "CACHE_CHANGED_WHILE_READING")
        require(fingerprint(os.stat(name, dir_fd=directory_fd,
                                    follow_symlinks=False)) == fingerprint(before),
                "CACHE_PATH_CHANGED_WHILE_READING")
        return {"name": name, "relative_path": f"{CACHE_RELATIVE}/{name}",
                "stat": fingerprint(before), "atime_ns": before.st_atime_ns,
                "sha256": hashlib.sha256(data).hexdigest(), "data": data}
    finally:
        os.close(fd)


def member_identity(record: dict) -> dict:
    return {key: value for key, value in record.items()
            if key not in {"data", "atime_ns"}}


def snapshot() -> dict:
    cache = APP / CACHE_RELATIVE
    before = real_directory(cache)
    fd = os.open(cache, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        require(fingerprint(os.fstat(fd)) == fingerprint(before),
                "CACHE_DIRECTORY_CHANGED")
        require(not os.listxattr(fd), "CACHE_DIRECTORY_EXTENDED_METADATA_PRESENT")
        names = sorted(os.listdir(fd))
        require(len(names) == 2, "EXPECTED_EXACTLY_TWO_CACHE_FILES")
        records = [read_member(fd, name) for name in names]
        require(sorted(os.listdir(fd)) == names and
                fingerprint(os.fstat(fd)) == fingerprint(before) and
                fingerprint(cache.lstat()) == fingerprint(before),
                "CACHE_MEMBERSHIP_OR_DIRECTORY_CHANGED")
        identity = {"head": EXPECTED_HEAD, "tree": EXPECTED_TREE,
                    "directory": fingerprint(before),
                    "files": [member_identity(item) for item in records]}
        return {"identity": identity, "files": records,
                "directory_atime_ns": before.st_atime_ns,
                "inventory_sha256": hashlib.sha256(canonical(identity)).hexdigest()}
    finally:
        os.close(fd)


def fsync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_exclusive(path: Path, data: bytes, record: dict | None = None) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb", closefd=False) as target:
            target.write(data)
            target.flush()
        if record is not None:
            meta = record["stat"]
            present = os.fstat(fd)
            if (present.st_uid, present.st_gid) != (meta["uid"], meta["gid"]):
                os.fchown(fd, meta["uid"], meta["gid"])
            os.fchmod(fd, stat.S_IMODE(meta["mode"]))
            os.utime(fd, ns=(record["atime_ns"], meta["mtime_ns"]))
        os.fsync(fd)
    finally:
        os.close(fd)


def verify_backup(path: Path, record: dict) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        meta = record["stat"]
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                (stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid,
                 info.st_size, info.st_mtime_ns) ==
                (stat.S_IMODE(meta["mode"]), meta["uid"], meta["gid"],
                 meta["size"], meta["mtime_ns"]), "BACKUP_METADATA_MISMATCH")
        with os.fdopen(fd, "rb", closefd=False) as source:
            actual_hash = hashlib.sha256(source.read(MAX_FILE_BYTES + 1)).hexdigest()
        require(actual_hash == record["sha256"], "BACKUP_HASH_MISMATCH")
        os.utime(fd, ns=(record["atime_ns"], meta["mtime_ns"]))
        os.fsync(fd)
    finally:
        os.close(fd)


def quarantine(expected_digest: str, progress: dict) -> dict:
    require(re.fullmatch(r"[0-9a-f]{64}", expected_digest) is not None,
            "EXACT_INVENTORY_SHA256_REQUIRED")
    original = snapshot()
    require(original["inventory_sha256"] == expected_digest, "INVENTORY_CHANGED")
    real_directory(BACKUP_PARENT)
    backup = Path(tempfile.mkdtemp(prefix="mezan-erp-source-bytecode-copy.",
                                   dir=BACKUP_PARENT))
    os.chmod(backup, 0o700)
    progress["backup_directory"] = str(backup)
    backup_cache = backup / CACHE_RELATIVE
    backup_cache.parent.mkdir(mode=0o700)
    backup_cache.mkdir(mode=0o700)
    for record in original["files"]:
        write_exclusive(backup_cache / record["name"], record["data"], record)
    manifest = {"schema": "mezan-generated-bytecode-private-backup-v1",
                "inventory_sha256": expected_digest,
                "identity": original["identity"],
                "directory_atime_ns": original["directory_atime_ns"],
                "files": [{key: value for key, value in record.items() if key != "data"}
                          for record in original["files"]]}
    manifest_data = canonical(manifest) + b"\n"
    write_exclusive(backup / "manifest.json", manifest_data)
    for record in original["files"]:
        verify_backup(backup_cache / record["name"], record)
    require((backup / "manifest.json").read_bytes() == manifest_data,
            "BACKUP_MANIFEST_MISMATCH")
    for directory in (backup_cache, backup_cache.parent, backup, BACKUP_PARENT):
        fsync_directory(directory)
    progress["backup_verified"] = True
    progress["backup_manifest_sha256"] = hashlib.sha256(manifest_data).hexdigest()

    # Every backup is verified and durable before any source unlink occurs.
    verify_repository()
    require(not os.path.lexists(APP / ".git/mezan-production-release.lock"),
            "RELEASE_LEASE_DIRECTORY_PRESENT")
    require(snapshot()["identity"] == original["identity"],
            "SOURCE_CHANGED_AFTER_BACKUP")
    backend = APP / "backend"
    backend_info = real_directory(backend)
    backend_fd = os.open(backend, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    cache_fd = os.open("__pycache__", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                       dir_fd=backend_fd)
    try:
        require(fingerprint(os.fstat(backend_fd)) == fingerprint(backend_info),
                "BACKEND_DIRECTORY_CHANGED")
        original_dir = original["identity"]["directory"]
        require(fingerprint(os.fstat(cache_fd)) == original_dir,
                "CACHE_DIRECTORY_CHANGED")
        remaining = {item["name"]: item for item in original["files"]}
        for record in original["files"]:
            require(sorted(os.listdir(cache_fd)) == sorted(remaining),
                    "CACHE_MEMBERSHIP_CHANGED_BEFORE_DELETE")
            for name, expected in remaining.items():
                require(member_identity(read_member(cache_fd, name)) ==
                        member_identity(expected), "CACHE_CHANGED_BEFORE_DELETE")
            path_info = os.stat("__pycache__", dir_fd=backend_fd,
                                follow_symlinks=False)
            require((path_info.st_dev, path_info.st_ino) ==
                    (original_dir["dev"], original_dir["ino"]),
                    "CACHE_DIRECTORY_PATH_CHANGED")
            os.unlink(record["name"], dir_fd=cache_fd)
            progress["source_files_removed"].append(record["relative_path"])
            os.fsync(cache_fd)
            del remaining[record["name"]]
        require(not os.listdir(cache_fd), "CACHE_NOT_EMPTY_AFTER_REMOVAL")
        path_info = os.stat("__pycache__", dir_fd=backend_fd, follow_symlinks=False)
        require((path_info.st_dev, path_info.st_ino) ==
                (original_dir["dev"], original_dir["ino"]),
                "CACHE_DIRECTORY_PATH_CHANGED")
        os.rmdir("__pycache__", dir_fd=backend_fd)
        os.fsync(backend_fd)
        progress["empty_cache_directory_removed"] = True
    finally:
        os.close(cache_fd)
        os.close(backend_fd)
    verify_repository()
    return {"status": "complete", "inventory_sha256": expected_digest, **progress}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("inventory", "quarantine"))
    parser.add_argument("--expected-inventory-sha256")
    args = parser.parse_args()
    progress = {"backup_directory": None, "backup_verified": False,
                "source_files_removed": [], "empty_cache_directory_removed": False,
                "build_invoked": False, "lease_created": False,
                "published": False, "source_flags_changed": False}
    try:
        with inactive_release_context():
            if args.action == "inventory":
                require(args.expected_inventory_sha256 is None,
                        "INVENTORY_DOES_NOT_ACCEPT_EXPECTED_DIGEST")
                result = snapshot()
                output = {"status": "inventory_only",
                          "inventory_sha256": result["inventory_sha256"],
                          "identity": result["identity"], **progress}
            else:
                output = quarantine(args.expected_inventory_sha256 or "", progress)
        print(json.dumps(output, sort_keys=True))
        return 0
    except (Refused, OSError, subprocess.SubprocessError, ValueError) as exc:
        reason = (str(exc) if isinstance(exc, Refused) else
                  f"{type(exc).__name__}:{getattr(exc, 'errno', 'unavailable')}")
        print(json.dumps({"status": "refused", "reason": reason, **progress},
                         sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
