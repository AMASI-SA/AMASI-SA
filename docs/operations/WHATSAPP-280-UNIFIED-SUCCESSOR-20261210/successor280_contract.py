"""Offline release inputs and independently retained predecessor evidence.

This module has no SSH, Docker, systemd, provider or publication operations.
Digests bind supplied records; they do not establish that a host was observed.
The operator must obtain the expected digests through the existing independent
review channel. In particular a failed #267 export is not a successful backup.
All H0, frontier, backup and runtime records remain private.
"""
import copy
import datetime as dt
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import types
from dataclasses import dataclass


SHA = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
SOURCE = re.compile(r"[0-9a-f]{40}\Z", re.ASCII)
IMAGE = re.compile(r"sha256:[0-9a-f]{64}\Z", re.ASCII)
IDENTITY_KEYS = frozenset({"source_sha", "receipt_sha256", "image_id", "runtime_sha256",
    "activation_sha256", "profile_sha256", "worker_files_sha256", "helper_files_sha256",
    "windows_task_sha256"})
H0_KEYS = IDENTITY_KEYS | frozenset({"schema", "observed_at", "loaded_source_sha",
    "loaded_runtime_sha256", "containers", "native_snapshot", "native_environment",
    "native_environment_literals"})
H0_SCHEMA = "amasi_ovh_successor_h0_v1"
PREDECESSOR_SCHEMA = "amasi_ovh_accepted_predecessor_v1"
FRONTIER_SCHEMA = "amasi_ovh_unified_frontier_review_v1"
FRONTIER_FIELDS = frozenset({"schema", "decision", "reviewed_at", "attempt_namespace",
    "owner_result_sha256", "failure_readout_sha256", "predecessor_sha256",
    "offhost_metadata_sha256", "offhost_ack_sha256", "current_operation_sha256"})
OWNER_FIELDS = frozenset({"schema", "source_sha", "revision", "ok", "reason_code",
    "profile_sha256", "activation_requested", "activation_performed",
    "activation_outcome_unknown", "windows_task_outcome_unknown",
    "original_local_records_untouched", "prior_windows_task_resumed", "retry_permitted",
    "handset_verified", "final_proof"})
REVIEWED_RUBYOPT = "-r/amasi-infra/ruby_proxy_route.rb"
TOP_ENTRIES = frozenset({"release-receipt.json", "chatwoot-image.tar.gz",
    "agentbot_update.py", "AGENTBOT_UPDATE.md", "mezan_catalog_control.py", "worker"})


class Rejected(ValueError):
    """A fixed, non-sensitive diagnostic; never include source record values."""


def need(condition, code):
    if not condition:
        raise Rejected(code)


def canonical(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise Rejected("invalid_record") from None


def digest(raw):
    need(type(raw) is bytes, "record_bytes_required")
    return hashlib.sha256(raw).hexdigest()


def _pairs(items):
    result = {}
    for key, value in items:
        need(key not in result, "duplicate_record_key")
        result[key] = value
    return result


def parse(raw, expected_sha256, *, limit=1024 * 1024):
    need(type(expected_sha256) is str and SHA.fullmatch(expected_sha256)
         and type(raw) is bytes and 0 < len(raw) <= limit
         and digest(raw) == expected_sha256, "independent_record_hash_mismatch")
    try:
        value = json.loads(raw, object_pairs_hook=_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(Rejected("invalid_record")))
    except (ValueError, UnicodeError, RecursionError):
        raise Rejected("invalid_record") from None
    need(type(value) is dict, "object_record_required")
    canonical(value)
    return value


def file_digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def _plain(path):
    path = Path(path)
    try:
        info = path.lstat()
        need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
             and path.absolute() == path.resolve(strict=True)
             and not info.st_mode & 0o022, "unsafe_offline_input_file")
    except OSError:
        raise Rejected("offline_input_unavailable") from None
    return info


