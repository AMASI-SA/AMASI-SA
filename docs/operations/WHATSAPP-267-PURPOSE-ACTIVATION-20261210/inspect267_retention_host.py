"""Read-only aggregate observation of the stopped #267 backup retention gate.

Run as isolated Python on stdin. No helper is imported or executed, no lock is
created, and no service, task, archive, journal or policy is changed. Snapshot
names, private metadata, database counts and paths from metadata are not output.
"""
import ast
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import time


SCHEMA = "amasi267_retention_observation_v1"
SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
OLD_SOURCE = "51ddec9ea34dfd6de98c1a4e4007ec9753b0029c"
OLD_IMAGE = "sha256:76a79237a45f065d7e0cb6c686526b478fb7fe851310d9a404667534bd0d2fe5"
OLD_SCOPE = "chatwoot-active-v2-open-owner-test"
HOST_SHA256 = "90380c87951a938e344e3beb91e1dfba1ec8952e380ba282c97850deb9faa5bc"
MACHINE_ID = Path("/etc/machine-id")
HELPER = Path("/usr/local/lib/amasi-chatwoot-v2-open-51ddec9e/routine_backup_active.py")
HELPER_SHA256 = "3c21be7da64c7182c08a2343a329e5695ef8dc841de28c4fc655bf17bc99f048"
SPOOL = Path("/var/lib/amasi-chatwoot-active-backup")
CAPTURE_LOCK = Path("/run/amasi-chatwoot-active-backup/capture.lock")
CONTINUATION = Path("/root/amasi-ovh-setup/continuation-267-e478f145-v1")
SWITCH_JOURNAL = Path("/srv/amasi/chatwoot/unified-267-activation-" + SOURCE)
PREPARED_PROFILE = Path("/root/amasi-ovh-setup/profile-267-e478f145/inactive-manifest.json")
BASE_FILES = frozenset({"lock", "begin.json", "begin-complete.json"})
ID = re.compile(r"cw-v2open-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}\Z")
ANY_ID = re.compile(r"cw-[a-z0-9]{1,32}-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}\Z")
HEX = re.compile(r"[0-9a-f]{64}\Z")
CODE = re.compile(r"[A-Z][A-Z0-9_]{1,100}\Z")
MAX_SNAPSHOTS = 20
MAX_SPOOL = 3 * 1024**3
MAX_ENTRIES = 512
MAX_JSON = 2 * 1024**2
MAX_SECONDS = 120
MAX_REPORT = 32768
CHUNK = 1024**2


class Rejected(Exception):
    pass


class Deadline(BaseException):
    pass


def need(value, code):
    if not value:
        raise Rejected(code)


def signature(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_uid,
            value.st_gid, value.st_nlink, value.st_size,
            value.st_mtime_ns, value.st_ctime_ns)


def parse(raw):
    def pairs(rows):
        result = {}
        for key, value in rows:
            need(key not in result, "DUPLICATE_JSON_KEY")
            result[key] = value
        return result
    try:
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(Rejected("NONFINITE_JSON")))
    except (ValueError, UnicodeError):
        raise Rejected("PRIVATE_METADATA_INVALID") from None
    need(type(result) is dict, "PRIVATE_METADATA_INVALID")
    return result


