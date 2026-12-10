#!/usr/bin/env python3
"""One-shot continuation of the actually prepared #267 rubyopt operations revision.

UNBOUND WIP: reviewed current Mezan evidence and authenticated receiver/pair
sources are mandatory. The original owners and every stopped/successful prior
record remain immutable. No old launcher or activation entry point is reused.
"""
import argparse
import base64
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import threading
import time
import types
import uuid


SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
IMAGE = "sha256:d727602b773a1e8836adbf749e71ea3bbc78e8a821de2f5c99749a9dd0b71d96"
SCHEMA = "amasi267_rubyopt_activation_owner_v1"
HOST_SCHEMA = "amasi267_rubyopt_continuation_host_v1"
BINDING_SCHEMA = "amasi267_rubyopt_activation_binding_v1"
REVISION = "rubyopt-v1"
PROFILE_SHA256 = "1ec5371a31adcc32b882a8fe50a6a44ed9be233ce4ae09c51a464a63d9d7c939"
CONTROLLER_SHA256 = "932c30759ac352563fdf3b579cabbdc6e2ef96c1d8225e894788971774648fd4"
REVISION_PACKAGE_SHA256 = "ad6bf6bf7e4c8c359bb3798437bda98d0c50fc082e5a4115eeae9dcb84b19a24"
REVISION_MANIFEST_SHA256 = "f8a9306b8c758a13d7fdf7bfd84bd2ba6fcba05fb58b0f6e6b10292742ec8499"
PREPARE_NAME = "Prepare-AMASI-267-Rubyopt-Revision.py"
PREPARE_BYTES = 133464
PREPARE_SHA256 = "c7d9b6d58814c52721452f0a3ef17ab545e42fbcd0a7cf3935ef63b17f5a4e3d"
PREPARE_HOST_SHA256 = "9f1a1321507ff6274cfcfa2ccca852ade7c8a90514176c902b4f745ff875ec72"
PREPARE_RESULT_SHA256 = "3da2b370e8a2e4923275cac8d4eb88d3aa5fb1d08bf2abc6bad88ac01588e5f0"
RECOVERY_SHA256 = "2d68ff3e0de90aab089743acac0388e6ee151d1ab1e4467ea859efc106e29ac3"
FAILED_SHA256 = "cdf5b8ab969fca4d680909861f58cc0124ba75998b08d05d735a021e3067d916"
RECORD_NAMES = {
    "original_record_sha256": "activation-267-e478f145-owner-state.json",
    "failed_continuation_sha256": "activation-267-e478f145-continuation-v1.json",
    "recovery_record_sha256": "activation-267-e478f145-retention-recovery-v1.json",
    "purpose_attempt_sha256": "purpose-267-e478f145-owner-attempt.json",
}
PREPARE_ATTEMPT_NAME = "rubyopt-267-e478f145-prepare-v1"
ATTEMPT_NAME = "rubyopt-267-e478f145-activate-v1"
WINDOWS_NAME = "chatwoot-v2-267-e478f145-rubyopt-v1"
WINDOWS_TARGET = "C:/Users/amasi/AppData/Local/AMASI/OVH-Setup/chatwoot-migration/" + WINDOWS_NAME
CONTINUATION_CONTRACT = {}
HOST_B64 = "UNBUILT"
HOST_SHA256 = "UNBUILT"
HOST_BYTES = 0
INPUT_SOURCES_B64 = {}
REPORT_CONTRACT = {}
MAX_FILE = 2 * 1024**2
MAX_OUTPUT = 512 * 1024
MAX_BOOTSTRAP = 8 * 1024**2
PUBLICATION_AGE = 6 * 3600
HEX = re.compile(r"[0-9a-f]{64}\Z")
CODE = re.compile(r"[A-Z][A-Z0-9_]{1,120}\Z")
OPERATIONS = frozenset({"begin", "capture-prior-backup", "windows-bundle", "preflight", "pair", "activate", "mounted", "finalize", "safe-old"})
STAGE_OPERATIONS = frozenset({"capture-prior-backup", "windows-bundle", "preflight", "activate", "finalize"})
CONTRACT_KEYS = frozenset({"schema", "source_sha", "revision", "profile_sha256", "controller_sha256",
    "revision_package_sha256", "revision_manifest_sha256", "prepare_result_sha256", "input_sources",
    "pair_module_name", "publication_name", "publication", "publication_sha256",
    "publication_verified_at", "owner_capability_observed_at"})
HOST_FIELDS = frozenset({"schema", "operation", "source_sha", "attempt_id", "binding_sha256",
    "profile_sha256", "publication_sha256", "ok", "reason_code", "controller_invoked", "controller_result",
    "controller_exit", "proof", "gate_completed", "activation_may_have_started", "activation_outcome_unknown",
    "safe_to_resume_old_task", "old_records_untouched", "journal_created", "partial_state_retained", "retry_permitted"})
PAIR_FIELDS = frozenset({"schema", "operation", "source_sha", "attempt_id", "publication_sha256",
    "original_record_sha256", "ok", "reason_code", "private_journal_bound", "journal_created",
    "mezan_network_called", "http_requests_attempted", "checks_passed", "purpose_pairing_verified",
    "purpose_credentials_unchanged", "loaded_credentials_verified", "business_writes_performed",
    "security_bookkeeping_may_have_occurred", "retry_permitted", "started_at_unix", "completed_at_unix"})


class Blocked(Exception):
    pass


def need(value, code):
    if not value:
        raise Blocked(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def encoded(value):
    return canonical(value) + b"\n"


def parse(raw):
    def unique(rows):
        value = {}
        for key, item in rows:
            need(key not in value, "DUPLICATE_JSON_KEY")
            value[key] = item
        return value
    try:
        return json.loads(raw, object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(Blocked("NONFINITE_JSON")))
    except (ValueError, TypeError, UnicodeError):
        raise Blocked("JSON_REJECTED") from None


def plain(path, directory=False):
    value = path.lstat()
    need(not path.is_symlink() and not getattr(value, "st_file_attributes", 0) & 0x400
         and (stat.S_ISDIR(value.st_mode) if directory else stat.S_ISREG(value.st_mode) and value.st_nlink == 1),
         "UNSAFE_OWNER_PATH")
    return value


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_nlink,
            info.st_mtime_ns, info.st_ctime_ns, getattr(info, "st_file_attributes", 0))


