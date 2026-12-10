"""Prepare and fully preflight the reviewed #267 RUBYOPT operational revision once."""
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
import time
import types

SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
SCHEMA = "amasi267_rubyopt_prepare_owner_v1"
HOST_SCHEMA = "amasi267_rubyopt_prepare_host_v1"
DEPENDENCY_NAME = "Inspect-AMASI-267-Environment.py"
DEPENDENCY_SHA256 = "e3569408bc40eb417e5e66fe06d3185ecdbfbda189c421b827ddc4103fc4f080"
DEPENDENCY_BYTES = 106299
PACKAGE_NAME = "AMASI-267-Rubyopt-Revision.zip"
ATTEMPT_NAME = "rubyopt-267-e478f145-prepare-v1"
PACKAGE_SHA256 = "__PACKAGE_SHA256__"
PACKAGE_BYTES = 0
HOST_B64 = "__HOST_B64__"
HOST_SHA256 = "__HOST_SHA256__"
HOST_BYTES = 0
MANIFEST = {}
REPORT_CONTRACT = {}
MAX_FILE = 2 * 1024 * 1024
MAX_OUTPUT = 64 * 1024
PROCESS_TIMEOUT = 2400
PROGRESS_INTERVAL = 30
HEX = re.compile(r"[0-9a-f]{64}\Z")
LOCAL_CODES = frozenset({
    "WINDOWS_OWNER_REQUIRED", "UNSAFE_REVISION_INPUT", "REVISION_INPUT_CHANGED",
    "REVISION_INPUT_SIZE", "EXACT_ENVIRONMENT_OBSERVER_REQUIRED", "OBSERVER_CONTRACT_CHANGED",
    "REVIEWED_REVISION_BUILD_REQUIRED", "REVISION_PACKAGE_CHANGED", "REVISION_HOST_CHANGED",
    "REVISION_HOST_ENCODING_REJECTED", "REVISION_MANIFEST_REJECTED", "REVISION_REPORT_REJECTED",
    "REVISION_REPORT_CONTRADICTION", "REVISION_REPORT_CONTRACT_REJECTED", "REVISION_JSON_REJECTED",
    "REVISION_DUPLICATE_JSON_KEY", "REVISION_NONFINITE_JSON", "REVISION_ALREADY_ATTEMPTED",
    "REVISION_EXCLUSIVE_RECORD_FAILED", "REVISION_BOOTSTRAP_LIMIT", "REVISION_TRANSPORT_FAILED",
    "REVISION_TRANSPORT_TIMEOUT", "REVISION_OUTPUT_LIMIT", "REVISION_EXIT_MISMATCH",
    "ORIGINAL_INPUT_ADMISSION_REJECTED", "ORIGINAL_INPUT_CHANGED", "LOCAL_RECEIPT_NOT_SAVED",
    "REVISION_PREPARATION_REVIEW_REQUIRED",
})


class Blocked(Exception):
    pass


def need(value, code):
    if not value:
        raise Blocked(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def plain(path, directory=False):
    info = path.lstat()
    need(not path.is_symlink() and not getattr(info, "st_file_attributes", 0)
         & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)
         and (stat.S_ISDIR(info.st_mode) if directory else
              stat.S_ISREG(info.st_mode) and info.st_nlink == 1), "UNSAFE_REVISION_INPUT")
    return info


def identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode,
            info.st_nlink, getattr(info, "st_file_attributes", 0))


def read_plain(path, limit=MAX_FILE):
    for parent in path.parents:
        plain(parent, True)
    before = plain(path)
    need(0 < before.st_size <= limit, "REVISION_INPUT_SIZE")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    need(identity(before) == identity(opened) == identity(after) == identity(plain(path))
         and len(raw) == before.st_size, "REVISION_INPUT_CHANGED")
    return raw


def parse(raw):
    def unique(rows):
        result = {}
        for key, value in rows:
            need(key not in result, "REVISION_DUPLICATE_JSON_KEY")
            result[key] = value
        return result
    def constant(_):
        raise Blocked("REVISION_NONFINITE_JSON")
    try:
        return json.loads(raw, object_pairs_hook=unique, parse_constant=constant)
    except (ValueError, TypeError, UnicodeError):
        raise Blocked("REVISION_JSON_REJECTED") from None


def encoded(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False,
                       separators=(",", ":")) + "\n").encode("ascii")


