"""Copy-only custody of one fixed old leaf. Inert unless --archive; never frees space."""
import argparse
import base64
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

APP = Path("/app")
LEGACY = APP / ".release-preserved/AMASI-AI-MANAGEMENT-20261226-root-M8fc7"
SOURCE = LEGACY / "frontend/node_modules/date-fns"
MAIN = APP / "frontend/node_modules/date-fns"
J = "0c42a172cc85eda26e1781b50dbaebfd19d5176d"
PROD = "hotfix/prod-snap-meta-final"
MAX_BYTES, MAX_ENTRIES, MAX_ARCHIVE, MAX_META = 64 << 20, 8192, 96 << 20, 8 << 20
UID, APP_DEV, TMP_DEV = 0, 66347, 66305
PINS = {
    APP / "scripts/production_release_guard.py": (68995, "4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a"),
    APP / "backend/frontend_build_identity.py": (27060, "7896dfa2c9b4fea8c426b47c5b75e331380c0a4a3f947028aa4f5afa101f9d87"),
    APP / "backend/release_protocol_v5.py": (61486, "54ace456e6b04f825e5d0582962d754c115d6c8cd0d00e65c87e76a32b9cbd69"),
    LEGACY / "PRESERVATION.json": (1512, "9cf8b0e2169105d26f9b9fed966dd722ae7b36daa97501505496019b6cb43841"),
    LEGACY / "PREPARED-SUMMARY.json": (1604, "c79ec1369011409158f94295eb86e21243961e82a05c09704d2cc30ba1ca1bb2"),
    LEGACY / "REHEARSAL-RESULT.json": (2791, "d35865e551a8c93126e7376d3da8d213f93b24f106d612d4ac7084e6be88983b"),
    LEGACY / "abort-M8fc7.json": (324, "63ee87053f32cd7d326a280e3e03af4efe191a3704c723c508e5b3056f8b156c"),
    LEGACY / "post-abort-M8fc7-status.json": (75, "98fc317aa20de09ae39c1cf1c59f0a06491a85b2f812a859d6f6640966f1a1f4"),
}


def need(condition, message):
    if not condition:
        raise RuntimeError(message)


def encode(value):
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def identity(value):
    return [value.st_dev, value.st_ino, value.st_uid, value.st_gid, value.st_mode,
            value.st_nlink, value.st_size, value.st_mtime_ns, value.st_ctime_ns]


def directory_sync(fd):
    os.fsync(fd)


def directory_open(path):
    """Anchor every absolute component; never resolve through a symlink."""
    need(path.is_absolute() and ".." not in path.parts, "unsafe absolute path")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NOATIME
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
            need(os.fstat(fd).st_uid == UID, "non-owner ancestor")
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def opened_file(root_fd, relative):
    parts = PurePosixPath(relative).parts
    need(parts and not PurePosixPath(relative).is_absolute() and "\\" not in relative
         and all(part not in {".", ".."} for part in parts), "unsafe relative file")
    fd = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NOATIME, dir_fd=fd)
            os.close(fd)
            fd = child
        raw = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NOATIME, dir_fd=fd)
        with os.fdopen(raw, "rb") as stream:
            yield stream
    finally:
        os.close(fd)


def validate_stat(info, device, file=False, label="entry"):
    need(info.st_uid == UID and info.st_dev == device, label + ": UID or device drift")
    need(not info.st_mode & 0o7000, label + ": privileged mode refused")
    need(stat.S_ISREG(info.st_mode) if file else stat.S_ISDIR(info.st_mode), label + ": link or special type refused")
    if file:
        need(info.st_nlink == 1, label + ": non-exclusive regular-file link count")


def hash_opened(stream, expected):
    need(identity(os.fstat(stream.fileno())) == expected, "file changed before read")
    total, hasher = 0, hashlib.sha256()
    for chunk in iter(lambda: stream.read(1 << 20), b""):
        total += len(chunk)
        need(total <= MAX_BYTES and total <= expected[6], "file byte bound exceeded")
        hasher.update(chunk)
    need(total == expected[6] and identity(os.fstat(stream.fileno())) == expected, "file changed during read")
    return hasher.hexdigest()