class Reader:
    """Read-only, bounded filesystem access with final identity rechecks."""
    def __init__(self):
        self.seen = {}
        self.missing = set()
        self.deadline = time.monotonic() + MAX_SECONDS

    def check_time(self):
        need(time.monotonic() <= self.deadline, "OBSERVATION_DEADLINE")

    def remember(self, path, value):
        self.check_time()
        item = signature(value)
        need(path not in self.missing, "OBSERVATION_CHANGED")
        need(path not in self.seen or self.seen[path] == item, "OBSERVATION_CHANGED")
        self.seen[path] = item
        return value

    def directory(self, path, private=False):
        value = path.lstat()
        need(path.resolve(strict=True) == path and stat.S_ISDIR(value.st_mode)
             and value.st_uid == 0 and not value.st_mode & (0o077 if private else 0o022),
             "DIRECTORY_METADATA_REJECTED")
        return self.remember(path, value)

    def regular(self, path, *, private=True, maximum=MAX_JSON, empty=False):
        value = path.lstat()
        need(path.resolve(strict=True) == path and stat.S_ISREG(value.st_mode)
             and value.st_uid == 0 and value.st_nlink == 1
             and not value.st_mode & (0o077 if private else 0o022)
             and (0 <= value.st_size if empty else 0 < value.st_size)
             and value.st_size <= maximum, "FILE_METADATA_REJECTED")
        return self.remember(path, value)

    def present(self, path):
        try:
            value = path.lstat()
        except FileNotFoundError:
            need(path not in self.seen, "OBSERVATION_CHANGED")
            self.missing.add(path)
            return False
        self.remember(path, value)
        return True

    def read(self, path, *, private=True, maximum=MAX_JSON, empty=False, digest_only=False):
        before = self.regular(path, private=private, maximum=maximum, empty=empty)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        blocks = []
        digestor = hashlib.sha256()
        length = 0
        try:
            need(signature(os.fstat(fd)) == signature(before), "OBSERVATION_CHANGED")
            while True:
                self.check_time()
                block = os.read(fd, min(CHUNK, maximum + 1 - length))
                if not block:
                    break
                length += len(block)
                need(length <= maximum and length <= before.st_size, "OBSERVATION_CHANGED")
                digestor.update(block)
                if not digest_only:
                    blocks.append(block)
            need(signature(os.fstat(fd)) == signature(before) and length == before.st_size,
                 "OBSERVATION_CHANGED")
        finally:
            os.close(fd)
        self.regular(path, private=private, maximum=maximum, empty=empty)
        return digestor.hexdigest() if digest_only else b"".join(blocks)

    def optional_json(self, path):
        return parse(self.read(path)) if self.present(path) else None

    def inventory(self, path):
        self.directory(path, private=True)
        result = {}
        with os.scandir(path) as entries:
            for entry in entries:
                need(len(result) < MAX_ENTRIES, "DIRECTORY_ENTRY_LIMIT")
                item = path / entry.name
                value = self.regular(item, maximum=MAX_SPOOL * 2, empty=True)
                result[entry.name] = value
        self.directory(path, private=True)
        return result

    def unchanged(self):
        self.check_time()
        for path, wanted in self.seen.items():
            need(signature(path.lstat()) == wanted, "OBSERVATION_CHANGED")
        for path in self.missing:
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            raise Rejected("OBSERVATION_CHANGED")


def summarize_entries(entries):
    """Pure count/byte calculation matching the frozen helper's suffix rules."""
    complete = [size for name, size in entries if name.endswith(".tar.age")]
    partial = [size for name, size in entries if name.endswith(".tar.age.partial")]
    count = len(complete) + len(partial)
    size = sum(complete) + sum(partial)
    return {"complete_count": len(complete), "partial_count": len(partial),
        "count": count, "complete_bytes": sum(complete), "partial_bytes": sum(partial),
        "ciphertext_bytes": size, "count_limit_reached": count >= MAX_SNAPSHOTS,
        "byte_limit_exceeded": size > MAX_SPOOL,
        "capacity_gate_passes": count < MAX_SNAPSHOTS and size <= MAX_SPOOL}


def anchor_id(value):
    item = value.get("snapshot_id") if type(value) is dict else None
    return item if type(item) is str and ANY_ID.fullmatch(item) else None


