#!/usr/bin/env python3
"""Build the reviewed #267 continuation from an actual, current publication proof.

This local build never contacts services or invokes activation. Its output is a
new delivery directory; it never edits the reviewed template or existing files.
The publication pin is the canonical JSON SHA-256 including its trailing LF.
"""
import argparse
import ast
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import types
import zipfile


SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
SCHEMA = "amasi267_continuation_build_manifest_v1"
OWNER_TEMPLATE_NAME = "Continue-AMASI-267.py"
OWNER_NAME = "Continue-AMASI-267-Renewed.py"
PACKAGE_NAME = "AMASI-267-Continuation-Renewed.zip"
MANIFEST_NAME = "AMASI-267-Continuation-Build.json"
PUBLICATION_NAME = "mezan-publication-proof.json"
REQUEST_NAME = "AMASI-267-Purpose-Public-Request.json"
PAIR_NAME = "pair267_live_host.py"
REQUEST_CANONICAL_SHA256 = "ffb0377ef8420227a13f95ab0838313bb595b9e3dcb4ec65a768dbd145bec665"
MAX_SOURCE = 2 * 1024 * 1024
MAX_PUBLICATION = 16384
MAX_PACKAGE = 4 * 1024 * 1024
MAX_MANIFEST = 16384
HEX = re.compile(r"[0-9a-f]{64}\Z")
TEMPLATE_PIN = {"bytes": 48993,
    "sha256": "d8dcfa7a17278e49b1a96e55905acc3b7e01fd89867bcf1c98226fc2ed17d7f3"}
SOURCE_PINS = {
    "pair267_live_host.py": {"bytes": 41046,
        "sha256": "f2611c23fa7b44cc2a02d3cc94517d549da7db35fe537299616c1acfc5601cb8"},
    "resume267_postpurpose_host.py": {"bytes": 25272,
        "sha256": "918ea123e158cd6abc3667a83136eab06f201af292d27999ba49daf9bf88aea8"},
    "resume267_frontier_host.py": {"bytes": 24658,
        "sha256": "8315f3974a19eae394269994b58354892ed774510d80278a9e3d08349fad4291"},
    "provision267_purpose_host.py": {"bytes": 25860,
        "sha256": "038307e1b07aeb0ddf37c2314c62bacca11524a15c7d93545eb21211597666f3"},
    "diagnose267_prepare_host.py": {"bytes": 18756,
        "sha256": "924cf9c9f1fdd46ecc3491c0dd8dc57df8c42faf9ae3a1cd6d8d7c582bb86aae"},
    "AMASI-267-Purpose-Public-Request.json": {"bytes": 1348,
        "sha256": "5832ecef611115451b67f6dea8d47d51492a4ab810a1bdca6f6f68c6bbff4aed"},
}
CONSTANTS = ("PACKAGE_SHA256", "PACKAGE_BYTES", "PACKAGE_MEMBERS", "PUBLICATION_SHA256")
UNBUILT_VALUES = {"PACKAGE_SHA256": "UNBUILT", "PACKAGE_BYTES": 0,
                  "PACKAGE_MEMBERS": {}, "PUBLICATION_SHA256": "UNBUILT"}
PACKAGE_MEMBERS = frozenset(SOURCE_PINS) | {PUBLICATION_NAME}
DELIVERY_FILES = frozenset({OWNER_NAME, PACKAGE_NAME, MANIFEST_NAME})


class BuildRejected(Exception):
    pass


def need(value, reason):
    if not value:
        raise BuildRejected(reason)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def metadata(raw):
    return {"bytes": len(raw), "sha256": digest(raw)}


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")


def identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns, getattr(info, "st_file_attributes", 0))


def read_plain(path, limit=MAX_SOURCE):
    path = Path(path)
    try:
        before = path.lstat()
    except FileNotFoundError:
        raise BuildRejected("REQUIRED_BUILD_INPUT_MISSING") from None
    need(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and not path.is_symlink()
         and not getattr(before, "st_file_attributes", 0) & 0x400
         and 0 < before.st_size <= limit, "BUILD_INPUT_METADATA_REJECTED")
    raw = path.read_bytes()
    need(len(raw) == before.st_size and identity(before) == identity(path.lstat()),
         "BUILD_INPUT_CHANGED_DURING_READ")
    return raw


def load_module(raw, name):
    value = types.ModuleType(name)
    value.__file__ = "<" + name + ">"
    exec(compile(raw, value.__file__, "exec"), value.__dict__)
    return value


def authenticated_inputs(directory):
    directory = Path(directory)
    template = read_plain(directory / OWNER_TEMPLATE_NAME)
    need(metadata(template) == TEMPLATE_PIN, "OWNER_TEMPLATE_HASH_CHANGED")
    result = {}
    for name, pin in SOURCE_PINS.items():
        raw = read_plain(directory / name)
        need(metadata(raw) == pin, "FROZEN_DEPENDENCY_HASH_CHANGED")
        if name.endswith(".py"):
            compile(raw, name, "exec")
        result[name] = raw
    return template, result


