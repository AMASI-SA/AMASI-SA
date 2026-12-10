#!/usr/bin/env python3
"""Read only the stopped #267 attempt and backup-capacity metadata.

The generated delivery embeds the independently reviewed host observer. It
does not capture/export a backup, change retention, resume an attempt, or run
the activation launcher. Private backup records are never printed.
"""
import argparse
import base64
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

SCHEMA = "amasi267_backup_capacity_owner_v1"
SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
OLD_SOURCE = "51ddec9ea34dfd6de98c1a4e4007ec9753b0029c"
PACKAGE_SHA256 = "3b0e0eeacad6973b24b7d83567ec3117df6a835e0ad7cc35087760985c93aee4"
PUBLICATION_SHA256 = "6677af5091d663ea10f3d32e5b3c9cc5ce89ce5e75c1e235fbe9124ad3e003f1"
PARENT = Path("C:/Users/amasi/AppData/Local/AMASI/OVH-Setup/chatwoot-migration")
DESTINATION = Path("C:/Users/amasi/AMASI-OVH-Recovery/chatwoot-active")
ATTEMPT = "activation-267-e478f145-continuation-v1.json"
HOST_SOURCE_B64 = "UNBOUND"
HOST_SOURCE_SHA256 = "UNBOUND"
MAX_BYTES = 3 * 1024**3
MAX_SNAPSHOTS = 20
MAX_METADATA = 128 * 1024
FAILED_FIELDS = frozenset({
    "schema", "source_sha", "supplement_package_sha256", "publication_sha256",
    "original_record_sha256", "purpose_attempt_sha256", "transfer_sha256",
    "attempt_id", "started_at_unix", "phase", "activation_requested",
    "activation_performed", "retry_permitted", "host_begin", "prepare",
    "capture-prior-backup", "reason_code", "prior_windows_task_resumed",
    "activation_outcome_unknown",
})


class Blocked(Exception):
    pass