def _file_identity(info):
    return (info.st_dev, info.st_ino, info.st_nlink, info.st_mode, info.st_uid,
            info.st_gid, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _read_stable(path, limit):
    before = _plain(path)
    need(0 < before.st_size <= limit, "offline_input_size_invalid")
    descriptor = None
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        need(_file_identity(os.fstat(descriptor)) == _file_identity(before), "offline_input_changed")
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = None
            data = stream.read(limit + 1)
            need(_file_identity(os.fstat(stream.fileno())) == _file_identity(before), "offline_input_changed")
        need(len(data) == before.st_size and _file_identity(_plain(path)) == _file_identity(before),
             "offline_input_changed")
        return data, _file_identity(before)
    except OSError:
        raise Rejected("offline_input_unavailable") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


@dataclass(frozen=True)
class ReleaseInputs:
    bundle: Path
    identity: dict
    receipt: dict
    api: object

    def public(self):
        return {"schema": "amasi_ovh_unified_release_inputs_v1",
            "state": "RELEASE_INPUTS_VERIFIED_ONLY", **copy.deepcopy(self.identity),
            "worker_files": len(self.receipt["runtime_files"]),
            "checks": sorted(self.receipt["checks"]), "profile_prepared": False,
            "host_verified": False, "activation_performed": False}


def verify_release_inputs(bundle, *, source_sha, receipt_sha256, image_id, updater_sha256):
    """Verify an already downloaded accepted bundle without legacy host guards.

    The accepted updater's original pure API and allowlists are used unchanged.
    This offline reader supports operator-owned files and never changes its
    OWNER_UID, host paths, apply command or any other updater global. The real
    host publisher must still apply its own root/path/ownership checks.
    """
    bundle = Path(bundle).absolute()
    need(type(source_sha) is str and SOURCE.fullmatch(source_sha)
         and type(image_id) is str and IMAGE.fullmatch(image_id)
         and type(updater_sha256) is str and SHA.fullmatch(updater_sha256),
         "accepted_release_pins_required")
    try:
        need(bundle == bundle.resolve(strict=True) and bundle.is_dir()
             and not bundle.stat().st_mode & 0o022, "unsafe_offline_bundle")
        need({p.name for p in bundle.iterdir()} == TOP_ENTRIES, "unexpected_bundle_inventory")
        _plain(bundle / "AGENTBOT_UPDATE.md")
        receipt_path = bundle / "release-receipt.json"
        receipt_raw, receipt_stat = _read_stable(receipt_path, 256 * 1024)
        receipt = parse(receipt_raw, receipt_sha256, limit=256 * 1024)
        updater = bundle / "agentbot_update.py"
        updater_raw, updater_stat = _read_stable(updater, 512 * 1024)
        need(digest(updater_raw) == updater_sha256 == receipt.get("updater_sha256"),
             "accepted_updater_mismatch")
        # Check the entire receipt-bound local origin, including both profile
        # helpers, before executing even the independently pinned updater.
        preliminary = receipt.get("runtime_files")
        profile_paths = {"deploy/persistent/open_composition_profile.py",
                         "deploy/persistent/unified_release_profile.py"}
        need(type(preliminary) is dict and profile_paths <= set(preliminary)
             and 10 <= len(preliminary) <= 200, "complete_unified_runtime_required")
        for name, expected in preliminary.items():
            need(type(name) is str and re.fullmatch(r"[A-Za-z0-9_./-]+", name)
                 and not name.startswith("/") and ".." not in PurePosixPath(name).parts
                 and PurePosixPath(name).parts[0] in {"ai", "intelligence_lab", "deploy"}
                 and type(expected) is str and SHA.fullmatch(expected), "invalid_runtime_path")
            target = bundle / "worker" / name
            _plain(target)
            need(file_digest(target) == expected, "runtime_source_mismatch")
        api = types.ModuleType("_successor280_verified_updater_" + updater_sha256)
        api.__file__ = str(updater)
        need(_file_identity(_plain(updater)) == updater_stat, "offline_input_changed")
        exec(compile(updater_raw, str(updater), "exec"), api.__dict__)
        need(_file_identity(_plain(updater)) == updater_stat, "offline_input_changed")
        expected_checks = set(api.CHECKS) | {api.META_CHECK, api.NEXT_CHECK, api.CSAT_CHECK}
        need(receipt.get("schema") == "mezan-csa-accepted-release-v1"
             and receipt.get("repository") == api.REPOSITORY
             and receipt.get("upstream_sha") == api.UPSTREAM
             and receipt.get("source_sha") == source_sha
             and receipt.get("image_id") == image_id
             and (receipt.get("os"), receipt.get("architecture")) == ("linux", "amd64")
             and type(receipt.get("image_size")) is int and 0 < receipt["image_size"] <= 16 * 1024**3,
             "accepted_release_identity_mismatch")
        checks = receipt.get("checks")
        need(type(checks) is list and all(type(x) is str for x in checks)
             and len(checks) == len(set(checks)) and set(checks) == expected_checks,
             "complete_unified_acceptance_required")
        need(type(receipt.get("run_url")) is str and re.fullmatch(
            r"https://github\.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/actions/runs/[0-9]+",
            receipt["run_url"]), "accepted_run_required")
        control = bundle / "mezan_catalog_control.py"
        _plain(control)
        need(file_digest(control) == receipt.get("catalog_control_sha256"), "catalog_control_mismatch")
        files = receipt.get("runtime_files")
        need(type(files) is dict and 10 <= len(files) <= 200
             and set(api.STATIC_WORKER_FILES) | set(api.V2_RUNTIME_SOURCES)
                 | set(api.PROFILE_RUNTIME_SOURCES) <= set(files)
             and {"ai/agentbot_runtime.py", "ai/native_worker.py", "ai/catalog.py",
                  "ai/mezan_catalog.py", "ai/mezan_provider_probe.py", "ai/store_knowledge.py"} <= set(files),
             "complete_unified_runtime_required")
        for name, expected in files.items():
            need(type(name) is str and (api.RUNTIME_NAME.fullmatch(name)
                 or name in api.STATIC_WORKER_FILES or name in api.V2_RUNTIME_SOURCES
                 or name in api.PROFILE_RUNTIME_SOURCES)
                 and type(expected) is str and SHA.fullmatch(expected), "invalid_runtime_path")
            target = bundle / "worker" / name
            _plain(target)
            need(file_digest(target) == expected, "runtime_source_mismatch")
        worker = bundle / "worker"
        actual = {p.relative_to(worker).as_posix() for p in worker.rglob("*")
                  if p.is_file() or p.is_symlink()}
        need(actual == set(files), "unverified_runtime_file")
        expected_dirs = {Path(".")}
        for name in files:
            expected_dirs.update(Path(name).parents)
        actual_dirs = {Path("."), *(p.relative_to(worker) for p in worker.rglob("*") if p.is_dir())}
        need(actual_dirs == expected_dirs, "unverified_runtime_directory")
        for directory in [worker, *(p for p in worker.rglob("*") if p.is_dir())]:
            need(not directory.is_symlink() and not directory.stat().st_mode & 0o022,
                 "unsafe_offline_worker_directory")
        overlays = receipt.get("image_files")
        required = set(api.CSAT_OVERLAY_FILES) | {"app/finders/conversation_finder.rb",
            "app/javascript/dashboard/components/ChatList.vue"}
        need(type(overlays) is dict and 8 <= len(overlays) <= 40 and required <= set(overlays),
             "complete_compiled_overlay_receipt_required")
        for name, expected in overlays.items():
            need(type(name) is str and ".." not in PurePosixPath(name).parts
                 and (name.startswith("app/") or name in api.CSAT_LIBRARY_FILES)
                 and re.fullmatch(r"[A-Za-z0-9_./-]+", name)
                 and type(expected) is str and SHA.fullmatch(expected), "invalid_compiled_overlay_path")
        archive = receipt.get("archive")
        need(type(archive) is dict and archive.get("name") == "chatwoot-image.tar.gz"
             and type(archive.get("size")) is int and 0 < archive["size"] <= 12 * 1024**3
             and type(archive.get("sha256")) is str and SHA.fullmatch(archive["sha256"]),
             "accepted_image_archive_required")
        image_path = bundle / archive["name"]
        info = _plain(image_path)
        need(info.st_size == archive["size"] and file_digest(image_path) == archive["sha256"],
             "accepted_image_archive_mismatch")
        need(file_digest(updater) == updater_sha256
             and file_digest(receipt_path) == receipt_sha256
             and _file_identity(_plain(updater)) == updater_stat
             and _file_identity(_plain(receipt_path)) == receipt_stat,
             "accepted_release_changed_during_read")
    except Rejected:
        raise
    except Exception:
        raise Rejected("accepted_release_input_rejected") from None
    return ReleaseInputs(bundle, {"source_sha": source_sha, "receipt_sha256": receipt_sha256,
        "image_id": image_id, "updater_sha256": updater_sha256}, copy.deepcopy(receipt), api)


def _identity(value):
    need(type(value) is dict and type(value.get("source_sha")) is str
         and SOURCE.fullmatch(value["source_sha"]) and type(value.get("image_id")) is str
         and IMAGE.fullmatch(value["image_id"])
         and all(type(value.get(k)) is str and SHA.fullmatch(value[k])
                 for k in IDENTITY_KEYS - {"source_sha", "image_id"}), "predecessor_identity_invalid")
    return {key: value[key] for key in IDENTITY_KEYS}


def _literal_environment(values):
    need(type(values) is list and 0 < len(values) <= 2048, "literal_environment_required")
    result, seen = {}, {}
    for item in values:
        need(type(item) is str and "=" in item and "\0" not in item,
             "literal_environment_required")
        key, value = item.split("=", 1)
        need(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key)
             and (key not in result or key == "RUBYOPT" and seen[key] == 1
                  and result[key] == value == REVIEWED_RUBYOPT), "unreviewed_environment_duplicate")
        result[key] = value
        seen[key] = seen.get(key, 0) + 1
    return result


