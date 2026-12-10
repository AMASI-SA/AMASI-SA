#!/usr/bin/env python3
"""Build a separate, reproducible operations revision for the accepted #267.

This builder performs no host operation and never executes supplied source.
Only the authenticated four-member operational source delta is permitted. The
accepted image, worker, runtime planner, original package and original prepared
profile stay unchanged. A separate receiver authorizes prepare/preflight only.
"""
import argparse
import ast
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import zipfile


SOURCE = "e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"
IMAGE = "sha256:d727602b773a1e8836adbf749e71ea3bbc78e8a821de2f5c99749a9dd0b71d96"
RECEIPT_SHA256 = "3da2dfdf1783db89791f5e74aa4051dba77ee2c9480831eb68a6fe6353ac5bf4"
REVISION = "rubyopt-v1"
SCHEMA = "amasi267_rubyopt_revision_build_v1"
PACKAGE_NAME = "AMASI-267-Rubyopt-Revision.zip"
MANIFEST_NAME = "AMASI-267-Rubyopt-Revision-Build.json"
ORIGINAL_PACKAGE = {"bytes": 130423,
    "sha256": "f43430f8b96fe8c333dae7fc43d480715b0ce3d10e35bdf6feba44c2d20947bb"}
ORIGINAL_CONTROLLER = {"bytes": 82319,
    "sha256": "6d91df2e1490649c5ae6b5d60eba7fa4fbab4b09806cb7ce8325363660b017df"}
CORRECTED_META = {"bytes": 24340,
    "sha256": "e0a3a64bd78c436781ca4ff4d05c569c30d47a457af7089e6189fb872e1a756d"}
ORIGINAL_PROFILE_SHA256 = "213a619d65029366f2bb051f248241d457dcd5c720727bffcec0c8756a67d7fd"
ORIGINAL_STAGE = "/root/amasi-ovh-setup/stage-267-e478f145"
ORIGINAL_PROFILE = "/root/amasi-ovh-setup/profile-267-e478f145"
ORIGINAL_TOOLS = "/usr/local/lib/amasi-chatwoot-v2-267-e478f145"
ORIGINAL_META_TOOLS = "/usr/local/lib/amasi-chatwoot-meta-267"
ORIGINAL_META_SERVICE = "amasi-meta-catalog-267.service"
ORIGINAL_META_TIMER = "amasi-meta-catalog-267.timer"
PATHS = {
    "stage": ORIGINAL_STAGE + "-rubyopt-v1",
    "program": ORIGINAL_STAGE + "-rubyopt-v1/program",
    "profile": ORIGINAL_PROFILE + "-rubyopt-v1",
    "tools": ORIGINAL_TOOLS + "-rubyopt-v1",
    "meta_tools": ORIGINAL_META_TOOLS + "-rubyopt-v1",
    "meta_service": "amasi-meta-catalog-267-rubyopt-v1.service",
    "meta_timer": "amasi-meta-catalog-267-rubyopt-v1.timer",
    "release_cache": ORIGINAL_STAGE,
    "bundle": ORIGINAL_STAGE + "/accepted",
    "release": "/srv/amasi/chatwoot/runtime/accepted-" + SOURCE,
    "switch_journal": "/srv/amasi/chatwoot/unified-267-activation-" + SOURCE,
}
CHANGED_MEMBERS = (
    "activate267_host.py", "catalog_refresh267.py", "helper267_build.py", "meta267_host.py",
)


class BuildRejected(ValueError):
    pass