def need(value, code):
    if not value:
        raise Blocked(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def parse(raw):
    def unique(rows):
        result = {}
        for key, value in rows:
            need(key not in result, "DUPLICATE_JSON_KEY")
            result[key] = value
        return result
    def nonfinite(_):
        raise Blocked("NONFINITE_JSON_VALUE")
    try:
        return json.loads(raw, object_pairs_hook=unique, parse_constant=nonfinite)
    except (ValueError, UnicodeError):
        raise Blocked("PRIVATE_JSON_READ_REJECTED") from None


def regular(path, maximum):
    info = path.lstat()
    need(path.resolve(strict=True) == path and not path.is_symlink()
         and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
         and not getattr(info, "st_file_attributes", 0) & 1024
         and 0 <= info.st_size <= maximum, "OWNER_FILE_METADATA_REJECTED")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def read(path, maximum=2 * 1024**2):
    before = regular(path, maximum)
    raw = path.read_bytes()
    need(len(raw) == before[2] and regular(path, maximum) == before,
         "OWNER_FILE_CHANGED_DURING_READ")
    return raw


def directory(path):
    info = path.lstat()
    need(path.resolve(strict=True) == path and not path.is_symlink()
         and stat.S_ISDIR(info.st_mode)
         and not getattr(info, "st_file_attributes", 0) & 1024,
         "OWNER_DIRECTORY_REJECTED")


def digest_file(path, expected_bytes):
    before = regular(path, MAX_BYTES)
    need(before[2] == expected_bytes, "OWNER_CIPHERTEXT_SIZE_CHANGED")
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            total += len(block)
            need(total <= expected_bytes, "OWNER_CIPHERTEXT_SIZE_CHANGED")
            digest.update(block)
    need(total == expected_bytes and regular(path, MAX_BYTES) == before,
         "OWNER_CIPHERTEXT_CHANGED_DURING_READ")
    return digest.hexdigest()


def inspect_failure(raw):
    value = parse(raw)
    need(type(value) is dict and set(value) == FAILED_FIELDS,
         "STOPPED_CONTINUATION_SHAPE_REJECTED")
    need(value["schema"] == "amasi267_owner_continuation_v1"
         and value["source_sha"] == SOURCE
         and value["supplement_package_sha256"] == PACKAGE_SHA256
         and value["publication_sha256"] == PUBLICATION_SHA256
         and value["phase"] == "capture-prior-backup_requested"
         and value["reason_code"] == "NO_SWITCH_STARTED"
         and all(value[k] is False for k in (
             "activation_requested", "activation_performed", "retry_permitted",
             "prior_windows_task_resumed", "activation_outcome_unknown")),
         "STOPPED_CONTINUATION_FRONTIER_REJECTED")
    prepare, capture = value["prepare"], value["capture-prior-backup"]
    for record, stage in ((prepare, "prepare"), (capture, "capture-prior-backup")):
        need(type(record) is dict and record.get("schema") == "amasi-267-owner-stage-v1"
             and record.get("source_sha") == SOURCE and record.get("stage") == stage
             and record.get("activation_performed") is False
             and record.get("safe_to_resume_old_task") is True,
             "STOPPED_STAGE_REJECTED")
    need(prepare.get("ok") is True and prepare.get("reason_code") == "PREPARE_PASS"
         and type(prepare.get("profile_sha256")) is str
         and re.fullmatch(r"[0-9a-f]{64}", prepare["profile_sha256"])
         and capture.get("ok") is False and capture.get("reason_code") == "NO_SWITCH_STARTED"
         and capture.get("failure_reason_code") == "BACKUP_RETENTION_CAP_REACHED"
         and capture.get("partial_state_retained") is False,
         "STOPPED_RETENTION_FAILURE_REJECTED")
    need(type(value["started_at_unix"]) is int and value["started_at_unix"] > 0,
         "STOPPED_ATTEMPT_TIME_REJECTED")
    return {"record_sha256": sha(raw), "phase": value["phase"],
            "failure_reason_code": capture["failure_reason_code"],
            "prepare_profile_sha256": prepare["profile_sha256"],
            "started_at_unix": value["started_at_unix"],
            "activation_requested": False, "activation_performed": False}


def inventory_entries(path):
    directory(path)
    entries = list(path.iterdir())
    need(len(entries) <= 512, "OWNER_BACKUP_ENTRY_LIMIT")
    return {entry.name: regular(entry, MAX_BYTES) for entry in entries}


def inspect_windows(path):
    entries = inventory_entries(path)
    complete = [name for name in entries if name.endswith(".tar.age")]
    partial = [name for name in entries if ".partial-" in name and name not in complete]
    used = sum(value[2] for value in entries.values())
    count = len(complete) + len(partial)
    latest = {"present": "success.latest.json" in entries,
              "ciphertext_copy_verified": False,
              "application_restore_verified": False}
    if latest["present"]:
        result = parse(read(path / "success.latest.json", MAX_METADATA))
        identifier = result.get("snapshot_id") if type(result) is dict else None
        need(type(identifier) is str and re.fullmatch(r"cw-[A-Za-z0-9-]{8,100}", identifier),
             "OWNER_LATEST_SNAPSHOT_ID_REJECTED")
        metadata = parse(read(path / (identifier + ".json"), MAX_METADATA))
        length, expected = result.get("cipher_bytes"), result.get("cipher_sha256")
        need(result.get("success") is True and result.get("ciphertext_export_verified") is True
             and type(length) is int and 0 < length <= MAX_BYTES
             and type(expected) is str and re.fullmatch(r"[0-9a-f]{64}", expected)
             and type(metadata) is dict and metadata.get("snapshot_id") == identifier
             and metadata.get("cipher_bytes") == length and metadata.get("cipher_sha256") == expected,
             "OWNER_LATEST_COPY_METADATA_REJECTED")
        need(digest_file(path / (identifier + ".tar.age"), length) == expected,
             "OWNER_LATEST_CIPHERTEXT_HASH_REJECTED")
        latest.update(ciphertext_copy_verified=True, cipher_bytes=length,
                      expected_prior_source=metadata.get("source_sha") == OLD_SOURCE)
    need(inventory_entries(path) == entries, "OWNER_BACKUP_CHANGED_DURING_OBSERVATION")
    return {"complete_count": len(complete), "partial_count": len(partial),
            "counted_snapshots": count, "all_file_bytes": used,
            "snapshot_limit": MAX_SNAPSHOTS, "byte_limit": MAX_BYTES,
            "count_limit_reached": count >= MAX_SNAPSHOTS,
            "capacity_without_incoming_bytes": used + MAX_METADATA <= MAX_BYTES,
            "incoming_ciphertext_headroom_bytes": max(0, MAX_BYTES - used - MAX_METADATA),
            "disk_free_bytes": shutil.disk_usage(path).free,
            "latest_success": latest, "private_acl_check_performed": False,
            "stable_observation": True}


def run_host():
    need(re.fullmatch(r"[0-9a-f]{64}", HOST_SOURCE_SHA256) is not None,
         "HOST_OBSERVER_NOT_BOUND")
    try:
        source = base64.b64decode(HOST_SOURCE_B64, validate=True)
    except (ValueError, TypeError):
        raise Blocked("HOST_OBSERVER_NOT_BOUND") from None
    need(0 < len(source) <= 128 * 1024 and sha(source) == HOST_SOURCE_SHA256,
         "HOST_OBSERVER_HASH_REJECTED")
    ssh = shutil.which("ssh.exe")
    need(ssh is not None, "SSH_EXECUTABLE_MISSING")
    executable = Path(ssh).resolve(strict=True)
    info = executable.lstat()
    need(stat.S_ISREG(info.st_mode) and not executable.is_symlink()
         and not getattr(info, "st_file_attributes", 0) & 1024,
         "SSH_EXECUTABLE_REJECTED")
    command = [str(executable), "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
               "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15",
               "-o", "ServerAliveCountMax=3", "amasi-ovh", "sudo -n /usr/bin/python3 -I -B -"]
    process = subprocess.run(command, input=source, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=180, check=False)
    need(process.returncode in (0, 2) and 0 < len(process.stdout) <= 65536,
         "HOST_OBSERVATION_TRANSPORT_FAILED")
    result = parse(process.stdout)
    need(type(result) is dict and result.get("schema") == "amasi267_retention_observation_v1"
         and result.get("read_only") is True and result.get("activation_performed") is False
         and (process.returncode == 0) is (result.get("ok") is True),
         "HOST_OBSERVATION_RECEIPT_REJECTED")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observe-only", action="store_true", required=True)
    parser.parse_args(argv)
    sys.dont_write_bytecode = True
    result = {"schema": SCHEMA, "source_sha": SOURCE, "ok": False,
              "read_only": True, "activation_performed": False,
              "retention_changed": False, "retry_permitted": False}
    try:
        need(os.name == "nt", "OWNER_WINDOWS_REQUIRED")
        need(str(PARENT).replace("\\", "/").casefold() ==
             (os.environ.get("LOCALAPPDATA", "") + "/AMASI/OVH-Setup/chatwoot-migration").replace("\\", "/").casefold(),
             "APPROVED_WINDOWS_OWNER_REQUIRED")
        directory(PARENT)
        raw = read(PARENT / ATTEMPT)
        result["stopped_attempt"] = inspect_failure(raw)
        print("AMASI267_BACKUP_CAPACITY_READING_ONLY", flush=True)
        print("AMASI267_WINDOWS_BACKUP_INVENTORY_RUNNING", flush=True)
        result["windows"] = inspect_windows(DESTINATION)
        print("AMASI267_HOST_BACKUP_INVENTORY_RUNNING", flush=True)
        result["host"] = run_host()
        need(read(PARENT / ATTEMPT) == raw, "STOPPED_ATTEMPT_CHANGED_DURING_OBSERVATION")
        result["stopped_continuation_record_untouched"] = True
        result["ok"] = result["host"]["ok"] is True
        result["observed_at_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
    except Exception as error:
        code = str(error) if type(error) is Blocked else "BACKUP_CAPACITY_OBSERVATION_REVIEW_REQUIRED"
        result["reason_code"] = code if re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", code) else "BACKUP_CAPACITY_OBSERVATION_REVIEW_REQUIRED"
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