def read_plain(path, limit=MAX_FILE):
    path = Path(path)
    for parent in path.parents:
        plain(parent, True)
    before = plain(path)
    need(0 < before.st_size <= limit, "OWNER_INPUT_SIZE_REJECTED")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    final = plain(path)
    path_identity, handle_identity = identity(before), identity(opened)
    # This Windows-only owner observed stable but different st_ctime_ns values
    # from lstat/fstat on CPython 3.13.15. Windows ctime is deprecated:
    # https://docs.python.org/3.13/library/os.html#os.stat_result.st_ctime_ns
    # Keep all eight fields stable within each API; compare the other seven
    # across APIs. identity() retains ctime at index 6 for both stability checks.
    need(path_identity == identity(final) and handle_identity == identity(after)
         and path_identity[:6] + path_identity[7:] == handle_identity[:6] + handle_identity[7:]
         and len(raw) == before.st_size, "OWNER_INPUT_CHANGED")
    return raw


def utc(value):
    need(type(value) is str and len(value) <= 40, "PUBLICATION_TIME_REJECTED")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        need(parsed.tzinfo is not None and parsed.utcoffset() == dt.timedelta(0), "PUBLICATION_TIME_REJECTED")
        return parsed.timestamp()
    except (ValueError, OverflowError):
        raise Blocked("PUBLICATION_TIME_REJECTED") from None


def publication_freshness(contract):
    verified = utc(contract["publication_verified_at"])
    capability = utc(contract["owner_capability_observed_at"])
    now = time.time()
    need(verified <= capability and 0 <= now - verified <= PUBLICATION_AGE
         and 0 <= now - capability <= PUBLICATION_AGE, "CURRENT_PUBLICATION_EXPIRED_OR_FUTURE")


def bound_sources():
    value = CONTINUATION_CONTRACT
    need(type(value) is dict and set(value) == CONTRACT_KEYS, "REVIEWED_CONTINUATION_BUILD_REQUIRED")
    expected = {"schema": "amasi267_rubyopt_continuation_contract_v1", "source_sha": SOURCE,
        "revision": REVISION, "profile_sha256": PROFILE_SHA256, "controller_sha256": CONTROLLER_SHA256,
        "revision_package_sha256": REVISION_PACKAGE_SHA256, "revision_manifest_sha256": REVISION_MANIFEST_SHA256,
        "prepare_result_sha256": PREPARE_RESULT_SHA256}
    need(all(type(value[key]) is type(wanted) and value[key] == wanted for key, wanted in expected.items()),
         "CONTINUATION_IDENTITY_REJECTED")
    need(type(value["publication"]) is dict and type(value["publication_sha256"]) is str
         and HEX.fullmatch(value["publication_sha256"])
         and sha(encoded(value["publication"])) == value["publication_sha256"], "PUBLICATION_BINDING_REJECTED")
    publication_freshness(value)
    need(type(HOST_BYTES) is int and 0 < HOST_BYTES <= MAX_FILE and type(HOST_SHA256) is str
         and HEX.fullmatch(HOST_SHA256), "REVIEWED_CONTINUATION_BUILD_REQUIRED")
    need(type(value["input_sources"]) is dict and 2 <= len(value["input_sources"]) <= 20
         and set(INPUT_SOURCES_B64) == set(value["input_sources"]), "INPUT_SOURCE_SET_REJECTED")
    need(type(REPORT_CONTRACT) is dict
         and set(REPORT_CONTRACT) == {"host_reason_codes", "pair_reason_codes", "pair_schema"}
         and type(REPORT_CONTRACT["pair_schema"]) is str
         and re.fullmatch(r"amasi267_[a-z0-9_]{1,80}", REPORT_CONTRACT["pair_schema"]), "REPORT_CONTRACT_UNBOUND")
    for key in ("host_reason_codes", "pair_reason_codes"):
        codes = REPORT_CONTRACT[key]
        need(type(codes) is list and 0 < len(codes) <= 2048 and len(set(codes)) == len(codes)
             and all(type(code) is str and CODE.fullmatch(code) for code in codes), "REPORT_CONTRACT_UNBOUND")
    try:
        host = base64.b64decode(HOST_B64, validate=True)
        sources = {name: base64.b64decode(raw, validate=True) for name, raw in INPUT_SOURCES_B64.items()}
    except (ValueError, TypeError):
        raise Blocked("EMBEDDED_SOURCE_ENCODING_REJECTED") from None
    need(len(host) == HOST_BYTES and sha(host) == HOST_SHA256, "HOST_SOURCE_CHANGED")
    compile(host, "<reviewed_rubyopt_continuation_host>", "exec")
    for name, pin in value["input_sources"].items():
        need(type(name) is str and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name)
             and type(pin) is dict and set(pin) == {"bytes", "sha256"}
             and type(pin["bytes"]) is int and 0 < pin["bytes"] <= MAX_FILE
             and type(pin["sha256"]) is str and HEX.fullmatch(pin["sha256"])
             and len(sources[name]) == pin["bytes"] and sha(sources[name]) == pin["sha256"], "EMBEDDED_SOURCE_CHANGED")
        if name.endswith(".py"):
            compile(sources[name], "<" + name + ">", "exec")
    need(sum(map(len, sources.values())) <= 4 * MAX_FILE
         and value["pair_module_name"] in sources and value["pair_module_name"].endswith(".py")
         and value["publication_name"] in sources
         and parse(sources[value["publication_name"]]) == value["publication"], "PUBLICATION_SOURCE_REJECTED")
    return host, sources


