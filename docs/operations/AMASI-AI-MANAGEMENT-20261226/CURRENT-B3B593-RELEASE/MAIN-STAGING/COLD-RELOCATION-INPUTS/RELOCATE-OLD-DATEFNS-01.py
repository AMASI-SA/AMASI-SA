"""One separately authorized old-cache relocation. Default inert; not release work."""
import argparse
import base64
import ctypes
import errno
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import stat
import sys
import tarfile
import tempfile
import time

SOURCE = Path("/app/.release-preserved/AMASI-AI-MANAGEMENT-20261226-root-M8fc7/frontend/node_modules/date-fns")
MAIN = Path("/app/frontend/node_modules/date-fns")
BASE = Path("/app/.release-preserved")
J = "0c42a172cc85eda26e1781b50dbaebfd19d5176d"
COMMON_SHA = "8447747ccb95acb6bb73108f81aab98df5c38b340c4d83e82a14655280303e69"
MANIFEST_PIN = (1901705, "65b3db04c2f9547ebb46cdaf1484288479cbc07195406e003681da1b9223d63d")
TAR_PIN = (20561920, "f7ba510bb516f77a9e4b329af9b189d7b4ebe7e258bc3cf321dc6d4943fa96bd")
NATIVE_TAR = Path("/app/.release-preserved/AMASI-AI-MANAGEMENT-20261226-root-B3B-NATIVE-RECOVERY-RUN-88c00530e42f4628959368b80f959d0c/mirrors/native/generated-package-inputs.tar.gz")
NATIVE_PIN = (4108716, "0e9eb2d8f7fcffae4f71f5b060a0a666b1b64d379d39093d44f0120c9a865f9c")
MAX_META, MAX_JOURNAL, OP_FLOOR = 8 << 20, 8 << 20, 4 << 20


def need(value, message):
    if not value:
        raise RuntimeError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def packed(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def load_common():
    path = Path(__file__).with_name("ARCHIVE-COMMON-02.py")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        need(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1 and info.st_size <= 65536, "companion type/owner/link/bound")
        data = stream.read(65537)
        need(sha(data) == COMMON_SHA, "frozen archive companion changed")
    spec = importlib.util.spec_from_file_location("reviewed_archive02_operations", path)
    module = importlib.util.module_from_spec(spec)
    exec(compile(data, str(path), "exec"), module.__dict__)  # Execute the verified bytes, not a reopened path; never its CLI.
    return module


def file_pin(A, path, expected):
    parent = A.directory_open(path.parent)
    try:
        with A.opened_file(parent, path.name) as stream:
            stamp = os.fstat(stream.fileno())
            need(stat.S_ISREG(stamp.st_mode) and stamp.st_uid == 0 and stamp.st_nlink == 1, "input type/owner/link")
            need(stamp.st_size == expected[0], "input size changed")
            data = stream.read(expected[0] + 1)
            need(len(data) == expected[0] and sha(data) == expected[1], "input hash changed")
            need(A.identity(os.fstat(stream.fileno())) == A.identity(stamp), "input changed while reading")
            return data
    finally:
        os.close(parent)


def parent_fd(A, root_fd, relative, expected=None):
    parts = PurePosixPath(relative).parts
    need(parts and not PurePosixPath(relative).is_absolute() and ".." not in parts and "\\" not in relative, "unsafe relative entry")
    fd, walked = os.dup(root_fd), ""
    try:
        for part in parts[:-1]:
            walked = walked + "/" + part if walked else part
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NOATIME, dir_fd=fd)
            os.close(fd)
            fd = child
            if expected is not None:
                need(A.identity(os.fstat(fd))[:5] == expected[walked]["stat"][:5], "parent inode/owner/mode drift")
        return fd, parts[-1]
    except BaseException:
        os.close(fd)
        raise


def empty_xattrs(fd):
    need(hasattr(os, "listxattr"), "xattr/ACL inspection unsupported")
    need(os.listxattr(fd) == [], "unarchived xattr/ACL/security metadata; do not remove")