def bound_host():
    need(type(HOST_BYTES) is int and 0 < HOST_BYTES < MAX_FILE
         and type(HOST_SHA256) is str and HEX.fullmatch(HOST_SHA256)
         and type(PACKAGE_BYTES) is int and 0 < PACKAGE_BYTES < MAX_FILE
         and type(PACKAGE_SHA256) is str and HEX.fullmatch(PACKAGE_SHA256),
         "REVIEWED_REVISION_BUILD_REQUIRED")
    try:
        raw = base64.b64decode(HOST_B64, validate=True)
    except (ValueError, TypeError):
        raise Blocked("REVISION_HOST_ENCODING_REJECTED") from None
    need(len(raw) == HOST_BYTES and sha(raw) == HOST_SHA256, "REVISION_HOST_CHANGED")
    compile(raw, "<prepare267_rubyopt_host.py>", "exec")
    need(type(MANIFEST) is dict and MANIFEST.get("source_sha") == SOURCE,
         "REVISION_MANIFEST_REJECTED")
    need(type(REPORT_CONTRACT) is dict
         and set(REPORT_CONTRACT) == {"keys", "stages", "error_codes"},
         "REVISION_REPORT_CONTRACT_REJECTED")
    for values in REPORT_CONTRACT.values():
        need(type(values) is list and 0 < len(values) <= 4096
             and all(type(value) is str and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,120}", value)
                     for value in values) and len(values) == len(set(values)),
             "REVISION_REPORT_CONTRACT_REJECTED")
    return raw


def load_inputs(folder):
    host = bound_host()
    path = folder / DEPENDENCY_NAME
    raw = read_plain(path)
    need(len(raw) == DEPENDENCY_BYTES and sha(raw) == DEPENDENCY_SHA256,
         "EXACT_ENVIRONMENT_OBSERVER_REQUIRED")
    dependency = types.ModuleType("reviewed267_rubyopt_inputs")
    dependency.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), dependency.__dict__)
    need(dependency.SOURCE == SOURCE, "OBSERVER_CONTRACT_CHANGED")
    try:
        prior = dependency.load_inputs(folder)
    except Exception:
        raise Blocked("ORIGINAL_INPUT_ADMISSION_REJECTED") from None
    package_path = folder / PACKAGE_NAME
    package = read_plain(package_path)
    need(len(package) == PACKAGE_BYTES and sha(package) == PACKAGE_SHA256,
         "REVISION_PACKAGE_CHANGED")
    context = types.SimpleNamespace(dependency=dependency, prior=prior, host=host, package=package,
        immutable=((path, sha(raw)), (package_path, sha(package))),
        attempt=prior.inputs.owner.WINDOWS_PARENT / ATTEMPT_NAME)
    unchanged(context)
    return context


def unchanged(context):
    try:
        context.dependency.unchanged(context.prior)
    except Exception:
        raise Blocked("ORIGINAL_INPUT_CHANGED") from None
    for path, expected in context.immutable:
        need(sha(read_plain(path)) == expected, "REVISION_INPUT_CHANGED")


def exclusive_json(path, value):
    for parent in path.parents:
        plain(parent, True)
    raw = encoded(value)
    need(len(raw) <= MAX_OUTPUT, "REVISION_OUTPUT_LIMIT")
    fd = None
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as stream:
            fd = None
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        need(read_plain(path) == raw, "REVISION_EXCLUSIVE_RECORD_FAILED")
    except (OSError, ValueError):
        raise Blocked("REVISION_EXCLUSIVE_RECORD_FAILED") from None
    finally:
        if fd is not None:
            os.close(fd)


def claim(context):
    unchanged(context)
    for parent in context.attempt.parents:
        plain(parent, True)
    need(not os.path.lexists(context.attempt), "REVISION_ALREADY_ATTEMPTED")
    try:
        context.attempt.mkdir(mode=0o700, exist_ok=False)
    except OSError:
        raise Blocked("REVISION_ALREADY_ATTEMPTED") from None
    plain(context.attempt, True)
    exclusive_json(context.attempt / "begin.json", {
        "schema": SCHEMA, "source_sha": SOURCE, "phase": "prepare_preflight_requested",
        "owner_revision": "rubyopt-v1", "package_sha256": PACKAGE_SHA256,
        "host_sha256": HOST_SHA256, "manifest_sha256": sha(encoded(MANIFEST)),
        "started_at_unix": int(time.time()), "activation_requested": False,
        "activation_performed": False, "retry_permitted": False,
    })