def latest_observation(reader, latest, current):
    result = {"present": latest is not None, "source_matches_expected": False,
        "scope_matches_expected": False, "image_matches_expected": False,
        "metadata_alias_matches": False, "age_seconds": None,
        "cipher_present": False, "cipher_size_matches": False,
        "cipher_hash_checked": False, "cipher_hash_matches": False,
        "reusable": False, "reuse_reason": "LATEST_METADATA_MISSING"}
    if latest is None:
        return result
    result.update(source_matches_expected=latest.get("source_sha") == OLD_SOURCE,
                  scope_matches_expected=latest.get("scope") == OLD_SCOPE,
                  image_matches_expected=latest.get("image_id") == OLD_IMAGE)
    try:
        identifier = latest.get("snapshot_id")
        need(type(identifier) is str and ID.fullmatch(identifier), "SNAPSHOT_ID_INVALID")
        metadata_path = SPOOL / (identifier + ".json")
        need(reader.present(metadata_path), "SNAPSHOT_METADATA_MISSING")
        value = parse(reader.read(metadata_path))
        need(value.get("schema") == 1 and value.get("scope") == OLD_SCOPE
             and value.get("snapshot_id") == identifier and value.get("machine_id_sha256") == HOST_SHA256
             and value.get("source_sha") == OLD_SOURCE and value.get("image_id") == OLD_IMAGE
             and value.get("cross_component_atomic") is False
             and type(value.get("cipher_sha256")) is str and HEX.fullmatch(value["cipher_sha256"])
             and type(value.get("cipher_bytes")) is int and 0 < value["cipher_bytes"] <= MAX_SPOOL,
             "SNAPSHOT_METADATA_INVALID")
        result["metadata_alias_matches"] = value == latest
        need(result["metadata_alias_matches"], "LATEST_BACKUP_PROFILE_CHANGED")
        try:
            stamp = dt.datetime.fromisoformat(value["completed_at"])
            need(stamp.tzinfo is not None and stamp.utcoffset() is not None, "BACKUP_TIME_INVALID")
            age = (current - stamp).total_seconds()
        except (ValueError, TypeError, KeyError, OverflowError):
            raise Rejected("BACKUP_TIME_INVALID") from None
        result["age_seconds"] = int(age)
        archive = SPOOL / (identifier + ".tar.age")
        result["cipher_present"] = reader.present(archive)
        if result["cipher_present"]:
            info = reader.regular(archive, maximum=MAX_SPOOL)
            result["cipher_size_matches"] = info.st_size == value["cipher_bytes"]
        # Keep the controller's reason precedence: freshness precedes hashing.
        need(0 <= age <= 7200, "FRESH_BACKUP_REQUIRED")
        need(result["cipher_present"], "BACKUP_CIPHERTEXT_MISSING")
        need(result["cipher_size_matches"], "ARCHIVE_SIZE_CHANGED")
        digest = reader.read(archive, maximum=MAX_SPOOL, digest_only=True)
        result["cipher_hash_checked"] = True
        result["cipher_hash_matches"] = digest == value["cipher_sha256"]
        need(result["cipher_hash_matches"], "ARCHIVE_HASH_CHANGED")
        result.update(reusable=True, reuse_reason="FRESH_BACKUP_REUSABLE")
    except Rejected as error:
        if str(error) in {"OBSERVATION_CHANGED", "OBSERVATION_DEADLINE"}:
            raise
        result["reuse_reason"] = str(error)
    return result


def frontier(reader):
    reader.directory(CONTINUATION.parent)
    entries = reader.inventory(CONTINUATION)
    reader.directory(SWITCH_JOURNAL.parent)
    switch_absent = not reader.present(SWITCH_JOURNAL)
    reader.directory(PREPARED_PROFILE.parent, private=True)
    profile = reader.read(PREPARED_PROFILE, maximum=128 * 1024)
    value = parse(profile)
    return {"continuation_exact_base_files": set(entries) == BASE_FILES,
        "continuation_private_file_metadata_verified": True,
        "switch_journal_absent": switch_absent,
        "prepared_profile_sha256": hashlib.sha256(profile).hexdigest(),
        "prepared_profile_source_matches": value.get("source_sha") == SOURCE}