def validated_publication(pair, raw, expected_pin):
    need(type(expected_pin) is str and HEX.fullmatch(expected_pin), "PUBLICATION_PIN_REQUIRED")
    try:
        value = pair.parse(raw)
        need(type(value) is dict and value.get("schema") == pair.RENEWED_PUBLICATION_SCHEMA,
             "ACTUAL_CURRENT_PUBLICATION_PROOF_REJECTED")
        pair.validate_publication(value, expected_pin)
    except Exception:
        raise BuildRejected("ACTUAL_CURRENT_PUBLICATION_PROOF_REJECTED") from None
    need(digest(canonical(value)) == expected_pin, "PUBLICATION_CANONICAL_PIN_MISMATCH")
    return value


def assignment_map(tree):
    result = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and isinstance(node.targets[0], ast.Name) and node.targets[0].id in CONSTANTS:
            name = node.targets[0].id
            need(name not in result, "OWNER_CONSTANT_ASSIGNMENT_AMBIGUOUS")
            result[name] = node
    need(set(result) == set(CONSTANTS), "OWNER_CONSTANT_ASSIGNMENT_MISSING")
    return result


def replace_constants(template, substitutions):
    need(type(substitutions) is dict and set(substitutions) == set(CONSTANTS),
         "OWNER_SUBSTITUTION_SET_REJECTED")
    text = template.decode("utf-8", "strict")
    tree = ast.parse(text)
    nodes = assignment_map(tree)
    for name, node in nodes.items():
        need(ast.literal_eval(node.value) == UNBUILT_VALUES[name]
             and type(ast.literal_eval(node.value)) is type(UNBUILT_VALUES[name])
             and node.lineno == node.end_lineno, "OWNER_TEMPLATE_NOT_UNBUILT")
    lines = text.splitlines(keepends=True)
    for name, node in nodes.items():
        need(lines[node.lineno - 1].startswith(name + " = ")
             and lines[node.lineno - 1].endswith("\n"), "OWNER_CONSTANT_TEXT_REJECTED")
        lines[node.lineno - 1] = name + " = " + repr(substitutions[name]) + "\n"
    return "".join(lines).encode("utf-8")


def verify_owner_diff(template, generated, substitutions):
    need(generated == replace_constants(template, substitutions), "OWNER_CHANGE_OUTSIDE_FOUR_CONSTANTS")
    original_tree, generated_tree = ast.parse(template), ast.parse(generated)
    old_nodes, new_nodes = assignment_map(original_tree), assignment_map(generated_tree)
    for name in CONSTANTS:
        actual = ast.literal_eval(new_nodes[name].value)
        need(type(actual) is type(substitutions[name]) and actual == substitutions[name],
             "OWNER_CONSTANT_VALUE_REJECTED")
        old_nodes[name].value = ast.Constant(value="reviewed-constant-substitution")
        new_nodes[name].value = ast.Constant(value="reviewed-constant-substitution")
    need(ast.dump(original_tree, include_attributes=False) == ast.dump(generated_tree, include_attributes=False),
         "OWNER_AST_CHANGE_OUTSIDE_FOUR_CONSTANTS")
    compile(generated, OWNER_NAME, "exec")


def deterministic_package(members):
    need(type(members) is dict and set(members) == PACKAGE_MEMBERS and len(members) == 7,
         "PACKAGE_CLOSURE_REJECTED")
    need(all(type(value) is bytes and 0 < len(value) <= MAX_SOURCE for value in members.values())
         and sum(map(len, members.values())) <= MAX_PACKAGE, "PACKAGE_SIZE_REJECTED")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.comment = b""
        for name in sorted(members):
            row = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            row.create_system = 3
            row.compress_type = zipfile.ZIP_STORED
            row.external_attr = (stat.S_IFREG | 0o644) << 16
            row.internal_attr = 0
            row.extra = b""
            row.comment = b""
            archive.writestr(row, members[name])
    raw = output.getvalue()
    need(len(raw) <= MAX_PACKAGE, "PACKAGE_SIZE_REJECTED")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        rows = archive.infolist()
        need(len(rows) == 7 and [row.filename for row in rows] == sorted(PACKAGE_MEMBERS)
             and all(archive.read(row) == members[row.filename] for row in rows),
             "PACKAGE_ROUNDTRIP_REJECTED")
    return raw


def ensure_absent_output(output):
    output = Path(output)
    need(output.is_absolute() and not os.path.lexists(output), "NEW_ABSOLUTE_DELIVERY_DIRECTORY_REQUIRED")
    parent = output.parent
    need(parent.is_dir() and parent.resolve(strict=True) == parent,
         "DELIVERY_PARENT_MISSING_OR_REDIRECTED")


def write_new(path, raw):
    with path.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    need(read_plain(path, limit=MAX_PACKAGE) == raw, "DELIVERY_READBACK_REJECTED")