def validate_prepare(preparer, context, begin_raw, result_raw):
    need(sha(result_raw) == PREPARE_RESULT_SHA256, "ACTUAL_PREPARATION_RESULT_CHANGED")
    result = parse(result_raw)
    fields = {"schema", "source_sha", "ok", "activation_requested", "activation_performed", "provider_called",
        "retry_permitted", "host_preparation_outcome_unknown", "original_local_records_untouched", "host_report", "reason_code"}
    need(type(result) is dict and set(result) == fields and result["schema"] == "amasi267_rubyopt_prepare_owner_v1"
         and result["source_sha"] == SOURCE and result["ok"] is True
         and result["original_local_records_untouched"] is True and result["reason_code"] == "PREPARE_PREFLIGHT_PASS"
         and all(result[name] is False for name in ("activation_requested", "activation_performed", "provider_called",
             "retry_permitted", "host_preparation_outcome_unknown")) and result_raw == encoded(result),
         "ACTUAL_PREPARATION_RESULT_REJECTED")
    preparer.validate_report(result["host_report"])
    need(result["host_report"]["ok"] is True and result["host_report"]["profile_sha256"] == PROFILE_SHA256,
         "ACTUAL_PREPARATION_PROFILE_REJECTED")
    begin = parse(begin_raw)
    fields = {"schema", "source_sha", "phase", "owner_revision", "package_sha256", "host_sha256",
              "manifest_sha256", "started_at_unix", "activation_requested", "activation_performed", "retry_permitted"}
    expected = {"schema": "amasi267_rubyopt_prepare_owner_v1", "source_sha": SOURCE,
        "phase": "prepare_preflight_requested", "owner_revision": REVISION,
        "package_sha256": REVISION_PACKAGE_SHA256, "host_sha256": PREPARE_HOST_SHA256,
        "manifest_sha256": REVISION_MANIFEST_SHA256, "activation_requested": False,
        "activation_performed": False, "retry_permitted": False}
    need(type(begin) is dict and set(begin) == fields
         and all(type(begin[key]) is type(wanted) and begin[key] == wanted for key, wanted in expected.items())
         and type(begin["started_at_unix"]) is int and 0 < begin["started_at_unix"] <= time.time()
         and begin_raw == encoded(begin), "ACTUAL_PREPARATION_BEGIN_REJECTED")
    need(preparer.ATTEMPT_NAME == PREPARE_ATTEMPT_NAME
         and context.attempt.name == PREPARE_ATTEMPT_NAME, "PREPARATION_PATH_REJECTED")
    return result


def unchanged(context):
    try:
        context.preparer.unchanged(context.prepared_inputs)
    except BaseException:
        raise Blocked("ORIGINAL_INPUT_CHANGED") from None
    for path, pin in context.immutable:
        need(sha(read_plain(path)) == pin, "IMMUTABLE_OWNER_INPUT_CHANGED")
    if getattr(context, "begin_pin", None) is not None:
        need(sha(read_plain(context.attempt / "begin.json")) == context.begin_pin, "OWNED_ATTEMPT_CHANGED")


def load_inputs(folder):
    host, sources = bound_sources()
    dependency_path = folder / PREPARE_NAME
    raw = read_plain(dependency_path)
    need(len(raw) == PREPARE_BYTES and sha(raw) == PREPARE_SHA256, "EXACT_PREPARATION_OWNER_REQUIRED")
    preparer = types.ModuleType("reviewed267_successful_preparation")
    preparer.__file__ = str(dependency_path)
    exec(compile(raw, str(dependency_path), "exec"), preparer.__dict__)
    prepared = preparer.load_inputs(folder)
    owner = prepared.prior.inputs.owner
    expected_parent = (os.environ.get("LOCALAPPDATA", "") + "/AMASI/OVH-Setup/chatwoot-migration").replace("\\", "/").casefold()
    need(str(owner.WINDOWS_PARENT).replace("\\", "/").casefold() == expected_parent, "APPROVED_WINDOWS_OWNER_REQUIRED")
    plain(prepared.attempt, True)
    need({path.name for path in prepared.attempt.iterdir()} == {"begin.json", "result.json"}, "PREPARATION_RECORD_SET_CHANGED")
    begin_path, result_path = prepared.attempt / "begin.json", prepared.attempt / "result.json"
    begin_raw, result_raw = read_plain(begin_path), read_plain(result_path)
    validate_prepare(preparer, prepared, begin_raw, result_raw)
    immutable = [(dependency_path, sha(raw)), (begin_path, sha(begin_raw)), (result_path, sha(result_raw))]
    records, hashes = {}, {}
    for field, name in RECORD_NAMES.items():
        path = owner.WINDOWS_PARENT / name
        data = read_plain(path)
        hashes[field] = sha(data)
        records[field] = parse(data)
        immutable.append((path, sha(data)))
    need(hashes["recovery_record_sha256"] == RECOVERY_SHA256
         and hashes["failed_continuation_sha256"] == FAILED_SHA256, "STOPPED_RECORD_CHANGED")
    recovery = records["recovery_record_sha256"]
    need(recovery["original_record_sha256"] == hashes["original_record_sha256"]
         and recovery["purpose_attempt_sha256"] == hashes["purpose_attempt_sha256"], "PRIOR_RECORD_BINDING_CHANGED")
    powershell = owner.executable("powershell.exe")
    original_task = records["original_record_sha256"]["original_task"]
    current = owner.task_operation(powershell, "inspect")
    need(current == original_task and current["state"] == "Ready" and owner.task_enabled(current), "ORIGINAL_TASK_CHANGED_OR_BUSY")
    owner.exporter_action(current, owner.OLD_WINDOWS)
    for name, pin in owner.WINDOWS_PINS.items():
        path = owner.OLD_WINDOWS / name
        owner.pinned_file(path, pin)
        immutable.append((path, pin))
    for name, pin in owner.PARENT_PINS.items():
        path = owner.WINDOWS_PARENT / name
        owner.pinned_file(path, pin)
        immutable.append((path, pin))
    target = owner.WINDOWS_PARENT / WINDOWS_NAME
    need(str(target).replace("\\", "/").casefold() == WINDOWS_TARGET.casefold()
         and not os.path.lexists(target), "VERSIONED_WINDOWS_TARGET_EXISTS_OR_CHANGED")
    need(not os.path.lexists(owner.NEW_WINDOWS), "UNEXPECTED_UNVERSIONED_WINDOWS_TARGET")
    context = types.SimpleNamespace(owner=owner, preparer=preparer, prepared_inputs=prepared,
        host=host, input_sources=sources, contract=CONTINUATION_CONTRACT, powershell=powershell,
        ssh=prepared.prior.inputs.ssh, immutable=tuple(immutable), original_task=original_task,
        target=target, attempt=owner.WINDOWS_PARENT / ATTEMPT_NAME, begin_pin=None, state_pin=None)
    context.binding = {"schema": BINDING_SCHEMA, "source_sha": SOURCE, "revision": REVISION,
        "attempt_id": uuid.uuid4().hex, "profile_sha256": PROFILE_SHA256, "controller_sha256": CONTROLLER_SHA256,
        "revision_package_sha256": REVISION_PACKAGE_SHA256, "publication_sha256": CONTINUATION_CONTRACT["publication_sha256"],
        "prepare_begin_sha256": sha(begin_raw), "prepare_result_sha256": sha(result_raw), **hashes}
    unchanged(context)
    return context