def inventory(root, hash_files):
    rows, logical, discovered = [], 0, 1
    root_fd = directory_open(root)
    try:
        def visit(fd, relative):
            nonlocal logical, discovered
            before = os.fstat(fd)
            validate_stat(before, APP_DEV, label=str(root / relative))
            need(len(rows) < MAX_ENTRIES, "entry cap; no partial inventory accepted")
            rows.append({"path": relative, "type": "dir", "stat": identity(before), "allocated": before.st_blocks * 512})
            children = []
            with os.scandir(fd) as listing:
                for entry in listing:
                    discovered += 1
                    need(discovered <= MAX_ENTRIES, "entry cap before sorting; no partial inventory")
                    children.append(entry)
            for entry in sorted(children, key=lambda item: item.name):
                name = entry.name
                need(name not in {".", ".."} and "\\" not in name and len(name.encode()) <= 255, "unsafe name")
                path = relative + "/" + name if relative else name
                need(len(path.encode()) <= 1024 and len(PurePosixPath(path).parts) <= 32, "path bound")
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NOATIME, dir_fd=fd)
                    try:
                        need(identity(os.fstat(child)) == identity(info), "directory replacement")
                        visit(child, path)
                    finally:
                        os.close(child)
                else:
                    validate_stat(info, APP_DEV, file=True, label=str(root / path))
                    need(len(rows) < MAX_ENTRIES, "entry cap")
                    logical += info.st_size
                    need(logical <= MAX_BYTES, "64MiB source cap")
                    row = {"path": path, "type": "file", "stat": identity(info), "allocated": info.st_blocks * 512}
                    if hash_files:
                        with opened_file(root_fd, path) as stream:
                            row["sha256"] = hash_opened(stream, row["stat"])
                    rows.append(row)
            need(identity(os.fstat(fd)) == identity(before), "directory changed during inventory")
        visit(root_fd, "")
        need(logical > 0, "empty leaf refused")
        need(len({tuple(row["stat"][:2]) for row in rows}) == len(rows), "duplicate inode within leaf")
        return rows
    finally:
        os.close(root_fd)


def no_alias(source, current):
    source_ids = {tuple(row["stat"][:2]) for row in source}
    need(not source_ids.intersection(tuple(row["stat"][:2]) for row in current), "old/current Main inode alias")


def pinned_file(path, pin):
    fd = directory_open(path.parent)
    try:
        with opened_file(fd, path.name) as stream:
            info = os.fstat(stream.fileno())
            validate_stat(info, APP_DEV, file=True, label=str(path))
            need(info.st_size == pin[0], "pinned file size changed")
            data = stream.read(pin[0] + 1)
            need(len(data) == pin[0] and digest(data) == pin[1], "pinned file hash changed")
            need(identity(os.fstat(stream.fileno())) == identity(info), "pinned file changed during read")
            return data
    finally:
        os.close(fd)


def command(argv, records):
    row = {"argv": argv, "started_ns": time.time_ns()}
    try:
        result = subprocess.run(argv, cwd=APP, capture_output=True, timeout=30, check=False)
        row.update(exit=result.returncode, stdout=result.stdout, stderr=result.stderr)
    except BaseException as error:
        row.update(exception=type(error).__name__, message=str(error), stdout=getattr(error, "stdout", None), stderr=getattr(error, "stderr", None))
        raise
    finally:
        for key in ("stdout", "stderr"):
            value = row.get(key)
            row[key] = ({"bytes": len(value), "sha256": digest(value), "base64": base64.b64encode(value[:16384]).decode(), "truncated": len(value) > 16384}
                        if isinstance(value, bytes) else {"unavailable": True})
        row["ended_ns"] = time.time_ns()
        records.append(row)
    need(result.returncode == 0, "original command refused; raw records retained")
    return result.stdout