def bootstrap(context):
    inputs = context.prior.inputs
    dependencies = {
        "diagnose267_prepare_host.py": inputs.prepare_source,
        "diagnose267_preflight_host.py": inputs.host_source,
        "inspect267_environment_host.py": context.prior.host_source,
    }
    data = {"RECEIVER_B64": base64.b64encode(context.host).decode("ascii"),
        "RECEIVER_SHA256": HOST_SHA256, "ZIP_B64": base64.b64encode(context.package).decode("ascii"),
        "ZIP_SHA256": PACKAGE_SHA256,
        "DEPS_B64": {key: base64.b64encode(raw).decode("ascii") for key, raw in dependencies.items()},
        "PROGRAM_MEMBERS": inputs.owner.PACKAGE_MEMBERS, "HOST_IDENTITY_SHA256": inputs.owner.HOST_PIN}
    text = "\n".join(key + "=" + repr(value) for key, value in data.items()) + r'''
import base64,hashlib,os,sys,types
from pathlib import Path
sys.dont_write_bytecode=True
os.umask(0o077)
if os.geteuid()!=0 or hashlib.sha256(Path('/etc/machine-id').read_bytes().strip()).hexdigest()!=HOST_IDENTITY_SHA256:
 raise SystemExit(2)
receiver=base64.b64decode(RECEIVER_B64,validate=True)
package=base64.b64decode(ZIP_B64,validate=True)
if hashlib.sha256(receiver).hexdigest()!=RECEIVER_SHA256 or hashlib.sha256(package).hexdigest()!=ZIP_SHA256:
 raise SystemExit(2)
deps={name:base64.b64decode(raw,validate=True) for name,raw in DEPS_B64.items()}
module=types.ModuleType('reviewed267_rubyopt_prepare')
module.__file__='<prepare267_rubyopt_host.py>'
exec(compile(receiver,module.__file__,'exec'),module.__dict__)
raise SystemExit(module.main(PROGRAM_MEMBERS,deps,package))
'''
    raw = text.encode("ascii")
    need(len(raw) < 4 * MAX_FILE, "REVISION_BOOTSTRAP_LIMIT")
    compile(raw, "<reviewed_rubyopt_bootstrap>", "exec")
    return raw


def run_bounded(argv, source, progress=None):
    process = None
    worker = None
    finished = threading.Event()
    outcome = {}
    started = time.monotonic()
    def transfer():
        try:
            process.stdin.write(source)
            process.stdin.close()
            raw = process.stdout.read(MAX_OUTPUT + 1)
            if len(raw) > MAX_OUTPUT:
                raise Blocked("REVISION_OUTPUT_LIMIT")
            outcome["raw"] = raw
            outcome["code"] = process.wait()
        except Exception as error:
            outcome["error"] = error
        finally:
            finished.set()
    try:
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL)
        worker = threading.Thread(target=transfer, daemon=True)
        worker.start()
        while not finished.wait(min(PROGRESS_INTERVAL, PROCESS_TIMEOUT)):
            elapsed = int(time.monotonic() - started)
            need(elapsed < PROCESS_TIMEOUT, "REVISION_TRANSPORT_TIMEOUT")
            if progress is not None:
                progress(elapsed)
        if "error" in outcome:
            error = outcome["error"]
            if type(error) is Blocked:
                raise error
            raise Blocked("REVISION_TRANSPORT_FAILED")
        need(outcome.get("code") in (0, 1) and outcome.get("raw"), "REVISION_TRANSPORT_FAILED")
        return outcome["code"], outcome["raw"]
    except (OSError, subprocess.SubprocessError):
        raise Blocked("REVISION_TRANSPORT_FAILED") from None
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