def exclusive_json(path, value):
    for parent in path.parents:
        plain(parent, True)
    raw = encoded(value)
    need(len(raw) <= MAX_FILE, "OWNER_RECORD_LIMIT")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        need(read_plain(path) == raw, "OWNER_RECORD_WRITE_FAILED")
    except OSError:
        raise Blocked("OWNER_RECORD_WRITE_FAILED") from None
    return sha(raw)


def checkpoint(context, record):
    unchanged(context)
    path = context.attempt / "state.json"
    if context.state_pin is None:
        context.state_pin = exclusive_json(path, record)
        return
    need(sha(read_plain(path)) == context.state_pin, "OWNED_STATE_CHANGED")
    temporary = path.with_name("state-write-" + uuid.uuid4().hex + ".json")
    new_pin = exclusive_json(temporary, record)
    os.replace(temporary, path)
    need(sha(read_plain(path)) == new_pin, "OWNER_RECORD_WRITE_FAILED")
    context.state_pin = new_pin


def claim(context, record):
    unchanged(context)
    publication_freshness(context.contract)
    for parent in context.attempt.parents:
        plain(parent, True)
    need(not os.path.lexists(context.attempt), "ACTIVATION_ATTEMPT_EXISTS_NO_RETRY")
    try:
        context.attempt.mkdir(mode=0o700, exist_ok=False)
    except OSError:
        raise Blocked("ACTIVATION_ATTEMPT_EXISTS_NO_RETRY") from None
    context.begin_pin = exclusive_json(context.attempt / "begin.json", {
        "schema": SCHEMA, "source_sha": SOURCE, "binding": context.binding,
        "binding_sha256": sha(canonical(context.binding)), "host_sha256": HOST_SHA256,
        "started_at_unix": int(time.time()), "original_task": context.original_task,
        "activation_requested": False, "activation_performed": False, "retry_permitted": False})
    checkpoint(context, record)


def validate_pair(context, value, operation):
    need(type(value) is dict and set(value) == PAIR_FIELDS
         and value["schema"] == REPORT_CONTRACT["pair_schema"] and value["operation"] == operation
         and value["source_sha"] == SOURCE and value["attempt_id"] == context.binding["attempt_id"]
         and value["publication_sha256"] == context.binding["publication_sha256"]
         and value["original_record_sha256"] == context.binding["original_record_sha256"], "PAIR_REPORT_REJECTED")
    flags = {"ok", "private_journal_bound", "journal_created", "mezan_network_called", "purpose_pairing_verified",
        "purpose_credentials_unchanged", "loaded_credentials_verified", "business_writes_performed",
        "security_bookkeeping_may_have_occurred", "retry_permitted"}
    need(all(type(value[key]) is bool for key in flags) and value["business_writes_performed"] is False
         and value["retry_permitted"] is False and value["reason_code"] in REPORT_CONTRACT["pair_reason_codes"]
         and type(value["http_requests_attempted"]) is int and 0 <= value["http_requests_attempted"] <= 5
         and type(value["checks_passed"]) is int and 0 <= value["checks_passed"] <= 5
         and type(value["started_at_unix"]) is int and type(value["completed_at_unix"]) is int
         and 0 < value["started_at_unix"] <= value["completed_at_unix"] <= time.time() + 5, "PAIR_REPORT_REJECTED")
    if value["ok"]:
        expected = {"private_journal_bound": True, "journal_created": operation == "begin",
            "mezan_network_called": operation == "pair", "purpose_pairing_verified": operation != "begin",
            "purpose_credentials_unchanged": True, "loaded_credentials_verified": operation == "mounted",
            "security_bookkeeping_may_have_occurred": operation == "pair"}
        reasons = {"begin": "JOURNAL_STARTED", "pair": "LIVE_PAIRS_VERIFIED", "mounted": "MOUNTED_PAIRS_VERIFIED"}
        need(all(value[key] is wanted for key, wanted in expected.items()) and value["reason_code"] == reasons[operation]
             and value["http_requests_attempted"] == (5 if operation == "pair" else 0)
             and value["checks_passed"] == {"begin": 0, "pair": 5, "mounted": 1}[operation], "PAIR_SUCCESS_INCOMPLETE")
    return value


