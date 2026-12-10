#!/usr/bin/env python3
"""Build and independently reproduce the public #267 renewal review closure.

Only the explicit public paths below are read. This never creates a publication
proof or delivery package: the real renewed proof and all three delivery files
must already exist. The original 35-file fixture closure is retained with fresh
hashes. No recursive directory/archive collection, private host input, encrypted
transfer or release bundle is included.

build requires a new absolute ZIP path and the root-reviewed canonical renewed
proof hash. Before writing that ZIP, its exact bytes are extracted into a fresh
temporary directory and the selected 116 tests run with isolated Python.
verify repeats that closure check for an already built, explicitly pinned ZIP;
it remains usable after the publication's activation freshness window expires.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import zipfile


SCHEMA = "amasi267_renewed_review_archive_v1"
SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
ORIGINAL_PUBLICATION_SHA = "974e16352ee2d81fb95625889e6303a35a9c00e45dd40384d5497e6094944a65"
GUARD_SHA = "4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a"
MANIFEST_NAME = "renewed-review-manifest.json"
PUBLICATION_PATH = "ops267/mezan-publication-renewed-proof.json"
DELIVERY_MANIFEST = "delivery-renewed/AMASI-267-Continuation-Build.json"
DELIVERY_PACKAGE = "delivery-renewed/AMASI-267-Continuation-Renewed.zip"
DELIVERY_OWNER = "delivery-renewed/Continue-AMASI-267-Renewed.py"
DELIVERY_MEMBERS = frozenset({
    "AMASI-267-Purpose-Public-Request.json", "diagnose267_prepare_host.py",
    "pair267_live_host.py", "provision267_purpose_host.py",
    "resume267_frontier_host.py", "resume267_postpurpose_host.py",
    "mezan-publication-proof.json",
})
FIXTURE_PATHS = tuple(sorted((
    "ops267/AMASI-267-Activation-Package.zip",
    "ops267/AMASI-267-Purpose-Public-Request.json",
    "ops267/Activate-AMASI-267.py", "ops267/Continue-AMASI-267.py",
    "ops267/Diagnose-AMASI-267-Prepare.py", "ops267/Prepare-AMASI-267-Purpose-Keys.py",
    "ops267/activate267_host.py", "ops267/diagnose267_prepare_host.py",
    "ops267/helper267_build.py",
    "ops267/host-source/fixed/activate_stack_target.py",
    "ops267/host-source/fixed/observe_r7.py",
    "ops267/host-source/helpers/90-v2-profile.conf",
    "ops267/host-source/helpers/backup_status_active.py",
    "ops267/host-source/helpers/host_backup_active.py",
    "ops267/host-source/helpers/monitor_active.py",
    "ops267/host-source/helpers/native_launch.py",
    "ops267/host-source/helpers/routine_backup_active.py",
    "ops267/host-source/helpers/verify_active_recovery_target.py",
    "ops267/host-source/manifest-metadata.json",
    "ops267/host-source/windows/export_active_backup.py",
    "ops267/host-source/windows/verify_active_backup_owner.py",
    "ops267/host-source/windows/verify_active_recovery_target.py",
    "ops267/pair267_live_host.py", "ops267/provision267_purpose_host.py",
    "ops267/resume267_frontier_host.py", "ops267/resume267_postpurpose_host.py",
    "ops267/test_activate_amasi_267_owner.py", "ops267/test_continue_amasi267_owner.py",
    "ops267/test_helper267_build.py", "ops267/test_pair267_live_host.py",
    "ops267/test_prepare267_purpose_owner.py", "ops267/test_resume267_frontier_host.py",
    "ops267/test_resume267_postpurpose_host.py",
    "published-267-manifest-reconstructed.json", "published-267-release.json",
)))
EXTRA_PATHS = (
    "ops267/mezan-publication-proof.json", PUBLICATION_PATH,
    "ops267/mezan-readonly-revalidation-result.json", "ops267/mezan-renewal-observation.json",
    "ops267/revalidate267_mezan_readonly.py", "ops267/test_revalidate267_mezan_readonly.py",
    "ops267/build_continuation267_package.py", "ops267/test_build_continuation267_package.py",
    "ops267/mezan-production-release-guard-M.py", "ops267/build_renewed267_review_archive.py",
    DELIVERY_MANIFEST, DELIVERY_PACKAGE, DELIVERY_OWNER,
    "README-AMASI-267-Renewed.md", "TEST-REPORT-AMASI-267-Renewed.md",
    "TEST-LOG-AMASI-267-Renewed.txt",
)
APPROVED_PATHS = tuple(sorted(FIXTURE_PATHS + EXTRA_PATHS))
SUITES = {
    "test_continue_amasi267_owner.py": 35,
    "test_pair267_live_host.py": 28,
    "test_resume267_postpurpose_host.py": 17,
    "test_build_continuation267_package.py": 17,
    "test_revalidate267_mezan_readonly.py": 19,
}
MAX_FILE = 2 * 1024 * 1024
MAX_TOTAL = 6 * 1024 * 1024
MAX_ARCHIVE = 8 * 1024 * 1024
HEX = re.compile(r"[0-9a-f]{64}\Z")


class ReviewRejected(RuntimeError):
    pass


def need(condition, code):
    if not condition:
        raise ReviewRejected(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def metadata(raw):
    return {"bytes": len(raw), "sha256": sha(raw)}


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")


def parse(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            need(key not in result, "DUPLICATE_JSON_FIELD")
            result[key] = value
        return result
    def invalid(_):
        raise ReviewRejected("NONFINITE_JSON_VALUE")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=invalid)
    need(isinstance(value, dict), "JSON_OBJECT_REQUIRED")
    return value


def file_identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def read_plain(path, maximum=MAX_FILE):
    need(path.is_absolute() and path.parent.resolve(strict=True) == path.parent,
         "INPUT_PARENT_REDIRECTED")
    before = path.lstat()
    need(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
         and 0 < before.st_size <= maximum, "INPUT_METADATA_REJECTED")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        need(file_identity(os.fstat(descriptor)) == file_identity(before), "INPUT_OPEN_RACE")
        with os.fdopen(os.dup(descriptor), "rb") as stream:
            raw = stream.read(maximum + 1)
        need(len(raw) == before.st_size
             and file_identity(os.fstat(descriptor)) == file_identity(before)
             and file_identity(path.lstat()) == file_identity(before), "INPUT_CHANGED")
    finally:
        os.close(descriptor)
    return raw, file_identity(before)


def validate_delivery(members, publication_pin):
    need(isinstance(publication_pin, str) and HEX.fullmatch(publication_pin),
         "REVIEWED_PUBLICATION_PIN_REQUIRED")
    original = members["ops267/mezan-publication-proof.json"]
    need(len(original) == 715 and sha(original) == ORIGINAL_PUBLICATION_SHA,
         "ORIGINAL_PUBLICATION_CHANGED")
    need(sha(members["ops267/mezan-production-release-guard-M.py"]) == GUARD_SHA,
         "FROZEN_GUARD_CHANGED")
    proof_raw = members[PUBLICATION_PATH]
    proof = parse(proof_raw)
    need(proof.get("schema") == "amasi267_mezan_purpose_publication_v2"
         and canonical(proof) == proof_raw and sha(proof_raw) == publication_pin,
         "ACTUAL_RENEWED_PUBLICATION_REJECTED")
    need(canonical(proof.get("publication")) == original
         and proof.get("publication_sha256") == ORIGINAL_PUBLICATION_SHA,
         "ORIGINAL_PUBLICATION_BINDING_REJECTED")
    revalidation = parse(members["ops267/mezan-readonly-revalidation-result.json"])
    need(canonical(proof.get("revalidation")) == canonical(revalidation)
         and revalidation.get("schema") == "amasi267_mezan_readonly_revalidation_v1"
         and revalidation.get("ok") is True and revalidation.get("read_only") is True
         and revalidation.get("activation_performed") is False
         and revalidation.get("publication_performed") is False
         and revalidation.get("configuration_changed") is False,
         "ACTUAL_REVALIDATION_BINDING_REJECTED")
    parse(members["ops267/mezan-renewal-observation.json"])
    build = parse(members[DELIVERY_MANIFEST])
    need(build.get("schema") == "amasi267_continuation_build_manifest_v1"
         and build.get("source_sha") == SOURCE
         and build.get("publication", {}).get("canonical_sha256") == publication_pin
         and build.get("publication", {}).get("input_sha256") == sha(proof_raw)
         and build.get("publication", {}).get("input_bytes") == len(proof_raw),
         "DELIVERY_MANIFEST_PUBLICATION_REJECTED")
    for key, path in (("owner", DELIVERY_OWNER), ("package", DELIVERY_PACKAGE)):
        row = build.get(key, {})
        need(row.get("name") == Path(path).name
             and {field: row.get(field) for field in ("bytes", "sha256")} == metadata(members[path]),
             "DELIVERY_MANIFEST_HASH_REJECTED")
    with zipfile.ZipFile(io.BytesIO(members[DELIVERY_PACKAGE])) as archive:
        rows = archive.infolist()
        expected = set(build["package"].get("members", {}))
        need(len(rows) == 7 and expected == DELIVERY_MEMBERS
             and {row.filename for row in rows} == expected, "DELIVERY_PACKAGE_CLOSURE_REJECTED")
        for row in rows:
            need(0 < row.file_size <= MAX_FILE and not row.flag_bits & 1,
                 "DELIVERY_MEMBER_METADATA_REJECTED")
            raw = archive.read(row)
            need(metadata(raw) == build["package"]["members"][row.filename],
                 "DELIVERY_MEMBER_HASH_REJECTED")
            source = proof_raw if row.filename == "mezan-publication-proof.json" else members.get("ops267/" + row.filename)
            need(raw == source, "DELIVERY_MEMBER_SOURCE_REJECTED")
    constants = {}
    for node in ast.parse(members[DELIVERY_OWNER]).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in {"PACKAGE_SHA256", "PACKAGE_BYTES", "PACKAGE_MEMBERS", "PUBLICATION_SHA256"}:
                need(name not in constants, "DUPLICATE_OWNER_CONSTANT")
                constants[name] = ast.literal_eval(node.value)
    need(constants == {
        "PACKAGE_SHA256": sha(members[DELIVERY_PACKAGE]),
        "PACKAGE_BYTES": len(members[DELIVERY_PACKAGE]),
        "PACKAGE_MEMBERS": {name: row["sha256"] for name, row in build["package"]["members"].items()},
        "PUBLICATION_SHA256": publication_pin,
    }, "GENERATED_OWNER_BINDING_REJECTED")
    trees = [ast.parse(members[name]) for name in ("ops267/Continue-AMASI-267.py", DELIVERY_OWNER)]
    for tree in trees:
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id in constants:
                node.value = ast.Constant(value="reviewed-build-constant")
    need(ast.dump(trees[0], include_attributes=False) == ast.dump(trees[1], include_attributes=False),
         "GENERATED_OWNER_SOURCE_REJECTED")
    return proof


def pack(members):
    need(set(members) == set(APPROVED_PATHS) | {MANIFEST_NAME}, "ARCHIVE_ALLOWLIST_REJECTED")
    need(sum(map(len, members.values())) <= MAX_TOTAL, "ARCHIVE_EXPANDED_SIZE_REJECTED")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for name in sorted(members):
            row = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            row.create_system = 3
            row.external_attr = (stat.S_IFREG | 0o644) << 16
            row.compress_type = zipfile.ZIP_STORED
            archive.writestr(row, members[name])
    raw = output.getvalue()
    need(len(raw) <= MAX_ARCHIVE, "ARCHIVE_SIZE_REJECTED")
    return raw


def unpack(raw):
    need(len(raw) <= MAX_ARCHIVE, "ARCHIVE_SIZE_REJECTED")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        rows = archive.infolist()
        need([row.filename for row in rows] == sorted((*APPROVED_PATHS, MANIFEST_NAME)),
             "ARCHIVE_ALLOWLIST_REJECTED")
        need(sum(row.file_size for row in rows) <= MAX_TOTAL, "ARCHIVE_EXPANDED_SIZE_REJECTED")
        for row in rows:
            need(0 < row.file_size <= MAX_FILE and row.compress_type == zipfile.ZIP_STORED
                 and row.create_system == 3 and row.external_attr >> 16 == (stat.S_IFREG | 0o644)
                 and row.date_time == (1980, 1, 1, 0, 0, 0)
                 and not row.flag_bits & 1 and not row.extra and not row.comment,
                 "ARCHIVE_MEMBER_METADATA_REJECTED")
        members = {row.filename: archive.read(row) for row in rows}
    need(pack(members) == raw, "ARCHIVE_NOT_DETERMINISTIC")
    manifest = parse(members[MANIFEST_NAME])
    expected = {name: metadata(members[name]) for name in APPROVED_PATHS}
    need(manifest.get("schema") == SCHEMA and manifest.get("source_sha") == SOURCE
         and manifest.get("files") == expected
         and manifest.get("original_fixture_paths") == list(FIXTURE_PATHS)
         and manifest.get("selected_suites") == SUITES,
         "ARCHIVE_MANIFEST_REJECTED")
    validate_delivery(members, manifest.get("renewed_publication_sha256"))
    return members


def verify_bytes(raw):
    members = unpack(raw)
    suites = []
    with tempfile.TemporaryDirectory(prefix="amasi267-renewed-review-") as temporary:
        root = Path(temporary).resolve()
        for name, content in members.items():
            destination = root / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
        for test_file, expected_count in SUITES.items():
            command = [sys.executable, "-I", "-B", "-m", "unittest", "discover",
                       "-s", "ops267", "-p", test_file, "-v"]
            result = subprocess.run(command, cwd=root, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
            log = (result.stdout + result.stderr).decode("utf-8", "replace")
            match = re.search(r"^Ran (\d+) tests? in [0-9.]+s$", log, re.MULTILINE)
            observed = int(match.group(1)) if match else None
            if result.returncode != 0 or observed != expected_count or not re.search(r"^OK$", log, re.MULTILINE):
                print(log, file=sys.stderr)
                raise ReviewRejected("ISOLATED_REVIEW_TESTS_FAILED")
            suites.append({"test_file": test_file, "tests": observed, "exit_code": 0})
        need({str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()} == set(members),
             "ISOLATED_REVIEW_INVENTORY_CHANGED")
        for name, content in members.items():
            need(read_plain(root / name)[0] == content, "ISOLATED_REVIEW_SOURCE_CHANGED")
    return {"isolated_python": True, "fresh_temporary_directory": True,
            "source_hashes_rechecked": True, "tests_passed": sum(row["tests"] for row in suites),
            "suites": suites}


def build(root, publication_pin, output):
    need(root.is_absolute() and root.resolve(strict=True) == root, "REVIEW_ROOT_REDIRECTED")
    need(output.is_absolute() and not os.path.lexists(output)
         and output.parent.resolve(strict=True) == output.parent,
         "NEW_ABSOLUTE_OUTPUT_REQUIRED")
    need(len(FIXTURE_PATHS) == 35 and len(APPROVED_PATHS) == len(set(APPROVED_PATHS)),
         "STATIC_ALLOWLIST_REJECTED")
    states = {name: read_plain(root / name) for name in APPROVED_PATHS}
    members = {name: state[0] for name, state in states.items()}
    validate_delivery(members, publication_pin)
    members[MANIFEST_NAME] = canonical({
        "schema": SCHEMA, "source_sha": SOURCE,
        "renewed_publication_sha256": publication_pin,
        "original_publication_sha256": ORIGINAL_PUBLICATION_SHA,
        "original_fixture_paths": list(FIXTURE_PATHS),
        "files": {name: metadata(members[name]) for name in APPROVED_PATHS},
        "selected_suites": SUITES, "expected_test_count": sum(SUITES.values()),
        "includes_private_inputs": False, "includes_release_bundle": False,
        "source_collection": "explicit_allowlist_only",
    })
    raw = pack(members)
    verification = verify_bytes(raw)
    for name, state in states.items():
        need(read_plain(root / name) == state, "REVIEW_SOURCE_CHANGED_DURING_BUILD")
    descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    need(read_plain(output, MAX_ARCHIVE)[0] == raw, "REVIEW_ARCHIVE_READBACK_FAILED")
    return {"schema": SCHEMA, "ok": True, "archive": {"name": output.name, **metadata(raw)},
            "members": len(members), "renewed_publication_sha256": publication_pin,
            "verification": verification, "activation_performed": False, "network_called": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("build")
    create.add_argument("--root", type=Path, required=True)
    create.add_argument("--publication-sha256", required=True)
    create.add_argument("--output", type=Path, required=True)
    check = commands.add_parser("verify")
    check.add_argument("--archive", type=Path, required=True)
    check.add_argument("--sha256", required=True)
    args = parser.parse_args(argv)
    sys.dont_write_bytecode = True
    try:
        if args.command == "build":
            result = build(args.root, args.publication_sha256, args.output)
        else:
            raw, before = read_plain(args.archive, MAX_ARCHIVE)
            need(isinstance(args.sha256, str) and HEX.fullmatch(args.sha256)
                 and sha(raw) == args.sha256, "REVIEW_ARCHIVE_PIN_REJECTED")
            verification = verify_bytes(raw)
            need(read_plain(args.archive, MAX_ARCHIVE) == (raw, before), "REVIEW_ARCHIVE_CHANGED")
            result = {"schema": SCHEMA, "ok": True, "archive": metadata(raw),
                      "verification": verification, "activation_performed": False,
                      "network_called": False}
    except Exception as error:
        reason = str(error) if isinstance(error, ReviewRejected) else "REVIEW_ARCHIVE_BUILD_REJECTED"
        result = {"schema": SCHEMA, "ok": False, "reason_code": reason,
                  "activation_performed": False, "network_called": False}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