def gates(expected, records):
    need(expected == J and sys.platform.startswith("linux") and os.geteuid() == UID, "expected J/Linux/UID gate")
    need(all(hasattr(os, key) for key in ("O_DIRECTORY", "O_NOFOLLOW", "O_NOATIME")), "required POSIX flags absent")
    app, tmp = directory_open(APP), directory_open(Path("/tmp"))
    try:
        need(os.fstat(app).st_dev == APP_DEV and os.fstat(tmp).st_dev == TMP_DEV and APP_DEV != TMP_DEV, "filesystem identity changed")
    finally:
        os.close(app)
        os.close(tmp)
    values = {path: pinned_file(path, pin) for path, pin in PINS.items()}
    status = json.loads(command([sys.executable, "-B", "scripts/production_release_guard.py", "status"], records))
    need(status.get("active") is False, "active original lease")
    incomplete = status.get("incomplete_lease_directory")
    need(incomplete is None or incomplete is False, "incomplete_lease_directory refused")
    git = lambda *args: command(["git", "--no-optional-locks", *args], records).decode().strip()
    need(git("branch", "--show-current") == PROD and git("rev-parse", "HEAD") == J, "Main branch/head drift")
    need(git("status", "--porcelain=v1", "--untracked-files=no") == "", "tracked Source dirty")
    need(git("ls-remote", "--exit-code", "origin", "refs/heads/" + PROD).split() == [J, "refs/heads/" + PROD], "fresh origin drift")
    need(git("ls-files", "--", str(SOURCE.relative_to(APP)), str(MAIN.relative_to(APP))) == "", "leaf is tracked Source")
    old = json.loads(values[LEGACY / "PRESERVATION.json"])
    aborted = json.loads(values[LEGACY / "abort-M8fc7.json"])
    need(old["preservation_root"] == str(LEGACY) and "frontend/node_modules" in old["atomic_renames"], "legacy provenance mismatch")
    need(old["before_and_after_inode_mode_equal"] is True and old["original_files_deleted"] is False and old["tracked_source_changed"] is False, "legacy preservation refused")
    need(aborted["aborted"] is True and aborted["deployment_git_sha"] == old["HEAD"] and json.loads(values[LEGACY / "post-abort-M8fc7-status.json"])["active"] is False, "historical abort binding refused")


class LimitedWriter:
    def __init__(self, stream):
        self.stream, self.total, self.hasher = stream, 0, hashlib.sha256()

    def write(self, data):
        need(self.total + len(data) <= MAX_ARCHIVE, "archive output cap")
        result = self.stream.write(data)
        need(result == len(data), "short archive write")
        self.total += result
        self.hasher.update(data)
        return result


class HashedReader:
    def __init__(self, stream):
        self.stream, self.hasher, self.total = stream, hashlib.sha256(), 0

    def read(self, count):
        need(0 <= count <= 1 << 20, "unbounded source read refused")
        data = self.stream.read(count)
        self.hasher.update(data)
        self.total += len(data)
        need(self.total <= MAX_BYTES, "stream source cap")
        return data


def tar_name(row):
    path = PurePosixPath(row["path"])
    need(not path.is_absolute() and ".." not in path.parts and "\\" not in row["path"], "unsafe TAR relative path")
    return "date-fns" + ("/" + row["path"] if row["path"] else "")