def validate_host(context, value, operation):
    need(type(value) is dict and set(value) == HOST_FIELDS and value["schema"] == HOST_SCHEMA
         and value["operation"] == operation and value["source_sha"] == SOURCE
         and value["attempt_id"] == context.binding["attempt_id"]
         and value["binding_sha256"] == sha(canonical(context.binding)) and value["profile_sha256"] == PROFILE_SHA256
         and value["publication_sha256"] == context.binding["publication_sha256"]
         and value["reason_code"] in REPORT_CONTRACT["host_reason_codes"], "HOST_REPORT_REJECTED")
    flags = {"ok", "controller_invoked", "gate_completed", "activation_may_have_started", "activation_outcome_unknown",
        "safe_to_resume_old_task", "old_records_untouched", "journal_created", "partial_state_retained", "retry_permitted"}
    need(all(type(value[key]) is bool for key in flags) and value["retry_permitted"] is False
         and (value["reason_code"] == "HOST_OPERATION_PASS") is value["ok"], "HOST_REPORT_CONTRADICTION")
    stage = value["controller_result"]
    if stage is not None:
        need(operation in STAGE_OPERATIONS and value["controller_invoked"] is True
             and type(value["controller_exit"]) is int and value["controller_exit"] in (0, 1), "HOST_STAGE_REJECTED")
        context.owner.validate_stage(stage, operation)
        need(stage.get("image_id") == IMAGE and (value["controller_exit"] == 0) is stage["ok"], "HOST_STAGE_REJECTED")
    else:
        need(value["controller_exit"] is None, "HOST_REPORT_CONTRADICTION")
    if operation == "activate":
        need(value["activation_may_have_started"] is value["controller_invoked"]
             and value["activation_outcome_unknown"] is (value["controller_invoked"] and stage is None)
             and value["proof"] is None, "ACTIVATION_REPORT_CONTRADICTION")
        if stage is not None and stage["activation_performed"]:
            need(not value["safe_to_resume_old_task"], "ACTIVATION_REPORT_CONTRADICTION")
    else:
        need(value["activation_may_have_started"] is False and value["activation_outcome_unknown"] is False
             and (operation == "finalize" or value["gate_completed"] is False), "NONACTIVATING_REPORT_CONTRADICTION")
    if operation not in STAGE_OPERATIONS:
        need(not value["controller_invoked"] and stage is None, "NONSTAGE_REPORT_CONTRADICTION")
    if operation in {"capture-prior-backup", "windows-bundle", "preflight"} and stage is not None:
        need(stage["activation_performed"] is False, "NONACTIVATING_STAGE_CONTRADICTION")
    if value["proof"] is not None:
        need(operation in {"begin", "pair", "mounted"}, "UNEXPECTED_PAIR_PROOF")
        validate_pair(context, value["proof"], operation)
    if value["ok"]:
        need(value["old_records_untouched"] is True, "HOST_OLD_RECORDS_NOT_VERIFIED")
        if operation in STAGE_OPERATIONS:
            need(stage is not None and stage["ok"] is True, "HOST_SUCCESS_INCOMPLETE")
        elif operation in {"begin", "pair", "mounted"}:
            need(value["proof"] is not None and value["proof"]["ok"] is True, "HOST_SUCCESS_INCOMPLETE")
        if operation == "activate":
            need(value["gate_completed"] is True and stage["activation_performed"] is True
                 and stage.get("backup_capture_verified") is True, "ACTIVATION_SUCCESS_INCOMPLETE")
        if operation == "finalize":
            need(value["gate_completed"] is True and stage["activation_performed"] is True,
                 "FINALIZATION_SUCCESS_INCOMPLETE")
        if operation == "safe-old":
            need(value["safe_to_resume_old_task"] is True and not value["controller_invoked"], "SAFE_OLD_PROOF_REJECTED")
    return value


def bootstrap(context, operation):
    need(operation in OPERATIONS, "HOST_OPERATION_REJECTED")
    data = {"OPERATION": operation, "BINDING": context.binding, "HOST_IDENTITY_SHA256": context.owner.HOST_PIN,
        "RECEIVER_B64": base64.b64encode(context.host).decode("ascii"), "RECEIVER_SHA256": HOST_SHA256,
        "INPUT_SOURCES_B64": {name: base64.b64encode(raw).decode("ascii") for name, raw in context.input_sources.items()}}
    text = "\n".join(key + "=" + repr(value) for key, value in data.items()) + r'''
import base64,hashlib,os,sys,types
from pathlib import Path
sys.dont_write_bytecode=True
os.umask(0o077)
if os.geteuid()!=0 or hashlib.sha256(Path('/etc/machine-id').read_bytes().strip()).hexdigest()!=HOST_IDENTITY_SHA256:
 raise SystemExit(2)
raw=base64.b64decode(RECEIVER_B64,validate=True)
if hashlib.sha256(raw).hexdigest()!=RECEIVER_SHA256:raise SystemExit(2)
sources={name:base64.b64decode(raw,validate=True) for name,raw in INPUT_SOURCES_B64.items()}
module=types.ModuleType('reviewed267_rubyopt_continuation')
module.__file__='<resume267_rubyopt_host.py>'
exec(compile(raw,module.__file__,'exec'),module.__dict__)
raise SystemExit(module.main(OPERATION,BINDING,sources))
'''
    raw = text.encode("ascii")
    need(len(raw) <= MAX_BOOTSTRAP, "HOST_BOOTSTRAP_LIMIT")
    compile(raw, "<reviewed_rubyopt_continuation_bootstrap>", "exec")
    return raw


