"""One-time, no-delete archival for the exact stopped #267 retention frontier.

Only an authenticated owner wrapper calls plan() / apply(). The wrapper owns
the original shared/meta/pair locks and Windows task coordination. This module
locks the existing capture lock, preserves every source byte, and never starts
a service, changes a cap, executes SSH, activates a release, or retries a partial
archive operation. Plans contain private operational file identities and must
not be printed as a public receipt.
"""
import contextlib
import ctypes
import datetime as dt
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time


SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
OLD_SOURCE = "51ddec9ea34dfd6de98c1a4e4007ec9753b0029c"
HOST_SHA256 = "90380c87951a938e344e3beb91e1dfba1ec8952e380ba282c97850deb9faa5bc"
FAILED_RECORD_SHA256 = "cdf5b8ab969fca4d680909861f58cc0124ba75998b08d05d735a021e3067d916"
PREPARED_PROFILE_SHA256 = "213a619d65029366f2bb051f248241d457dcd5c720727bffcec0c8756a67d7fd"
HELPER_SHA256 = "3c21be7da64c7182c08a2343a329e5695ef8dc841de28c4fc655bf17bc99f048"
MACHINE_ID = Path("/etc/machine-id")
HELPER = Path("/usr/local/lib/amasi-chatwoot-v2-open-51ddec9e/routine_backup_active.py")
SPOOL = Path("/var/lib/amasi-chatwoot-active-backup")
VAULT = Path("/var/lib/amasi-chatwoot-archive-267-e478f145")
JOURNAL = Path("/root/amasi-ovh-setup/retention-267-e478f145-v1")
CAPTURE_LOCK = Path("/run/amasi-chatwoot-active-backup/capture.lock")
PAIR_JOURNAL = Path("/root/amasi-ovh-setup/continuation-267-e478f145-v1")
SWITCH_JOURNAL = Path("/srv/amasi/chatwoot/unified-267-activation-" + SOURCE)
PREPARED_PROFILE = Path("/root/amasi-ovh-setup/profile-267-e478f145/inactive-manifest.json")
BASE_FILES = frozenset({"lock", "begin.json", "begin-complete.json"})
ANY_ID = re.compile(r"cw-[a-z0-9]{1,32}-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}\Z")
HEX = re.compile(r"[0-9a-f]{64}\Z")
GIT_SHA = re.compile(r"[0-9a-f]{40}\Z")
CHUNK = 1024**2
MAX_FILES = 512
MAX_JSON = 2 * 1024**2
MAX_PLAN = 256 * 1024
MAX_CANDIDATES = 64
MAX_SECONDS = 300
MAX_PLAN_AGE = 900
POLICY = {"min_groups": 4, "max_groups": 8, "vault_limit_bytes": 1024**3,
          "combined_limit_bytes": 4 * 1024**3, "min_free_bytes": 3 * 1024**3}
CANDIDATE_FIELDS = frozenset({"snapshot_id", "cipher_sha256", "cipher_bytes", "metadata_sha256",
                              "metadata_bytes", "metadata_canonical_sha256"})
PLAN_FIELDS = frozenset({"schema", "ok", "source_sha", "binding", "binding_sha256",
    "candidates_sha256", "local_candidates", "observed_at", "selected", "inventory_sha256",
    "active_before", "selected_bytes", "active_after", "policy", "protections"})


class ArchiveRejected(Exception):
    pass


def need(value, code):
    if not value:
        raise ArchiveRejected(code)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def parse(raw):
    def unique(rows):
        result = {}
        for key, value in rows:
            need(key not in result, "ARCHIVE_DUPLICATE_JSON_KEY")
            result[key] = value
        return result
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(ArchiveRejected("ARCHIVE_NONFINITE_JSON")))
    except (ValueError, UnicodeError):
        raise ArchiveRejected("ARCHIVE_JSON_REJECTED") from None
    need(type(value) is dict, "ARCHIVE_JSON_REJECTED")
    return value