def validate_report(value):
    need(type(value) is dict and set(value) == set(REPORT_CONTRACT["keys"])
         and value.get("schema") == HOST_SCHEMA and value.get("source_sha") == SOURCE
         and value.get("stage") in REPORT_CONTRACT["stages"]
         and value.get("reason_code") in REPORT_CONTRACT["error_codes"], "REVISION_REPORT_REJECTED")
    for key in ("ok", "prepare_passed", "preflight_passed", "old_records_untouched",
                "safe_to_resume_old_task", "host_transition_claimed", "partial_preparation_retained"):
        need(type(value.get(key)) is bool, "REVISION_REPORT_REJECTED")
    for key in ("activation_requested", "activation_performed", "provider_called", "retry_permitted"):
        need(value.get(key) is False, "REVISION_REPORT_REJECTED")
    pin = value.get("profile_sha256")
    need(pin is None or type(pin) is str and HEX.fullmatch(pin), "REVISION_REPORT_REJECTED")
    need(not value["preflight_passed"] or value["prepare_passed"], "REVISION_REPORT_CONTRADICTION")
    need((value["reason_code"] == "PREPARE_PREFLIGHT_PASS") is value["ok"],
         "REVISION_REPORT_CONTRADICTION")
    need(not value["prepare_passed"] or (value["host_transition_claimed"] and pin is not None),
         "REVISION_REPORT_CONTRADICTION")
    need(value["partial_preparation_retained"] is (value["host_transition_claimed"] and not value["ok"]),
         "REVISION_REPORT_CONTRADICTION")
    if value["ok"]:
        need(value["stage"] == "verify" and all(value[name] for name in (
            "prepare_passed", "preflight_passed", "old_records_untouched", "safe_to_resume_old_task"))
            and pin is not None, "REVISION_REPORT_CONTRADICTION")
    return value


def run_once(context):
    result = {"schema": SCHEMA, "source_sha": SOURCE, "ok": False,
        "activation_requested": False, "activation_performed": False, "provider_called": False,
        "retry_permitted": False, "host_preparation_outcome_unknown": False,
        "original_local_records_untouched": False, "host_report": None,
        "reason_code": "REVISION_PREPARATION_REVIEW_REQUIRED"}
    claimed = False
    sent = False
    try:
        payload = bootstrap(context)
        claim(context)
        claimed = True
        print("AMASI267_RUBYOPT_REVIEWED_INPUTS_VERIFIED", flush=True)
        unchanged(context)
        argv = context.prior.inputs.owner.ssh_args(context.prior.inputs.ssh) + [
            "sudo -n /usr/bin/python3 -I -B -"]
        print("AMASI267_RUBYOPT_PREPARE_AND_PREFLIGHT_RUNNING", flush=True)
        sent = True
        code, raw = run_bounded(argv, payload,
            lambda elapsed: print("AMASI267_RUBYOPT_WAITING_FOR_HOST_SECONDS=" + str(elapsed), flush=True))
        report = validate_report(parse(raw))
        need((code == 0) is report["ok"], "REVISION_EXIT_MISMATCH")
        result["host_report"] = report
        unchanged(context)
        result["original_local_records_untouched"] = True
        result["ok"] = report["ok"]
        result["reason_code"] = report["reason_code"]
    except Exception as error:
        code = str(error) if type(error) is Blocked and str(error) in LOCAL_CODES else "REVISION_PREPARATION_REVIEW_REQUIRED"
        result["reason_code"] = code
        result["host_preparation_outcome_unknown"] = sent and result["host_report"] is None
        try:
            unchanged(context)
            result["original_local_records_untouched"] = True
        except Exception:
            result["original_local_records_untouched"] = False
    if claimed:
        try:
            exclusive_json(context.attempt / "result.json", result)
        except Exception:
            result["ok"] = False
            result["reason_code"] = "LOCAL_RECEIPT_NOT_SAVED"
    if result["ok"]:
        print("AMASI267_RUBYOPT_PREPARE_AND_FULL_PREFLIGHT_PASS", flush=True)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare-reviewed-rubyopt-revision", required=True, action="store_true")
    parser.parse_args(argv)
    sys.dont_write_bytecode = True
    try:
        need(os.name == "nt", "WINDOWS_OWNER_REQUIRED")
        report = run_once(load_inputs(Path(__file__).absolute().parent))
    except Exception as error:
        reason = str(error) if type(error) is Blocked and str(error) in LOCAL_CODES else "REVISION_PREPARATION_REVIEW_REQUIRED"
        report = {"schema": SCHEMA, "source_sha": SOURCE, "ok": False,
            "activation_requested": False, "activation_performed": False, "provider_called": False,
            "retry_permitted": False, "host_preparation_outcome_unknown": False,
            "original_local_records_untouched": False, "host_report": None, "reason_code": reason}
    print(json.dumps(report, sort_keys=True, ensure_ascii=True, allow_nan=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