def run_bounded(argv, source, timeout, progress=None):
    process = worker = None
    finished = threading.Event()
    result = {}
    started = time.monotonic()
    def transfer():
        try:
            process.stdin.write(source)
            process.stdin.close()
            raw = process.stdout.read(MAX_OUTPUT + 1)
            need(len(raw) <= MAX_OUTPUT, "HOST_OUTPUT_LIMIT")
            result.update(raw=raw, code=process.wait())
        except BaseException as error:
            result["error"] = error
        finally:
            finished.set()
    try:
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        worker = threading.Thread(target=transfer, daemon=True)
        worker.start()
        while not finished.wait(min(30, timeout)):
            elapsed = time.monotonic() - started
            need(elapsed < timeout, "HOST_TRANSPORT_TIMEOUT_UNKNOWN")
            if progress is not None:
                progress(int(elapsed))
        if "error" in result:
            if type(result["error"]) is Blocked:
                raise result["error"]
            raise Blocked("HOST_TRANSPORT_FAILED_UNKNOWN")
        need(result.get("code") in (0, 1) and result.get("raw"), "HOST_TRANSPORT_FAILED_UNKNOWN")
        return result["code"], result["raw"]
    except (OSError, subprocess.SubprocessError):
        raise Blocked("HOST_TRANSPORT_FAILED_UNKNOWN") from None
    finally:
        if process is not None:
            if process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    pass
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            if worker is not None:
                worker.join(timeout=10)
            for stream in (process.stdin, process.stdout):
                if stream is not None and not stream.closed:
                    try:
                        stream.close()
                    except OSError:
                        pass


def remote(context, operation):
    unchanged(context)
    if operation != "safe-old":
        publication_freshness(context.contract)
    argv = context.owner.ssh_args(context.ssh) + ["sudo -n /usr/bin/python3 -I -B -"]
    timeout = 3900 if operation in {"activate", "capture-prior-backup", "finalize"} else 2400 if operation == "preflight" else 300
    code, raw = run_bounded(argv, bootstrap(context, operation), timeout,
        lambda elapsed: print("AMASI267_RUBYOPT_WAITING_FOR_HOST_SECONDS=" + str(elapsed), flush=True))
    value = validate_host(context, parse(raw), operation)
    need((code == 0) is value["ok"], "HOST_EXIT_PROOF_MISMATCH")
    # The caller records a known result before the next immutable-input check.
    # A local file change cannot erase an already-observed activation result.
    return value


def windows_sources(context, report):
    need(report["profile_sha256"] == PROFILE_SHA256, "WINDOWS_BUNDLE_PROFILE_CHANGED")
    return context.owner.validate_windows_bundle(report)


