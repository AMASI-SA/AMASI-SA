"""Source-only verification of the separately versioned #267 operations closure.

No generated stage or host command is executed. Real generated helper and
maintenance bytes are checked; small in-memory host adapters exercise the new
parent and maintenance admission without reading or changing an OVH path.
"""
import ast
import copy
import io
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch
import zipfile

import build_rubyopt267_revision as revision
import test_helper267_build as fixture


ROOT = Path(__file__).resolve().parent


def result():
    return revision.build((ROOT / "AMASI-267-Activation-Package.zip").read_bytes(),
                          (ROOT / "rubyopt-compat/meta267_host.py").read_bytes())


def module(raw, name):
    value = types.ModuleType(name)
    value.__file__ = "<" + name + ">"
    exec(compile(raw, value.__file__, "exec"), value.__dict__)
    return value


def isolated(raw, names, **values):
    selected = [item for item in ast.parse(raw).body if isinstance(item, ast.FunctionDef) and item.name in names]
    assert {item.name for item in selected} == set(names)
    namespace = dict(values)
    exec(compile(ast.Module(body=selected, type_ignores=[]), "isolated_revision_contract", "exec"), namespace)
    return namespace


def literal(raw, name):
    return ast.literal_eval(revision.node(raw.decode(), name, "assignment").value)


def function(raw, name):
    text = raw.decode()
    return revision.segment(text, revision.node(text, name, "function"))


def helpers(program):
    build = module(program["helper267_build.py"], "fixture_revision_helper")
    sources, receipt, manifest, runtime, bankpin = fixture.inputs()
    build.RECEIPT_PIN = revision.sha(fixture.encoded(receipt))
    build.BANK_PIN = bankpin
    generated = build.build(sources, fixture.encoded(receipt), fixture.encoded(manifest), fixture.encoded(runtime))
    return build, generated, sources, receipt, manifest, runtime


def maintenance(program, helperpins):
    plan = module(program["meta267_plan.py"], "meta267_plan")
    with patch.dict(sys.modules, {"meta267_plan": plan}):
        meta = module(program["meta267_host.py"], "fixture_revision_meta")
    files = {
        "meta267_host.py": program["meta267_host.py"],
        "meta267_plan.py": program["meta267_plan.py"],
        "catalog_refresh267.py": meta.render_refresh_script(program["catalog_refresh267.py"],
            backup_sha256=helperpins["routine_backup_active.py"],
            host_sha256=revision.sha(program["meta267_host.py"]),
            plan_sha256=revision.sha(program["meta267_plan.py"])),
    }
    return meta, files, meta.service_timer_content()


class RevisionBuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.built = result()
        cls.original = revision.unpack_original((ROOT / "AMASI-267-Activation-Package.zip").read_bytes())

    def test_exact_authenticated_inputs_and_deterministic_twenty_member_archive(self):
        built = self.built
        self.assertEqual(built, result())
        self.assertEqual(len(built["program"]), 20)
        self.assertEqual(set(built["program"]), set(self.original))
        self.assertEqual(built["manifest"]["changed_members"], list(revision.CHANGED_MEMBERS))
        with zipfile.ZipFile(io.BytesIO(built["zip_bytes"])) as archive:
            self.assertEqual(archive.namelist(), sorted(self.original))
            self.assertTrue(all(row.date_time == (1980, 1, 1, 0, 0, 0) and row.compress_type == zipfile.ZIP_STORED
                                for row in archive.infolist()))
            self.assertEqual({name: archive.read(name) for name in archive.namelist()}, built["program"])
        manifest = json.loads(built["manifest_bytes"])
        self.assertEqual(manifest, built["manifest"])
        self.assertEqual(manifest["package"], {"name": revision.PACKAGE_NAME, **revision.metadata(built["zip_bytes"])})
        self.assertEqual(manifest["program_members"], {name: revision.metadata(raw) for name, raw in built["program"].items()})
        self.assertEqual(manifest["controller_sha256"], revision.sha(built["program"]["activate267_host.py"]))
        self.assertFalse(manifest["activation_performed"])

    def test_tampered_package_or_unreviewed_meta_source_cannot_build(self):
        archive = (ROOT / "AMASI-267-Activation-Package.zip").read_bytes()
        meta = (ROOT / "rubyopt-compat/meta267_host.py").read_bytes()
        for changed_archive, changed_meta, code in (
            (archive + b"\n", meta, "ORIGINAL_PACKAGE_CHANGED"),
            (archive[:-1], meta, "ORIGINAL_PACKAGE_CHANGED"),
            (archive, meta + b"\n", "REVIEWED_META_SOURCE_CHANGED"),
            (archive, self.original["meta267_host.py"], "REVIEWED_META_SOURCE_CHANGED"),
        ):
            with self.subTest(code=code), self.assertRaisesRegex(revision.BuildRejected, code):
                revision.build(changed_archive, changed_meta)

    def test_source_scope_and_every_unchanged_stage_are_byte_exact(self):
        program = self.built["program"]
        self.assertEqual({name for name in self.original if self.original[name] != program[name]}, set(revision.CHANGED_MEMBERS))
        controller = program["activate267_host.py"]
        for name in ("preflight", "activate", "finalize", "capture_prior", "runtime_candidate", "config_plan", "check_config",
                     "latest_backup", "old_profile", "perform_stage", "main"):
            with self.subTest(function=name):
                self.assertEqual(function(controller, name), function(self.original["activate267_host.py"], name))
        for name in ("SOURCE", "IMAGE", "RECEIPT_PIN", "ZIP_PIN", "ZIP_BYTES", "PUBLIC_MANIFEST_PIN", "BANK_CANONICAL"):
            self.assertEqual(literal(controller, name), literal(self.original["activate267_host.py"], name))
        pins = literal(controller, "MODULE_PINS")
        self.assertEqual(pins, {name: revision.sha(raw) for name, raw in program.items() if name != "activate267_host.py"})
        for name in ("LOCK", "BACKUP_LOCK", "JOURNAL", "RELEASE", "RUNTIME", "ACTIVATION"):
            before = self.original["activate267_host.py"].decode()
            after = controller.decode()
            self.assertEqual(revision.segment(before, revision.node(before, name, "assignment")),
                             revision.segment(after, revision.node(after, name, "assignment")))

    def test_unlisted_source_change_is_rejected_by_ast_and_exact_source_guard(self):
        source = "VALUE = 1\n\ndef allowed():\n    return 1\n\ndef preserved():\n    return 2\n"
        for mutation in (
            source.replace("return 2", "return 3"),
            source.replace("    return 2", "    return 2  # unreviewed"),
            source + "UNREVIEWED = True\n",
        ):
            with self.assertRaises(revision.BuildRejected):
                revision.checked_delta(source, mutation)
        self.assertEqual(revision.checked_delta(source, source.replace("return 1", "return 3"), functions={"allowed"}), None)

    def test_original_cache_only_reads_and_no_extraction_or_redirected_release(self):
        controller = self.built["program"]["activate267_host.py"]
        source = function(controller, "extract_release")
        tree = ast.parse(source)
        called = {node.func.attr for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
        self.assertFalse(called & {"mkdtemp", "mkdir", "open", "copyfileobj", "rename", "chmod", "extract", "extractall"})
        self.assertIn("file_hash(archive,ZIP_BYTES,ZIP_PIN)", source)
        self.assertIn("ORIGINAL_ACCEPTED_CACHE_REQUIRED", source)
        self.assertIn("return verify_bundle()", source)
        self.assertEqual(self.built["manifest"]["paths"]["bundle"], revision.ORIGINAL_STAGE + "/accepted")
        self.assertEqual(self.built["manifest"]["paths"]["release"], "/srv/amasi/chatwoot/runtime/accepted-" + revision.SOURCE)

    def test_real_helper_windows_and_maintenance_closure_use_versioned_paths_and_pins(self):
        program = self.built["program"]
        build, generated, sources, receipt, manifest, runtime = helpers(program)
        old_generated, *_ = fixture.generated()
        self.assertEqual(generated["metadata"]["runtime_template_sha256"], old_generated["metadata"]["runtime_template_sha256"])
        self.assertEqual(generated["metadata"]["runtime_sha256"], old_generated["metadata"]["runtime_sha256"])
        self.assertEqual(generated["metadata"]["worker_manifest_sha256"], old_generated["metadata"]["worker_manifest_sha256"])
        self.assertEqual(generated["metadata"]["profile_path"], revision.PATHS["profile"])
        self.assertEqual(generated["metadata"]["tools_path"], revision.PATHS["tools"])
        self.assertEqual(generated["helpers"]["native_launch.py"], old_generated["helpers"]["native_launch.py"])
        for group in ("helpers", "windows"):
            self.assertEqual(set(generated[group]), set(old_generated[group]))
            for name, raw in generated[group].items():
                if name.endswith(".py"):
                    compile(raw, name, "exec")
        backup = generated["helpers"]["routine_backup_active.py"].decode()
        for target in (revision.PATHS["meta_tools"], "/etc/systemd/system/" + revision.PATHS["meta_service"],
                       "/etc/systemd/system/" + revision.PATHS["meta_timer"]):
            self.assertIn("Path(" + repr(target) + ")", backup)
            self.assertIn("active-config/" + target.lstrip("/"), backup)
        exporter = generated["windows"]["export_active_backup.py"]
        self.assertEqual(literal(exporter, "HELPER"), revision.PATHS["tools"] + "/routine_backup_active.py")
        self.assertEqual(literal(exporter, "HELPER_SHA256"), generated["metadata"]["helper_pins"]["routine_backup_active.py"])
        self.assertIn(revision.PATHS["tools"].encode(), generated["windows"]["verify_active_backup_owner.py"])
        self.assertIn(revision.PATHS["meta_tools"].encode(), generated["helpers"]["host_backup_active.py"])
        meta, files, units = maintenance(program, generated["metadata"]["helper_pins"])
        refresh = files["catalog_refresh267.py"]
        self.assertEqual(set(units), {revision.PATHS["meta_service"], revision.PATHS["meta_timer"]})
        self.assertIn((revision.PATHS["meta_tools"] + "/catalog_refresh267.py").encode(), units[revision.PATHS["meta_service"]])
        self.assertEqual(literal(refresh, "BACKUP_HELPER_SHA256"), generated["metadata"]["helper_pins"]["routine_backup_active.py"])
        self.assertEqual(literal(refresh, "HOST_MODULE_SHA256"), revision.sha(program["meta267_host.py"]))
        self.assertEqual(literal(refresh, "PLAN_MODULE_SHA256"), revision.sha(program["meta267_plan.py"]))
        self.assertNotIn(b"__HOST_MODULE_SHA256__", refresh)
        self.assertIn(b"/run/lock/amasi-meta-catalog-267.lock", refresh)
        self.assertNotIn(b"/run/lock/amasi-meta-catalog-267-rubyopt", refresh)

    def test_semantic_meta_change_survives_path_binding_without_further_logic_delta(self):
        program = self.built["program"]
        corrected = (ROOT / "rubyopt-compat/meta267_host.py").read_bytes()
        for name in ("environment_map", "normalized_profile", "expected_candidate_profile", "profiles_equal"):
            self.assertEqual(function(program["meta267_host.py"], name), function(corrected, name))
        meta, _, _ = maintenance(program, {"routine_backup_active.py": "a" * 64})
        reviewed = meta.REVIEWED_DUPLICATE_RUBYOPT
        self.assertEqual(meta.environment_map(["RUBYOPT=" + reviewed] * 2), {"RUBYOPT": reviewed})
        for invalid in (["RUBYOPT=" + reviewed] * 3, ["RUBYOPT=" + reviewed, "RUBYOPT=other"], ["OTHER=1", "OTHER=1"]):
            with self.assertRaises(meta.HostRejected):
                meta.environment_map(invalid)

    def parent_guard(self):
        template = b'{"active_since":0,"active_until":0,"scope":"fixture"}'
        parent = {"runtime_template_sha256": revision.sha(template)}
        raw = revision.encoded(parent)
        profile = Path(revision.ORIGINAL_PROFILE)
        files = {profile / "inactive-manifest.json": raw, profile / "runtime-template.json": template}
        previous = types.SimpleNamespace(PROFILE=profile, BUNDLE=Path(revision.PATHS["bundle"]), RELEASE=Path(revision.PATHS["release"]),
            META_SERVICE=revision.ORIGINAL_META_SERVICE, META_TIMER=revision.ORIGINAL_META_TIMER,
            host_guard=Mock(), verify_prepared=Mock())
        reads = []
        def read(path, pin=None, limit=None):
            reads.append((path, pin))
            value = files[path]
            revision.need(pin is None or revision.sha(value) == pin, "FILE_PIN_CHANGED")
            return value
        loader = Mock(return_value=previous)
        ns = isolated(self.built["program"]["activate267_host.py"], {"original_prepared_profile"},
            load=loader, read=read, parse=json.loads, canonical=lambda v: json.dumps(v, sort_keys=True, separators=(",", ":")).encode(),
            sha=revision.sha, need=revision.need, running=lambda _: False,
            ORIGINAL_PROGRAM=Path(revision.ORIGINAL_STAGE) / "program", ORIGINAL_PROFILE=profile,
            ORIGINAL_CONTROLLER_SHA256=revision.ORIGINAL_CONTROLLER["sha256"], ORIGINAL_PREPARED_SHA256=revision.sha(raw),
            BUNDLE=Path(revision.PATHS["bundle"]), RELEASE=Path(revision.PATHS["release"]))
        return ns, files, previous, loader, reads

    def test_parent_guard_authenticates_original_controller_profile_and_preserves_bytes(self):
        ns, files, previous, loader, reads = self.parent_guard()
        before = dict(files)
        manifest, template = ns["original_prepared_profile"]()
        self.assertEqual(files, before)
        loader.assert_called_once_with(Path(revision.ORIGINAL_STAGE) / "program/activate267_host.py",
                                      revision.ORIGINAL_CONTROLLER["sha256"], "original267_revision_parent")
        previous.host_guard.assert_called_once_with()
        previous.verify_prepared.assert_called_once_with(manifest)
        self.assertEqual(sum(path.name == "inactive-manifest.json" for path, _ in reads), 2)

    def test_parent_drift_and_original_maintenance_activity_fail_closed(self):
        for mutate in (
            lambda ns, files, old: files.__setitem__(Path(revision.ORIGINAL_PROFILE) / "inactive-manifest.json", b"{}"),
            lambda ns, files, old: files.__setitem__(Path(revision.ORIGINAL_PROFILE) / "runtime-template.json", b'{"changed":true}'),
            lambda ns, files, old: setattr(old, "PROFILE", Path("/different")),
            lambda ns, files, old: setattr(old.verify_prepared, "side_effect", revision.BuildRejected("PARENT_HELPER_CHANGED")),
            lambda ns, files, old: ns.__setitem__("running", lambda _: True),
        ):
            ns, files, previous, *_ = self.parent_guard()
            mutate(ns, files, previous)
            with self.assertRaises(revision.BuildRejected):
                ns["original_prepared_profile"]()

    def prepared_guard(self):
        program = self.built["program"]
        build, generated, sources, receipt, manifest, runtime = helpers(program)
        meta, maintenance_files, units = maintenance(program, generated["metadata"]["helper_pins"])
        profile, tools, program_path = (Path(revision.PATHS[key]) for key in ("profile", "tools", "program"))
        meta_tools, release = Path(revision.PATHS["meta_tools"]), Path(revision.PATHS["release"])
        template = json.dumps(dict(runtime, active_since=0, active_until=0), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        m = dict(generated["metadata"], operations_revision=revision.REVISION, parent_prepared_sha256=revision.ORIGINAL_PROFILE_SHA256,
            previous_runtime_sha256="c" * 64, old_profile_sha256="d" * 64, previous_activation_sha256="e" * 64,
            services_changed=False, runtime_proof={"active_since": runtime["active_since"]},
            maintenance={"files": {name: revision.sha(raw) for name, raw in maintenance_files.items()},
                         "units": {name: revision.sha(raw) for name, raw in units.items()}})
        parent = {"worker_manifest_sha256": m["worker_manifest_sha256"], "previous_activation_sha256": m["previous_activation_sha256"]}
        files = {profile / "inactive-manifest.json": revision.encoded(m), profile / "release-receipt.json": fixture.encoded(receipt),
                 profile / "worker-successor.json": fixture.encoded(manifest), release / "worker-successor.json": fixture.encoded(manifest),
                 release / "worker-delta.json": b"fixture-delta", profile / "runtime-template.json": template,
                 **{profile / "helpers" / name: raw for name, raw in generated["helpers"].items()},
                 **{tools / name: raw for name, raw in generated["helpers"].items()},
                 **{profile / "windows" / name: raw for name, raw in generated["windows"].items()},
                 **{program_path / "host-source" / name: raw for name, raw in sources.items()},
                 **{program_path / name: raw for name, raw in program.items()},
                 **{meta_tools / name: raw for name, raw in maintenance_files.items()},
                 **{Path("/etc/systemd/system") / name: raw for name, raw in units.items()}}
        calls = []
        def read(path, pin=None, limit=None):
            calls.append(path)
            value = files[path]
            revision.need(pin is None or revision.sha(value) == pin, "FILE_PIN_CHANGED")
            return value
        ns = isolated(program["activate267_host.py"], {"verify_prepared", "maintenance_materials"},
            original_prepared_profile=lambda: (parent, template), read=read, need=revision.need, sha=revision.sha,
            canonical=lambda v: json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(), parse=json.loads,
            runtime_encoded=lambda v: json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(),
            Path=Path, PROFILE=profile, TOOLS=tools, PROGRAM=program_path, META_TOOLS=meta_tools, RELEASE=release,
            SOURCE=revision.SOURCE, IMAGE=revision.IMAGE, RECEIPT_PIN=revision.sha(fixture.encoded(receipt)),
            OLD_CONFIG_PIN="c" * 64, OLD_MANIFEST_PIN="d" * 64, DELTA_PIN=revision.sha(b"fixture-delta"),
            ORIGINAL_PREPARED_SHA256=revision.ORIGINAL_PROFILE_SHA256, OPERATIONS_REVISION=revision.REVISION,
            HELPERS=set(generated["helpers"]), WINDOWS=set(generated["windows"]), verify_worker=Mock(),
            program_module=lambda name: build, meta_module=lambda: meta,
            MODULE_PINS=literal(program["activate267_host.py"], "MODULE_PINS"),
            META_SERVICE=revision.PATHS["meta_service"], META_TIMER=revision.PATHS["meta_timer"])
        return ns, m, files, calls

    def test_prepared_guard_recomputes_real_generated_helpers_windows_and_maintenance(self):
        ns, manifest, files, calls = self.prepared_guard()
        before = dict(files)
        self.assertEqual(ns["verify_prepared"](), manifest)
        self.assertEqual(files, before)
        for name in ("catalog_refresh267.py", "meta267_host.py", "meta267_plan.py"):
            self.assertIn(Path(revision.PATHS["meta_tools"]) / name, calls)
        self.assertIn(Path("/etc/systemd/system") / revision.PATHS["meta_timer"], calls)

    def test_self_consistent_manifest_tampering_cannot_replace_maintenance_authority(self):
        ns, manifest, files, calls = self.prepared_guard()
        path = Path(revision.PATHS["meta_tools"]) / "catalog_refresh267.py"
        files[path] = b"# replaced runner\n"
        manifest["maintenance"]["files"]["catalog_refresh267.py"] = revision.sha(files[path])
        with self.assertRaisesRegex(revision.BuildRejected, "GENERATED_MAINTENANCE_DRIFT"):
            ns["verify_prepared"](manifest)
        self.assertNotIn(path, calls)

    def test_changed_template_or_unversioned_profile_metadata_is_rejected(self):
        for mutate, code in (
            (lambda m, files: files.__setitem__(Path(revision.PATHS["profile"]) / "runtime-template.json",
                                               files[Path(revision.PATHS["profile"]) / "runtime-template.json"] + b"\n"),
             "PARENT_RUNTIME_TEMPLATE_CHANGED"),
            (lambda m, files: m.update(profile_path=revision.ORIGINAL_PROFILE), "REVISION_PARENT_BINDING_CHANGED"),
            (lambda m, files: m.update(parent_prepared_sha256="0" * 64), "REVISION_PARENT_BINDING_CHANGED"),
            (lambda m, files: m["helper_pins"].update(**{"monitor_active.py": "0" * 64}), "GENERATED_HELPER_DRIFT"),
        ):
            ns, manifest, files, _ = self.prepared_guard()
            mutate(manifest, files)
            with self.subTest(code=code), self.assertRaisesRegex(revision.BuildRejected, code):
                ns["verify_prepared"](manifest)


if __name__ == "__main__":
    unittest.main()