def stamp(value):
    need(type(value) is str and len(value) <= 64, "ARCHIVE_TIMESTAMP_REJECTED")
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        raise ArchiveRejected("ARCHIVE_TIMESTAMP_REJECTED") from None
    need(parsed.tzinfo is not None and parsed.utcoffset() is not None,
         "ARCHIVE_TIMESTAMP_REJECTED")
    return parsed


def identity(value):
    return {"bytes": value.st_size, "device": value.st_dev, "inode": value.st_ino,
            "mtime_ns": value.st_mtime_ns, "ctime_ns": value.st_ctime_ns,
            "mode": stat.S_IMODE(value.st_mode), "uid": value.st_uid,
            "gid": value.st_gid, "nlink": value.st_nlink}


def same_after_rename(before, after):
    return all(before[key] == after[key] for key in before if key != "ctime_ns")


class Reader:
    def __init__(self):
        self.seen = {}
        self.absent = set()
        self.deadline = time.monotonic() + MAX_SECONDS

    def check_time(self):
        need(time.monotonic() <= self.deadline, "ARCHIVE_DEADLINE")

    def remember(self, path, value):
        self.check_time()
        item = (stat.S_IFMT(value.st_mode), identity(value))
        need(path not in self.absent and (path not in self.seen or self.seen[path] == item),
             "ARCHIVE_SOURCE_CHANGED")
        self.seen[path] = item
        return value

    def present(self, path):
        try:
            value = path.lstat()
        except FileNotFoundError:
            need(path not in self.seen, "ARCHIVE_SOURCE_CHANGED")
            self.absent.add(path)
            return False
        self.remember(path, value)
        return True

    def directory(self, path, private=False):
        value = path.lstat()
        need(path.resolve(strict=True) == path and stat.S_ISDIR(value.st_mode)
             and value.st_uid == 0 and not value.st_mode & (0o077 if private else 0o022),
             "ARCHIVE_DIRECTORY_REJECTED")
        return self.remember(path, value)

    def regular(self, path, *, maximum=MAX_JSON, empty=False, private=True):
        value = path.lstat()
        need(path.resolve(strict=True) == path and stat.S_ISREG(value.st_mode)
             and value.st_uid == 0 and value.st_nlink == 1
             and not value.st_mode & (0o077 if private else 0o022)
             and (value.st_size >= 0 if empty else value.st_size > 0)
             and value.st_size <= maximum, "ARCHIVE_FILE_REJECTED")
        return self.remember(path, value)

    def read(self, path, *, maximum=MAX_JSON, empty=False, private=True, hash_only=False):
        before = self.regular(path, maximum=maximum, empty=empty, private=private)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        digest = hashlib.sha256()
        blocks = []
        size = 0
        try:
            need(identity(os.fstat(fd)) == identity(before), "ARCHIVE_SOURCE_CHANGED")
            while True:
                self.check_time()
                block = os.read(fd, min(CHUNK, maximum + 1 - size))
                if not block:
                    break
                size += len(block)
                need(size <= before.st_size and size <= maximum, "ARCHIVE_SOURCE_CHANGED")
                digest.update(block)
                if not hash_only:
                    blocks.append(block)
            need(identity(os.fstat(fd)) == identity(before) and size == before.st_size,
                 "ARCHIVE_SOURCE_CHANGED")
        finally:
            os.close(fd)
        self.regular(path, maximum=maximum, empty=empty, private=private)
        return digest.hexdigest() if hash_only else b"".join(blocks)

    def inventory(self, path):
        self.directory(path, private=True)
        result = {}
        with os.scandir(path) as entries:
            for entry in entries:
                need(len(result) < MAX_FILES, "ARCHIVE_DIRECTORY_ENTRY_LIMIT")
                item = path / entry.name
                result[entry.name] = identity(self.regular(item,
                    maximum=POLICY["combined_limit_bytes"], empty=True))
        self.directory(path, private=True)
        return result

    def unchanged(self):
        self.check_time()
        for path, wanted in self.seen.items():
            value = path.lstat()
            need((stat.S_IFMT(value.st_mode), identity(value)) == wanted, "ARCHIVE_SOURCE_CHANGED")
        for path in self.absent:
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            raise ArchiveRejected("ARCHIVE_NAMESPACE_CHANGED")