def make_archive(path, rows, opener):
    need(len(rows) <= MAX_ENTRIES and sum(row["stat"][6] for row in rows if row["type"] == "file") <= MAX_BYTES, "archive cohort bound")
    with path.open("xb") as output:
        os.fchmod(output.fileno(), 0o600)
        writer = LimitedWriter(output)
        with tarfile.open(fileobj=writer, mode="w|", format=tarfile.PAX_FORMAT) as archive:
            for row in rows:
                info = tarfile.TarInfo(tar_name(row))
                stamp = row["stat"]
                info.uid, info.gid, info.mode = stamp[2], stamp[3], stat.S_IMODE(stamp[4])
                info.mtime = stamp[7] // 10**9
                info.pax_headers = {"mtime": str(info.mtime) + "." + str(stamp[7] % 10**9).zfill(9)}
                if row["type"] == "dir":
                    info.type, info.size = tarfile.DIRTYPE, 0
                    archive.addfile(info)
                else:
                    info.size = stamp[6]
                    with opener(row["path"]) as source:
                        need(identity(os.fstat(source.fileno())) == stamp, "source replaced before archive")
                        reader = HashedReader(source)
                        archive.addfile(info, reader)
                        need(reader.total == stamp[6] and reader.hasher.hexdigest() == row["sha256"], "source body changed while archiving")
                        need(identity(os.fstat(source.fileno())) == stamp, "source stat changed while archiving")
        output.flush()
        os.fsync(output.fileno())
        return {"bytes": writer.total, "sha256": writer.hasher.hexdigest(), "stat": identity(os.fstat(output.fileno()))}


