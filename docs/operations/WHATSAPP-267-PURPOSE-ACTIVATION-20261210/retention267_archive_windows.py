"""Bounded paired-copy archival for the stopped #267 owner attempt.

Called only by the separately pinned recovery owner. It preserves payloads by
same-volume, no-overwrite renames, keeps active anchors/partials, and restores
the original Windows task before the original activation sequence begins.
"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import time

SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
OLD_SOURCE = "51ddec9ea34dfd6de98c1a4e4007ec9753b0029c"
HOST = "90380c87951a938e344e3beb91e1dfba1ec8952e380ba282c97850deb9faa5bc"
FAILED_SHA = "cdf5b8ab969fca4d680909861f58cc0124ba75998b08d05d735a021e3067d916"
PROFILE_SHA = "213a619d65029366f2bb051f248241d457dcd5c720727bffcec0c8756a67d7fd"
DESTINATION = Path("C:/Users/amasi/AMASI-OVH-Recovery/chatwoot-active")
VAULT = DESTINATION.parent / "chatwoot-archive-267-e478f145"
PARENT = Path("C:/Users/amasi/AppData/Local/AMASI/OVH-Setup/chatwoot-migration")
JOURNAL = DESTINATION.parent / "chatwoot-archive-267-e478f145-journal-v1"
MAX_ACTIVE = 3 * 1024**3
MAX_VAULT = 1024**3
MAX_COMBINED = 4 * 1024**3
MIN_FREE = 3 * 1024**3
MAX_METADATA = 128 * 1024
MAX_ENTRIES = 512
MIN_GROUPS = 4
MAX_GROUPS = 8
ID = re.compile(r"cw-[a-z0-9]{1,32}-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}\Z")
HEX = re.compile(r"[0-9a-f]{64}\Z")
SOURCE_RE = re.compile(r"[0-9a-f]{40}\Z")
LOCAL_CANDIDATE_FIELDS = frozenset({"snapshot_id", "cipher_sha256", "cipher_bytes",
    "metadata_sha256", "metadata_bytes", "metadata_canonical_sha256"})
SELECTED_FIELDS = frozenset({"snapshot_id", "source_sha", "completed_at", "cipher_sha256",
    "cipher_bytes", "metadata_sha256", "metadata_bytes", "metadata_canonical_sha256",
    "windows_metadata_sha256", "windows_metadata_bytes", "host_files"})
PLAN_FIELDS = frozenset({"schema", "ok", "source_sha", "binding", "binding_sha256",
    "candidates_sha256", "local_candidates", "observed_at", "selected", "inventory_sha256",
    "active_before", "selected_bytes", "active_after", "policy", "protections"})
SCHEMA = "amasi267_retention_windows_receipt_v1"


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
    def pairs(rows):
        result = {}
        for key, value in rows:
            need(key not in result, "ARCHIVE_DUPLICATE_JSON_KEY")
            result[key] = value
        return result
    def invalid(_):
        raise ArchiveRejected("ARCHIVE_NONFINITE_JSON")
    try:
        result = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)
    except (ValueError, UnicodeError):
        raise ArchiveRejected("ARCHIVE_JSON_REJECTED") from None
    need(type(result) is dict, "ARCHIVE_JSON_REJECTED")
    return result


def present(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def identity(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            info.st_nlink, getattr(info, "st_file_attributes", 0)]


def plain(path, *, directory=False):
    info = path.lstat()
    need(path.resolve(strict=True) == path and not path.is_symlink()
         and not getattr(info, "st_file_attributes", 0) & 1024
         and (stat.S_ISDIR(info.st_mode) if directory else
              stat.S_ISREG(info.st_mode) and info.st_nlink == 1),
         "ARCHIVE_WINDOWS_PATH_REJECTED")
    return info


def read(path, limit=MAX_METADATA):
    before = plain(path)
    need(0 < before.st_size <= limit, "ARCHIVE_METADATA_SIZE_REJECTED")
    raw = path.read_bytes()
    need(len(raw) == before.st_size and identity(plain(path)) == identity(before),
         "ARCHIVE_FILE_CHANGED")
    return raw


def digest(path, limit):
    before = plain(path)
    need(0 < before.st_size <= limit, "ARCHIVE_CIPHERTEXT_SIZE_REJECTED")
    value = hashlib.sha256()
    length = 0
    with path.open("rb") as incoming:
        for block in iter(lambda: incoming.read(1024**2), b""):
            length += len(block)
            need(length <= before.st_size, "ARCHIVE_FILE_CHANGED")
            value.update(block)
    need(length == before.st_size and identity(plain(path)) == identity(before),
         "ARCHIVE_FILE_CHANGED")
    return value.hexdigest()


def inventory(path, exporter):
    plain(path, directory=True)
    exporter.private_acl(path)
    entries = list(path.iterdir())
    need(len(entries) <= MAX_ENTRIES, "ARCHIVE_ENTRY_LIMIT")
    result = {}
    for entry in entries:
        exporter.private_acl(entry)
        info = plain(entry)
        need(0 <= info.st_size <= MAX_ACTIVE, "ARCHIVE_ENTRY_SIZE_REJECTED")
        result[entry.name] = identity(info)
    return result


def capacity(entries):
    count = sum(name.endswith(".tar.age") or ".partial-" in name for name in entries)
    size = sum(row[2] for row in entries.values())
    return {"count": count, "all_bytes": size}


def timestamp(value):
    need(type(value) is str and len(value) <= 64, "ARCHIVE_TIME_REJECTED")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ArchiveRejected("ARCHIVE_TIME_REJECTED") from None
    need(parsed.tzinfo is not None and parsed.utcoffset() is not None
         and parsed.timestamp() <= time.time(), "ARCHIVE_TIME_REJECTED")
    return parsed.timestamp()


def group_names(identifier):
    need(type(identifier) is str and ID.fullmatch(identifier), "ARCHIVE_ID_REJECTED")
    return {identifier + ".tar.age", identifier + ".json",
            identifier + "-active-owner-restore-proof.json"}


def snapshot_metadata(value, identifier):
    need(type(value.get("schema")) is int and value["schema"] == 1
         and value.get("snapshot_id") == identifier
         and value.get("machine_id_sha256") == HOST
         and type(value.get("source_sha")) is str and SOURCE_RE.fullmatch(value["source_sha"])
         and value["source_sha"] not in {OLD_SOURCE, SOURCE}
         and type(value.get("cipher_bytes")) is int and 0 < value["cipher_bytes"] <= MAX_VAULT
         and type(value.get("cipher_sha256")) is str and HEX.fullmatch(value["cipher_sha256"]),
         "ARCHIVE_HISTORICAL_METADATA_REJECTED")
    timestamp(value.get("completed_at"))


def anchors_and_candidates(path, exporter):
    entries = inventory(path, exporter)
    need(capacity(entries)["all_bytes"] <= MAX_ACTIVE, "ARCHIVE_LOCAL_CAPACITY_DRIFT")
    anchors = set()
    anchor_files = {}
    for name in entries:
        if name.endswith(".latest.json"):
            raw = read(path / name)
            anchor_files[name] = {"sha256": sha(raw), "identity": entries[name]}
            value = parse(raw)
            identifier = value.get("snapshot_id")
            if identifier is not None:
                need(type(identifier) is str and ID.fullmatch(identifier), "ARCHIVE_ANCHOR_REJECTED")
                anchors.add(identifier)
    need("success.latest.json" in anchor_files, "ARCHIVE_SUCCESS_ANCHOR_MISSING")
    success = parse(read(path / "success.latest.json"))
    sid = success.get("snapshot_id")
    need(type(sid) is str and ID.fullmatch(sid) and success.get("success") is True
         and success.get("ciphertext_export_verified") is True,
         "ARCHIVE_SUCCESS_ANCHOR_REJECTED")
    latest_metadata_raw = read(path / (sid + ".json"))
    latest_metadata = parse(latest_metadata_raw)
    need(latest_metadata.get("snapshot_id") == sid
         and latest_metadata.get("cipher_sha256") == success.get("cipher_sha256")
         and latest_metadata.get("cipher_bytes") == success.get("cipher_bytes")
         and latest_metadata.get("source_sha") == OLD_SOURCE,
         "ARCHIVE_LATEST_BINDING_REJECTED")
    need(digest(path / (sid + ".tar.age"), MAX_ACTIVE) == success["cipher_sha256"]
         and plain(path / (sid + ".tar.age")).st_size == success["cipher_bytes"],
         "ARCHIVE_LATEST_COPY_REJECTED")
    anchor_files[sid + ".json"] = {"sha256": sha(latest_metadata_raw), "identity": entries[sid + ".json"]}
    anchor_files[sid + ".tar.age"] = {"sha256": success["cipher_sha256"], "identity": entries[sid + ".tar.age"]}
    candidates = []
    for name in sorted(entries):
        if not name.endswith(".tar.age"):
            continue
        identifier = name[:-8]
        if not ID.fullmatch(identifier) or identifier in anchors:
            continue
        allowed = group_names(identifier)
        actual = {n for n in entries if n.startswith(identifier)}
        if not {identifier + ".tar.age", identifier + ".json"} <= actual or not actual <= allowed:
            continue
        raw = read(path / (identifier + ".json"))
        value = parse(raw)
        if value.get("source_sha") in {OLD_SOURCE, SOURCE}:
            continue
        snapshot_metadata(value, identifier)
        need(entries[name][2] == value["cipher_bytes"]
             and digest(path / name, MAX_VAULT) == value["cipher_sha256"],
             "ARCHIVE_HISTORICAL_COPY_REJECTED")
        proof_name = identifier + "-active-owner-restore-proof.json"
        if proof_name in actual:
            proof = parse(read(path / proof_name))
            need(proof.get("snapshot_id") == identifier
                 and proof.get("cipher_sha256") == value["cipher_sha256"]
                 and proof.get("source_sha") == value["source_sha"],
                 "ARCHIVE_RESTORE_PROOF_REJECTED")
        candidates.append({"snapshot_id": identifier, "cipher_sha256": value["cipher_sha256"],
            "cipher_bytes": value["cipher_bytes"], "metadata_sha256": sha(raw),
            "metadata_bytes": len(raw), "metadata_canonical_sha256": sha(canonical(value))})
    need(inventory(path, exporter) == entries, "ARCHIVE_LOCAL_INVENTORY_CHANGED")
    need(MIN_GROUPS <= len(candidates) <= MAX_ENTRIES, "ARCHIVE_MATCHING_COPIES_INSUFFICIENT")
    return candidates, entries, anchor_files


def validate_plan(plan, candidates, binding, entries):
    need(type(plan) is dict and set(plan) == PLAN_FIELDS and plan["schema"] == "amasi267_retention_plan_v1"
         and plan["ok"] is True and plan["source_sha"] == SOURCE
         and plan["binding"] == binding and plan["binding_sha256"] == sha(canonical(binding))
         and plan["local_candidates"] == candidates and plan["candidates_sha256"] == sha(canonical(candidates)),
         "ARCHIVE_HOST_PLAN_REJECTED")
    expected_policy = {"min_groups": MIN_GROUPS, "max_groups": MAX_GROUPS,
        "vault_limit_bytes": MAX_VAULT, "combined_limit_bytes": MAX_COMBINED,
        "min_free_bytes": MIN_FREE}
    need(plan["policy"] == expected_policy and plan["protections"] == {
        "current_sources_excluded": True, "latest_anchors_preserved": True,
        "most_recent_two_preserved": True, "partials_preserved": True}, "ARCHIVE_POLICY_REJECTED")
    need(type(plan["selected"]) is list and MIN_GROUPS <= len(plan["selected"]) <= MAX_GROUPS,
         "ARCHIVE_SELECTION_COUNT_REJECTED")
    known = {row["snapshot_id"]: row for row in candidates}
    identifiers = set()
    files = []
    for row in plan["selected"]:
        need(type(row) is dict and set(row) == SELECTED_FIELDS, "ARCHIVE_SELECTED_SHAPE_REJECTED")
        identifier = row["snapshot_id"]
        need(identifier in known and identifier not in identifiers, "ARCHIVE_SELECTION_REJECTED")
        identifiers.add(identifier)
        candidate = known[identifier]
        need(row["cipher_sha256"] == candidate["cipher_sha256"]
             and row["cipher_bytes"] == candidate["cipher_bytes"]
             and row["metadata_canonical_sha256"] == candidate["metadata_canonical_sha256"]
             and row["windows_metadata_sha256"] == candidate["metadata_sha256"]
             and row["windows_metadata_bytes"] == candidate["metadata_bytes"]
             and type(row["source_sha"]) is str and SOURCE_RE.fullmatch(row["source_sha"])
             and row["source_sha"] not in {OLD_SOURCE, SOURCE}, "ARCHIVE_SELECTED_BINDING_REJECTED")
        timestamp(row["completed_at"])
        for name in sorted(group_names(identifier) & set(entries)):
            path = DESTINATION / name
            raw = None if name.endswith(".tar.age") else read(path)
            wanted = row["cipher_sha256"] if raw is None else sha(raw)
            if name == identifier + ".json":
                need(wanted == candidate["metadata_sha256"] and len(raw) == candidate["metadata_bytes"],
                     "ARCHIVE_SELECTED_METADATA_CHANGED")
            files.append({"name": name, "bytes": entries[name][2], "sha256": wanted,
                          "identity": entries[name]})
    size = sum(row["bytes"] for row in files)
    after = {name: value for name, value in entries.items() if name not in {row["name"] for row in files}}
    need(size <= MAX_VAULT and capacity(after)["count"] <= 16
         and capacity(after)["all_bytes"] + MAX_METADATA <= MAX_ACTIVE,
         "ARCHIVE_PROJECTED_CAPACITY_REJECTED")
    return files


def load_exporter(context):
    owner = context.owner
    for name, pin in owner.PARENT_PINS.items():
        owner.pinned_file(owner.WINDOWS_PARENT / name, pin)
    file = owner.OLD_WINDOWS / "export_active_backup.py"
    owner.pinned_file(file, owner.WINDOWS_PINS[file.name])
    raw = read(file, 128 * 1024)
    module = context.continuation.module_from(raw, "retention267_reviewed_exporter", file)
    need(module.DESTINATION == DESTINATION and module.RECOVERY_ROOT == DESTINATION.parent
         and module.MAX_SNAPSHOTS == 20 and module.MAX_CIPHER == MAX_ACTIVE
         and module.SOURCE == OLD_SOURCE, "ARCHIVE_EXPORTER_CONTRACT_REJECTED")
    module.private_acl(DESTINATION.parent)
    return module


def write_exclusive(path, value, exporter):
    need(not present(path), "ARCHIVE_JOURNAL_COLLISION")
    raw = canonical(value) + b"\n"
    with path.open("xb") as target:
        exporter.private_acl(path)
        target.write(raw)
        target.flush()
        os.fsync(target.fileno())
    exporter.private_acl(path)
    need(read(path, 1024**2) == raw, "ARCHIVE_JOURNAL_READBACK_REJECTED")


def verify_file(path, row, exporter):
    exporter.private_acl(path)
    need(identity(plain(path)) == row["identity"] and digest(path, MAX_ACTIVE) == row["sha256"],
         "ARCHIVE_SELECTED_FILE_CHANGED")


def protected_unchanged(anchors, exporter):
    for name, row in anchors.items():
        exporter.private_acl(DESTINATION / name)
        need(identity(plain(DESTINATION / name)) == row["identity"]
             and digest(DESTINATION / name, MAX_ACTIVE) == row["sha256"],
             "ARCHIVE_PROTECTED_ANCHOR_CHANGED")


def local_archive(plan, files, entries, anchors, exporter, context):
    need(os.name == "nt", "ARCHIVE_WINDOWS_REQUIRED")
    need(not present(VAULT) and not present(JOURNAL), "ARCHIVE_PRIOR_ATTEMPT_EXISTS")
    plain(DESTINATION.parent, directory=True)
    exporter.private_acl(DESTINATION.parent)
    need(shutil.disk_usage(DESTINATION).free >= MIN_FREE,
         "ARCHIVE_PHYSICAL_HEADROOM_REQUIRED")
    need(inventory(DESTINATION, exporter) == entries, "ARCHIVE_LOCAL_INVENTORY_CHANGED")
    protected_unchanged(anchors, exporter)
    for row in files:
        verify_file(DESTINATION / row["name"], row, exporter)
    JOURNAL.mkdir()
    exporter.private_acl(JOURNAL)
    write_exclusive(JOURNAL / "intent.json", {"schema": "amasi267_local_archive_intent_v1",
        "source_sha": SOURCE, "failed_record_sha256": FAILED_SHA, "binding": context.binding,
        "plan_sha256": sha(canonical(plan)), "files": files,
        "anchors": anchors, "active_before": entries, "retry_permitted": False}, exporter)
    VAULT.mkdir()
    exporter.private_acl(VAULT)
    need(plain(VAULT, directory=True).st_dev == plain(DESTINATION, directory=True).st_dev,
         "ARCHIVE_SAME_VOLUME_REQUIRED")
    for number, row in enumerate(files):
        context.immutable.unchanged()
        source, destination = DESTINATION / row["name"], VAULT / row["name"]
        verify_file(source, row, exporter)
        need(not present(destination), "ARCHIVE_DESTINATION_COLLISION")
        write_exclusive(JOURNAL / ("%04d-intent.json" % number), row, exporter)
        # On the required Windows platform os.rename refuses existing targets;
        # same-device validation prevents a copy/delete fallback.
        os.rename(source, destination)
        need(not present(source), "ARCHIVE_SOURCE_STILL_PRESENT")
        verify_file(destination, row, exporter)
        write_exclusive(JOURNAL / ("%04d-complete.json" % number), row, exporter)
    wanted_names = {row["name"] for row in files}
    need(set(inventory(VAULT, exporter)) == wanted_names, "ARCHIVE_VAULT_INVENTORY_REJECTED")
    after = inventory(DESTINATION, exporter)
    need(after == {name: row for name, row in entries.items() if name not in wanted_names},
         "ARCHIVE_UNSELECTED_ENTRY_CHANGED")
    protected_unchanged(anchors, exporter)
    for row in files:
        verify_file(VAULT / row["name"], row, exporter)
    active, archived = capacity(after), sum(row["bytes"] for row in files)
    need(active["count"] <= 16 and active["all_bytes"] + archived <= MAX_COMBINED
         and archived <= MAX_VAULT and shutil.disk_usage(DESTINATION).free >= MIN_FREE,
         "ARCHIVE_FINAL_CAPACITY_REJECTED")
    result = {"schema": "amasi267_local_archive_complete_v1", "ok": True,
        "plan_sha256": sha(canonical(plan)), "groups": len(plan["selected"]),
        "files": len(files), "archived_bytes": archived, "active_after": active,
        "selected_bytes_preserved": True, "anchors_preserved": True,
        "partials_preserved": True, "no_deleted": True, "retry_permitted": False}
    write_exclusive(JOURNAL / "complete.json", result, exporter)
    return result


def restore_original_task(context, anchors, exporter):
    owner = context.owner
    context.immutable.unchanged()
    protected_unchanged(anchors, exporter)
    # This operation contains no activation, but re-observe the original host
    # profile and prepared/base-journal frontier before enabling its exporter.
    context.remote_retention("admit", None)
    current = owner.task_operation(context.powershell, "inspect")
    owner.task_equivalent(context.original_task, current)
    owner.exporter_action(current, owner.OLD_WINDOWS)
    if current == context.original_task:
        return True
    need(current["state"] == "Disabled" and not owner.task_enabled(current),
         "ARCHIVE_TASK_STATE_CHANGED")
    resumed = owner.task_operation(context.powershell, "enable", current)
    need(resumed == context.original_task and resumed["state"] == "Ready"
         and owner.task_enabled(resumed), "ARCHIVE_ORIGINAL_TASK_NOT_RESTORED")
    return True


def archive_for_recovery(context, record, checkpoint):
    exporter = None
    anchors = None
    disable_requested = False
    result = {"schema": SCHEMA, "ok": False, "retention_completed": False,
        "original_task_restored": False, "activation_performed": False,
        "retry_permitted": False, "local_archive_requested": False,
        "local_archive_outcome_unknown": False, "host_archive_requested": False,
        "host_archive_outcome_unknown": False}
    try:
        need(os.name == "nt", "ARCHIVE_WINDOWS_REQUIRED")
        need(context.binding == {"schema": "amasi267_retention_binding_v1",
            "source_sha": SOURCE, "failed_record_sha256": FAILED_SHA,
            "prepared_profile_sha256": PROFILE_SHA}, "ARCHIVE_BINDING_REJECTED")
        need(not present(VAULT) and not present(JOURNAL), "ARCHIVE_PRIOR_ATTEMPT_EXISTS")
        context.immutable.unchanged()
        exporter = load_exporter(context)
        record["phase"] = "retention_local_copy_verification"
        checkpoint(record)
        print("AMASI267_RETENTION_VERIFYING_EXISTING_COPIES", flush=True)
        candidates, entries, anchors = anchors_and_candidates(DESTINATION, exporter)
        need(shutil.disk_usage(DESTINATION).free >= MIN_FREE,
             "ARCHIVE_PHYSICAL_HEADROOM_REQUIRED")
        plan = context.remote_retention("plan", candidates)
        files = validate_plan(plan, candidates, context.binding, entries)
        record["retention_plan"] = plan
        record["retention_local_files"] = files
        record["phase"] = "retention_plan_verified"
        checkpoint(record)
        need(context.owner.task_operation(context.powershell, "inspect") == context.original_task,
             "ARCHIVE_ORIGINAL_TASK_CHANGED")
        need(inventory(DESTINATION, exporter) == entries, "ARCHIVE_LOCAL_INVENTORY_CHANGED")
        record["phase"] = "retention_windows_task_disable_requested"
        checkpoint(record)
        disable_requested = True
        disabled = context.owner.task_operation(context.powershell, "disable", context.original_task)
        context.owner.task_equivalent(context.original_task, disabled)
        context.owner.exporter_action(disabled, context.owner.OLD_WINDOWS)
        need(disabled["state"] == "Disabled" and not context.owner.task_enabled(disabled),
             "ARCHIVE_TASK_PAUSE_UNVERIFIED")
        record["retention_disabled_task"] = disabled
        record["phase"] = "retention_local_archive_requested"
        result.update(local_archive_requested=True, local_archive_outcome_unknown=True)
        record["retention_receipt"] = dict(result)
        checkpoint(record)
        print("AMASI267_RETENTION_ARCHIVING_VERIFIED_WINDOWS_COPIES", flush=True)
        local = local_archive(plan, files, entries, anchors, exporter, context)
        record["retention_local_complete"] = local
        result["local_archive_outcome_unknown"] = False
        record["phase"] = "retention_host_archive_requested"
        result.update(host_archive_requested=True, host_archive_outcome_unknown=True)
        record["retention_receipt"] = dict(result)
        checkpoint(record)
        print("AMASI267_RETENTION_ARCHIVING_VERIFIED_HOST_COPIES", flush=True)
        host = context.remote_retention("apply", plan)
        record["retention_host_complete"] = host
        checkpoint(record)
        need(host.get("schema") == "amasi267_retention_apply_v1"
             and all(host.get(k) is True for k in ("ok", "complete", "no_deleted", "all_bytes_preserved", "active_caps_unchanged"))
             and host.get("activation_performed") is False and host.get("retry_permitted") is False
             and host.get("plan_sha256") == sha(canonical(plan))
             and host.get("binding_sha256") == sha(canonical(context.binding)),
             "ARCHIVE_HOST_COMPLETION_REJECTED")
        result["host_archive_outcome_unknown"] = False
        record["phase"] = "retention_restore_original_task_requested"
        record["retention_receipt"] = dict(result)
        checkpoint(record)
        result["original_task_restored"] = restore_original_task(context, anchors, exporter)
        disable_requested = False
        result.update(ok=True, retention_completed=True, groups=len(plan["selected"]),
            windows_archived_bytes=local["archived_bytes"], selected_bytes_preserved=True,
            no_deleted=True, active_caps_unchanged=True, plan_sha256=sha(canonical(plan)))
        record["retention_receipt"] = result
        record["phase"] = "retention_complete_original_task_restored"
        checkpoint(record)
        print("AMASI267_RETENTION_COMPLETE_ORIGINAL_BACKUP_TASK_VERIFIED", flush=True)
        return result
    except Exception as error:
        if disable_requested and exporter is not None and anchors is not None:
            try:
                result["original_task_restored"] = restore_original_task(context, anchors, exporter)
            except Exception:
                result["original_task_restored"] = False
        known = (ArchiveRejected, context.owner.Blocked, context.continuation.Blocked,
                 getattr(context, "recovery_blocked", ArchiveRejected))
        code = str(error) if isinstance(error, known) else "ARCHIVE_OPERATION_REVIEW_REQUIRED"
        if re.fullmatch(r"[A-Z][A-Z0-9_]{1,120}", code) is None:
            code = "ARCHIVE_OPERATION_REVIEW_REQUIRED"
        result["reason_code"] = code
        record["retention_receipt"] = result
        try:
            checkpoint(record)
        except Exception:
            pass
        raise ArchiveRejected(code) from None
