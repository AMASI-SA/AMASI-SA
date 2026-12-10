#!/usr/bin/env python3
"""Build the exact reviewed, single-file #267 read-only preflight observer."""
import argparse
import ast
import base64
import hashlib
import json
from pathlib import Path
import stat
import types


OWNER_NAME = "Diagnose-AMASI-267-Preflight.py"
HOST_NAME = "diagnose267_preflight_host.py"
PREPARE_NAME = "diagnose267_prepare_host.py"
PINS = {
    OWNER_NAME: "aafac2e01b16ac3648705f2256ae1443be69957a2593b3bfda65ac42d699393c",
    HOST_NAME: "461e88a0b2e0915a5b5845965d6f73507e874837aecdc4d04ed3f982591ae9d4",
    PREPARE_NAME: "924cf9c9f1fdd46ecc3491c0dd8dc57df8c42faf9ae3a1cd6d8d7c582bb86aae",
}
BINDINGS = ("HOST_B64", "HOST_SHA256", "HOST_BYTES", "PREPARE_B64", "REPORT_CONTRACT")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def require(condition, code):
    if not condition:
        raise RuntimeError(code)


def source(path, expected):
    before = path.lstat()
    require(not path.is_symlink() and stat.S_ISREG(before.st_mode) and before.st_nlink == 1
            and 0 < before.st_size <= 512 * 1024, "REVIEWED_SOURCE_METADATA_REJECTED")
    raw = path.read_bytes()
    after = path.lstat()
    require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
            and len(raw) == before.st_size and sha(raw) == expected, "REVIEWED_SOURCE_PIN_REJECTED")
    compile(raw, str(path), "exec")
    return raw


def declarations(raw):
    result = {}
    for node in ast.parse(raw).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            require(name not in result, "DUPLICATE_SOURCE_CONSTANT")
            result[name] = node
    return result


def literal(node):
    if isinstance(node, ast.Call):
        require(isinstance(node.func, ast.Name) and node.func.id == "frozenset"
                and len(node.args) == 1 and not node.keywords, "NON_LITERAL_REPORT_CONTRACT")
        return frozenset(ast.literal_eval(node.args[0]))
    return ast.literal_eval(node)


def report_contract(raw):
    nodes = declarations(raw)
    result = {
        "stages": list(literal(nodes["STAGES"].value)) + ["diagnostic_guard"],
        "omitted_checks": list(literal(nodes["OMITTED_CHECKS"].value)),
        "error_codes": sorted(literal(nodes["ERROR_CODES"].value)),
        "exception_classes": sorted(literal(nodes["EXCEPTION_CLASSES"].value)),
        "frame_modules": sorted(literal(nodes["FRAME_MODULES"].value)),
    }
    require(all(values and len(values) == len(set(values))
                and all(type(v) is str for v in values) for values in result.values()),
            "INVALID_REPORT_CONTRACT")
    return result


def bind(template, values):
    nodes = declarations(template)
    before = template.decode("utf-8").splitlines(keepends=True)
    after = list(before)
    for name in BINDINGS:
        node = nodes[name]
        require(node.lineno == node.end_lineno, "MULTILINE_BINDING_REJECTED")
        after[node.lineno - 1] = name + " = " + repr(values[name]) + "\n"
    generated = "".join(after).encode("utf-8")
    restored = list(after)
    for name in BINDINGS:
        restored[nodes[name].lineno - 1] = before[nodes[name].lineno - 1]
    require("".join(restored).encode("utf-8") == template, "OWNER_NONBINDING_BYTES_CHANGED")
    original_ast = ast.parse(template)
    generated_ast = ast.parse(generated)
    replacements = {name: nodes[name].value for name in BINDINGS}
    for node in generated_ast.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in replacements:
                node.value = replacements[node.targets[0].id]
    require(ast.dump(original_ast, include_attributes=False) == ast.dump(generated_ast, include_attributes=False),
            "OWNER_AST_CHANGED_OUTSIDE_BINDINGS")
    return generated


def build(directory, output):
    inputs = {name: source(directory / name, pin) for name, pin in PINS.items()}
    contract = report_contract(inputs[HOST_NAME])
    values = {
        "HOST_B64": base64.b64encode(inputs[HOST_NAME]).decode("ascii"),
        "HOST_SHA256": PINS[HOST_NAME],
        "HOST_BYTES": len(inputs[HOST_NAME]),
        "PREPARE_B64": base64.b64encode(inputs[PREPARE_NAME]).decode("ascii"),
        "REPORT_CONTRACT": contract,
    }
    generated = bind(inputs[OWNER_NAME], values)
    module = types.ModuleType("reviewed_preflight267_generated_owner")
    module.__file__ = str(output / OWNER_NAME)
    exec(compile(generated, module.__file__, "exec"), module.__dict__)
    host, prepare = module.bound_sources()
    require(host == inputs[HOST_NAME] and prepare == inputs[PREPARE_NAME]
            and module.REPORT_CONTRACT == contract, "GENERATED_SOURCE_ROUNDTRIP_REJECTED")
    manifest = {
        "schema": "amasi267_preflight_diagnostic_build_v1",
        "source_sha": module.SOURCE,
        "recovery_record_sha256": module.RECOVERY_SHA256,
        "owner": {"name": OWNER_NAME, "bytes": len(generated), "sha256": sha(generated)},
        "reviewed_inputs": {name: {"bytes": len(raw), "sha256": sha(raw)} for name, raw in inputs.items()},
        "changed_constants": list(BINDINGS),
        "only_five_constants_changed": True,
        "source_roundtrip_verified": True,
        "implemented_checks": len(contract["stages"]) - 1,
        "omitted_checks": contract["omitted_checks"],
        "read_only": True,
        "host_observation_performed": False,
        "activation_performed": False,
        "publication_renewed": False,
        "private_inputs_included": False,
        "network_called": False,
        "required_original_owner_sha256": module.OWNER_SHA256,
        "required_original_package_sha256": module.PACKAGE_SHA256,
    }
    manifest_name = "AMASI-267-Preflight-Diagnostic-Build.json"
    require(not output.is_symlink(), "OUTPUT_DIRECTORY_REJECTED")
    output.mkdir(parents=True, exist_ok=True)
    require(not (output / OWNER_NAME).exists() and not (output / manifest_name).exists(),
            "OUTPUT_ALREADY_EXISTS")
    with (output / OWNER_NAME).open("xb") as stream:
        stream.write(generated)
    with (output / manifest_name).open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    require((output / OWNER_NAME).read_bytes() == generated, "OWNER_OUTPUT_READBACK_MISMATCH")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build(Path(__file__).resolve().parent, args.output.resolve()), sort_keys=True))


if __name__ == "__main__":
    main()