def verify_archive(path, rows, written=None):
    need(len(rows) <= MAX_ENTRIES, "archive entry verification cap")
    expected, seen = {tar_name(row): row for row in rows}, set()
    observed = path.lstat()
    need(stat.S_ISREG(observed.st_mode) and observed.st_nlink == 1, "archive link or special type")
    need(observed.st_size <= MAX_ARCHIVE and len(expected) <= MAX_ENTRIES, "archive verification cap")
    if written is not None:
        need(identity(observed) == written["stat"], "archive replaced before verification")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    with os.fdopen(fd, "rb") as source, tarfile.open(fileobj=source, mode="r|") as archive:
        need(identity(os.fstat(source.fileno())) == identity(observed), "archive open identity changed")
        for member in archive:
            need(member.name in expected and member.name not in seen, "unexpected or duplicate TAR member")
            seen.add(member.name)
            row, stamp = expected[member.name], expected[member.name]["stat"]
            need(member.isdir() if row["type"] == "dir" else member.isreg(), "TAR link/special/type mismatch")
            need((member.uid, member.gid, member.mode) == (stamp[2], stamp[3], stat.S_IMODE(stamp[4])), "TAR ownership/mode mismatch")
            need(member.pax_headers.get("mtime") == str(stamp[7] // 10**9) + "." + str(stamp[7] % 10**9).zfill(9), "TAR mtime mismatch")
            need(member.size == (stamp[6] if row["type"] == "file" else 0), "TAR size mismatch")
            if row["type"] == "file":
                total, hasher = 0, hashlib.sha256()
                with archive.extractfile(member) as stream:
                    for chunk in iter(lambda: stream.read(1 << 20), b""):
                        total += len(chunk)
                        need(total <= stamp[6], "TAR body cap")
                        hasher.update(chunk)
                need(total == stamp[6] and hasher.hexdigest() == row["sha256"], "TAR body mismatch")
        need(identity(os.fstat(source.fileno())) == identity(observed), "archive changed while validating")
    need(seen == set(expected), "missing TAR members")


def write_json(root, name, value):
    data = encode(value)
    need(len(data) <= MAX_META, "metadata cap")
    with (root / name).open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    fd = directory_open(root)
    try:
        directory_sync(fd)
    finally:
        os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", action="store_true")
    parser.add_argument("--expected-j")
    args = parser.parse_args(argv)
    if not args.archive:
        print(json.dumps({"state": "INERT_ARCHIVE_ONLY_PLAN", "source": str(SOURCE), "not_current_Main": str(MAIN), "J": J,
            "limits": [MAX_BYTES, MAX_ENTRIES], "source_changes_space_freed": 0, "D_download_required_before_any_separate_relocation_decision": True}))
        return 0
    records, out, phase = [], None, "fresh_original_gates"
    try:
        gates(args.expected_j, records)
        phase = "full_source_and_Main_alias_inventory"
        before, current = inventory(SOURCE, True), inventory(MAIN, False)
        no_alias(before, current)
        tmp = os.statvfs("/tmp")
        need(tmp.f_bavail * tmp.f_frsize >= MAX_ARCHIVE + MAX_META * 2, "independent tmp capacity refused")
        out = Path(tempfile.mkdtemp(prefix="amasi-old-date-fns-archive-", dir="/tmp"))
        parent_fd = directory_open(Path("/tmp"))
        try:
            directory_sync(parent_fd)
        finally:
            os.close(parent_fd)
        print(json.dumps({"state": "ARCHIVE_STARTED_NOT_COMPLETE_NOT_RELOCATED", "output_root": str(out)}), flush=True)
        write_json(out, "START.json", {"phase": phase, "source": str(SOURCE), "Main": str(MAIN), "J": J, "records": records})
        write_json(out, "SOURCE-MANIFEST.json", {"source": str(SOURCE), "entries": before, "Source_unchanged_Main_not_archived": True})
        phase = "bounded_copy"
        source_fd = directory_open(SOURCE)
        try:
            written = make_archive(out / "date-fns.tar", before, lambda relative: opened_file(source_fd, relative))
        finally:
            os.close(source_fd)
        output_fd = directory_open(out)
        try:
            directory_sync(output_fd)
        finally:
            os.close(output_fd)
        phase = "full_roundtrip_source_recheck"
        verify_archive(out / "date-fns.tar", before, written)
        after, current_after = inventory(SOURCE, True), inventory(MAIN, False)
        need(before == after and current == current_after, "Source or Main cohort changed")
        no_alias(after, current_after)
        gates(args.expected_j, records)
        archive = out / "date-fns.tar"
        hasher = hashlib.sha256()
        archive_fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(archive_fd, "rb") as stream:
            need(identity(os.fstat(stream.fileno())) == written["stat"], "archive replaced before final hash")
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                hasher.update(chunk)
            need(identity(os.fstat(stream.fileno())) == written["stat"] and hasher.hexdigest() == written["sha256"], "archive final bytes changed")
        write_json(out, "GATE-RECORDS.json", records)
        result = {"state": "ARCHIVE_CREATED_NOT_RELOCATED_NOT_RELEASE_ACCEPTANCE", "archive": {"path": str(archive), "bytes": archive.stat().st_size, "sha256": hasher.hexdigest()},
            "entries": len(before), "logical_bytes": sum(row["stat"][6] for row in before if row["type"] == "file"),
            "observed_exclusive_file_allocated_bytes": sum(row["allocated"] for row in before if row["type"] == "file"),
            "reclaimable_space": "NOT_PROVEN; allocation observation only, no deletion/relocation authority", "source_changes": 0, "space_freed": 0,
            "Source_hash_stat_and_Main_stat_roundtrip": True, "writers_excluded_or_no_in_use": "NOT_PROVEN", "durable_D_download_verified": False}
        write_json(out, "RESULT.json", result)
        print(json.dumps(result))
        return 0
    except BaseException as error:
        refusal = {"state": "ARCHIVE_INCOMPLETE_OR_REFUSED_NO_SOURCE_CHANGES", "phase": phase, "output_root": str(out) if out else None,
                   "exception": type(error).__name__, "message": str(error)[:2048], "records": records, "no_cleanup_or_retry": True}
        if out is not None:
            try:
                write_json(out, "FAILURE.json", refusal)
            except BaseException as storage:
                refusal["failure_receipt_storage_error"] = type(storage).__name__
        print(encode(refusal).decode(), file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    if sys.flags.optimize or not sys.dont_write_bytecode:
        raise RuntimeError("Use unoptimized Python with -B; no environment clearing")
    raise SystemExit(main())