def need(ok, code):
    if not ok:
        raise BuildRejected(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def metadata(raw):
    return {"bytes": len(raw), "sha256": sha(raw)}


def encoded(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")


def ast_key(item):
    if isinstance(item, ast.Assign) and len(item.targets) == 1 and isinstance(item.targets[0], ast.Name):
        return "assignment:" + item.targets[0].id
    if isinstance(item, (ast.FunctionDef, ast.ClassDef)):
        return ("function:" if isinstance(item, ast.FunctionDef) else "class:") + item.name
    return "other:" + ast.dump(item, include_attributes=False)


def nodes(text):
    result = {}
    for item in ast.parse(text).body:
        key = ast_key(item)
        need(key not in result, "SOURCE_AST_DUPLICATE_ANCHOR")
        result[key] = item
    return result


def segment(text, item):
    return "".join(text.splitlines(keepends=True)[item.lineno - 1:item.end_lineno])


def node(text, name, kind):
    item = nodes(text).get(kind + ":" + name)
    need(item is not None, "SOURCE_AST_ANCHOR_CHANGED")
    return item


def replace_node(text, name, kind, replacement):
    item = node(text, name, kind)
    lines = text.splitlines(keepends=True)
    return "".join(lines[:item.lineno - 1]) + replacement.rstrip() + "\n" + "".join(lines[item.end_lineno:])


def replace_exact(text, old, new, *, count=1):
    need(type(count) is int and count > 0 and text.count(old) == count, "SOURCE_TEXT_ANCHOR_CHANGED")
    return text.replace(old, new)


def edit_function(text, name, transform):
    return replace_node(text, name, "function", transform(segment(text, node(text, name, "function"))))


def assignment(text, name, expression):
    return replace_node(text, name, "assignment", name + " = " + expression)


def checked_delta(before, after, *, assignments=(), functions=(), added=()):
    """Every unlisted top-level node retains both exact bytes and exact AST."""
    old, new = nodes(before), nodes(after)
    changed = {"assignment:" + name for name in assignments} | {"function:" + name for name in functions}
    additions = set(added)
    need(not additions & set(old) and set(new) == set(old) | additions, "UNREVIEWED_SOURCE_STRUCTURE")
    need([key for key in new if key not in additions] == list(old), "UNREVIEWED_SOURCE_ORDER")
    actual = set()
    for key, item in old.items():
        ast_same = ast.dump(item, include_attributes=False) == ast.dump(new[key], include_attributes=False)
        bytes_same = segment(before, item) == segment(after, new[key])
        if not ast_same or not bytes_same:
            actual.add(key)
    need(actual == changed, "UNREVIEWED_SOURCE_DELTA")
    compile(after, "reviewed267_revision", "exec")


def unpack_original(raw):
    need(type(raw) is bytes and metadata(raw) == ORIGINAL_PACKAGE, "ORIGINAL_PACKAGE_CHANGED")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            rows = archive.infolist()
            names = [row.filename for row in rows]
            need(len(rows) == 20 and len(set(names)) == 20, "ORIGINAL_INVENTORY_CHANGED")
            for row in rows:
                need(not row.is_dir() and not row.flag_bits & 1 and not stat.S_ISLNK(row.external_attr >> 16)
                     and 0 < row.file_size <= 128 * 1024
                     and all(part not in ("", ".", "..") for part in row.filename.split("/"))
                     and not row.filename.startswith("/"), "ORIGINAL_MEMBER_REJECTED")
            members = {row.filename: archive.read(row) for row in rows}
    except BuildRejected:
        raise
    except Exception:
        raise BuildRejected("ORIGINAL_PACKAGE_REJECTED") from None
    controller = members.get("activate267_host.py", b"")
    need(metadata(controller) == ORIGINAL_CONTROLLER, "ORIGINAL_CONTROLLER_CHANGED")
    pins = ast.literal_eval(node(controller.decode("utf-8"), "MODULE_PINS", "assignment").value)
    need(type(pins) is dict and len(pins) == 19 and set(members) == set(pins) | {"activate267_host.py"},
         "ORIGINAL_PROGRAM_MAP_CHANGED")
    for name, pin in pins.items():
        need(sha(members[name]) == pin, "ORIGINAL_MEMBER_HASH_CHANGED")
    return members


def meta_revision(raw):
    need(type(raw) is bytes and metadata(raw) == CORRECTED_META, "REVIEWED_META_SOURCE_CHANGED")
    before = raw.decode("utf-8")
    text = assignment(before, "REFRESH_SERVICE", repr(PATHS["meta_service"]))
    text = assignment(text, "REFRESH_TIMER", repr(PATHS["meta_timer"]))
    text = edit_function(text, "service_timer_content", lambda part: replace_exact(
        part, ORIGINAL_META_TOOLS + "/catalog_refresh267.py", PATHS["meta_tools"] + "/catalog_refresh267.py"))
    checked_delta(before, text, assignments={"REFRESH_SERVICE", "REFRESH_TIMER"}, functions={"service_timer_content"})
    return text.encode("utf-8")


def refresh_revision(raw):
    before = raw.decode("utf-8")
    text = assignment(before, "ROOT", "Path(" + repr(PATHS["meta_tools"]) + ")")
    text = assignment(text, "BACKUP", "Path(" + repr(PATHS["tools"] + "/routine_backup_active.py") + ")")
    checked_delta(before, text, assignments={"ROOT", "BACKUP"})
    return text.encode("utf-8")


def helper_revision(raw):
    before = raw.decode("utf-8")
    text = before
    for name, path in (("TOOLS", "tools"), ("PROFILE", "profile"), ("META_TOOLS", "meta_tools")):
        text = assignment(text, name, repr(PATHS[path]))
    def backup_paths(part):
        for old, new in ((ORIGINAL_META_TOOLS, PATHS["meta_tools"]),
                         (ORIGINAL_META_SERVICE, PATHS["meta_service"]),
                         (ORIGINAL_META_TIMER, PATHS["meta_timer"])):
            part = replace_exact(part, old, new, count=2)
        return part
    text = edit_function(text, "build_backup", backup_paths)
    checked_delta(before, text, assignments={"TOOLS", "PROFILE", "META_TOOLS"}, functions={"build_backup"})
    return text.encode("utf-8")


PARENT_GUARD = '''def original_prepared_profile():
    """Authenticate the unchanged parent operations/profile without executing a stage."""
    previous=load(ORIGINAL_PROGRAM/'activate267_host.py',ORIGINAL_CONTROLLER_SHA256,'original267_revision_parent')
    previous.host_guard()
    need(previous.PROFILE==ORIGINAL_PROFILE and previous.BUNDLE==BUNDLE and previous.RELEASE==RELEASE,
         'ORIGINAL_PREPARED_PATH_CHANGED')
    raw=read(ORIGINAL_PROFILE/'inactive-manifest.json',ORIGINAL_PREPARED_SHA256)
    manifest=parse(raw)
    previous.verify_prepared(manifest)
    template=read(ORIGINAL_PROFILE/'runtime-template.json',limit=65536)
    need(sha(canonical(parse(template)))==manifest['runtime_template_sha256'],'ORIGINAL_PREPARED_TEMPLATE_CHANGED')
    need(not running(previous.META_SERVICE) and not running(previous.META_TIMER),'ORIGINAL_MAINTENANCE_ACTIVE')
    need(read(ORIGINAL_PROFILE/'inactive-manifest.json',ORIGINAL_PREPARED_SHA256)==raw,
         'ORIGINAL_PREPARED_PROFILE_CHANGED')
    return manifest,template
'''


MAINTENANCE_MATERIALS = '''def maintenance_materials(helperpins):
    """Recreate the exact maintenance closure from authenticated source and helper pins."""
    meta=meta_module()
    hostraw=read(PROGRAM/'meta267_host.py',MODULE_PINS['meta267_host.py'])
    planraw=read(PROGRAM/'meta267_plan.py',MODULE_PINS['meta267_plan.py'])
    refresh=meta.render_refresh_script(read(PROGRAM/'catalog_refresh267.py',MODULE_PINS['catalog_refresh267.py']),
        backup_sha256=helperpins['routine_backup_active.py'],host_sha256=sha(hostraw),plan_sha256=sha(planraw))
    files={'meta267_host.py':hostraw,'meta267_plan.py':planraw,'catalog_refresh267.py':refresh}
    units=meta.service_timer_content()
    need(set(units)=={META_SERVICE,META_TIMER} and all(type(raw) is bytes for raw in units.values()),
         'MAINTENANCE_UNIT_SCOPE')
    return files,units
'''


MAINTENANCE_INSTALL = '''def install_maintenance(helperpins):
    files,units=maintenance_materials(helperpins)
    install_tree(META_TOOLS,files)
    for name,raw in units.items():
        path=Path('/etc/systemd/system')/name
        if path.exists():read(path,sha(raw))
        else:atomic(path,raw,mode=0o644)
    need(not running(META_SERVICE) and not running(META_TIMER),'MAINTENANCE_ALREADY_STARTED')
    return {'files':{n:sha(v) for n,v in files.items()},'units':{n:sha(v) for n,v in units.items()}}
'''


def controller_revision(raw, members):
    before = raw.decode("utf-8")
    text = before
    for name, expression in (
        ("STAGE", "Path(" + repr(PATHS["stage"]) + ")"),
        ("BUNDLE", "RELEASE_CACHE/'accepted'"),
        ("PROFILE", "Path(" + repr(PATHS["profile"]) + ")"),
        ("TOOLS", "Path(" + repr(PATHS["tools"]) + ")"),
        ("META_TOOLS", "Path(" + repr(PATHS["meta_tools"]) + ")"),
        ("META_SERVICE", repr(PATHS["meta_service"])),
        ("META_TIMER", repr(PATHS["meta_timer"])),
        ("MODULE_PINS", repr({name: sha(value) for name, value in sorted(members.items())
                              if name != "activate267_host.py"})),
    ):
        text = assignment(text, name, expression)
    declarations = (
        "OPERATIONS_REVISION = " + repr(REVISION) + "\n"
        "RELEASE_CACHE = Path(" + repr(ORIGINAL_STAGE) + ")\n"
        "ORIGINAL_PROGRAM = RELEASE_CACHE/'program'\n"
        "ORIGINAL_PROFILE = Path(" + repr(ORIGINAL_PROFILE) + ")\n"
        "ORIGINAL_CONTROLLER_SHA256 = " + repr(ORIGINAL_CONTROLLER["sha256"]) + "\n"
        "ORIGINAL_PREPARED_SHA256 = " + repr(ORIGINAL_PROFILE_SHA256) + "\n"
    )
    text = replace_exact(text, "BUNDLE = RELEASE_CACHE/'accepted'\n", declarations + "BUNDLE = RELEASE_CACHE/'accepted'\n")
    def cache_read(part):
        part = replace_exact(part, "read(STAGE/'csa-release-manifest.json'", "read(RELEASE_CACHE/'csa-release-manifest.json'")
        part = replace_exact(part, "archive=STAGE/('csa-accepted-'", "archive=RELEASE_CACHE/('csa-accepted-'")
        start = part.index("        if not BUNDLE.exists():\n")
        end = part.index("    return verify_bundle()", start)
        extraction = part[start:end]
        need(extraction.endswith("            temp.rename(BUNDLE);sync_dir(STAGE)\n"), "CACHE_EXTRACTION_ANCHOR_CHANGED")
        return part[:start] + "        need(BUNDLE.is_dir(),'ORIGINAL_ACCEPTED_CACHE_REQUIRED')\n" + part[end:]
    text = edit_function(text, "extract_release", cache_read)
    text = replace_node(text, "install_maintenance", "function", MAINTENANCE_INSTALL)
    text = replace_exact(text, "def install_maintenance(helperpins):", PARENT_GUARD + "\n\n" + MAINTENANCE_MATERIALS + "\n\ndef install_maintenance(helperpins):")
    def prepare(part):
        part = replace_exact(part, "    global _PRIOR_RAW\n", "    global _PRIOR_RAW\n    parent,parent_template=original_prepared_profile()\n")
        part = replace_exact(part, "    manifest_raw=generate_manifest(receipt,oldmeta,oldreceipt,oldmanifest)\n",
            "    manifest_raw=generate_manifest(receipt,oldmeta,oldreceipt,oldmanifest)\n"
            "    need(sha(manifest_raw)==parent['worker_manifest_sha256'],'PARENT_WORKER_MANIFEST_CHANGED')\n")
        part = replace_exact(part, "    m=generated['metadata'];template=dict(parse(candidate),active_since=0,active_until=0)\n",
            "    m=generated['metadata'];template=dict(parse(candidate),active_since=0,active_until=0)\n"
            "    need(runtime_encoded(template)==parent_template,'PARENT_RUNTIME_TEMPLATE_CHANGED')\n")
        part = replace_exact(part, "    m.update(previous_source_sha=OLD_SOURCE,",
            "    m.update(operations_revision=OPERATIONS_REVISION,parent_prepared_sha256=ORIGINAL_PREPARED_SHA256,\n"
            "        previous_source_sha=OLD_SOURCE,")
        return part
    text = edit_function(text, "prepare", prepare)
    def verify(part):
        part = replace_exact(part, "def verify_prepared(m=None):\n",
            "def verify_prepared(m=None):\n    parent,parent_template=original_prepared_profile()\n")
        part = replace_exact(part, "    need(set(m['helper_pins'])==HELPERS",
            "    need(m.get('operations_revision')==OPERATIONS_REVISION and m.get('parent_prepared_sha256')==ORIGINAL_PREPARED_SHA256\n"
            "         and m.get('profile_path')==str(PROFILE) and m.get('tools_path')==str(TOOLS)\n"
            "         and m.get('worker_manifest_sha256')==parent['worker_manifest_sha256']\n"
            "         and m.get('previous_activation_sha256')==parent['previous_activation_sha256'],\n"
            "         'REVISION_PARENT_BINDING_CHANGED')\n"
            "    need(set(m['helper_pins'])==HELPERS")
        part = replace_exact(part, "    template=read(PROFILE/'runtime-template.json',limit=65536)\n",
            "    template=read(PROFILE/'runtime-template.json',limit=65536)\n"
            "    need(template==parent_template,'PARENT_RUNTIME_TEMPLATE_CHANGED')\n")
        part = replace_exact(part, "    for name,pin in m['maintenance']['files'].items():read(META_TOOLS/name,pin)\n",
            "    maintenance_files,maintenance_units=maintenance_materials(m['helper_pins'])\n"
            "    expected_maintenance={'files':{n:sha(v) for n,v in maintenance_files.items()},\n"
            "                          'units':{n:sha(v) for n,v in maintenance_units.items()}}\n"
            "    need(m.get('maintenance')==expected_maintenance,'GENERATED_MAINTENANCE_DRIFT')\n"
            "    for name,pin in m['maintenance']['files'].items():read(META_TOOLS/name,pin)\n")
        return part
    text = edit_function(text, "verify_prepared", verify)
    checked_delta(before, text,
        assignments={"STAGE", "BUNDLE", "PROFILE", "TOOLS", "META_TOOLS", "META_SERVICE", "META_TIMER", "MODULE_PINS"},
        functions={"extract_release", "install_maintenance", "prepare", "verify_prepared"},
        added={"function:original_prepared_profile", "function:maintenance_materials",
               *("assignment:" + name for name in ("OPERATIONS_REVISION", "RELEASE_CACHE", "ORIGINAL_PROGRAM",
                    "ORIGINAL_PROFILE", "ORIGINAL_CONTROLLER_SHA256", "ORIGINAL_PREPARED_SHA256"))})
    return text.encode("utf-8")


def deterministic_zip(members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, raw in sorted(members.items()):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o600) << 16
            info.compress_type = zipfile.ZIP_STORED
            archive.writestr(info, raw)
    return buffer.getvalue()


def build(original_zip, corrected_meta):
    original = unpack_original(original_zip)
    program = dict(original)
    program["meta267_host.py"] = meta_revision(corrected_meta)
    program["catalog_refresh267.py"] = refresh_revision(original["catalog_refresh267.py"])
    program["helper267_build.py"] = helper_revision(original["helper267_build.py"])
    program["activate267_host.py"] = controller_revision(original["activate267_host.py"], program)
    need(tuple(sorted(name for name in original if original[name] != program[name])) == CHANGED_MEMBERS,
         "PROGRAM_CHANGE_SCOPE_INVALID")
    for name, raw in program.items():
        if name.endswith(".py"):
            compile(raw, name, "exec")
    zip_bytes = deterministic_zip(program)
    manifest = {
        "schema": SCHEMA, "revision": REVISION, "source_sha": SOURCE, "image_id": IMAGE,
        "receipt_sha256": RECEIPT_SHA256,
        "original_package": dict(ORIGINAL_PACKAGE), "corrected_meta_source": dict(CORRECTED_META),
        "parent_prepared_profile": {"path": ORIGINAL_PROFILE + "/inactive-manifest.json", "sha256": ORIGINAL_PROFILE_SHA256},
        "paths": dict(PATHS), "program_members": {name: metadata(raw) for name, raw in sorted(program.items())},
        "changed_members": list(CHANGED_MEMBERS), "package": {"name": PACKAGE_NAME, **metadata(zip_bytes)},
        "controller_sha256": sha(program["activate267_host.py"]), "activation_performed": False,
    }
    return {"program": program, "zip_bytes": zip_bytes, "manifest": manifest, "manifest_bytes": encoded(manifest)}


def read_plain(path, limit):
    path = Path(path)
    before = path.lstat()
    need(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and not path.is_symlink()
         and not getattr(before, "st_file_attributes", 0) & 0x400 and 0 < before.st_size <= limit,
         "BUILD_FILE_METADATA_REJECTED")
    raw = path.read_bytes()
    after = path.lstat()
    identity = lambda item: (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns, item.st_ctime_ns, item.st_mode, item.st_nlink)
    need(identity(before) == identity(after) and len(raw) == before.st_size, "BUILD_FILE_CHANGED_DURING_READ")
    return raw


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original-package", type=Path, required=True)
    parser.add_argument("--corrected-meta", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    result = build(read_plain(args.original_package, 256 * 1024), read_plain(args.corrected_meta, 64 * 1024))
    args.output.mkdir(mode=0o700, parents=False, exist_ok=False)
    for name, raw in ((PACKAGE_NAME, result["zip_bytes"]), (MANIFEST_NAME, result["manifest_bytes"])):
        fd = os.open(args.output / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    print(json.dumps({"schema": SCHEMA, "ok": True, "activation_performed": False,
                      "package": result["manifest"]["package"], "manifest": metadata(result["manifest_bytes"])}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