def build(publication_path, publication_pin, output, *, source_directory=None):
    """Authenticate, build, validate, then create one new local delivery directory."""
    source_directory = Path(source_directory) if source_directory is not None else Path(__file__).resolve().parent
    publication_path, output = Path(publication_path), Path(output)
    ensure_absent_output(output)
    template, sources = authenticated_inputs(source_directory)
    publication_raw = read_plain(publication_path, MAX_PUBLICATION)
    pair = load_module(sources[PAIR_NAME], "authenticated_pair267_build_validator")
    publication = validated_publication(pair, publication_raw, publication_pin)
    owner_template = load_module(template, "authenticated_continue267_template")
    owner_template.validate_publication_freshness(publication)
    request = pair.parse(sources[REQUEST_NAME])
    need(digest(canonical(request).rstrip(b"\n")) == REQUEST_CANONICAL_SHA256,
         "FROZEN_PUBLIC_REQUEST_CANONICAL_HASH_CHANGED")
    members = dict(sources, **{PUBLICATION_NAME: publication_raw})
    package = deterministic_package(members)
    substitutions = {"PACKAGE_SHA256": digest(package), "PACKAGE_BYTES": len(package),
        "PACKAGE_MEMBERS": {name: digest(members[name]) for name in sorted(members)},
        "PUBLICATION_SHA256": publication_pin}
    generated = replace_constants(template, substitutions)
    verify_owner_diff(template, generated, substitutions)
    generated_owner = load_module(generated, "generated_continue267_build_validation")
    generated_owner.package_contract()
    with tempfile.TemporaryDirectory(prefix="amasi267-validated-build-") as temporary:
        package_path = Path(temporary) / PACKAGE_NAME
        write_new(package_path, package)
        loaded, loaded_request, loaded_publication, loaded_package = generated_owner.load_package(package_path)
        need(loaded == members and loaded_request == request and loaded_publication == publication
             and loaded_package == package, "GENERATED_OWNER_PACKAGE_VALIDATION_FAILED")
    manifest = {"schema": SCHEMA, "source_sha": SOURCE,
        "owner_template": {"name": OWNER_TEMPLATE_NAME, **TEMPLATE_PIN},
        "publication": {"name": PUBLICATION_NAME, "input_bytes": len(publication_raw),
            "input_sha256": digest(publication_raw), "canonical_sha256": publication_pin,
            "original_verified_at": publication["publication"]["verified_at"],
            "revalidated_at": publication["revalidation"]["completed_at"],
            "original_publication_sha256": publication["publication_sha256"],
            "owner_capability_observed_at": publication["owner_capability_observed_at"]},
        "package": {"name": PACKAGE_NAME, **metadata(package),
            "members": {name: metadata(members[name]) for name in sorted(members)}},
        "owner": {"name": OWNER_NAME, **metadata(generated)},
        "constant_substitutions": list(CONSTANTS), "only_four_constants_changed": True,
        "generated_owner_package_verified": True, "credential_material_included": False,
        "release_cache_included": False, "activation_performed": False,
        "original_activation_record_included": False, "encrypted_transfer_included": False,
        "network_called": False}
    manifest_raw = canonical(manifest)
    need(len(manifest_raw) <= MAX_MANIFEST, "MANIFEST_SIZE_REJECTED")
    artifacts = {OWNER_NAME: generated, PACKAGE_NAME: package, MANIFEST_NAME: manifest_raw}
    need(set(artifacts) == DELIVERY_FILES, "DELIVERY_CLOSURE_REJECTED")
    # No production output is created until every input, code diff and roundtrip passes.
    need(read_plain(source_directory / OWNER_TEMPLATE_NAME) == template, "OWNER_TEMPLATE_CHANGED_DURING_BUILD")
    for name, raw in sources.items():
        need(read_plain(source_directory / name) == raw, "DEPENDENCY_CHANGED_DURING_BUILD")
    need(read_plain(publication_path, MAX_PUBLICATION) == publication_raw,
         "PUBLICATION_CHANGED_DURING_BUILD")
    validated_publication(pair, publication_raw, publication_pin)
    ensure_absent_output(output)
    output.mkdir(mode=0o700)
    for name in sorted(artifacts):
        write_new(output / name, artifacts[name])
    need({entry.name for entry in output.iterdir()} == DELIVERY_FILES, "DELIVERY_INVENTORY_CHANGED")
    return {"schema": SCHEMA, "source_sha": SOURCE, "ok": True, "activation_performed": False,
        "network_called": False, "publication_sha256": publication_pin,
        "files": {name: metadata(artifacts[name]) for name in sorted(artifacts)}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publication", type=Path, required=True)
    parser.add_argument("--publication-sha256", required=True,
        help="Root-reviewed canonical publication SHA-256, including its trailing LF")
    parser.add_argument("--output", type=Path, required=True, help="New absolute delivery directory")
    args = parser.parse_args(argv)
    sys.dont_write_bytecode = True
    try:
        result = build(args.publication, args.publication_sha256, args.output)
    except Exception as error:
        reason = str(error) if type(error) is BuildRejected and re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", str(error)) \
            else "CONTINUATION_BUILD_REVIEW_REQUIRED"
        result = {"schema": SCHEMA, "source_sha": SOURCE, "ok": False,
            "activation_performed": False, "network_called": False, "reason_code": reason}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