def verify_h0(raw, expected_sha256, *, predecessor_raw, expected_predecessor_sha256,
              prior_runtime, api, now_epoch):
    """Bind fresh supplied observation to an independently accepted descriptor."""
    need(type(now_epoch) is int and now_epoch > 0, "current_clock_required")
    prior = parse(predecessor_raw, expected_predecessor_sha256)
    need(set(prior) == IDENTITY_KEYS | {"schema"} and prior["schema"] == PREDECESSOR_SCHEMA,
         "accepted_predecessor_descriptor_required")
    identity = _identity(prior)
    h0 = parse(raw, expected_sha256)
    need(set(h0) == H0_KEYS and h0["schema"] == H0_SCHEMA and _identity(h0) == identity,
         "unknown_or_mixed_predecessor")
    need(type(h0["observed_at"]) is int and 0 <= now_epoch - h0["observed_at"] <= 120,
         "fresh_predecessor_observation_required")
    need(h0["loaded_source_sha"] == identity["source_sha"]
         and h0["loaded_runtime_sha256"] == digest(prior_runtime) == identity["runtime_sha256"],
         "loaded_predecessor_mismatch")
    containers = h0["containers"]
    need(type(containers) is dict and set(containers) == {"rails", "sidekiq"}, "predecessor_containers_required")
    for row in containers.values():
        need(type(row) is dict and set(row) == {"id", "image_id", "profile_sha256"}
             and type(row["id"]) is str and SHA.fullmatch(row["id"])
             and row["image_id"] == identity["image_id"]
             and type(row["profile_sha256"]) is str and SHA.fullmatch(row["profile_sha256"]),
             "mixed_predecessor_containers")
    need(containers["rails"]["id"] != containers["sidekiq"]["id"], "distinct_predecessor_containers_required")
    try:
        api.native_snapshot(h0["native_snapshot"])
    except Exception:
        raise Rejected("full_native_snapshot_required") from None
    runtime = parse(prior_runtime, identity["runtime_sha256"])
    need(all(type(runtime.get(key)) is int
             and runtime[key] == h0["native_snapshot"][key]
             for key in ("account", "inbox", "bot")), "native_predecessor_scope_mismatch")
    env, literals = h0["native_environment"], h0["native_environment_literals"]
    need(type(env) is dict and set(env) == {"rails", "sidekiq"}
         and type(literals) is dict and set(literals) == set(env), "full_native_environment_required")
    need(all(_literal_environment(literals[role]) == env[role] for role in env),
         "literal_environment_mismatch")
    return copy.deepcopy(h0)


