#!/usr/bin/env python3
"""Freeze the separate reviewed RUBYOPT preparation receiver and Windows wrapper."""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import base64
import sys
import types

ROOT = Path(__file__).absolute().parent
OWNER_NAME = "Prepare-AMASI-267-Rubyopt-Revision.py"
HOST_NAME = "prepare267_rubyopt_host.py"
HOST_TEMPLATE_SHA256 = "dfc60223e4b1c5815cbc71806621e1d69e9e8db36d13b829475dde31fbe75532"
OWNER_TEMPLATE_SHA256 = "49c66395389ca115bf01dc6decbd0197920b430d892419046c071775f7ffcfca"
BUILDER_SHA256 = "2ded0634c218cd9828ffd3431c5505ef93601e5758c9a3143d495dac1eaa9f1b"


def need(value, code):
    if not value:
        raise ValueError(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                       allow_nan=False) + "\n").encode("ascii")


def bindings(raw):
    text = raw.decode("utf-8")
    tree = ast.parse(text)
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            need(name not in values, "TEMPLATE_DUPLICATE_BINDING")
            values[name] = node
    return text, tree, values


def literal(node):
    value = node.value
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "frozenset":
        need(len(value.args) == 1 and not value.keywords, "CONTRACT_LITERAL_REJECTED")
        return frozenset(ast.literal_eval(value.args[0]))
    return ast.literal_eval(value)


def replace_constants(raw, changes):
    text, before, nodes = bindings(raw)
    need(set(changes) <= set(nodes), "TEMPLATE_BINDING_MISSING")
    lines = text.splitlines(keepends=True)
    for name, value in sorted(changes.items(), key=lambda pair: nodes[pair[0]].lineno, reverse=True):
        node = nodes[name]
        lines[node.lineno - 1:node.end_lineno] = [name + " = " + repr(value) + "\n"]
    output = "".join(lines).encode("utf-8")
    _, after, changed = bindings(output)
    def strip(tree):
        return [ast.dump(node, include_attributes=False) for node in tree.body
                if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id in changes)]
    need(strip(before) == strip(after), "UNREVIEWED_TEMPLATE_CHANGE")
    for name, value in changes.items():
        need(literal(changed[name]) == value, "GENERATED_BINDING_CHANGED")
    compile(output, "reviewed267_generated_owner", "exec")
    return output


def render_receiver(template, manifest):
    _, _, nodes = bindings(template)
    need(literal(nodes["REVISION_CONTRACT"]) == {}, "RECEIVER_ALREADY_BOUND")
    return replace_constants(template, {"REVISION_CONTRACT": manifest})


def render_owner(template, host, manifest):
    _, _, nodes = bindings(host)
    contract = {"keys": sorted(literal(nodes["REPORT_KEYS"])),
                "stages": list(literal(nodes["STAGES"])),
                "error_codes": sorted(literal(nodes["ERROR_CODES"]))}
    need("PREPARE_PREFLIGHT_PASS" in contract["error_codes"], "SUCCESS_CONTRACT_MISSING")
    return replace_constants(template, {
        "PACKAGE_SHA256": manifest["package"]["sha256"],
        "PACKAGE_BYTES": manifest["package"]["bytes"],
        "HOST_B64": base64.b64encode(host).decode("ascii"),
        "HOST_SHA256": sha(host), "HOST_BYTES": len(host),
        "MANIFEST": manifest, "REPORT_CONTRACT": contract,
    })


def build_delivery(builder, original, corrected, receiver_template, owner_template):
    need(sha(receiver_template) == HOST_TEMPLATE_SHA256, "RECEIVER_TEMPLATE_CHANGED")
    need(sha(owner_template) == OWNER_TEMPLATE_SHA256, "OWNER_TEMPLATE_CHANGED")
    build = builder.build(original, corrected)
    manifest = build["manifest"]
    need(manifest["package"]["sha256"] == sha(build["zip_bytes"])
         and manifest["package"]["bytes"] == len(build["zip_bytes"]), "BUILT_PACKAGE_CHANGED")
    host = render_receiver(receiver_template, manifest)
    owner = render_owner(owner_template, host, manifest)
    files = {builder.PACKAGE_NAME: build["zip_bytes"], builder.MANIFEST_NAME: build["manifest_bytes"],
             HOST_NAME: host, OWNER_NAME: owner}
    proof = {"schema": "amasi267_rubyopt_owner_build_v1", "source_sha": builder.SOURCE,
        "revision": builder.REVISION, "activation_performed": False,
        "owner_template_sha256": sha(owner_template), "host_template_sha256": sha(receiver_template),
        "revision_builder_sha256": BUILDER_SHA256,
        "files": {name: {"bytes": len(raw), "sha256": sha(raw)} for name, raw in sorted(files.items())}}
    files["AMASI-267-Rubyopt-Preparation-Build.json"] = encoded(proof)
    return files


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    source_path = ROOT / "build_rubyopt267_revision.py"
    raw = source_path.read_bytes()
    need(sha(raw) == BUILDER_SHA256, "REVISION_BUILDER_CHANGED")
    builder = types.ModuleType("reviewed267_revision_builder")
    builder.__file__ = str(source_path)
    exec(compile(raw, str(source_path), "exec"), builder.__dict__)
    files = build_delivery(builder, (ROOT / "AMASI-267-Activation-Package.zip").read_bytes(),
        (ROOT / "rubyopt-compat/meta267_host.py").read_bytes(),
        (ROOT / "prepare267_rubyopt_host.py").read_bytes(),
        (ROOT / "prepare267_rubyopt_owner_template.py").read_bytes())
    args.output.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        destination = args.output / name
        need(not destination.is_symlink(), "DELIVERY_SYMLINK_REJECTED")
        if destination.exists():
            need(destination.read_bytes() == content, "DELIVERY_ALREADY_DIFFERS")
        else:
            with destination.open("xb") as stream:
                stream.write(content)
    print(encoded({"ok": True, "files": {name: {"bytes": len(raw), "sha256": sha(raw)}
        for name, raw in sorted(files.items())}}).decode("ascii"), end="")
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    raise SystemExit(main())
