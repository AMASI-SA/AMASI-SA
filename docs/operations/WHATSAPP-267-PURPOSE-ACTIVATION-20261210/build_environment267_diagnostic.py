#!/usr/bin/env python3
"""Build the reviewed environment-shape companion without running a host probe."""
import argparse
import ast
import base64
import hashlib
import json
from pathlib import Path
import stat
import types

OWNER_NAME = "Inspect-AMASI-267-Environment.py"
HOST_NAME = "inspect267_environment_host.py"
DEPENDENCY_NAME = "Diagnose-AMASI-267-Preflight.py"
DEPENDENCY_SHA256 = "a010bb9657f1e2c230214d303f4291d147f0f53cc32e0bfc9e38d187415151c8"
DEPENDENCY_BYTES = 145724
PINS = {
    OWNER_NAME: "b5e32dfff7f7850c3dd422bdc3eda3b205c2156be88e906a35643f38dd27728c",
    HOST_NAME: "d7e21d94b5b368a8c3d9b42e4e312c9f720f1be2fc4c848bdf2f46622191985d",
}
BINDINGS = ("HOST_B64", "HOST_SHA256", "HOST_BYTES", "REPORT_CONTRACT")
ORDERED_CONTRACT = {
    "stages": "STAGES",
    "subjects": "SUBJECTS",
    "role_subjects": "ROLE_SUBJECTS",
    "provenance_labels": "PROVENANCE_LABELS",
    "provenance_bool_fields": "PROVENANCE_BOOL_FIELDS",
}
SORTED_CONTRACT = {
    "shape_fields": "SHAPE_FIELDS",
    "shape_count_fields": "SHAPE_COUNT_FIELDS",
    "first_rejection_categories": "FIRST_REJECTION_CATEGORIES",
    "provenance_count_fields": "PROVENANCE_COUNT_FIELDS",
    "error_codes": "ERROR_CODES",
    "exception_classes": "EXCEPTION_CLASSES",
    "frame_modules": "FRAME_MODULES",
}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def require(condition, code):
    if not condition:
        raise RuntimeError(code)


def source(path, pin):
    before = path.lstat()
    require(not path.is_symlink() and stat.S_ISREG(before.st_mode)
            and before.st_nlink == 1 and 0 < before.st_size <= 512 * 1024,
            "REVIEWED_SOURCE_METADATA_REJECTED")
    raw = path.read_bytes()
    after = path.lstat()
    require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
            and len(raw) == before.st_size and sha(raw) == pin,
            "REVIEWED_SOURCE_PIN_REJECTED")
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
    result = {key: list(literal(nodes[name].value)) for key, name in ORDERED_CONTRACT.items()}
    result.update({key: sorted(literal(nodes[name].value)) for key, name in SORTED_CONTRACT.items()})
    result["stages"].append("diagnostic_guard")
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
    for node in generated_ast.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in BINDINGS:
                node.value = nodes[node.targets[0].id].value
    require(ast.dump(original_ast, include_attributes=False) == ast.dump(generated_ast, include_attributes=False),
            "OWNER_AST_CHANGED_OUTSIDE_BINDINGS")
    return generated


def build(directory, output, dependency_path):
    inputs = {name: source(directory / name, pin) for name, pin in PINS.items()}
    dependency = source(dependency_path, DEPENDENCY_SHA256)
    require(len(dependency) == DEPENDENCY_BYTES, "PRIOR_DELIVERY_SIZE_REJECTED")
    contract = report_contract(inputs[HOST_NAME])
    generated = bind(inputs[OWNER_NAME], {
        "HOST_B64": base64.b64encode(inputs[HOST_NAME]).decode("ascii"),
        "HOST_SHA256": PINS[HOST_NAME],
        "HOST_BYTES": len(inputs[HOST_NAME]),
        "REPORT_CONTRACT": contract,
    })
    module = types.ModuleType("reviewed_environment267_generated_owner")
    module.__file__ = str(output / OWNER_NAME)
    exec(compile(generated, module.__file__, "exec"), module.__dict__)
    require(module.bound_host() == inputs[HOST_NAME] and module.REPORT_CONTRACT == contract,
            "GENERATED_SOURCE_ROUNDTRIP_REJECTED")
    require(module.DEPENDENCY_SHA256 == DEPENDENCY_SHA256
            and module.DEPENDENCY_BYTES == DEPENDENCY_BYTES
            and module.DEPENDENCY_NAME == DEPENDENCY_NAME, "PRIOR_DELIVERY_CONTRACT_REJECTED")
    manifest = {
        "schema": "amasi267_environment_diagnostic_build_v1",
        "source_sha": module.SOURCE,
        "recovery_record_sha256": "2d68ff3e0de90aab089743acac0388e6ee151d1ab1e4467ea859efc106e29ac3",
        "owner": {"name": OWNER_NAME, "bytes": len(generated), "sha256": sha(generated)},
        "reviewed_inputs": {name: {"bytes": len(raw), "sha256": sha(raw)} for name, raw in inputs.items()},
        "required_prior_delivery": {"name": DEPENDENCY_NAME, "bytes": len(dependency), "sha256": sha(dependency)},
        "changed_constants": list(BINDINGS),
        "only_four_constants_changed": True,
        "source_roundtrip_verified": True,
        "implemented_stages": len(contract["stages"]) - 1,
        "scope": "environment_shape_and_private_provenance_only",
        "success_means_collection_not_activation_readiness": True,
        "read_only": True,
        "host_observation_performed": False,
        "activation_performed": False,
        "publication_renewed": False,
        "private_inputs_included": False,
        "network_called": False,
    }
    manifest_name = "AMASI-267-Environment-Diagnostic-Build.json"
    require(not output.is_symlink(), "OUTPUT_DIRECTORY_REJECTED")
    output.mkdir(parents=True, exist_ok=True)
    require(not (output / OWNER_NAME).exists() and not (output / manifest_name).exists(), "OUTPUT_ALREADY_EXISTS")
    with (output / OWNER_NAME).open("xb") as stream:
        stream.write(generated)
    with (output / manifest_name).open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    require((output / OWNER_NAME).read_bytes() == generated, "OWNER_OUTPUT_READBACK_MISMATCH")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--preflight-delivery", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build(Path(__file__).resolve().parent, args.output.resolve(),
                           args.preflight_delivery.resolve()), sort_keys=True))


if __name__ == "__main__":
    main()