def verify_closed_frontier(*, review_raw, expected_review_sha256, owner_result_raw,
                           failure_readout_raw, current_operation_raw,
                           predecessor_sha256, metadata_raw, ack_raw,
                           predecessor, now_epoch):
    """Validate supplied reviewed closure and original metadata/ACK correspondence.

    This does not manufacture a closure, repair an exporter, attribute a shared
    latest receipt to a process, or verify an archive on disk. Those facts must
    already have been independently reviewed before pinning review_raw. The
    actual publisher must re-read/hash the archive and ACK before fencing.
    """
    review = parse(review_raw, expected_review_sha256)
    need(set(review) == FRONTIER_FIELDS and review["schema"] == FRONTIER_SCHEMA
         and review["decision"] == "new_successor_after_export_failure_review"
         and type(review["reviewed_at"]) is int and 0 < review["reviewed_at"] <= now_epoch
         and type(review["attempt_namespace"]) is str and re.fullmatch(
             r"unified280-[a-z0-9][a-z0-9-]{7,63}", review["attempt_namespace"])
         and review["predecessor_sha256"] == predecessor_sha256,
         "closed_frontier_review_required")
    owner = parse(owner_result_raw, review["owner_result_sha256"])
    need(set(owner) == OWNER_FIELDS and owner["schema"] == "amasi267_rubyopt_activation_owner_v1"
         and owner["reason_code"] == "OFFHOST_BACKUP_EXPORT_REVIEW_REQUIRED"
         and owner["ok"] is False and owner["original_local_records_untouched"] is True
         and owner["final_proof"] is None
         and all(owner[k] is False for k in ("activation_requested", "activation_performed",
             "activation_outcome_unknown", "windows_task_outcome_unknown", "prior_windows_task_resumed",
             "retry_permitted", "handset_verified"))
         and type(owner["source_sha"]) is str and SOURCE.fullmatch(owner["source_sha"])
         and type(owner["profile_sha256"]) is str and SHA.fullmatch(owner["profile_sha256"])
         and owner["revision"] == "rubyopt-v1", "stopped_frontier_required")
    # The historical stopped receipt cannot close a different/current window.
    # A separately reviewed, recent correlation record must resolve all owner
    # reports and running attempts. No such real record is created here.
    operation = parse(current_operation_raw, review["current_operation_sha256"])
    need(set(operation) == {"schema", "observed_at", "state", "owner_result_sha256",
             "attempt_id", "running_attempts", "unresolved_owner_reports"}
         and operation["schema"] == "amasi_ovh_current_operation_observation_v1"
         and operation["state"] == "terminal_correlated"
         and type(operation["observed_at"]) is int
         and 0 <= now_epoch - operation["observed_at"] <= 120
         and operation["observed_at"] <= review["reviewed_at"]
         and operation["owner_result_sha256"] == review["owner_result_sha256"]
         and type(operation["attempt_id"]) is str
         and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,127}", operation["attempt_id"])
         and operation["running_attempts"] == []
         and operation["unresolved_owner_reports"] == [], "current_operation_unresolved")
    # A reviewed readout is required; the known top-level failure alone is not
    # a closure. Its independently pinned bytes remain private and untouched.
    parse(failure_readout_raw, review["failure_readout_sha256"])
    metadata = parse(metadata_raw, review["offhost_metadata_sha256"])
    ack = parse(ack_raw, review["offhost_ack_sha256"])
    need(metadata.get("source_sha") == predecessor["source_sha"]
         and metadata.get("image_id") == predecessor["image_id"]
         and type(metadata.get("snapshot_id")) is str
         and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", metadata["snapshot_id"])
         and type(metadata.get("cipher_sha256")) is str and SHA.fullmatch(metadata["cipher_sha256"])
         and type(metadata.get("cipher_bytes")) is int and 0 < metadata["cipher_bytes"] <= 1024**4
         and all(ack.get(k) == metadata[k] for k in ("snapshot_id", "cipher_sha256", "cipher_bytes"))
         and ack.get("snapshot_completed_at") == metadata.get("completed_at"),
         "offhost_backup_ack_mismatch")
    try:
        stamp = dt.datetime.fromisoformat(metadata["completed_at"])
        need(stamp.tzinfo is not None and 0 <= now_epoch - stamp.timestamp() <= 7200,
             "fresh_offhost_backup_required")
    except (KeyError, ValueError, TypeError, OverflowError):
        raise Rejected("fresh_offhost_backup_required") from None
    need(stamp.timestamp() <= review["reviewed_at"], "offhost_evidence_postdates_review")
    return copy.deepcopy(review)