def observe():
    need(os.geteuid() == 0, "ROOT_REQUIRED")
    need(not any(key.startswith(("DOCKER_", "COMPOSE_")) for key in os.environ),
         "DOCKER_OVERRIDE_FORBIDDEN")
    reader = Reader()
    reader.directory(MACHINE_ID.parent)
    machine = reader.read(MACHINE_ID, private=False, maximum=4096)
    need(hashlib.sha256(machine.strip()).hexdigest() == HOST_SHA256, "WRONG_BACKUP_HOST")
    reader.directory(HELPER.parent.parent)
    reader.directory(HELPER.parent)
    helper = reader.read(HELPER, private=False, maximum=128 * 1024)
    need(hashlib.sha256(helper).hexdigest() == HELPER_SHA256, "BACKUP_HELPER_PIN_CHANGED")
    # Emit only codes literally present in the authenticated public helper,
    # never arbitrary strings retained in a private attempt record.
    backup_codes = frozenset(node.value for node in ast.walk(ast.parse(helper))
        if isinstance(node, ast.Constant) and type(node.value) is str and CODE.fullmatch(node.value))
    reader.directory(CAPTURE_LOCK.parent, private=True)
    lock_info = reader.regular(CAPTURE_LOCK, maximum=4096, empty=True)
    lock = os.open(CAPTURE_LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        need(signature(os.fstat(lock)) == signature(lock_info), "CAPTURE_LOCK_CHANGED")
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Rejected("BACKUP_CAPTURE_BUSY") from None
        current = dt.datetime.now(dt.timezone.utc)
        entries = reader.inventory(SPOOL)
        summary = summarize_entries([(name, value.st_size) for name, value in entries.items()])
        summary["current_prefix_complete_count"] = sum(1 for name in entries
            if name.endswith(".tar.age") and ID.fullmatch(name[:-8]))
        summary["other_complete_count"] = summary["complete_count"] - summary["current_prefix_complete_count"]
        latest = reader.optional_json(SPOOL / "metadata.latest.json")
        ack = reader.optional_json(SPOOL / "export.latest.json")
        attempt = reader.optional_json(SPOOL / "attempt.latest.json")
        latest_id, ack_id, attempt_id = (anchor_id(item) for item in (latest, ack, attempt))
        anchors = {item for item in (latest_id, ack_id, attempt_id) if item is not None}
        last_error = attempt.get("error") if attempt is not None else None
        safe_error = last_error if type(last_error) is str and last_error in backup_codes else None
        usage = os.statvfs(SPOOL)
        result = {"schema": SCHEMA, "source_sha": SOURCE, "ok": True,
            "read_only": True, "activation_performed": False, "retry_permitted": False,
            "helper_pin_verified": True, "host_identity_verified": True,
            "existing_capture_lock_shared": True, "snapshot_names_emitted": False,
            "private_payload_or_counts_emitted": False,
            "limits": {"snapshots": MAX_SNAPSHOTS, "ciphertext_bytes": MAX_SPOOL},
            "spool": summary, "disk_free_bytes": usage.f_bavail * usage.f_frsize,
            "anchors": {"metadata_present": latest is not None, "export_present": ack is not None,
                "attempt_present": attempt is not None, "distinct_snapshot_references": len(anchors),
                "latest_and_export_same_snapshot": latest_id is not None and latest_id == ack_id,
                "referenced_ciphertexts_present": bool(anchors) and all(item + ".tar.age" in entries for item in anchors),
                "last_attempt_success": attempt.get("success") is True if attempt else None,
                "last_attempt_error": safe_error,
                "last_attempt_error_redacted": last_error is not None and safe_error is None},
            "latest": latest_observation(reader, latest, current),
            "frontier": frontier(reader), "observed_at": current.isoformat()}
        reader.unchanged()
        need(signature(os.fstat(lock)) == signature(lock_info), "CAPTURE_LOCK_CHANGED")
        result["stable_observation"] = True
        return result
    finally:
        os.close(lock)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        print(json.dumps({"schema": SCHEMA, "ok": False, "read_only": True,
            "activation_performed": False, "retry_permitted": False,
            "reason_code": "ARGUMENTS_REJECTED"}, sort_keys=True))
        return 2
    previous = signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(Deadline()))
    signal.alarm(MAX_SECONDS)
    try:
        result = observe()
    except (Exception, Deadline) as error:
        code = str(error) if type(error) is Rejected and CODE.fullmatch(str(error)) else "RETENTION_OBSERVATION_REJECTED"
        if type(error) is Deadline:
            code = "OBSERVATION_DEADLINE"
        result = {"schema": SCHEMA, "source_sha": SOURCE, "ok": False,
            "read_only": True, "activation_performed": False, "retry_permitted": False,
            "reason_code": code, "private_payload_or_counts_emitted": False}
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
    raw = json.dumps(result, sort_keys=True, allow_nan=False)
    need(len(raw) <= MAX_REPORT, "REPORT_SIZE_LIMIT")
    print(raw)
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    raise SystemExit(main())