def validate_binding(binding):
    wanted = {"schema": "amasi267_retention_binding_v1", "source_sha": SOURCE,
              "failed_record_sha256": FAILED_RECORD_SHA256,
              "prepared_profile_sha256": PREPARED_PROFILE_SHA256}
    need(type(binding) is dict and binding == wanted and all(type(v) is str for v in binding.values()),
         "ARCHIVE_BINDING_REJECTED")
    return dict(binding)


def candidates(value):
    need(type(value) is list and 4 <= len(value) <= MAX_CANDIDATES, "ARCHIVE_CANDIDATES_REJECTED")
    result = []
    seen = set()
    for item in value:
        need(type(item) is dict and set(item) == CANDIDATE_FIELDS,
             "ARCHIVE_CANDIDATES_REJECTED")
        identifier = item["snapshot_id"]
        need(type(identifier) is str and ANY_ID.fullmatch(identifier) and identifier not in seen,
             "ARCHIVE_CANDIDATES_REJECTED")
        seen.add(identifier)
        need(all(type(item[key]) is str and HEX.fullmatch(item[key]) for key in
                 ("cipher_sha256", "metadata_sha256", "metadata_canonical_sha256")),
             "ARCHIVE_CANDIDATES_REJECTED")
        need(type(item["cipher_bytes"]) is int and 0 < item["cipher_bytes"] <= 3 * 1024**3
             and type(item["metadata_bytes"]) is int and 0 < item["metadata_bytes"] <= MAX_JSON,
             "ARCHIVE_CANDIDATES_REJECTED")
        result.append(dict(item))
    return sorted(result, key=lambda item: item["snapshot_id"])


def authenticate(reader, binding):
    validate_binding(binding)
    need(os.geteuid() == 0, "ARCHIVE_ROOT_REQUIRED")
    need(not any(key.startswith(("DOCKER_", "COMPOSE_")) for key in os.environ),
         "ARCHIVE_DOCKER_OVERRIDE_FORBIDDEN")
    reader.directory(MACHINE_ID.parent)
    need(sha(reader.read(MACHINE_ID, maximum=4096, private=False).strip()) == HOST_SHA256,
         "ARCHIVE_WRONG_HOST")
    reader.directory(HELPER.parent.parent)
    reader.directory(HELPER.parent)
    need(sha(reader.read(HELPER, maximum=128 * 1024, private=False)) == HELPER_SHA256,
         "ARCHIVE_HELPER_PIN_CHANGED")
    reader.directory(PREPARED_PROFILE.parent, private=True)
    raw = reader.read(PREPARED_PROFILE, maximum=128 * 1024)
    need(sha(raw) == PREPARED_PROFILE_SHA256 and parse(raw).get("source_sha") == SOURCE,
         "ARCHIVE_PREPARED_PROFILE_CHANGED")
    reader.directory(PAIR_JOURNAL.parent)
    pair_files = reader.inventory(PAIR_JOURNAL)
    need(set(pair_files) == BASE_FILES, "ARCHIVE_PAIR_FRONTIER_CHANGED")
    reader.directory(SWITCH_JOURNAL.parent)
    need(not reader.present(SWITCH_JOURNAL), "ARCHIVE_SWITCH_FRONTIER_CHANGED")
    reader.directory(JOURNAL.parent)
    reader.directory(VAULT.parent)
    need(not reader.present(JOURNAL) and not reader.present(VAULT),
         "ARCHIVE_PRIOR_OPERATION_EXISTS_NO_RETRY")
    spool_info = reader.directory(SPOOL, private=True)
    need(spool_info.st_dev == VAULT.parent.stat().st_dev, "ARCHIVE_SAME_FILESYSTEM_REQUIRED")
    usage = os.statvfs(SPOOL)
    need(usage.f_bavail * usage.f_frsize >= POLICY["min_free_bytes"], "ARCHIVE_FREE_SPACE_REQUIRED")


