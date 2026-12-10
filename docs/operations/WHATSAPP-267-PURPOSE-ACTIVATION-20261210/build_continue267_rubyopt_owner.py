#!/usr/bin/env python3
"""Deterministically bind the reviewed rubyopt continuation to supplied evidence.

This generator never obtains, invents, renews or retimes publication evidence.
The caller supplies the actual canonical proof and the independently reviewed
successor pair source with both exact SHA256 pins. Their authenticated pure
validators must accept the proof before any deliverable can be written.
No host stage, network request, scheduled task or activation is performed.
"""
import argparse
import ast
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import types


ROOT = Path(__file__).resolve().parent
SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
SCHEMA = "amasi267_rubyopt_continuation_build_v1"
OWNER_NAME = "Continue-AMASI-267-Rubyopt.py"
HOST_NAME = "resume267_rubyopt_host.py"
PAIR_NAME = "pair267_rubyopt_live_host.py"
PUBLICATION_NAME = "mezan2340-publication-proof.json"
BUILD_NAME = "AMASI-267-Rubyopt-Continuation-Build.json"
OWNER_TEMPLATE = {"bytes": 44841,
    "sha256": "df6cf1c34b9a1c4d74276a749539eb3959240a97e3d59f41f5aaacf628af0155"}
HOST_TEMPLATE = {"bytes": 31052,
    "sha256": "d25d270fdee98d0b402dc66c2577f3cad5e9006873b4f2f3051f0ede052f7283"}
BASE_SOURCES = {
    "AMASI-267-Activation-Package.zip": {"bytes": 130423, "sha256": "f43430f8b96fe8c333dae7fc43d480715b0ce3d10e35bdf6feba44c2d20947bb"},
    "AMASI-267-Rubyopt-Revision.zip": {"bytes": 390169, "sha256": "ad6bf6bf7e4c8c359bb3798437bda98d0c50fc082e5a4115eeae9dcb84b19a24"},
    "AMASI-267-Rubyopt-Revision-Build.json": {"bytes": 4419, "sha256": "f8a9306b8c758a13d7fdf7bfd84bd2ba6fcba05fb58b0f6e6b10292742ec8499"},
    "prepare267_rubyopt_host.py": {"bytes": 58462, "sha256": "dfc60223e4b1c5815cbc71806621e1d69e9e8db36d13b829475dde31fbe75532"},
    "diagnose267_prepare_host.py": {"bytes": 18756, "sha256": "924cf9c9f1fdd46ecc3491c0dd8dc57df8c42faf9ae3a1cd6d8d7c582bb86aae"},
    "diagnose267_preflight_host.py": {"bytes": 58155, "sha256": "461e88a0b2e0915a5b5845965d6f73507e874837aecdc4d04ed3f982591ae9d4"},
    "inspect267_environment_host.py": {"bytes": 47894, "sha256": "d7e21d94b5b368a8c3d9b42e4e312c9f720f1be2fc4c848bdf2f46622191985d"},
    "resume267_postpurpose_host.py": {"bytes": 25272, "sha256": "918ea123e158cd6abc3667a83136eab06f201af292d27999ba49daf9bf88aea8"},
    "provision267_purpose_host.py": {"bytes": 25860, "sha256": "038307e1b07aeb0ddf37c2314c62bacca11524a15c7d93545eb21211597666f3"},
}
OWNER_UNBOUND = {"CONTINUATION_CONTRACT": {}, "HOST_B64": "UNBUILT", "HOST_SHA256": "UNBUILT",
                 "HOST_BYTES": 0, "INPUT_SOURCES_B64": {}, "REPORT_CONTRACT": {}}
HOST_UNBOUND = {"CONTINUATION_CONTRACT": {}}
HEX = re.compile(r"[0-9a-f]{64}\Z")
CODE = re.compile(r"[A-Z][A-Z0-9_]{1,120}\Z")
MAX_SOURCE = 2 * 1024**2
MAX_PUBLICATION = 128 * 1024


class BuildRejected(ValueError):
    pass


