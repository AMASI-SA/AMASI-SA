#!/usr/bin/env python3
"""Read-only diagnosis of the exact stopped #267 recovery preflight.

No activation state machine is entered. The original records are immutable
inputs, and only an authenticated, bounded diagnostic is sent to the host.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import threading
import types

SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
IMAGE = "sha256:d727602b773a1e8836adbf749e71ea3bbc78e8a821de2f5c99749a9dd0b71d96"
SCHEMA = "amasi267_preflight_diagnostic_v1"
FAILURE_SCHEMA = "amasi267_preflight_owner_failure_v1"
OWNER_NAME = "Activate-AMASI-267.py"
OWNER_SHA256 = "586f1d8d906fd8c9228d6961950407c0ba0be7360e2a604c6dd62e3bf5b2717c"
OWNER_BYTES = 46836
PACKAGE_NAME = "AMASI-267-Activation-Package.zip"
PACKAGE_SHA256 = "f43430f8b96fe8c333dae7fc43d480715b0ce3d10e35bdf6feba44c2d20947bb"
PACKAGE_BYTES = 130423
RECOVERY_NAME = "activation-267-e478f145-retention-recovery-v1.json"
RECOVERY_SHA256 = "2d68ff3e0de90aab089743acac0388e6ee151d1ab1e4467ea859efc106e29ac3"
RECOVERY_PACKAGE_SHA256 = "3a4c33d18ca917ebe8ec97e78a895a6b8c6601816e9d70482e1fe9ca51a2bd1b"
ORIGINAL_NAME = "activation-267-e478f145-owner-state.json"
CONTINUATION_NAME = "activation-267-e478f145-continuation-v1.json"
PURPOSE_NAME = "purpose-267-e478f145-owner-attempt.json"
CONTINUATION_SHA256 = "cdf5b8ab969fca4d680909861f58cc0124ba75998b08d05d735a021e3067d916"
PREPARE_SHA256 = "924cf9c9f1fdd46ecc3491c0dd8dc57df8c42faf9ae3a1cd6d8d7c582bb86aae"
PREPARE_BYTES = 18756
# Root's reviewed builder binds these five values. The template fails closed.
HOST_B64 = "UNBUILT"
HOST_SHA256 = "UNBUILT"
HOST_BYTES = 0
PREPARE_B64 = "UNBUILT"
REPORT_CONTRACT = {}
MAX_SOURCE = 512 * 1024
MAX_RECORD = 2 * 1024 * 1024
MAX_OUTPUT = 64 * 1024
PROCESS_TIMEOUT = 600
HEX = re.compile(r"[0-9a-f]{64}\Z")
CODE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,120}\Z")
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,100}\Z")
SYNTHETIC_FRAMES = {"<module>", "<lambda>", "<genexpr>", "<listcomp>", "<dictcomp>", "<setcomp>"}


class Blocked(Exception):
    pass


def need(value, code):
    if not value:
        raise Blocked(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def plain(path, directory=False):
    info = path.lstat()
    need(not path.is_symlink() and
         not getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)
         and (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1),
         "UNSAFE_DIAGNOSTIC_INPUT")
    return info


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns,
            getattr(info, "st_file_attributes", 0))


def read_plain(path, limit=MAX_RECORD):
    for parent in path.parents:
        plain(parent, True)
    before = plain(path)
    need(0 < before.st_size <= limit, "DIAGNOSTIC_INPUT_SIZE_REJECTED")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    need(identity(before) == identity(opened) == identity(after) == identity(plain(path))
         and len(raw) == before.st_size, "DIAGNOSTIC_INPUT_CHANGED")
    return raw


def parse(raw):
    def unique(rows):
        value = {}
        for key, item in rows:
            need(key not in value, "DIAGNOSTIC_DUPLICATE_JSON_KEY")
            value[key] = item
        return value
    def constant(_):
        raise Blocked("DIAGNOSTIC_NONFINITE_JSON")
    try:
        return json.loads(raw, object_pairs_hook=unique, parse_constant=constant)
    except (ValueError, TypeError, UnicodeError):
        raise Blocked("DIAGNOSTIC_JSON_REJECTED") from None


def load_owner(raw, path):
    need(len(raw) == OWNER_BYTES and sha(raw) == OWNER_SHA256, "EXACT_ORIGINAL_OWNER_REQUIRED")
    value = types.ModuleType("reviewed267_preflight_owner")
    value.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), value.__dict__)
    value.program_contract()
    need(value.SOURCE == SOURCE and value.PACKAGE_NAME == PACKAGE_NAME
         and value.PACKAGE_SHA256 == PACKAGE_SHA256 and value.PACKAGE_BYTES == PACKAGE_BYTES,
         "ORIGINAL_OWNER_CONTRACT_REJECTED")
    return value


def validate_record(value, raw):
    need(sha(raw) == RECOVERY_SHA256, "EXACT_STOPPED_RECOVERY_REQUIRED")
    need(type(value) is dict and value.get("schema") == "amasi267_retention_recovery_owner_v1"
         and value.get("source_sha") == SOURCE and value.get("phase") == "preflight_requested"
         and value.get("reason_code") == "NO_SWITCH_STARTED"
         and value.get("recovery_package_sha256") == RECOVERY_PACKAGE_SHA256
         and value.get("failed_record_sha256") == CONTINUATION_SHA256,
         "RECOVERY_FRONTIER_REJECTED")
    for name in ("activation_requested", "activation_performed", "activation_outcome_unknown", "retry_permitted"):
        need(value.get(name) is False, "RECOVERY_OUTCOME_REJECTED")
    for name in ("host_archive_outcome_unknown", "local_archive_outcome_unknown"):
        need(value.get(name, False) is False, "RECOVERY_OUTCOME_REJECTED")
    for name in ("original_record_sha256", "failed_record_sha256", "purpose_attempt_sha256"):
        need(type(value.get(name)) is str and HEX.fullmatch(value[name]), "RECOVERY_INPUT_BINDING_REJECTED")
    preflight = value.get("preflight")
    need(type(preflight) is dict and preflight.get("schema") == "amasi-267-owner-stage-v1"
         and preflight.get("source_sha") == SOURCE and preflight.get("stage") == "preflight"
         and preflight.get("image_id") == IMAGE
         and preflight.get("ok") is False and preflight.get("reason_code") == "NO_SWITCH_STARTED"
         and preflight.get("failure_reason_code") == "STAGE_REJECTED_REVIEW_PRIVATE_STATE"
         and preflight.get("safe_to_resume_old_task") is True
         and preflight.get("activation_performed") is False
         and preflight.get("partial_state_retained") is False, "RECOVERY_PREFLIGHT_RECEIPT_REJECTED")
    retention = value.get("retention_receipt")
    need(type(retention) is dict and retention.get("schema") == "amasi267_retention_windows_receipt_v1"
         and all(retention.get(k) is True for k in ("ok", "retention_completed", "original_task_restored"))
         and all(retention.get(k) is False for k in ("activation_performed", "retry_permitted",
             "host_archive_outcome_unknown", "local_archive_outcome_unknown")),
         "RECOVERY_RETENTION_RECEIPT_REJECTED")
    return value


class ImmutableInputs:
    def __init__(self, rows):
        self.rows = tuple((path, sha(raw)) for path, raw in rows)

    def unchanged(self):
        for path, expected in self.rows:
            need(sha(read_plain(path)) == expected, "DIAGNOSTIC_INPUT_CHANGED")


def bound_sources():
    need(type(HOST_SHA256) is str and HEX.fullmatch(HOST_SHA256)
         and type(HOST_BYTES) is int and 0 < HOST_BYTES <= MAX_SOURCE,
         "REVIEWED_DIAGNOSTIC_BUILD_REQUIRED")
    try:
        host = base64.b64decode(HOST_B64, validate=True)
        prepare = base64.b64decode(PREPARE_B64, validate=True)
    except (ValueError, TypeError):
        raise Blocked("DIAGNOSTIC_SOURCE_ENCODING_REJECTED") from None
    need(len(host) == HOST_BYTES and sha(host) == HOST_SHA256, "DIAGNOSTIC_HOST_SOURCE_CHANGED")
    need(len(prepare) == PREPARE_BYTES and sha(prepare) == PREPARE_SHA256,
         "DIAGNOSTIC_PREPARE_SOURCE_CHANGED")
    for raw in (host, prepare):
        compile(raw, "<reviewed_preflight_diagnostic>", "exec")
    keys = {"stages", "omitted_checks", "error_codes", "exception_classes", "frame_modules"}
    need(type(REPORT_CONTRACT) is dict and set(REPORT_CONTRACT) == keys,
         "DIAGNOSTIC_REPORT_CONTRACT_UNBOUND")
    for key, values in REPORT_CONTRACT.items():
        need(type(values) is list and 0 < len(values) <= 4096 and len(values) == len(set(values))
             and all(type(v) is str and 0 < len(v) <= 150 for v in values),
             "DIAGNOSTIC_REPORT_CONTRACT_UNBOUND")
    need("diagnostic_guard" in REPORT_CONTRACT["stages"], "DIAGNOSTIC_REPORT_CONTRACT_UNBOUND")
    return host, prepare


def load_inputs(folder):
    host, prepare = bound_sources()
    owner_path = folder / OWNER_NAME
    owner_raw = read_plain(owner_path, MAX_SOURCE)
    owner = load_owner(owner_raw, owner_path)
    expected = (os.environ.get("LOCALAPPDATA", "") + "/AMASI/OVH-Setup/chatwoot-migration").replace("\\", "/").casefold()
    need(str(owner.WINDOWS_PARENT).replace("\\", "/").casefold() == expected,
         "APPROVED_WINDOWS_OWNER_REQUIRED")
    plain(owner.WINDOWS_PARENT, True)
    package_path = folder / PACKAGE_NAME
    package_raw = read_plain(package_path)
    need(len(package_raw) == PACKAGE_BYTES and sha(package_raw) == PACKAGE_SHA256,
         "EXACT_ORIGINAL_PACKAGE_REQUIRED")
    try:
        owner.inspect_program(package_path)
    except Exception:
        raise Blocked("ORIGINAL_PROGRAM_AUTHENTICATION_REJECTED") from None
    recovery_path = owner.WINDOWS_PARENT / RECOVERY_NAME
    recovery_raw = read_plain(recovery_path)
    record = validate_record(parse(recovery_raw), recovery_raw)
    rows = [(owner_path, owner_raw), (package_path, package_raw), (recovery_path, recovery_raw)]
    for name, field in ((ORIGINAL_NAME, "original_record_sha256"),
            (CONTINUATION_NAME, "failed_record_sha256"), (PURPOSE_NAME, "purpose_attempt_sha256")):
        path = owner.WINDOWS_PARENT / name
        raw = read_plain(path)
        need(sha(raw) == record[field], "REFERENCED_PRIVATE_RECORD_CHANGED")
        rows.append((path, raw))
    immutable = ImmutableInputs(rows)
    immutable.unchanged()
    try:
        ssh = owner.executable("ssh.exe")
    except Exception:
        raise Blocked("OWNER_SSH_UNAVAILABLE") from None
    return types.SimpleNamespace(owner=owner, ssh=ssh, immutable=immutable,
        host_source=host, prepare_source=prepare)


def bootstrap(context):
    data = {"HOST_SOURCE_B64": base64.b64encode(context.host_source).decode("ascii"),
        "HOST_SOURCE_SHA256": HOST_SHA256,
        "PREPARE_SOURCE_B64": base64.b64encode(context.prepare_source).decode("ascii"),
        "PREPARE_SOURCE_SHA256": PREPARE_SHA256,
        "HOST_IDENTITY_SHA256": context.owner.HOST_PIN,
        "PROGRAM_MEMBERS": context.owner.PACKAGE_MEMBERS}
    script = "\n".join(k + "=" + repr(v) for k, v in data.items()) + r'''
import base64,hashlib,os,sys,types
from pathlib import Path
sys.dont_write_bytecode=True
if os.geteuid()!=0 or hashlib.sha256(Path('/etc/machine-id').read_bytes().strip()).hexdigest()!=HOST_IDENTITY_SHA256:
 raise SystemExit(2)
raw=base64.b64decode(HOST_SOURCE_B64,validate=True)
prepare=base64.b64decode(PREPARE_SOURCE_B64,validate=True)
if hashlib.sha256(raw).hexdigest()!=HOST_SOURCE_SHA256 or hashlib.sha256(prepare).hexdigest()!=PREPARE_SOURCE_SHA256:
 raise SystemExit(2)
module=types.ModuleType('reviewed267_preflight_diagnostic')
module.__file__='<diagnose267_preflight_host.py>'
exec(compile(raw,module.__file__,'exec'),module.__dict__)
raise SystemExit(module.main(PROGRAM_MEMBERS,prepare))
'''
    raw = script.encode("ascii")
    need(len(raw) <= 4 * MAX_SOURCE, "DIAGNOSTIC_BOOTSTRAP_LIMIT")
    compile(raw, "<reviewed_preflight_bootstrap>", "exec")
    return raw


def run_bounded(argv, source):
    process = None
    timer = None
    expired = threading.Event()
    try:
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL)
        def timeout():
            expired.set()
            try:
                process.kill()
            except OSError:
                pass
        timer = threading.Timer(PROCESS_TIMEOUT, timeout)
        timer.daemon = True
        timer.start()
        try:
            process.stdin.write(source)
            process.stdin.close()
        except (OSError, BrokenPipeError):
            raise Blocked("DIAGNOSTIC_TRANSPORT_UNAVAILABLE") from None
        raw = process.stdout.read(MAX_OUTPUT + 1)
        need(len(raw) <= MAX_OUTPUT, "DIAGNOSTIC_OUTPUT_LIMIT")
        code = process.wait()
        need(not expired.is_set(), "DIAGNOSTIC_TRANSPORT_TIMEOUT")
        need(code in (0, 1) and raw, "DIAGNOSTIC_TRANSPORT_UNAVAILABLE")
        return code, raw
    except (OSError, subprocess.SubprocessError):
        raise Blocked("DIAGNOSTIC_TRANSPORT_UNAVAILABLE") from None
    finally:
        if timer is not None:
            timer.cancel()
        if process is not None:
            if process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    pass
            process.wait()
            if process.stdin is not None and not process.stdin.closed:
                process.stdin.close()
            if process.stdout is not None:
                process.stdout.close()


def validate_report(value):
    fields = {"schema", "source_sha", "read_only", "activation_performed", "provider_called",
              "record_untouched", "ok", "checks", "omitted_checks"}
    need(type(value) is dict and set(value) == fields and value["schema"] == SCHEMA
         and value["source_sha"] == SOURCE and value["read_only"] is True
         and value["activation_performed"] is False and value["provider_called"] is False
         and value["record_untouched"] is True and type(value["ok"]) is bool,
         "DIAGNOSTIC_REPORT_REJECTED")
    need(type(value["omitted_checks"]) is list
         and value["omitted_checks"] == REPORT_CONTRACT["omitted_checks"],
         "DIAGNOSTIC_OMISSIONS_REJECTED")
    rows = value["checks"]
    need(type(rows) is list and 0 < len(rows) <= len(REPORT_CONTRACT["stages"]),
         "DIAGNOSTIC_CHECK_SET_REJECTED")
    seen = set()
    for row in rows:
        need(type(row) is dict and set(row) == {"stage", "ok", "error_code", "exception_class", "frames"}
             and type(row["stage"]) is str and row["stage"] in REPORT_CONTRACT["stages"]
             and row["stage"] not in seen and type(row["ok"]) is bool
             and type(row["frames"]) is list and len(row["frames"]) <= 8,
             "DIAGNOSTIC_CHECK_REJECTED")
        seen.add(row["stage"])
        if row["ok"]:
            need(row["error_code"] is None and row["exception_class"] is None and row["frames"] == [],
                 "DIAGNOSTIC_SUCCESS_ROW_REJECTED")
        else:
            need(row["error_code"] in REPORT_CONTRACT["error_codes"]
                 and row["exception_class"] in REPORT_CONTRACT["exception_classes"],
                 "DIAGNOSTIC_ERROR_METADATA_REJECTED")
        for frame in row["frames"]:
            need(type(frame) is dict and set(frame) == {"module", "function", "line"}
                 and frame["module"] in REPORT_CONTRACT["frame_modules"]
                 and type(frame["function"]) is str
                 and (IDENTIFIER.fullmatch(frame["function"]) or frame["function"] in SYNTHETIC_FRAMES)
                 and type(frame["line"]) is int and 0 < frame["line"] <= 100000,
                 "DIAGNOSTIC_FRAME_REJECTED")
    stages = [row["stage"] for row in rows]
    complete = [stage for stage in REPORT_CONTRACT["stages"] if stage != "diagnostic_guard"]
    regular = stages[:-1] if stages[-1] == "diagnostic_guard" else stages
    need("diagnostic_guard" not in regular
         and regular == complete[:len(regular)]
         and (stages[-1] != "diagnostic_guard" or rows[-1]["ok"] is False),
         "DIAGNOSTIC_STAGE_ORDER_REJECTED")
    need(all(row["ok"] for row in rows[:max(0, len(regular) - 1)]),
         "DIAGNOSTIC_CONTINUED_AFTER_FAILURE")
    need(value["ok"] is (stages == complete and all(row["ok"] for row in rows)),
         "DIAGNOSTIC_RESULT_CONTRADICTION")
    return value


def collect(context):
    context.immutable.unchanged()
    print("AMASI267_PREFLIGHT_DIAGNOSTIC_READING_ONLY", flush=True)
    argv = context.owner.ssh_args(context.ssh) + ["sudo -n /usr/bin/python3 -I -B -"]
    try:
        code, raw = run_bounded(argv, bootstrap(context))
    finally:
        context.immutable.unchanged()
    value = validate_report(parse(raw))
    need((code == 0) is value["ok"], "DIAGNOSTIC_HOST_EXIT_MISMATCH")
    print("AMASI267_PREFLIGHT_DIAGNOSTIC_COLLECTED", flush=True)
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--diagnose-preflight", action="store_true", required=True)
    parser.parse_args(argv)
    try:
        need(os.name == "nt", "OWNER_WINDOWS_REQUIRED")
        sys.dont_write_bytecode = True
        value = collect(load_inputs(Path(__file__).resolve().parent))
        status = 0
    except Exception as error:
        code = str(error) if type(error) is Blocked and re.fullmatch(r"[A-Z][A-Z0-9_]{1,120}", str(error)) else "DIAGNOSTIC_REVIEW_REQUIRED"
        value = {"schema": FAILURE_SCHEMA, "source_sha": SOURCE, "ok": False,
                 "read_only": True, "activation_performed": False, "provider_called": False,
                 "retry_permitted": False, "reason_code": code}
        status = 2
    print(json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
