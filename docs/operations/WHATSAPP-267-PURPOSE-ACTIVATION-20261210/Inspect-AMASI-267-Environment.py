#!/usr/bin/env python3
"""Collect a bounded environment-shape observation without changing #267."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import types

SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
SCHEMA = "amasi267_environment_shape_v1"
FAILURE_SCHEMA = "amasi267_environment_owner_failure_v1"
DEPENDENCY_NAME = "Diagnose-AMASI-267-Preflight.py"
DEPENDENCY_SHA256 = "a010bb9657f1e2c230214d303f4291d147f0f53cc32e0bfc9e38d187415151c8"
DEPENDENCY_BYTES = 145724
RECOVERY_SHA256 = "2d68ff3e0de90aab089743acac0388e6ee151d1ab1e4467ea859efc106e29ac3"
PREFLIGHT_SHA256 = "461e88a0b2e0915a5b5845965d6f73507e874837aecdc4d04ed3f982591ae9d4"
PREFLIGHT_BYTES = 58155
PREPARE_SHA256 = "924cf9c9f1fdd46ecc3491c0dd8dc57df8c42faf9ae3a1cd6d8d7c582bb86aae"
PREPARE_BYTES = 18756
# The reviewed builder binds only these four constants.
HOST_B64 = "UNBUILT"
HOST_SHA256 = "UNBUILT"
HOST_BYTES = 0
REPORT_CONTRACT = {}
MAX_HOST = 512 * 1024
MAX_OUTPUT = 64 * 1024
HEX = re.compile(r"[0-9a-f]{64}\Z")
FUNCTION = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,100}\Z")
SYNTHETIC_FRAMES = {"<module>", "<lambda>", "<genexpr>", "<listcomp>", "<dictcomp>", "<setcomp>"}
CONTRACT_KEYS = {"stages", "subjects", "role_subjects", "shape_fields", "shape_count_fields",
    "first_rejection_categories", "provenance_labels", "provenance_count_fields", "provenance_bool_fields",
    "error_codes", "exception_classes", "frame_modules"}


class Blocked(Exception):
    pass


def need(value, code):
    if not value:
        raise Blocked(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def reviewed_call(prior, function, *args):
    try:
        return function(*args)
    except Exception as error:
        if type(error) is prior.Blocked and re.fullmatch(r"[A-Z][A-Z0-9_]{1,120}", str(error)):
            raise Blocked(str(error)) from None
        raise


def plain(path, directory=False):
    value = path.lstat()
    need(not path.is_symlink() and
         not getattr(value, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)
         and (stat.S_ISDIR(value.st_mode) if directory else stat.S_ISREG(value.st_mode) and value.st_nlink == 1),
         "ENVIRONMENT_DEPENDENCY_PATH_REJECTED")
    return value


def identity(value):
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_mode,
            value.st_nlink, getattr(value, "st_file_attributes", 0))


def load_dependency(path):
    for parent in path.parents:
        plain(parent, True)
    before = plain(path)
    need(before.st_size == DEPENDENCY_BYTES, "EXACT_PREFLIGHT_DIAGNOSTIC_REQUIRED")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        raw = stream.read(DEPENDENCY_BYTES + 1)
        after = os.fstat(stream.fileno())
    need(identity(before) == identity(opened) == identity(after) == identity(plain(path))
         and len(raw) == DEPENDENCY_BYTES and sha(raw) == DEPENDENCY_SHA256,
         "EXACT_PREFLIGHT_DIAGNOSTIC_REQUIRED")
    module = types.ModuleType("reviewed267_environment_input_dependency")
    module.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), module.__dict__)
    need(module.SOURCE == SOURCE and module.RECOVERY_SHA256 == RECOVERY_SHA256
         and module.HOST_SHA256 == PREFLIGHT_SHA256 and module.HOST_BYTES == PREFLIGHT_BYTES
         and module.PREPARE_SHA256 == PREPARE_SHA256 and module.PREPARE_BYTES == PREPARE_BYTES,
         "PREFLIGHT_DEPENDENCY_CONTRACT_CHANGED")
    return module, raw


def bound_host():
    need(type(HOST_SHA256) is str and HEX.fullmatch(HOST_SHA256)
         and type(HOST_BYTES) is int and 0 < HOST_BYTES <= MAX_HOST,
         "REVIEWED_ENVIRONMENT_BUILD_REQUIRED")
    try:
        raw = base64.b64decode(HOST_B64, validate=True)
    except (ValueError, TypeError):
        raise Blocked("ENVIRONMENT_SOURCE_ENCODING_REJECTED") from None
    need(len(raw) == HOST_BYTES and sha(raw) == HOST_SHA256,
         "ENVIRONMENT_HOST_SOURCE_CHANGED")
    compile(raw, "<inspect267_environment_host.py>", "exec")
    need(type(REPORT_CONTRACT) is dict and set(REPORT_CONTRACT) == CONTRACT_KEYS,
         "ENVIRONMENT_REPORT_CONTRACT_UNBOUND")
    for values in REPORT_CONTRACT.values():
        need(type(values) is list and 0 < len(values) <= 4096
             and all(type(value) is str and 0 < len(value) <= 150 for value in values)
             and len(values) == len(set(values)), "ENVIRONMENT_REPORT_CONTRACT_UNBOUND")
    need("diagnostic_guard" in REPORT_CONTRACT["stages"]
         and set(REPORT_CONTRACT["shape_count_fields"]) < set(REPORT_CONTRACT["shape_fields"])
         and {"entry_count", "scanned_entry_count"} <= set(REPORT_CONTRACT["shape_count_fields"])
         and {"first_rejection_index", "first_rejection_category", "is_list", "entry_count_truncated"}
             <= set(REPORT_CONTRACT["shape_fields"])
         and set(REPORT_CONTRACT["role_subjects"]) <= set(REPORT_CONTRACT["subjects"])
         and "RUBYOPT" in REPORT_CONTRACT["provenance_labels"]
         and set(REPORT_CONTRACT["provenance_bool_fields"]) == {"reviewed_override_present",
             "all_values_explained_by_reviewed_inputs", "matches_reviewed_file_then_override_sequence"},
         "ENVIRONMENT_REPORT_CONTRACT_UNBOUND")
    return raw


def load_inputs(folder):
    host = bound_host()
    dependency_path = folder / DEPENDENCY_NAME
    prior, raw = load_dependency(dependency_path)
    # This is the already-reviewed READ-ONLY diagnostic admission, not an
    # activation/recovery launcher. Existing stopped records must be present.
    inputs = reviewed_call(prior, prior.load_inputs, folder)
    need(len(inputs.host_source) == PREFLIGHT_BYTES and sha(inputs.host_source) == PREFLIGHT_SHA256
         and len(inputs.prepare_source) == PREPARE_BYTES and sha(inputs.prepare_source) == PREPARE_SHA256,
         "PREFLIGHT_EMBEDDED_SOURCES_CHANGED")
    dependency = prior.ImmutableInputs([(dependency_path, raw)])
    value = types.SimpleNamespace(prior=prior, inputs=inputs, dependency=dependency, host_source=host)
    unchanged(value)
    return value


def unchanged(context):
    reviewed_call(context.prior, context.dependency.unchanged)
    reviewed_call(context.prior, context.inputs.immutable.unchanged)


def bootstrap(context):
    data = {"SHAPE_SOURCE_B64": base64.b64encode(context.host_source).decode("ascii"),
        "SHAPE_SOURCE_SHA256": HOST_SHA256,
        "PREFLIGHT_SOURCE_B64": base64.b64encode(context.inputs.host_source).decode("ascii"),
        "PREFLIGHT_SOURCE_SHA256": PREFLIGHT_SHA256,
        "PREPARE_SOURCE_B64": base64.b64encode(context.inputs.prepare_source).decode("ascii"),
        "PREPARE_SOURCE_SHA256": PREPARE_SHA256,
        "HOST_IDENTITY_SHA256": context.inputs.owner.HOST_PIN,
        "PROGRAM_MEMBERS": context.inputs.owner.PACKAGE_MEMBERS}
    source = "\n".join(k + "=" + repr(v) for k, v in data.items()) + r'''
import base64,hashlib,os,sys,types
from pathlib import Path
sys.dont_write_bytecode=True
if os.geteuid()!=0 or hashlib.sha256(Path('/etc/machine-id').read_bytes().strip()).hexdigest()!=HOST_IDENTITY_SHA256:
 raise SystemExit(2)
shape=base64.b64decode(SHAPE_SOURCE_B64,validate=True)
preflight=base64.b64decode(PREFLIGHT_SOURCE_B64,validate=True)
prepare=base64.b64decode(PREPARE_SOURCE_B64,validate=True)
if any(hashlib.sha256(raw).hexdigest()!=expected for raw,expected in
 ((shape,SHAPE_SOURCE_SHA256),(preflight,PREFLIGHT_SOURCE_SHA256),(prepare,PREPARE_SOURCE_SHA256))):
 raise SystemExit(2)
module=types.ModuleType('reviewed267_environment_shape')
module.__file__='<inspect267_environment_host.py>'
exec(compile(shape,module.__file__,'exec'),module.__dict__)
raise SystemExit(module.main(PROGRAM_MEMBERS,preflight,prepare))
'''
    raw = source.encode("ascii")
    need(len(raw) <= 4 * MAX_HOST, "ENVIRONMENT_BOOTSTRAP_LIMIT")
    compile(raw, "<reviewed_environment_bootstrap>", "exec")
    return raw


def validate_report(value):
    fields = {"schema", "source_sha", "ok", "read_only", "activation_performed", "provider_called",
              "record_untouched", "checks", "observations", "provenance"}
    need(type(value) is dict and set(value) == fields and value["schema"] == SCHEMA
         and value["source_sha"] == SOURCE and type(value["ok"]) is bool
         and value["read_only"] is True and value["activation_performed"] is False
         and value["provider_called"] is False and value["record_untouched"] is True,
         "ENVIRONMENT_REPORT_REJECTED")
    checks = value["checks"]
    complete = [stage for stage in REPORT_CONTRACT["stages"] if stage != "diagnostic_guard"]
    need(type(checks) is list and 0 < len(checks) <= len(complete) + 1, "ENVIRONMENT_CHECKS_REJECTED")
    stages = []
    for row in checks:
        need(type(row) is dict and set(row) == {"stage", "ok", "error_code", "exception_class", "frames"}
             and type(row["stage"]) is str and row["stage"] in REPORT_CONTRACT["stages"]
             and row["stage"] not in stages and type(row["ok"]) is bool
             and type(row["frames"]) is list and len(row["frames"]) <= 8,
             "ENVIRONMENT_CHECK_REJECTED")
        stages.append(row["stage"])
        if row["ok"]:
            need(row["error_code"] is None and row["exception_class"] is None and row["frames"] == [],
                 "ENVIRONMENT_SUCCESS_CHECK_REJECTED")
        else:
            need(type(row["error_code"]) is str and row["error_code"] in REPORT_CONTRACT["error_codes"]
                 and type(row["exception_class"]) is str
                 and row["exception_class"] in REPORT_CONTRACT["exception_classes"],
                 "ENVIRONMENT_ERROR_METADATA_REJECTED")
        for frame in row["frames"]:
            need(type(frame) is dict and set(frame) == {"module", "function", "line"}
                 and type(frame["module"]) is str and frame["module"] in REPORT_CONTRACT["frame_modules"]
                 and type(frame["function"]) is str
                 and (FUNCTION.fullmatch(frame["function"]) or frame["function"] in SYNTHETIC_FRAMES)
                 and type(frame["line"]) is int and 0 < frame["line"] <= 100000,
                 "ENVIRONMENT_FRAME_REJECTED")
    regular = stages[:-1] if stages[-1] == "diagnostic_guard" else stages
    need("diagnostic_guard" not in regular and regular == complete[:len(regular)]
         and (stages[-1] != "diagnostic_guard" or checks[-1]["ok"] is False)
         and all(row["ok"] for row in checks[:max(0, len(regular) - 1)]),
         "ENVIRONMENT_CHECK_ORDER_REJECTED")

    observations = value["observations"]
    need(type(observations) is list and len(observations) <= len(REPORT_CONTRACT["subjects"]),
         "ENVIRONMENT_OBSERVATIONS_REJECTED")
    for index, row in enumerate(observations):
        need(type(row) is dict and set(row) == {"subject", "shape"}
             and row["subject"] == REPORT_CONTRACT["subjects"][index]
             and type(row["shape"]) is dict and set(row["shape"]) == set(REPORT_CONTRACT["shape_fields"]),
             "ENVIRONMENT_OBSERVATION_REJECTED")
        shape = row["shape"]
        for name in REPORT_CONTRACT["shape_count_fields"]:
            need(type(shape[name]) is int and 0 <= shape[name] <= 2048, "ENVIRONMENT_SHAPE_COUNT_REJECTED")
        for name in set(REPORT_CONTRACT["shape_fields"]) - set(REPORT_CONTRACT["shape_count_fields"]) - {
                "first_rejection_index", "first_rejection_category"}:
            need(type(shape[name]) is bool, "ENVIRONMENT_SHAPE_FLAG_REJECTED")
        category, first = shape["first_rejection_category"], shape["first_rejection_index"]
        need(type(category) is str and category in REPORT_CONTRACT["first_rejection_categories"],
             "ENVIRONMENT_SHAPE_CATEGORY_REJECTED")
        if category in {"none", "not_list", "empty_list", "too_many_entries"}:
            need(first is None, "ENVIRONMENT_SHAPE_INDEX_REJECTED")
        else:
            need(type(first) is int and 0 <= first < shape["entry_count"] <= 2048,
                 "ENVIRONMENT_SHAPE_INDEX_REJECTED")
        need(shape["scanned_entry_count"] <= shape["entry_count"], "ENVIRONMENT_SHAPE_COUNT_REJECTED")

    provenance = value["provenance"]
    roles, labels = REPORT_CONTRACT["role_subjects"], REPORT_CONTRACT["provenance_labels"]
    counts, booleans = REPORT_CONTRACT["provenance_count_fields"], REPORT_CONTRACT["provenance_bool_fields"]
    need(type(provenance) is list and len(provenance) <= len(roles), "ENVIRONMENT_PROVENANCE_REJECTED")
    for index, row in enumerate(provenance):
        need(type(row) is dict and set(row) == {"subject", "groups"} and row["subject"] == roles[index]
             and row["subject"] in [observed["subject"] for observed in observations]
             and type(row["groups"]) is list and len(row["groups"]) == len(labels),
             "ENVIRONMENT_PROVENANCE_ROLE_REJECTED")
        for offset, group in enumerate(row["groups"]):
            need(type(group) is dict and set(group) == {"label"} | set(counts) | set(booleans)
                 and group["label"] == labels[offset], "ENVIRONMENT_PROVENANCE_GROUP_REJECTED")
            need(all(type(group[name]) is int and 0 <= group[name] <= 2048 for name in counts),
                 "ENVIRONMENT_PROVENANCE_COUNT_REJECTED")
            need(all(type(group[name]) is bool for name in booleans)
                 and (group["label"] == "RUBYOPT" or all(group[name] is False for name in booleans)),
                 "ENVIRONMENT_PROVENANCE_FLAG_REJECTED")
    completed = (stages == complete and all(row["ok"] for row in checks)
                 and len(observations) == len(REPORT_CONTRACT["subjects"]) and len(provenance) == len(roles))
    need(value["ok"] is completed, "ENVIRONMENT_COLLECTION_RESULT_CONTRADICTION")
    return value


def collect(context):
    unchanged(context)
    print("AMASI267_ENVIRONMENT_SHAPE_READING_ONLY", flush=True)
    argv = context.inputs.owner.ssh_args(context.inputs.ssh) + ["sudo -n /usr/bin/python3 -I -B -"]
    try:
        status, raw = reviewed_call(context.prior, context.prior.run_bounded, argv, bootstrap(context))
    finally:
        unchanged(context)
    need(type(raw) is bytes and 0 < len(raw) <= MAX_OUTPUT, "ENVIRONMENT_OUTPUT_LIMIT")
    report = validate_report(reviewed_call(context.prior, context.prior.parse, raw))
    need((status == 0) is report["ok"], "ENVIRONMENT_HOST_EXIT_MISMATCH")
    print("AMASI267_ENVIRONMENT_SHAPE_COLLECTED", flush=True)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inspect-environment", required=True, action="store_true")
    parser.parse_args(argv)
    try:
        need(os.name == "nt", "OWNER_WINDOWS_REQUIRED")
        sys.dont_write_bytecode = True
        report = collect(load_inputs(Path(__file__).resolve().parent))
        status = 0
    except Exception as error:
        reason = str(error) if type(error) is Blocked and re.fullmatch(r"[A-Z][A-Z0-9_]{1,120}", str(error)) else "ENVIRONMENT_OBSERVATION_REVIEW_REQUIRED"
        report = {"schema": FAILURE_SCHEMA, "source_sha": SOURCE, "ok": False,
            "read_only": True, "activation_performed": False, "provider_called": False,
            "retry_permitted": False, "reason_code": reason}
        status = 2
    print(json.dumps(report, sort_keys=True, ensure_ascii=True, allow_nan=False))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