@contextlib.contextmanager
def capture_lock(reader):
    reader.directory(CAPTURE_LOCK.parent, private=True)
    before = reader.regular(CAPTURE_LOCK, maximum=4096, empty=True)
    fd = os.open(CAPTURE_LOCK, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        need(identity(os.fstat(fd)) == identity(before), "ARCHIVE_CAPTURE_LOCK_CHANGED")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ArchiveRejected("ARCHIVE_CAPTURE_BUSY") from None
        yield
        need(identity(os.fstat(fd)) == identity(before), "ARCHIVE_CAPTURE_LOCK_CHANGED")
    finally:
        os.close(fd)


def active_summary(entries):
    ciphertext = [value["bytes"] for name, value in entries.items()
                  if name.endswith((".tar.age", ".tar.age.partial"))]
    return {"count": len(ciphertext), "ciphertext_bytes": sum(ciphertext),
            "all_bytes": sum(value["bytes"] for value in entries.values())}


def anchor_ids(reader, entries):
    result = set()
    for name in ("metadata.latest.json", "export.latest.json", "attempt.latest.json"):
        need(name in entries, "ARCHIVE_ANCHOR_MISSING")
        value = parse(reader.read(SPOOL / name))
        identifier = value.get("snapshot_id")
        if identifier is None and name == "attempt.latest.json":
            continue
        need(type(identifier) is str and ANY_ID.fullmatch(identifier)
             and identifier + ".tar.age" in entries, "ARCHIVE_ANCHOR_REJECTED")
        result.add(identifier)
    return result


def metadata_group(reader, identifier, entries, current):
    cipher_name, meta_name = identifier + ".tar.age", identifier + ".json"
    need(cipher_name in entries and meta_name in entries, "ARCHIVE_GROUP_INCOMPLETE")
    raw = reader.read(SPOOL / meta_name)
    value = parse(raw)
    need(value.get("schema") == 1 and value.get("snapshot_id") == identifier
         and value.get("machine_id_sha256") == HOST_SHA256
         and type(value.get("source_sha")) is str and GIT_SHA.fullmatch(value["source_sha"])
         and type(value.get("cipher_sha256")) is str and HEX.fullmatch(value["cipher_sha256"])
         and type(value.get("cipher_bytes")) is int and value["cipher_bytes"] == entries[cipher_name]["bytes"]
         and 0 < value["cipher_bytes"] <= 3 * 1024**3, "ARCHIVE_METADATA_REJECTED")
    completed = stamp(value.get("completed_at"))
    need(completed <= current + dt.timedelta(seconds=300), "ARCHIVE_TIMESTAMP_REJECTED")
    return value, raw, completed


def build_plan(reader, local_candidates, binding, observed_at):
    candidate_list = candidates(local_candidates)
    current = dt.datetime.now(dt.timezone.utc)
    entries = reader.inventory(SPOOL)
    active = active_summary(entries)
    need(active["all_bytes"] <= POLICY["combined_limit_bytes"], "ARCHIVE_COMBINED_LIMIT")
    anchors = anchor_ids(reader, entries)
    known = {}
    for name in sorted(entries):
        if not name.endswith(".tar.age") or not ANY_ID.fullmatch(name[:-8]):
            continue
        identifier = name[:-8]
        try:
            known[identifier] = metadata_group(reader, identifier, entries, current)
        except ArchiveRejected as error:
            if str(error) in {"ARCHIVE_SOURCE_CHANGED", "ARCHIVE_DEADLINE"}:
                raise
            # Unknown groups stay in place and cannot become archive candidates.
            continue
    recent = set(sorted(known, key=lambda item: (known[item][2], item), reverse=True)[:2])
    need(len(recent) == 2, "ARCHIVE_RECENT_ANCHORS_REQUIRED")
    protected = anchors | recent
    candidate_by_id = {item["snapshot_id"]: item for item in candidate_list}
    eligible = []
    for identifier in candidate_by_id:
        if identifier not in known or identifier in protected:
            continue
        value, raw, completed = known[identifier]
        if value["source_sha"] in {SOURCE, OLD_SOURCE}:
            continue
        expected_names = {identifier + suffix for suffix in (".tar.age", ".json", ".export.json")}
        related = {name for name in entries if name == identifier or name.startswith((identifier + ".", identifier + "-"))}
        if related != expected_names:
            continue
        local = candidate_by_id[identifier]
        if (local["cipher_bytes"] != value["cipher_bytes"] or local["cipher_sha256"] != value["cipher_sha256"]
                or local["metadata_canonical_sha256"] != sha(canonical(value))):
            continue
        ack_raw = reader.read(SPOOL / (identifier + ".export.json"))
        ack = parse(ack_raw)
        if not (ack.get("schema") == 1 and ack.get("snapshot_id") == identifier
                and ack.get("cipher_sha256") == value["cipher_sha256"]
                and type(ack.get("cipher_bytes")) is int and ack["cipher_bytes"] == value["cipher_bytes"]
                and ack.get("snapshot_completed_at") == value["completed_at"]
                and ack.get("meaning") == "owner_device_verified_ciphertext_not_decryption_or_restore_proof"):
            continue
        try:
            acknowledged = stamp(ack.get("export_acknowledged_at"))
        except ArchiveRejected:
            continue
        if not completed <= acknowledged <= current + dt.timedelta(seconds=300):
            continue
        group_bytes = sum(entries[name]["bytes"] for name in expected_names)
        eligible.append((completed, identifier, value, raw, ack_raw, group_bytes))
    eligible.sort(key=lambda item: (item[0], item[1]))
    selected = []
    selected_bytes = 0
    for completed, identifier, value, raw, ack_raw, group_bytes in eligible:
        if len(selected) == POLICY["max_groups"] or selected_bytes + group_bytes > POLICY["vault_limit_bytes"]:
            break
        local = candidate_by_id[identifier]
        host_files = []
        for suffix, data in ((".json", raw), (".export.json", ack_raw), (".tar.age", None)):
            name = identifier + suffix
            digest = sha(data) if data is not None else reader.read(SPOOL / name,
                maximum=3 * 1024**3, hash_only=True)
            if suffix == ".tar.age":
                need(digest == value["cipher_sha256"], "ARCHIVE_CIPHERTEXT_HASH_CHANGED")
            host_files.append({"name": name, "sha256": digest, **entries[name]})
        selected.append({"snapshot_id": identifier, "source_sha": value["source_sha"],
            "completed_at": value["completed_at"], "cipher_sha256": value["cipher_sha256"],
            "cipher_bytes": value["cipher_bytes"], "metadata_sha256": sha(raw),
            "metadata_bytes": len(raw), "metadata_canonical_sha256": sha(canonical(value)),
            "windows_metadata_sha256": local["metadata_sha256"],
            "windows_metadata_bytes": local["metadata_bytes"], "host_files": host_files})
        selected_bytes += group_bytes
    need(POLICY["min_groups"] <= len(selected) <= POLICY["max_groups"], "ARCHIVE_ELIGIBLE_GROUPS_INSUFFICIENT")
    after = {"count": active["count"] - len(selected),
             "ciphertext_bytes": active["ciphertext_bytes"] - sum(item["cipher_bytes"] for item in selected)}
    need(after["count"] < 20 and after["ciphertext_bytes"] <= 3 * 1024**3,
         "ARCHIVE_ACTIVE_CAPACITY_NOT_RELIEVED")
    return {"schema": "amasi267_retention_plan_v1", "ok": True, "source_sha": SOURCE,
        "binding": dict(binding), "binding_sha256": sha(canonical(binding)),
        "candidates_sha256": sha(canonical(candidate_list)), "local_candidates": candidate_list,
        "observed_at": observed_at, "selected": selected, "inventory_sha256": sha(canonical(entries)),
        "active_before": active, "selected_bytes": selected_bytes, "active_after": after,
        "policy": dict(POLICY), "protections": {"current_sources_excluded": True,
            "latest_anchors_preserved": True, "most_recent_two_preserved": True, "partials_preserved": True}}, entries


def plan(local_candidates, binding):
    binding = validate_binding(binding)
    reader = Reader()
    authenticate(reader, binding)
    with capture_lock(reader):
        value, _ = build_plan(reader, local_candidates, binding, dt.datetime.now(dt.timezone.utc).isoformat())
        reader.unchanged()
        need(len(canonical(value)) <= MAX_PLAN, "ARCHIVE_PLAN_SIZE_LIMIT")
        return value


def fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def exclusive_json(path, value):
    raw = canonical(value) + b"\n"
    need(len(raw) <= MAX_PLAN, "ARCHIVE_JOURNAL_SIZE_LIMIT")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "wb", closefd=False) as output:
            output.write(raw)
            output.flush()
            os.fsync(fd)
    finally:
        os.close(fd)
    fsync_directory(path.parent)