def need(value, reason):
    if not value:
        raise BuildRejected(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def metadata(raw):
    return {"bytes": len(raw), "sha256": sha(raw)}


def encoded(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")


def parse(raw):
    def unique(rows):
        result = {}
        for key, value in rows:
            need(key not in result, "DUPLICATE_PUBLICATION_KEY")
            result[key] = value
        return result
    try:
        return json.loads(raw, object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(BuildRejected("NONFINITE_PUBLICATION")))
    except (ValueError, TypeError, UnicodeError):
        raise BuildRejected("PUBLICATION_JSON_REJECTED") from None


def bindings(raw):
    need(type(raw) is bytes and 0 < len(raw) <= MAX_SOURCE, "SOURCE_BYTES_REJECTED")
    text = raw.decode("utf-8")
    tree = ast.parse(text)
    result = {}
    for item in tree.body:
        if isinstance(item, ast.Assign) and len(item.targets) == 1 and isinstance(item.targets[0], ast.Name):
            name = item.targets[0].id
            need(name not in result, "DUPLICATE_SOURCE_BINDING")
            result[name] = item
    return text, tree, result


def literal(item):
    value = item.value
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "frozenset":
        need(len(value.args) == 1 and not value.keywords, "NONLITERAL_SOURCE_CONTRACT")
        return frozenset(ast.literal_eval(value.args[0]))
    return ast.literal_eval(value)


def reverse_bindings(generated, template, names):
    generated_text, _, generated_nodes = bindings(generated)
    original_text, _, original_nodes = bindings(template)
    need(set(names) <= set(generated_nodes) & set(original_nodes), "SOURCE_BINDING_MISSING")
    lines, original_lines = generated_text.splitlines(keepends=True), original_text.splitlines(keepends=True)
    for name in sorted(names, key=lambda key: generated_nodes[key].lineno, reverse=True):
        target, original = generated_nodes[name], original_nodes[name]
        lines[target.lineno - 1:target.end_lineno] = original_lines[original.lineno - 1:original.end_lineno]
    return "".join(lines).encode("utf-8")


def bind_literals(template, changes, expected):
    text, before, original_nodes = bindings(template)
    need(set(changes) == set(expected) and set(changes) <= set(original_nodes), "SOURCE_BINDING_SET_REJECTED")
    for name, value in expected.items():
        need(literal(original_nodes[name]) == value, "TEMPLATE_ALREADY_BOUND_OR_CHANGED")
    lines = text.splitlines(keepends=True)
    for name in sorted(changes, key=lambda key: original_nodes[key].lineno, reverse=True):
        target = original_nodes[name]
        lines[target.lineno - 1:target.end_lineno] = [name + " = " + repr(changes[name]) + "\n"]
    raw = "".join(lines).encode("utf-8")
    _, after, changed_nodes = bindings(raw)
    def unchanged(tree):
        return [ast.dump(item, include_attributes=False) for item in tree.body
                if not (isinstance(item, ast.Assign) and len(item.targets) == 1
                        and isinstance(item.targets[0], ast.Name) and item.targets[0].id in changes)]
    need(unchanged(before) == unchanged(after), "UNREVIEWED_TEMPLATE_AST_CHANGE")
    need(all(literal(changed_nodes[name]) == value for name, value in changes.items()), "GENERATED_BINDING_CHANGED")
    need(reverse_bindings(raw, template, changes) == template, "UNREVIEWED_TEMPLATE_BYTE_CHANGE")
    compile(raw, "<reviewed_generated_continuation>", "exec")
    return raw


def module_from_authenticated(raw, name):
    """Only called after exact source admission; no operational function runs."""
    result = types.ModuleType(name)
    result.__file__ = "<" + name + ">"
    exec(compile(raw, result.__file__, "exec"), result.__dict__)
    return result


def authenticated_templates(owner_raw, host_raw):
    need(type(owner_raw) is bytes and metadata(owner_raw) == OWNER_TEMPLATE, "FROZEN_OWNER_TEMPLATE_CHANGED")
    need(type(host_raw) is bytes and metadata(host_raw) == HOST_TEMPLATE, "FROZEN_HOST_TEMPLATE_CHANGED")
    for raw, expected in ((owner_raw, OWNER_UNBOUND), (host_raw, HOST_UNBOUND)):
        _, _, values = bindings(raw)
        need(set(expected) <= set(values) and all(literal(values[name]) == value for name, value in expected.items()),
             "FROZEN_TEMPLATE_NOT_UNBOUND")


def authenticated_inputs(base_sources, pair_source, publication_raw, pair_sha256, publication_sha256):
    need(type(base_sources) is dict and set(base_sources) == set(BASE_SOURCES), "FROZEN_DEPENDENCY_SET_CHANGED")
    for name, pin in BASE_SOURCES.items():
        need(type(base_sources[name]) is bytes and metadata(base_sources[name]) == pin, "FROZEN_DEPENDENCY_CHANGED")
    need(type(pair_sha256) is str and HEX.fullmatch(pair_sha256)
         and type(pair_source) is bytes and 0 < len(pair_source) <= 128 * 1024
         and sha(pair_source) == pair_sha256, "ACTUAL_REVIEWED_PAIR_REQUIRED")
    need(type(publication_sha256) is str and HEX.fullmatch(publication_sha256)
         and type(publication_raw) is bytes and 0 < len(publication_raw) <= MAX_PUBLICATION
         and sha(publication_raw) == publication_sha256, "ACTUAL_PUBLICATION_PROOF_REQUIRED")
    publication = parse(publication_raw)
    need(type(publication) is dict and encoded(publication) == publication_raw, "CANONICAL_PUBLICATION_REQUIRED")
    sources = dict(base_sources)
    sources[PAIR_NAME] = pair_source
    sources[PUBLICATION_NAME] = publication_raw
    for name, raw in sources.items():
        if name.endswith(".py"):
            compile(raw, name, "exec")
    return sources, publication


def make_contract(host, sources, publication, pair):
    """The reviewed pair supplies the real observation timestamps unchanged."""
    need(all(callable(getattr(pair, name, None)) for name in ("validate_publication", "publication_freshness", "canonical")),
         "REVIEWED_PAIR_PUBLICATION_API_REQUIRED")
    try:
        need(pair.canonical(publication) == sources[PUBLICATION_NAME], "PAIR_PUBLICATION_ENCODING_CHANGED")
        pair.validate_publication(publication, sha(sources[PUBLICATION_NAME]))
        observed = pair.publication_freshness(publication)
        need(type(observed) in (tuple, list) and len(observed) == 2
             and all(type(value) is str for value in observed), "PAIR_PUBLICATION_TIMES_REJECTED")
        verified, capability = observed
        host.timestamp(verified)
        host.timestamp(capability)
    except BuildRejected:
        raise
    except BaseException:
        raise BuildRejected("REVIEWED_PUBLICATION_PROOF_REJECTED") from None
    return {"schema": host.CONTRACT_SCHEMA, "source_sha": SOURCE, "revision": "rubyopt-v1",
        "profile_sha256": host.PROFILE_SHA256, "controller_sha256": host.CONTROLLER_SHA256,
        "revision_package_sha256": host.PACKAGE_SHA256, "revision_manifest_sha256": host.MANIFEST_SHA256,
        "prepare_result_sha256": host.PREPARE_RESULT_SHA256,
        "input_sources": {name: metadata(raw) for name, raw in sorted(sources.items())},
        "pair_module_name": PAIR_NAME, "publication_name": PUBLICATION_NAME,
        "publication": publication, "publication_sha256": sha(sources[PUBLICATION_NAME]),
        "publication_verified_at": verified, "owner_capability_observed_at": capability}


def report_contract(host, pair):
    need(type(pair.SCHEMA) is str and re.fullmatch(r"amasi267_[a-z0-9_]{1,80}", pair.SCHEMA), "PAIR_REPORT_SCHEMA_REJECTED")
    result = {"host_reason_codes": sorted(host.REASONS), "pair_reason_codes": sorted(pair.REASONS), "pair_schema": pair.SCHEMA}
    for key in ("host_reason_codes", "pair_reason_codes"):
        codes = result[key]
        need(0 < len(codes) <= 2048 and len(set(codes)) == len(codes)
             and all(type(code) is str and CODE.fullmatch(code) for code in codes), "REASON_CONTRACT_REJECTED")
    need("HOST_OPERATION_PASS" in result["host_reason_codes"]
         and {"JOURNAL_STARTED", "LIVE_PAIRS_VERIFIED", "MOUNTED_PAIRS_VERIFIED"} <= set(result["pair_reason_codes"]),
         "SUCCESS_REASON_CONTRACT_REJECTED")
    return result


def build_delivery(owner_template, host_template, base_sources, pair_source, publication_raw, *, pair_sha256, publication_sha256):
    authenticated_templates(owner_template, host_template)
    sources, publication = authenticated_inputs(base_sources, pair_source, publication_raw, pair_sha256, publication_sha256)
    host = module_from_authenticated(host_template, "reviewed_rubyopt_continuation_host_template")
    need(host.SOURCE == SOURCE and host.PAIR_NAME == PAIR_NAME and host.PUBLICATION_NAME == PUBLICATION_NAME
         and {name: {"bytes": value[0], "sha256": value[1]} for name, value in host.BASE_SOURCES.items()} == BASE_SOURCES,
         "HOST_DEPENDENCY_CONTRACT_CHANGED")
    pair = module_from_authenticated(pair_source, "reviewed_rubyopt_successor_pair")
    contract = make_contract(host, sources, publication, pair)
    try:
        # Exact source/package/profile identity and pure publication admission.
        # This does not call execute(), main(), host_guard() or any live stage.
        context = host.authenticate_inputs(contract, sources)
        host.fresh(context)
    except BaseException:
        raise BuildRejected("REVIEWED_INPUT_CONTRACT_REJECTED") from None
    host_raw = bind_literals(host_template, {"CONTINUATION_CONTRACT": contract}, HOST_UNBOUND)
    reports = report_contract(host, pair)
    owner_changes = {"CONTINUATION_CONTRACT": contract, "HOST_B64": base64.b64encode(host_raw).decode("ascii"),
        "HOST_SHA256": sha(host_raw), "HOST_BYTES": len(host_raw),
        "INPUT_SOURCES_B64": {name: base64.b64encode(raw).decode("ascii") for name, raw in sorted(sources.items())},
        "REPORT_CONTRACT": reports}
    owner_raw = bind_literals(owner_template, owner_changes, OWNER_UNBOUND)
    need(len(owner_raw) <= MAX_SOURCE, "GENERATED_OWNER_SIZE_REJECTED")
    bound_host = module_from_authenticated(host_raw, "reviewed_bound_rubyopt_host")
    bound_owner = module_from_authenticated(owner_raw, "reviewed_bound_rubyopt_owner")
    need(bound_host.contract() == contract, "BOUND_HOST_ROUNDTRIP_REJECTED")
    loaded_host, loaded_sources = bound_owner.bound_sources()
    need(loaded_host == host_raw and loaded_sources == sources and bound_owner.CONTINUATION_CONTRACT == contract
         and bound_owner.HOST_FIELDS == bound_host.REPORT_KEYS, "BOUND_OWNER_ROUNDTRIP_REJECTED")
    files = {OWNER_NAME: owner_raw, HOST_NAME: host_raw, PAIR_NAME: pair_source, PUBLICATION_NAME: publication_raw}
    manifest = {"schema": SCHEMA, "source_sha": SOURCE, "revision": "rubyopt-v1",
        "owner_template": dict(OWNER_TEMPLATE), "host_template": dict(HOST_TEMPLATE),
        "frozen_dependencies": dict(BASE_SOURCES), "reviewed_pair": metadata(pair_source),
        "actual_publication": metadata(publication_raw), "publication_verified_at": contract["publication_verified_at"],
        "owner_capability_observed_at": contract["owner_capability_observed_at"],
        "continuation_contract_sha256": sha(encoded(contract)),
        "binding_fields": {"owner": sorted(OWNER_UNBOUND), "host": sorted(HOST_UNBOUND)},
        "files": {name: metadata(raw) for name, raw in sorted(files.items())},
        "publication_performed": False, "activation_performed": False, "host_operations_performed": False}
    files[BUILD_NAME] = encoded(manifest)
    return files


def read_plain(path, limit=MAX_SOURCE):
    path = Path(path)
    try:
        before = path.lstat()
        need(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and not path.is_symlink()
             and not getattr(before, "st_file_attributes", 0) & 0x400
             and 0 < before.st_size <= limit, "BUILD_INPUT_METADATA_REJECTED")
        raw = path.read_bytes()
        after = path.lstat()
    except OSError:
        raise BuildRejected("REQUIRED_BUILD_INPUT_UNAVAILABLE") from None
    identity = lambda value: (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns,
                              value.st_ctime_ns, value.st_mode, value.st_nlink)
    need(identity(before) == identity(after) and len(raw) == before.st_size, "BUILD_INPUT_CHANGED_DURING_READ")
    return raw


def base_inputs(directory):
    directory = Path(directory)
    result = {}
    for name in BASE_SOURCES:
        path = directory / name
        if name in {"AMASI-267-Rubyopt-Revision.zip", "AMASI-267-Rubyopt-Revision-Build.json"}:
            path = directory / "rubyopt-package" / name
        result[name] = read_plain(path)
    return result


def write_delivery(directory, files):
    directory = Path(directory)
    need(not os.path.lexists(directory), "NEW_DELIVERY_DIRECTORY_REQUIRED")
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    for name, raw in sorted(files.items()):
        need(type(name) is str and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name)
             and type(raw) is bytes and len(raw) <= MAX_SOURCE, "DELIVERY_MEMBER_REJECTED")
        fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        need(read_plain(directory / name) == raw, "DELIVERY_WRITE_CHANGED")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, default=ROOT)
    parser.add_argument("--owner-template", type=Path, default=ROOT / OWNER_NAME)
    parser.add_argument("--host-template", type=Path, default=ROOT / HOST_NAME)
    parser.add_argument("--pair", type=Path, required=True)
    parser.add_argument("--pair-sha256", required=True)
    parser.add_argument("--publication", type=Path, required=True)
    parser.add_argument("--publication-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    files = build_delivery(read_plain(args.owner_template), read_plain(args.host_template),
        base_inputs(args.inputs), read_plain(args.pair, 128 * 1024), read_plain(args.publication, MAX_PUBLICATION),
        pair_sha256=args.pair_sha256, publication_sha256=args.publication_sha256)
    write_delivery(args.output, files)
    print(encoded({"schema": SCHEMA, "ok": True, "activation_performed": False,
        "files": {name: metadata(raw) for name, raw in sorted(files.items())}}).decode("ascii"), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