def install_windows_sources(context, files, pins):
    need(set(files) == set(pins) == set(context.owner.WINDOWS_PINS), "WINDOWS_HELPER_SET_CHANGED")
    need(str(context.target).replace("\\", "/").casefold() == WINDOWS_TARGET.casefold(), "WINDOWS_TARGET_CHANGED")
    plain(context.target.parent, True)
    need(not os.path.lexists(context.target), "VERSIONED_WINDOWS_TARGET_EXISTS_OR_CHANGED")
    context.target.mkdir(mode=0o700, exist_ok=False)
    for name in sorted(files):
        raw = files[name]
        need(type(raw) is bytes and 0 < len(raw) <= MAX_OUTPUT and sha(raw) == pins[name], "WINDOWS_HELPER_CHANGED")
        compile(raw, name, "exec")
        fd = os.open(context.target / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        context.owner.pinned_file(context.target / name, pins[name], len(raw))
    need({path.name for path in context.target.iterdir()} == set(files), "WINDOWS_HELPER_SET_CHANGED")


SWITCH_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$d = ConvertFrom-Json ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__DATA__')))
function Plain([string]$path, [bool]$directory) {
    $item = Get-Item -LiteralPath $path -Force
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0 -or $item.PSIsContainer -ne $directory) { throw 'UNSAFE_WINDOWS_PATH' }
}
function Sid([string]$value) {
    if ($value -match '^S-1-') { return ([Security.Principal.SecurityIdentifier]::new($value)).Value }
    return ([Security.Principal.NTAccount]::new($value)).Translate([Security.Principal.SecurityIdentifier]).Value
}
function Hash([string]$value) {
    $hasher = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($hasher.ComputeHash([Text.Encoding]::UTF8.GetBytes($value)))).Replace('-', '').ToLowerInvariant() }
    finally { $hasher.Dispose() }
}
function Snapshot {
    $tasks = @(Get-ScheduledTask -TaskName 'AMASI-OVH-Chatwoot-Active-Backup' -ErrorAction Stop)
    if ($tasks.Count -ne 1) { throw 'EXACT_OWNED_BACKUP_TASK_REQUIRED' }
    $task = $tasks[0]; $actions = @($task.Actions)
    if ((Sid $task.Principal.UserId) -ne [Security.Principal.WindowsIdentity]::GetCurrent().User.Value -or
        $task.Principal.LogonType.ToString() -ne 'Interactive' -or $task.Principal.RunLevel.ToString() -ne 'Limited' -or $actions.Count -ne 1) { throw 'BACKUP_TASK_OWNER_OR_ACTION_CHANGED' }
    $exe = [IO.Path]::GetFullPath($actions[0].Execute); Plain $exe $false
    return @{ xml = [string](Export-ScheduledTask -TaskName $task.TaskName -TaskPath $task.TaskPath); task_path = [string]$task.TaskPath;
        state = [string]$task.State; execute = $exe; arguments = [string]$actions[0].Arguments; working_directory = [string]$actions[0].WorkingDirectory }
}
try {
    $snapshot = Snapshot
    if ((Hash $snapshot.xml) -cne [string]$d.expected_xml_sha256 -or $snapshot.task_path -cne [string]$d.task_path -or $snapshot.state -ne 'Disabled') { throw 'BACKUP_TASK_CHANGED_DURING_OPERATION' }
    $target = 'C:\Users\amasi\AppData\Local\AMASI\OVH-Setup\chatwoot-migration\chatwoot-v2-267-e478f145-rubyopt-v1'
    Plain $target $true
    $exporter = Join-Path $target 'export_active_backup.py'; Plain $exporter $false
    if (-not [String]::Equals($snapshot.execute, [string]$d.python, [StringComparison]::OrdinalIgnoreCase)) { throw 'BACKUP_PYTHON_CHANGED' }
    foreach ($entry in $d.pins.PSObject.Properties) {
        $path = Join-Path $target $entry.Name; Plain $path $false
        if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant() -cne [string]$entry.Value) { throw 'VERSIONED_HELPER_HASH_CHANGED' }
    }
    $action = New-ScheduledTaskAction -Execute $snapshot.execute -Argument ('-X utf8 -B "' + $exporter + '"') -WorkingDirectory $target
    Set-ScheduledTask -TaskName 'AMASI-OVH-Chatwoot-Active-Backup' -TaskPath $snapshot.task_path -Action $action | Out-Null
    Snapshot | ConvertTo-Json -Depth 5 -Compress
} catch { Write-Output 'AMASI267_RUBYOPT_WINDOWS_SWITCH_BLOCKED'; exit 2 }
'''


def switch_windows_task(context, disabled, pins):
    need(set(pins) == set(context.owner.WINDOWS_PINS), "WINDOWS_HELPER_SET_CHANGED")
    for name, pin in pins.items():
        context.owner.pinned_file(context.target / name, pin)
    data = {"expected_xml_sha256": sha(disabled["xml"].encode("utf-8")), "task_path": disabled["task_path"],
            "python": disabled["execute"], "pins": pins}
    script = SWITCH_SCRIPT.replace("__DATA__", base64.b64encode(canonical(data)).decode("ascii"))
    raw = context.owner.command([context.powershell, "-NoProfile", "-NonInteractive", "-EncodedCommand",
        base64.b64encode(script.encode("utf-16le")).decode("ascii")], code="WINDOWS_SWITCH_OUTCOME_REVIEW_REQUIRED")
    value = parse(raw.decode("utf-8-sig"))
    need(type(value) is dict and set(value) == {"xml", "task_path", "state", "execute", "arguments", "working_directory"}
         and all(type(v) is str and len(v) <= 256 * 1024 for v in value.values()), "WINDOWS_TASK_SNAPSHOT_REJECTED")
    context.owner.task_equivalent(context.original_task, value, actions=False)
    context.owner.exporter_action(value, context.target)
    need(value["state"] == "Disabled" and not context.owner.task_enabled(value), "NEW_TASK_ENABLED_BEFORE_VERIFICATION")
    return value


def progress(name):
    print("AMASI267_RUBYOPT_" + name, flush=True)


def restore_old_task(context, record):
    """Only called when this owner can prove no unknown/candidate activation."""
    unchanged(context)
    safe = remote(context, "safe-old")
    record["safe_old_after_failure"] = safe
    need(safe["ok"] and safe["safe_to_resume_old_task"] and safe["old_records_untouched"], "SAFE_OLD_PROOF_REJECTED")
    current = context.owner.task_operation(context.powershell, "inspect")
    context.owner.task_equivalent(context.original_task, current)
    context.owner.exporter_action(current, context.owner.OLD_WINDOWS)
    if context.owner.task_enabled(current):
        need(current == context.original_task and current["state"] == "Ready", "ORIGINAL_TASK_CHANGED_DURING_FAILURE")
        return False
    need(current["state"] == "Disabled", "ORIGINAL_TASK_STATE_REJECTED")
    record["prior_task_restore_requested"] = True
    checkpoint(context, record)
    restored = context.owner.task_operation(context.powershell, "enable", current)
    context.owner.task_equivalent(context.original_task, restored)
    context.owner.exporter_action(restored, context.owner.OLD_WINDOWS)
    need(context.owner.task_enabled(restored) and restored["state"] in {"Ready", "Running"}, "ORIGINAL_TASK_RESTORE_UNVERIFIED")
    return True


def execute(context):
    owner = context.owner
    record = {"schema": SCHEMA, "source_sha": SOURCE, "binding": context.binding, "phase": "admission",
        "activation_requested": False, "activation_performed": False, "activation_outcome_unknown": False,
        "windows_task_outcome_unknown": False, "retry_permitted": False}
    claimed = disable_intent = activation_sent = completed = False
    allow_old_resume = True
    resumed_old = False
    original_untouched = False
    final = None
    error_code = "CONTINUATION_REVIEW_REQUIRED"
    def phase(name):
        record["phase"] = name
        checkpoint(context, record)
    def host_operation(operation):
        phase(operation.replace("-", "_") + "_requested")
        progress(operation.upper().replace("-", "_") + "_RUNNING")
        value = remote(context, operation)
        record[operation] = value
        checkpoint(context, record)
        need(value["ok"], value["reason_code"])
        return value
    try:
        claim(context, record)
        claimed = True
        progress("REVIEWED_PREPARATION_AND_NEW_BINDING_VERIFIED")
        host_operation("begin")
        host_operation("capture-prior-backup")
        phase("prior_offhost_export_requested")
        record["prior_offhost_export"] = owner.export_backup(context.original_task["execute"], owner.OLD_WINDOWS,
            owner.WINDOWS_PINS, "chatwoot-active-v2-open-owner-test")
        checkpoint(context, record)
        windows = host_operation("windows-bundle")["controller_result"]
        sources = windows_sources(context, windows)
        host_operation("preflight")
        need(owner.task_operation(context.powershell, "inspect") == context.original_task, "ORIGINAL_TASK_CHANGED_DURING_PREFLIGHT")
        host_operation("pair")
        need(owner.task_operation(context.powershell, "inspect") == context.original_task, "ORIGINAL_TASK_CHANGED_DURING_PAIRING")
        phase("disable_windows_backup_requested")
        disable_intent = True
        record["windows_task_outcome_unknown"] = True
        checkpoint(context, record)
        disabled = owner.task_operation(context.powershell, "disable", context.original_task)
        owner.task_equivalent(context.original_task, disabled)
        owner.exporter_action(disabled, owner.OLD_WINDOWS)
        need(disabled["state"] == "Disabled" and not owner.task_enabled(disabled), "ORIGINAL_TASK_DISABLE_UNVERIFIED")
        record["disabled_task"] = disabled
        record["windows_task_outcome_unknown"] = False
        checkpoint(context, record)
        record["activation_requested"] = True
        record["activation_outcome_unknown"] = True
        phase("activation_requested")
        activation_sent = True
        allow_old_resume = False
        progress("ACTIVATION_RUNNING")
        control = remote(context, "activate")
        record["activate"] = control
        activated = control["controller_result"]
        record["activation_outcome_unknown"] = control["activation_outcome_unknown"]
        if activated is not None:
            record["activation_performed"] = activated["activation_performed"]
        allow_old_resume = (not record["activation_outcome_unknown"] and not record["activation_performed"]
                            and control["safe_to_resume_old_task"])
        checkpoint(context, record)
        need(control["ok"] and activated is not None and activated["ok"] and activated["activation_performed"]
             and activated.get("backup_capture_verified") is True, "ACTIVATION_GATE_OR_OUTCOME_REVIEW_REQUIRED")
        allow_old_resume = False
        host_operation("mounted")
        phase("versioned_windows_helpers_install_requested")
        install_windows_sources(context, sources, windows["windows_pins"])
        need(owner.task_operation(context.powershell, "inspect") == disabled, "DISABLED_TASK_CHANGED_DURING_ACTIVATION")
        phase("versioned_windows_task_switch_requested")
        record["windows_task_outcome_unknown"] = True
        checkpoint(context, record)
        changed = switch_windows_task(context, disabled, windows["windows_pins"])
        record["new_disabled_task"] = changed
        record["windows_task_outcome_unknown"] = False
        checkpoint(context, record)
        need(activated.get("backup_scope") == "chatwoot-active-v2-267-owner-test", "NEW_BACKUP_SCOPE_CHANGED")
        phase("new_offhost_export_requested")
        record["new_offhost_export"] = owner.export_backup(context.original_task["execute"], context.target,
            windows["windows_pins"], activated["backup_scope"])
        checkpoint(context, record)
        finalized = host_operation("finalize")["controller_result"]
        final = owner.final_proof(finalized)
        phase("enable_versioned_windows_backup_requested")
        record["windows_task_outcome_unknown"] = True
        checkpoint(context, record)
        resumed = owner.task_operation(context.powershell, "enable", changed)
        owner.task_equivalent(context.original_task, resumed, actions=False)
        owner.exporter_action(resumed, context.target)
        need(owner.task_enabled(resumed) and resumed["state"] in {"Ready", "Running"}, "NEW_WINDOWS_TASK_RESUME_UNVERIFIED")
        record["new_task"] = resumed
        record["windows_task_outcome_unknown"] = False
        unchanged(context)
        original_untouched = True
        phase("complete")
        completed = True
        error_code = "ACTIVATION_AND_BACKUP_VERIFIED"
    except BaseException as error:
        if not activation_sent:
            record["activation_outcome_unknown"] = False
        if disable_intent and allow_old_resume and not record["activation_outcome_unknown"] and not record["activation_performed"]:
            try:
                resumed_old = restore_old_task(context, record)
                record["windows_task_outcome_unknown"] = False
            except BaseException:
                record["windows_task_outcome_unknown"] = True
        accepted = (Blocked, owner.Blocked)
        error_code = str(error) if type(error) in accepted and CODE.fullmatch(str(error)) else "CONTINUATION_REVIEW_REQUIRED"
        record["reason_code"] = error_code
        record["prior_windows_task_resumed"] = resumed_old
        try:
            unchanged(context)
            original_untouched = True
            if claimed:
                checkpoint(context, record)
        except BaseException:
            original_untouched = False
    result = {"schema": SCHEMA, "source_sha": SOURCE, "revision": REVISION,
        "ok": completed and original_untouched,
        "reason_code": error_code, "profile_sha256": PROFILE_SHA256,
        "activation_requested": record["activation_requested"], "activation_performed": record["activation_performed"],
        "activation_outcome_unknown": record["activation_outcome_unknown"],
        "windows_task_outcome_unknown": record["windows_task_outcome_unknown"],
        "original_local_records_untouched": original_untouched, "prior_windows_task_resumed": resumed_old,
        "retry_permitted": False, "handset_verified": False, "final_proof": final}
    if claimed:
        try:
            exclusive_json(context.attempt / "result.json", result)
        except BaseException:
            result.update(ok=False, reason_code="FINAL_OWNER_RECEIPT_NOT_SAVED")
    if result["ok"]:
        progress("ACTIVATION_AND_BACKUP_VERIFIED")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--continue-reviewed-rubyopt-release", required=True, action="store_true")
    parser.parse_args(argv)
    sys.dont_write_bytecode = True
    try:
        need(os.name == "nt", "WINDOWS_OWNER_REQUIRED")
        context = load_inputs(Path(__file__).absolute().parent)
    except BaseException as error:
        code = str(error) if type(error) is Blocked and CODE.fullmatch(str(error)) else "CONTINUATION_ADMISSION_REVIEW_REQUIRED"
        result = {"schema": SCHEMA, "source_sha": SOURCE, "ok": False, "reason_code": code,
            "activation_requested": False, "activation_performed": False, "activation_outcome_unknown": False,
            "retry_permitted": False}
    else:
        try:
            result = execute(context)
        except BaseException:
            # Execution may have passed the activating request. An unexpected
            # escape must never be converted into a no-activation admission
            # receipt; preserve all attempt files for a separate readback.
            print("AMASI267_RUBYOPT_ACTIVATION_OUTCOME_UNKNOWN_NO_RETRY", flush=True)
            return 2
    print(json.dumps(result, sort_keys=True, ensure_ascii=True, allow_nan=False))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
