#!/usr/bin/env python3
"""Build the exact reviewed #267 archival recovery; no host/network operation."""
import argparse
import ast
import hashlib
import io
import json
from pathlib import Path
import stat
import types
import zipfile

PINS = {
    "Recover-AMASI-267-After-Retention.py": "7fd80c31486f80876ed78447bc29ae8424f53f9e7c775a129b649f69644bc954",
    "retention267_archive_windows.py": "9026509c4bcf505bb975c57c72d4f9bc8b7868c5585e4fcb977755d0aaf0c185",
    "retention267_archive_host.py": "928864e93fb5cf1cbdd91a7c690ece73cdddb1a37846e47dc369d68c88555fd2",
}
OWNER = "Recover-AMASI-267-After-Retention.py"
PACKAGE = "AMASI-267-Retention-Recovery.zip"
MEMBERS = ("retention267_archive_host.py", "retention267_archive_windows.py")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def build(root, output):
    sources = {}
    for name, expected in PINS.items():
        path = root / name
        info = path.lstat()
        if path.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RuntimeError("REVIEWED_SOURCE_METADATA_REJECTED")
        raw = path.read_bytes()
        if sha(raw) != expected:
            raise RuntimeError("REVIEWED_SOURCE_HASH_REJECTED")
        ast.parse(raw)
        sources[name] = raw
    storage = io.BytesIO()
    with zipfile.ZipFile(storage, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name in MEMBERS:
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | 0o600) << 16
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, sources[name], compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    package_raw = storage.getvalue()
    changes = {"PACKAGE_SHA256": sha(package_raw), "PACKAGE_BYTES": len(package_raw),
               "PACKAGE_MEMBERS": {name: sha(sources[name]) for name in MEMBERS}}
    originals = {"PACKAGE_SHA256": '"UNBUILT"', "PACKAGE_BYTES": "0", "PACKAGE_MEMBERS": "{}"}
    text = sources[OWNER].decode("utf-8")
    for name, value in changes.items():
        old = name + " = " + originals[name]
        if text.count(old) != 1:
            raise RuntimeError("OWNER_BINDING_SITE_REJECTED")
        text = text.replace(old, name + " = " + repr(value), 1)
    owner_raw = text.encode("utf-8")
    before, after = ast.parse(sources[OWNER]), ast.parse(owner_raw)
    original_nodes = {node.targets[0].id: node.value for node in before.body
        if isinstance(node, ast.Assign) and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name) and node.targets[0].id in changes}
    for node in after.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id in changes:
                node.value = original_nodes[node.targets[0].id]
    if ast.dump(before, include_attributes=False) != ast.dump(after, include_attributes=False):
        raise RuntimeError("OWNER_LOGIC_CHANGED_DURING_BUILD")
    output.mkdir(parents=True, exist_ok=True)
    for name in (OWNER, PACKAGE, "AMASI-267-Retention-Recovery-Build.json"):
        if (output / name).exists() or (output / name).is_symlink():
            raise RuntimeError("DELIVERY_DESTINATION_EXISTS")
    (output / PACKAGE).write_bytes(package_raw)
    (output / OWNER).write_bytes(owner_raw)
    module = types.ModuleType("reviewed267_recovery_build")
    module.__file__ = str(output / OWNER)
    exec(compile(owner_raw, module.__file__, "exec"), module.__dict__)
    decoded, actual = module.load_recovery_package(output / PACKAGE)
    if actual != package_raw or decoded != {name: sources[name] for name in MEMBERS}:
        raise RuntimeError("RECOVERY_PACKAGE_ROUNDTRIP_REJECTED")
    result = {"schema": "amasi267_retention_recovery_build_v1", "source_sha": module.SOURCE,
        "owner": {"name": OWNER, "bytes": len(owner_raw), "sha256": sha(owner_raw)},
        "package": {"name": PACKAGE, "bytes": len(package_raw), "sha256": sha(package_raw),
                    "members": {name: {"bytes": len(sources[name]), "sha256": sha(sources[name])} for name in MEMBERS}},
        "owner_template_sha256": PINS[OWNER], "only_three_constants_changed": True,
        "package_roundtrip_verified": True, "failed_continuation_sha256": module.FAILED_SHA256,
        "prepared_profile_sha256": module.PREPARED_SHA256,
        "publication_sha256": module.PUBLICATION_SHA256,
        "required_renewed_owner": {"name": module.RENEWED_NAME, "sha256": module.RENEWED_SHA256},
        "network_called": False, "activation_performed": False, "retention_changed": False,
        "credentials_or_private_records_included": False}
    (output / "AMASI-267-Retention-Recovery-Build.json").write_text(
        json.dumps(result, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build(Path(__file__).resolve().parent, args.output.resolve()), sort_keys=True))


if __name__ == "__main__":
    main()