def check_attrs(A, root, rows):
    root_fd = A.directory_open(root)
    try:
        for row in rows:
            if row["type"] == "dir":
                fd = A.directory_open(root / row["path"])
                try:
                    need(A.identity(os.fstat(fd))[:5] == row["stat"][:5], "directory replaced before metadata check")
                    empty_xattrs(fd)
                finally:
                    os.close(fd)
            else:
                with A.opened_file(root_fd, row["path"]) as stream:
                    need(A.identity(os.fstat(stream.fileno())) == row["stat"], "file drift before metadata check")
                    empty_xattrs(stream.fileno())
    finally:
        os.close(root_fd)


def restore_verified(A, tar_path, rows, destination):
    """Fresh no-overwrite tree only. Original inode/dev/ctime are NOT restored."""
    need(len(rows) <= 8192 and sum(row["stat"][6] for row in rows if row["type"] == "file") <= 64 << 20, "restore bounds")
    expected = {A.tar_name(row): row for row in rows}
    need(len(expected) == len(rows), "duplicate manifest path")
    parent = A.directory_open(destination.parent)
    try:
        os.mkdir(destination.name, 0o700, dir_fd=parent)
        os.fsync(parent)
    finally:
        os.close(parent)
    root_fd, seen = A.directory_open(destination), set()
    try:
        tar_fd = os.open(tar_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(tar_fd, "rb") as source, tarfile.open(fileobj=source, mode="r|") as archive:
            for member in archive:
                need(member.name in expected and member.name not in seen, "unexpected restore TAR member")
                seen.add(member.name)
                row, stamp = expected[member.name], expected[member.name]["stat"]
                need(member.isdir() if row["type"] == "dir" else member.isreg(), "restore link/type refused")
                need((member.uid, member.gid, member.mode) == (stamp[2], stamp[3], stat.S_IMODE(stamp[4])), "restore metadata mismatch")
                need(member.pax_headers.get("mtime") == str(stamp[7] // 10**9) + "." + str(stamp[7] % 10**9).zfill(9), "restore mtime mismatch")
                if row["path"] == "":
                    continue
                fd, name = parent_fd(A, root_fd, row["path"])
                try:
                    if row["type"] == "dir":
                        os.mkdir(name, 0o700, dir_fd=fd)
                    else:
                        need(member.size == stamp[6], "restore byte count")
                        target = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
                        try:
                            total, hasher = 0, hashlib.sha256()
                            with archive.extractfile(member) as payload:
                                for chunk in iter(lambda: payload.read(1 << 20), b""):
                                    total += len(chunk)
                                    need(total <= stamp[6], "restore payload exceeded")
                                    hasher.update(chunk)
                                    view = memoryview(chunk)
                                    while view:
                                        written = os.write(target, view)
                                        need(written > 0, "short restore write")
                                        view = view[written:]
                            need(total == stamp[6] and hasher.hexdigest() == row["sha256"], "restore body mismatch")
                            os.fchown(target, stamp[2], stamp[3])
                            os.fchmod(target, stat.S_IMODE(stamp[4]))
                            os.utime(target, ns=(stamp[7], stamp[7]))
                            os.fsync(target)
                            empty_xattrs(target)
                        finally:
                            os.close(target)
                    os.fsync(fd)
                finally:
                    os.close(fd)
        need(seen == set(expected), "restore incomplete")
        for row in reversed(rows):
            if row["type"] == "dir":
                fd = A.directory_open(destination / row["path"])
                try:
                    stamp = row["stat"]
                    os.fchown(fd, stamp[2], stamp[3])
                    os.fchmod(fd, stat.S_IMODE(stamp[4]))
                    os.utime(fd, ns=(stamp[7], stamp[7]))
                    empty_xattrs(fd)
                    os.fsync(fd)
                finally:
                    os.close(fd)
    finally:
        os.close(root_fd)
    verify_copy(A, destination, rows)


def verify_copy(A, root, rows):
    expected = {row["path"]: row for row in rows}
    children = {row["path"]: set() for row in rows if row["type"] == "dir"}
    for row in rows:
        if row["path"]:
            parent = str(PurePosixPath(row["path"]).parent)
            children["" if parent == "." else parent].add(PurePosixPath(row["path"]).name)
    root_fd = A.directory_open(root)
    try:
        device = os.fstat(root_fd).st_dev
        for relative, row in expected.items():
            stamp = row["stat"]
            if row["type"] == "dir":
                fd = A.directory_open(root / relative)
                try:
                    info = os.fstat(fd)
                    need(set(os.listdir(fd)) == children[relative], "copy extra/missing entry")
                    need(stat.S_ISDIR(info.st_mode), "copy directory type")
                    empty_xattrs(fd)
                finally:
                    os.close(fd)
            else:
                with A.opened_file(root_fd, relative) as stream:
                    info = os.fstat(stream.fileno())
                    need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == stamp[6], "copy file type/link/size")
                    empty_xattrs(stream.fileno())
                    need(A.hash_opened(stream, A.identity(info)) == row["sha256"], "copy body mismatch")
            need(info.st_dev == device and [info.st_uid, info.st_gid, info.st_mode, info.st_mtime_ns] == [stamp[2], stamp[3], stamp[4], stamp[7]], "copy standard metadata mismatch")
    finally:
        os.close(root_fd)


def rename_noreplace(old_fd, old_name, new_fd, new_name, progress=None):
    need(os.fstat(old_fd).st_dev == os.fstat(new_fd).st_dev, "rename requires same device")
    libc = ctypes.CDLL(None, use_errno=True)
    function = libc.renameat2
    function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    function.restype = ctypes.c_int
    if function(old_fd, os.fsencode(old_name), new_fd, os.fsencode(new_name), 1) != 0:
        value = ctypes.get_errno()
        raise OSError(value, os.strerror(value))
    if progress is not None:
        progress["renamed"] = True  # A later fsync error cannot masquerade as no namespace mutation.
        value = os.stat(new_name, dir_fd=new_fd, follow_symlinks=False)
        progress["new_identity"] = [value.st_dev, value.st_ino, value.st_uid, value.st_gid, value.st_mode,
                                    value.st_nlink, value.st_size, value.st_mtime_ns, value.st_ctime_ns]
    os.fsync(old_fd)
    os.fsync(new_fd)


def return_if_untouched(A, quarantine, original_parent_fd, original_name, captured_identity, progress, original_parent_path=None, removal_started=False):
    need(not removal_started and progress.get("removed") == 0 and captured_identity is not None, "partial/unknown quarantine must not auto-return")
    original_absent(A, original_parent_fd, original_name, original_parent_path)
    parent = A.directory_open(quarantine.parent)
    try:
        need(A.identity(os.stat(quarantine.name, dir_fd=parent, follow_symlinks=False)) == captured_identity, "unexpected quarantine changed; retain instead of returning")
        rename_noreplace(parent, quarantine.name, original_parent_fd, original_name)
    finally:
        os.close(parent)


def same_detached(A, actual, original):
    need(len(actual) == len(original), "detached cohort length changed")
    for row, baseline in zip(actual, original):
        copied = dict(row)
        if row["path"] == "":
            copied["stat"] = row["stat"][:-1] + [baseline["stat"][-1]]  # Rename may change root ctime only.
        need(copied == baseline, "unexpected detached identity/body; no deletion allowed")


def absent_at(fd, name):
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
        return False
    except FileNotFoundError:
        return True


def original_absent(A, held_parent, name, parent_path=None):
    if parent_path is not None:
        actual = A.directory_open(parent_path)
        try:
            need(A.identity(os.fstat(actual))[:5] == A.identity(os.fstat(held_parent))[:5], "original parent identity changed")
            need(absent_at(actual, name), "original name reappeared; never follow or touch it")
        finally:
            os.close(actual)
    need(absent_at(held_parent, name), "original name reappeared; never touch it")


def process_references(prefixes):
    seen, references = [], []
    pids = sorted(path for path in Path("/proc").iterdir() if path.name.isdigit())
    need(len(pids) <= 512, "process observation cap")
    for path in pids:
        try:
            if path.stat().st_uid != 0:
                continue
            cmd = (path / "cmdline").read_bytes()
            need(len(cmd) <= 65536, "command line observation cap")
            cwd, exe = os.readlink(path / "cwd"), os.readlink(path / "exe")
        except FileNotFoundError:
            continue  # Process exited during bounded observation; not proof of global settlement.
        values = [cmd.decode(errors="replace"), cwd, exe]
        if any(prefix in value for prefix in prefixes for value in values):
            references.append(int(path.name))
        seen.append({"pid": int(path.name), "cmd_sha256": sha(cmd), "cwd_sha256": sha(cwd.encode()), "exe_sha256": sha(exe.encode())})
    need(not references, "current legacy/quarantine process reference observed")
    return {"samples": seen, "references": references, "global_or_future_writer_exclusion": False}


def delete_lines(rows):
    ordered = [row for row in rows if row["type"] == "file"] + sorted([row for row in rows if row["type"] == "dir"], key=lambda row: len(PurePosixPath(row["path"]).parts), reverse=True)
    return [(row, {"path": row["path"], "type": row["type"], "expected_inode": row["stat"][:2]}) for row in ordered]


def remove_expected(A, quarantine, rows, original_parent_fd, original_name, journal, progress, original_parent_path=None):
    """Only already-verified detached tree. No following the original name back."""
    expected = {row["path"]: row for row in rows}
    need(progress.get("removed") == 0, "fresh explicit removal progress required")
    root_fd = A.directory_open(quarantine)
    try:
        need(A.identity(os.fstat(root_fd))[:5] == expected[""]["stat"][:5], "quarantine root replaced")
        for row, details in delete_lines(rows):
            original_absent(A, original_parent_fd, original_name, original_parent_path)
            if not row["path"]:
                parent = A.directory_open(quarantine.parent)
                name = quarantine.name
            else:
                parent, name = parent_fd(A, root_fd, row["path"], expected)
            try:
                observed = os.stat(name, dir_fd=parent, follow_symlinks=False)
                if row["type"] == "file":
                    need(A.identity(observed) == row["stat"], "file changed before removal")
                    with A.opened_file(root_fd, row["path"]) as stream:
                        empty_xattrs(stream.fileno())
                        need(A.hash_opened(stream, row["stat"]) == row["sha256"], "file body changed before removal")
                        journal({"phase": "BEFORE_UNLINK", **details})
                        original_absent(A, original_parent_fd, original_name, original_parent_path)
                        need(A.identity(os.stat(name, dir_fd=parent, follow_symlinks=False)) == row["stat"], "name replaced before unlink")
                        os.unlink(name, dir_fd=parent)  # Not an atomic inode-conditional unlink; residual race is explicit.
                        progress["removed"] += 1
                else:
                    need(stat.S_ISDIR(observed.st_mode) and A.identity(observed)[:5] == row["stat"][:5], "directory inode/owner/mode drift")
                    fd = A.directory_open(quarantine / row["path"])
                    try:
                        empty_xattrs(fd)
                        need(os.listdir(fd) == [], "directory not empty; do not delete foreign entries")
                    finally:
                        os.close(fd)
                    journal({"phase": "BEFORE_RMDIR", **details})
                    original_absent(A, original_parent_fd, original_name, original_parent_path)
                    need(A.identity(os.stat(name, dir_fd=parent, follow_symlinks=False))[:5] == row["stat"][:5], "directory replaced before rmdir")
                    os.rmdir(name, dir_fd=parent)
                    progress["removed"] += 1
                os.fsync(parent)
                journal({"phase": "REMOVED", **details})
            finally:
                os.close(parent)
    finally:
        os.close(root_fd)
    return progress["removed"]


class Carrier:
    def __init__(self, A, path, capacity):
        self.A, self.path, self.used = A, path, 0
        self.capacity, self.controls_remaining = capacity, 1 << 20
        parent = A.directory_open(path.parent)
        try:
            os.mkdir(path.name, 0o700, dir_fd=parent)
            os.fsync(parent)
        finally:
            os.close(parent)
        fd = A.directory_open(path)
        try:
            self.log = os.open("JOURNAL.bin", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
            try:
                os.posix_fallocate(self.log, 0, capacity)
                os.fsync(self.log)
            except BaseException:
                os.close(self.log)
                raise
            os.fsync(fd)
        finally:
            os.close(fd)

    def put(self, name, value):
        data = value if isinstance(value, bytes) else packed(value)
        need(len(data) <= MAX_META, "carrier metadata cap")
        if name not in {"ROOT-DECISION.json", "ORIGINAL-MANIFEST.json", "MAIN-BASELINE.json"}:
            need(len(data) <= self.controls_remaining, "reserved carrier control budget")
            self.controls_remaining -= len(data)
        fd = self.A.directory_open(self.path)
        try:
            target = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
            try:
                view = memoryview(data)
                while view:
                    count = os.write(target, view)
                    need(count > 0, "short carrier write")
                    view = view[count:]
                os.fsync(target)
            finally:
                os.close(target)
            os.fsync(fd)
        finally:
            os.close(fd)

    def journal(self, record):
        data = packed(record)
        need(self.used + len(data) <= self.capacity, "preallocated journal bound")
        need(os.pwrite(self.log, data, self.used) == len(data), "short journal write")
        os.fsync(self.log)  # Durable intent before each removal; unused suffix remains zero-filled.
        self.used += len(data)


def validate_decision(value, operator_sha):
    required = {"action", "operator_sha256", "common_sha256", "source_manifest_sha256", "tar_sha256", "expected_J", "D_custody_verified", "D_receipt_sha256", "actual_peer_sha256", "ack_residual_same_UID_writer_race", "publication_authority"}
    need(set(value) == required, "Root decision schema")
    need(value["action"] == "ROOT_APPROVED_ONE_OLD_DATEFNS_RELOCATION_AFTER_D_REVIEW" and value["expected_J"] == J, "Root decision scope")
    need(value["operator_sha256"] == operator_sha and value["common_sha256"] == COMMON_SHA, "Root decision code binding")
    need(value["source_manifest_sha256"] == MANIFEST_PIN[1] and value["tar_sha256"] == TAR_PIN[1], "Root decision backup binding")
    need(value["D_custody_verified"] is True and value["ack_residual_same_UID_writer_race"] is True and value["publication_authority"] is False, "Root preservation acknowledgment")
    for key in ("D_receipt_sha256", "actual_peer_sha256"):
        need(isinstance(value[key], str) and len(value[key]) == 64 and all(char in "0123456789abcdef" for char in value[key]), "Root custody/actual peer receipt required")
    return value


def decision_read(A, args):
    need(isinstance(args.decision_sha, str) and len(args.decision_sha) == 64 and all(char in "0123456789abcdef" for char in args.decision_sha), "exact Root decision hash required")
    size = args.decision.lstat().st_size
    need(size <= 32768, "decision cap before reading")
    raw = file_pin(A, args.decision, (size, args.decision_sha))
    return raw, validate_decision(json.loads(raw), sha(Path(__file__).read_bytes()))


def original_inactive(value):
    need(isinstance(value, dict) and value.get("active") is False, "foreign or active original lease")
    incomplete = value.get("incomplete_lease_directory")
    need(incomplete is None or incomplete is False, "incomplete original lease")


def fresh_gates(A, records):
    A.gates(J, records)
    status_row = next(row for row in reversed(records) if row["argv"][-2:] == ["scripts/production_release_guard.py", "status"])
    need(not status_row["stdout"].get("truncated") and status_row.get("exit") == 0, "original status receipt incomplete")
    original_inactive(json.loads(base64.b64decode(status_row["stdout"]["base64"])))


def require_carrier_space(free, capacity, manifest_bytes, main_bytes, decision_bytes):
    need(0 < capacity <= MAX_JOURNAL and max(manifest_bytes, main_bytes, decision_bytes) <= MAX_META, "carrier budget cap")
    required = capacity + manifest_bytes + main_bytes + decision_bytes + (1 << 20) + OP_FLOOR
    need(free >= required, "app carrier reservation refused; not stager40MiB gate")
    return required


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--relocate", action="store_true")
    parser.add_argument("--decision", type=Path)
    parser.add_argument("--decision-sha")
    parser.add_argument("--backup-root", type=Path)
    args = parser.parse_args(argv)
    if not args.relocate:
        print(json.dumps({"state": "INERT_RELOCATION_PLAN_NOT_AUTHORIZED", "source": str(SOURCE), "J": J,
            "needs": "Verified D backup + Root decision/checkpoint + fresh guards + reviewed Linux fixture", "old_path_after_success": "absent, no compatibility symlink"}))
        return 0
    A, records, carrier, detached, progress = load_common(), [], None, False, {"removed": 0}
    rename_progress, carrier_path = {"renamed": False}, None
    removal_started = False
    original_parent = -1
    phase = "decision_and_original_gates"
    try:
        need(args.decision is not None and args.backup_root is not None, "required Root inputs absent")
        decision_bytes, decision = decision_read(A, args)
        fresh_gates(A, records)
        A.pinned_file(NATIVE_TAR, NATIVE_PIN)
        manifest_raw = file_pin(A, args.backup_root / "SOURCE-MANIFEST.json", MANIFEST_PIN)
        tar_path = args.backup_root / "date-fns.tar"
        file_pin(A, tar_path, TAR_PIN)
        baseline = json.loads(manifest_raw)
        rows = baseline["entries"]
        need(baseline["source"] == str(SOURCE) and len(rows) == 5337, "exact original Source cohort required")
        A.verify_archive(tar_path, rows)
        source, main_before = A.inventory(SOURCE, True), A.inventory(MAIN, False)
        need(source == rows, "Source not exact original archive")
        A.no_alias(source, main_before)
        check_attrs(A, SOURCE, source)
        phase = "verified_private_tmp_copy"
        need(os.statvfs("/tmp").f_bavail * os.statvfs("/tmp").f_frsize >= 96 << 20, "tmp capacity")
        holder = Path(tempfile.mkdtemp(prefix="amasi-date-fns-preserved-", dir="/tmp"))
        fd = A.directory_open(holder.parent)
        os.fsync(fd)
        os.close(fd)
        preserved = holder / "date-fns"
        restore_verified(A, tar_path, rows, preserved)
        main_blob = packed({"scope": "fresh Main stats-only baseline, not original retained rows", "entries": main_before})
        intents = delete_lines(rows)
        capacity = sum(len(packed({"phase": kind, **item})) for row, item in intents for kind in (("BEFORE_UNLINK", "REMOVED") if row["type"] == "file" else ("BEFORE_RMDIR", "REMOVED"))) + 65536
        capacity = (capacity + 4095) // 4096 * 4096
        need(capacity <= MAX_JOURNAL, "journal forecast exceeds cap")
        need(len(main_blob) <= MAX_META, "Main metadata cap")
        app_free = os.statvfs("/app").f_bavail * os.statvfs("/app").f_frsize
        require_carrier_space(app_free, capacity, len(manifest_raw), len(main_blob), len(decision_bytes))
        carrier_path = BASE / ("AMASI-AI-MANAGEMENT-20261226-root-DATEFNS-COLD-" + args.decision_sha[:24])
        carrier = Carrier(A, carrier_path, capacity)
        quarantine = carrier.path / "detached-date-fns"
        carrier.put("ROOT-DECISION.json", decision_bytes)
        carrier.put("ORIGINAL-MANIFEST.json", manifest_raw)
        carrier.put("MAIN-BASELINE.json", main_blob)
        carrier.put("RESTORE-LOCATOR.json", {"original_source": str(SOURCE), "quarantine": str(quarantine), "preserved_tmp": str(preserved),
            "D_backup_attestation": decision, "original_manifest_sha256": MANIFEST_PIN[1], "tar_sha256": TAR_PIN[1],
            "restore_policy": "Fresh complete tree from verified tar; never overwrite a reappeared original name. Tmp loss requires Root D recovery; new inode/dev/ctime expected."})
        print(json.dumps({"state": "PRESERVED_COPIES_READY_NOT_DETACHED", "carrier": str(carrier.path), "preserved_tmp": str(preserved)}), flush=True)
        fresh_gates(A, records)
        A.pinned_file(NATIVE_TAR, NATIVE_PIN)
        need(A.inventory(SOURCE, True) == rows and A.inventory(MAIN, False) == main_before, "pre-detach source/Main drift")
        check_attrs(A, SOURCE, rows)
        verify_copy(A, preserved, rows)
        carrier.put("PROCESS-BEFORE.json", process_references([str(A.LEGACY), str(carrier.path)]))
        original_parent = A.directory_open(SOURCE.parent)
        target_parent = A.directory_open(carrier.path)
        try:
            carrier.journal({"phase": "BEFORE_DETACH", "source_root_inode": rows[0]["stat"][:2]})
            need(A.identity(os.stat(SOURCE.name, dir_fd=original_parent, follow_symlinks=False)) == rows[0]["stat"], "source root replaced before detach")
            rename_noreplace(original_parent, SOURCE.name, target_parent, quarantine.name, rename_progress)
            detached = True
            detached_identity = rename_progress["new_identity"]
        finally:
            os.close(target_parent)
        phase = "detached_expected_original_verification"
        detached_rows = A.inventory(quarantine, True)
        same_detached(A, detached_rows, rows)
        need(absent_at(original_parent, SOURCE.name), "original source name reappeared; no removal")
        check_attrs(A, quarantine, detached_rows)
        verify_copy(A, preserved, rows)
        fresh_gates(A, records)
        A.pinned_file(NATIVE_TAR, NATIVE_PIN)
        need(A.inventory(MAIN, False) == main_before, "Main stats changed")
        carrier.put("PROCESS-DETACHED.json", process_references([str(A.LEGACY), str(carrier.path)]))
        carrier.put("GATE-RECORDS.json", records)
        phase = "bounded_expected_entry_removal"
        removal_started = True  # Even an interrupt between syscall success and progress update must never auto-return.
        removed = remove_expected(A, quarantine, detached_rows, original_parent, SOURCE.name, carrier.journal, progress, SOURCE.parent)
        qparent = A.directory_open(carrier.path)
        try:
            original_absent(A, original_parent, SOURCE.name, SOURCE.parent)
            need(absent_at(qparent, quarantine.name), "completion quarantine namespace changed")
        finally:
            os.close(qparent)
        verify_copy(A, preserved, rows)
        fresh_gates(A, records)
        A.pinned_file(NATIVE_TAR, NATIVE_PIN)
        need(A.inventory(MAIN, False) == main_before, "post-removal Main stats changed")
        carrier.put("POST-GATE-RECORDS.json", records)
        result = {"state": "OLD_EXPECTED_CACHE_RELOCATED_NOT_RELEASE_ACCEPTANCE", "carrier": str(carrier.path), "preserved_tmp": str(preserved), "removed_entries": removed,
            "journal_used_bytes": carrier.used, "journal_capacity": capacity, "source_old_path": "absent, no symlink", "Main": "fresh baseline stats-only/noalias unchanged",
            "D_backup": "Root hash-pinned attestation, not independent Linux access to D", "free_bytes_observed_after": os.statvfs("/app").f_bavail * os.statvfs("/app").f_frsize,
            "no_global_future_writer_exclusion": True, "inode_restoration_claim": False, "publication_authority": False}
        carrier.put("RESULT.json", result)
        print(json.dumps(result))
        return 0
    except BaseException as error:
        detached = detached or rename_progress["renamed"]
        detached_identity = rename_progress.get("new_identity")
        failure = {"state": "RELOCATION_REFUSED_OR_PARTIAL_NOT_SUCCESS", "phase": phase, "error": type(error).__name__, "message": str(error)[:2048],
                   "carrier": str(carrier.path) if carrier else str(carrier_path) if carrier_path else None, "detached": detached, "removed_entries_observed": progress["removed"], "records": records,
                   "removal_loop_entered": removal_started,
                   "restore": "Complete tmp/D copies and durable locator if carrier initialized; never overwrite original name or auto-return partial tree"}
        if detached and not removal_started and progress["removed"] == 0 and carrier is not None:
            try:
                return_if_untouched(A, quarantine, original_parent, SOURCE.name, detached_identity, progress, SOURCE.parent, removal_started)
                failure["returned_without_overwrite_before_any_remove"] = True
            except BaseException as back:
                failure["return_refusal_preserved_quarantine"] = str(back)[:512]
        if carrier is not None:
            try:
                carrier.put("FAILURE.json", failure)
            except BaseException as storage:
                failure["receipt_storage_error"] = type(storage).__name__
        print(json.dumps(failure), file=sys.stderr, flush=True)
        return 1
    finally:
        if original_parent >= 0:
            os.close(original_parent)
        if carrier is not None:
            os.close(carrier.log)


if __name__ == "__main__":
    if sys.flags.optimize or not sys.dont_write_bytecode:
        raise RuntimeError("Use unoptimized Python with -B; no environment clearing")
    raise SystemExit(main())