def no_replace_renamer():
    # A failed or unsupported no-replace primitive never falls back to rename.
    library = ctypes.CDLL(None, use_errno=True)
    function = getattr(library, "renameat2", None)
    need(function is not None, "ARCHIVE_NOREPLACE_UNAVAILABLE")
    function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    function.restype = ctypes.c_int
    def move(source, target):
        result = function(-100, os.fsencode(source), -100, os.fsencode(target), 1)
        if result != 0:
            code = ctypes.get_errno()
            if code == errno.EEXIST:
                raise ArchiveRejected("ARCHIVE_DESTINATION_COLLISION")
            if code == errno.EXDEV:
                raise ArchiveRejected("ARCHIVE_SAME_FILESYSTEM_REQUIRED")
            raise ArchiveRejected("ARCHIVE_NOREPLACE_FAILED")
    return move


def apply(value, binding):
    binding = validate_binding(binding)
    need(type(value) is dict and set(value) == PLAN_FIELDS and value.get("schema") == "amasi267_retention_plan_v1"
         and value.get("ok") is True and value.get("source_sha") == SOURCE,
         "ARCHIVE_PLAN_REJECTED")
    need(len(canonical(value)) <= MAX_PLAN and value["binding"] == binding
         and value["binding_sha256"] == sha(canonical(binding)), "ARCHIVE_PLAN_BINDING_REJECTED")
    age = (dt.datetime.now(dt.timezone.utc) - stamp(value.get("observed_at"))).total_seconds()
    need(0 <= age <= MAX_PLAN_AGE, "ARCHIVE_PLAN_EXPIRED_OR_FUTURE")
    reader = Reader()
    authenticate(reader, binding)
    renamer = no_replace_renamer()
    with capture_lock(reader):
        fresh, before = build_plan(reader, value["local_candidates"], binding, value["observed_at"])
        need(canonical(fresh) == canonical(value), "ARCHIVE_PLAN_OR_NAMESPACE_CHANGED")
        reader.unchanged()
        plan_hash = sha(canonical(value))
        # The directory itself is an exclusive one-time claim. Failures retain
        # every journal/partial move, requiring a separately reviewed recovery.
        os.mkdir(JOURNAL, 0o700)
        fsync_directory(JOURNAL.parent)
        exclusive_json(JOURNAL / "plan.json", value)
        exclusive_json(JOURNAL / "intent.json", {"schema": "amasi267_retention_intent_v1",
            "source_sha": SOURCE, "plan_sha256": plan_hash, "binding_sha256": value["binding_sha256"],
            "vault": str(VAULT), "no_deleted": True, "retry_permitted": False})
        os.mkdir(VAULT, 0o700)
        fsync_directory(VAULT.parent)
        need(VAULT.lstat().st_dev == SPOOL.lstat().st_dev, "ARCHIVE_SAME_FILESYSTEM_REQUIRED")
        moved = {}
        count = 0
        for group in value["selected"]:
            for record in group["host_files"]:
                reader.check_time()
                source, target = SPOOL / record["name"], VAULT / record["name"]
                checker = Reader()
                checker.deadline = reader.deadline
                digest = checker.read(source, maximum=3 * 1024**3, hash_only=True)
                original = identity(source.lstat())
                need(original == {key: record[key] for key in original} and digest == record["sha256"],
                     "ARCHIVE_SOURCE_CHANGED")
                checker.unchanged()
                exclusive_json(JOURNAL / ("step-%03d-intent.json" % count), {
                    "schema": "amasi267_retention_step_v1", "plan_sha256": plan_hash,
                    "index": count, "file": record, "operation": "rename_noreplace"})
                renamer(source, target)
                fsync_directory(SPOOL)
                fsync_directory(VAULT)
                verifier = Reader()
                verifier.deadline = reader.deadline
                after_hash = verifier.read(target, maximum=3 * 1024**3, hash_only=True)
                after = identity(target.lstat())
                need(same_after_rename(original, after) and after_hash == record["sha256"],
                     "ARCHIVE_MOVED_FILE_CHANGED")
                verifier.unchanged()
                need(not source.exists() and not source.is_symlink(), "ARCHIVE_SOURCE_REAPPEARED")
                exclusive_json(JOURNAL / ("step-%03d-complete.json" % count), {
                    "schema": "amasi267_retention_step_complete_v1", "plan_sha256": plan_hash,
                    "index": count, "sha256": after_hash, "identity": after})
                moved[record["name"]] = after
                count += 1
        final_reader = Reader()
        final_reader.deadline = reader.deadline
        remaining = final_reader.inventory(SPOOL)
        retained = final_reader.inventory(VAULT)
        need(set(remaining) == set(before) - set(moved) and set(retained) == set(moved),
             "ARCHIVE_FINAL_NAMESPACE_CHANGED")
        need(all(remaining[name] == before[name] for name in remaining)
             and all(retained[name] == moved[name] for name in retained), "ARCHIVE_FINAL_IDENTITIES_CHANGED")
        active = active_summary(remaining)
        vault_bytes = sum(record["bytes"] for record in retained.values())
        need(active["count"] == value["active_after"]["count"]
             and active["ciphertext_bytes"] == value["active_after"]["ciphertext_bytes"]
             and vault_bytes == value["selected_bytes"] <= POLICY["vault_limit_bytes"]
             and active["all_bytes"] + vault_bytes == value["active_before"]["all_bytes"]
             and active["all_bytes"] + vault_bytes <= POLICY["combined_limit_bytes"],
             "ARCHIVE_FINAL_CAPACITY_CHANGED")
        final_reader.unchanged()
        receipt = {"schema": "amasi267_retention_apply_v1", "ok": True, "complete": True,
            "source_sha": SOURCE, "binding_sha256": value["binding_sha256"], "plan_sha256": plan_hash,
            "groups_archived": len(value["selected"]), "files_archived": count,
            "bytes_archived": vault_bytes, "no_deleted": True, "all_bytes_preserved": True,
            "active_caps_unchanged": True, "activation_performed": False, "retry_permitted": False}
        exclusive_json(JOURNAL / "complete.json", receipt)
        return receipt
