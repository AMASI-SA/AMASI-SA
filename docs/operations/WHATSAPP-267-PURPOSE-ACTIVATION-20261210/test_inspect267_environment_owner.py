"""Offline companion-owner admission, dependency and sanitized shape tests."""
import base64
import contextlib
import copy
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent


def imported(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


m = imported("tested267_environment_owner", HERE / "Inspect-AMASI-267-Environment.py")
DEPENDENCY = HERE.parent / "delivery-preflight" / m.DEPENDENCY_NAME
prior, DEPENDENCY_RAW = m.load_dependency(DEPENDENCY)
PREFLIGHT_RAW, PREPARE_RAW = prior.bound_sources()
owner = prior.load_owner((HERE / prior.OWNER_NAME).read_bytes(), HERE / prior.OWNER_NAME)
CONTRACT = {"stages": ["authentication", "environment_shapes", "stability", "diagnostic_guard"],
    "subjects": ["rails", "sidekiq", "old_image", "new_image", "active_env_file"],
    "role_subjects": ["rails", "sidekiq"],
    "shape_fields": ["entry_count", "scanned_entry_count", "duplicate_group_count", "is_list",
        "entry_count_truncated", "strict_parser_accepts", "first_rejection_index", "first_rejection_category"],
    "shape_count_fields": ["entry_count", "scanned_entry_count", "duplicate_group_count"],
    "first_rejection_categories": ["none", "not_list", "empty_list", "too_many_entries", "duplicate_name"],
    "provenance_labels": ["RUBYOPT", "MEZAN_META_CATALOG_READ", "MEZAN_META_CATALOG_SEND",
        "MEZAN_NATIVE_CART_INTAKE", "MEZAN_NATIVE_CART_CATALOG_ID", "other_redacted"],
    "provenance_count_fields": ["group_count", "matching_file_count", "matching_image_count"],
    "provenance_bool_fields": ["reviewed_override_present", "all_values_explained_by_reviewed_inputs",
        "matches_reviewed_file_then_override_sequence"],
    "error_codes": ["uncategorized_exception", "frontier_changed"],
    "exception_classes": ["Exception", "FileNotFoundError"],
    "frame_modules": ["inspect267_environment_host.py", "activate267_host.py"]}


def shape(rejected=False):
    return {"entry_count": 2, "scanned_entry_count": 2, "duplicate_group_count": 1 if rejected else 0,
        "is_list": True, "entry_count_truncated": False, "strict_parser_accepts": not rejected,
        "first_rejection_index": 1 if rejected else None,
        "first_rejection_category": "duplicate_name" if rejected else "none"}


def result(ok=True):
    checks = [{"stage": stage, "ok": True, "error_code": None, "exception_class": None, "frames": []}
              for stage in CONTRACT["stages"][:-1]]
    observations = [{"subject": subject, "shape": shape(subject == "rails")} for subject in CONTRACT["subjects"]]
    provenance = [{"subject": role, "groups": [{"label": label,
        **{name: 1 if label == "RUBYOPT" else 0 for name in CONTRACT["provenance_count_fields"]},
        **{name: label == "RUBYOPT" for name in CONTRACT["provenance_bool_fields"]}}
        for label in CONTRACT["provenance_labels"]]} for role in CONTRACT["role_subjects"]]
    if not ok:
        checks = checks[:1] + [{"stage": "diagnostic_guard", "ok": False,
            "error_code": "uncategorized_exception", "exception_class": "Exception", "frames": []}]
        observations, provenance = [], []
    return {"schema": m.SCHEMA, "source_sha": m.SOURCE, "ok": ok, "read_only": True,
        "activation_performed": False, "provider_called": False, "record_untouched": True,
        "checks": checks, "observations": observations, "provenance": provenance}


def fixture_context():
    return types.SimpleNamespace(prior=prior, dependency=mock.Mock(), host_source=b"# shape source\n",
        inputs=types.SimpleNamespace(owner=owner, ssh="fixture-ssh", immutable=mock.Mock(),
            host_source=PREFLIGHT_RAW, prepare_source=PREPARE_RAW))


class Admission(unittest.TestCase):
    def test_exact_downloaded_dependency_import_has_no_entrypoint_execution(self):
        with mock.patch("subprocess.Popen", side_effect=AssertionError("unexpected process")):
            loaded, raw = m.load_dependency(DEPENDENCY)
        self.assertEqual(m.sha(raw), m.DEPENDENCY_SHA256)
        self.assertEqual(len(raw), m.DEPENDENCY_BYTES)
        self.assertNotEqual(loaded.__name__, "__main__")
        self.assertEqual(loaded.bound_sources(), (PREFLIGHT_RAW, PREPARE_RAW))

    def test_unbuilt_template_stops_before_dependency_read(self):
        with mock.patch.object(m, "load_dependency", side_effect=AssertionError("unbound read")):
            with self.assertRaisesRegex(m.Blocked, "REVIEWED_ENVIRONMENT_BUILD_REQUIRED"):
                m.load_inputs(Path("unused"))

    def test_changed_or_linked_dependency_refused_before_loading(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); path = root / m.DEPENDENCY_NAME
            path.write_bytes(DEPENDENCY_RAW[:-1] + b" ")
            with self.assertRaisesRegex(m.Blocked, "EXACT_PREFLIGHT_DIAGNOSTIC_REQUIRED"):
                m.load_dependency(path)
            path.write_bytes(DEPENDENCY_RAW)
            link = root / "linked.py"; link.symlink_to(path)
            with self.assertRaisesRegex(m.Blocked, "ENVIRONMENT_DEPENDENCY_PATH_REJECTED"):
                m.load_dependency(link)

    def test_host_binding_and_contract_cannot_change_silently(self):
        host = b"def main(members, preflight, prepare):\n return 0\n"
        with mock.patch.multiple(m, HOST_B64=base64.b64encode(host).decode(), HOST_SHA256=m.sha(host),
                HOST_BYTES=len(host), REPORT_CONTRACT=CONTRACT):
            self.assertEqual(m.bound_host(), host)
            with mock.patch.object(m, "HOST_B64", base64.b64encode(host + b"# altered").decode()):
                with self.assertRaisesRegex(m.Blocked, "ENVIRONMENT_HOST_SOURCE_CHANGED"):
                    m.bound_host()
            with mock.patch.object(m, "REPORT_CONTRACT", {}):
                with self.assertRaisesRegex(m.Blocked, "ENVIRONMENT_REPORT_CONTRACT_UNBOUND"):
                    m.bound_host()

    def test_existing_readonly_admission_is_reused_without_old_entrypoints(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary); path = folder / m.DEPENDENCY_NAME; path.write_bytes(DEPENDENCY_RAW)
            context = fixture_context()
            with mock.patch.object(m, "bound_host", return_value=context.host_source), \
                 mock.patch.object(m, "load_dependency", return_value=(prior, DEPENDENCY_RAW)), \
                 mock.patch.object(prior, "load_inputs", return_value=context.inputs) as admitted, \
                 mock.patch.object(prior, "main", side_effect=AssertionError("old main")), \
                 mock.patch.object(prior, "collect", side_effect=AssertionError("old collection")), \
                 mock.patch.object(owner, "host_stage", side_effect=AssertionError("activation stage")):
                loaded = m.load_inputs(folder)
                admitted.assert_called_once_with(folder)
                loaded.dependency.unchanged()
                self.assertEqual(path.read_bytes(), DEPENDENCY_RAW)
                path.write_bytes(DEPENDENCY_RAW + b" ")
                with self.assertRaisesRegex(m.Blocked, "DIAGNOSTIC_INPUT_CHANGED"):
                    m.unchanged(loaded)

    def test_failed_prior_admission_does_not_start_transport(self):
        with mock.patch.object(m, "bound_host", return_value=b"# source"), \
             mock.patch.object(m, "load_dependency", return_value=(prior, DEPENDENCY_RAW)), \
             mock.patch.object(prior, "load_inputs", side_effect=prior.Blocked("EXACT_STOPPED_RECOVERY_REQUIRED")), \
             mock.patch.object(prior, "run_bounded", side_effect=AssertionError("unexpected transport")):
            with self.assertRaisesRegex(m.Blocked, "EXACT_STOPPED_RECOVERY_REQUIRED"):
                m.load_inputs(Path("unused"))


class Reports(unittest.TestCase):
    def test_actual_host_shape_and_provenance_contract_roundtrip(self):
        host = imported("environment267_actual_shape_contract", HERE / "inspect267_environment_host.py")
        contract = {"stages": list(host.STAGES) + ["diagnostic_guard"], "subjects": list(host.SUBJECTS),
            "role_subjects": list(host.ROLE_SUBJECTS), "shape_fields": sorted(host.SHAPE_FIELDS),
            "shape_count_fields": sorted(host.SHAPE_COUNT_FIELDS),
            "first_rejection_categories": list(host.FIRST_REJECTION_CATEGORIES),
            "provenance_labels": list(host.PROVENANCE_LABELS),
            "provenance_count_fields": sorted(host.PROVENANCE_COUNT_FIELDS),
            "provenance_bool_fields": list(host.PROVENANCE_BOOL_FIELDS),
            "error_codes": sorted(host.ERROR_CODES), "exception_classes": sorted(host.EXCEPTION_CLASSES),
            "frame_modules": sorted(host.FRAME_MODULES)}
        override = host.REVIEWED_RUBYOPT
        values = {"rails": ["RUBYOPT=", "RUBYOPT=" + override], "sidekiq": ["RUBYOPT=" + override],
            "old_image": ["LANG=C.UTF-8"], "new_image": ["LANG=C.UTF-8"], "active_env_file": ["RUBYOPT="]}
        value = host.base_result()
        value.update(ok=True, checks=[dict(stage=stage, ok=True, error_code=None, exception_class=None, frames=[])
            for stage in host.STAGES], observations=[dict(subject=s, shape=host.classify(values[s])) for s in host.SUBJECTS],
            provenance=[dict(subject=s, groups=host.provenance(values[s], values["old_image"],
                values["new_image"], {"RUBYOPT": ""})) for s in host.ROLE_SUBJECTS])
        with mock.patch.object(m, "REPORT_CONTRACT", contract):
            self.assertEqual(m.validate_report(value), value)
        self.assertFalse(value["observations"][0]["shape"]["original_parser_accepts"])
        self.assertTrue(value["provenance"][0]["groups"][0]["matches_reviewed_file_then_override_sequence"])
        self.assertFalse(value["provenance"][1]["groups"][0]["matches_reviewed_file_then_override_sequence"])

    def test_collection_can_succeed_while_original_parser_rejects(self):
        with mock.patch.object(m, "REPORT_CONTRACT", CONTRACT):
            observed = m.validate_report(result(True))
            self.assertTrue(observed["ok"])
            self.assertFalse(observed["observations"][0]["shape"]["strict_parser_accepts"])
            self.assertTrue(observed["provenance"][0]["groups"][0]["matches_reviewed_file_then_override_sequence"])
            self.assertEqual(m.validate_report(result(False)), result(False))

    def test_arbitrary_values_names_hashes_and_unsafe_claims_are_rejected(self):
        changes = [lambda v: v.update(raw_env=["SECRET=value"]),
            lambda v: v.update(activation_performed=True),
            lambda v: v.update(provider_called=True),
            lambda v: v["observations"][0]["shape"].update(secret_value="private"),
            lambda v: v["observations"][0]["shape"].update(entry_count=True),
            lambda v: v["observations"][0]["shape"].update(entry_count=2049),
            lambda v: v["observations"][0]["shape"].update(first_rejection_index=2048),
            lambda v: v["observations"][0]["shape"].update(first_rejection_category="private key"),
            lambda v: v["observations"].reverse(),
            lambda v: v["provenance"][0]["groups"][0].update(label="SECRET_KEY_BASE"),
            lambda v: v["provenance"][0]["groups"][0].update(value_sha256="a" * 64),
            lambda v: v["provenance"][0]["groups"][1].update(reviewed_override_present=True),
            lambda v: v["provenance"][0]["groups"].pop(),
            lambda v: v["checks"].pop(0)]
        with mock.patch.object(m, "REPORT_CONTRACT", CONTRACT):
            for change in changes:
                value = result(True); change(value)
                with self.subTest(change=change), self.assertRaises(m.Blocked):
                    m.validate_report(value)

    def test_failed_collection_keeps_only_fixed_error_metadata(self):
        with mock.patch.object(m, "REPORT_CONTRACT", CONTRACT):
            value = result(False)
            value["checks"][-1]["frames"] = [{"module": "activate267_host.py", "function": "read", "line": 128}]
            self.assertEqual(m.validate_report(value), value)
            value["checks"][-1]["error_code"] = "PRIVATE_ERROR_TEXT"
            with self.assertRaisesRegex(m.Blocked, "ENVIRONMENT_ERROR_METADATA_REJECTED"):
                m.validate_report(value)

    def test_single_transport_preserves_dependency_and_private_records(self):
        for complete in (True, False):
            context = fixture_context()
            with self.subTest(complete=complete), mock.patch.object(m, "REPORT_CONTRACT", CONTRACT), \
                 mock.patch.object(m, "bootstrap", return_value=b"reviewed bootstrap"), \
                 mock.patch.object(prior, "run_bounded", return_value=(0 if complete else 1, json.dumps(result(complete)).encode())) as transport, \
                 mock.patch.object(prior, "main", side_effect=AssertionError("old main")), \
                 mock.patch.object(prior, "collect", side_effect=AssertionError("old collection")), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(m.collect(context), result(complete))
                transport.assert_called_once_with(owner.ssh_args("fixture-ssh") + ["sudo -n /usr/bin/python3 -I -B -"],
                                                  b"reviewed bootstrap")
                self.assertEqual(context.dependency.unchanged.call_count, 2)
                self.assertEqual(context.inputs.immutable.unchanged.call_count, 2)

    def test_dependency_change_after_transport_is_not_reported_as_success(self):
        context = fixture_context()
        context.dependency.unchanged.side_effect = [None, prior.Blocked("DIAGNOSTIC_INPUT_CHANGED")]
        output = io.StringIO()
        with mock.patch.object(m, "bootstrap", return_value=b"reviewed bootstrap"), \
             mock.patch.object(prior, "run_bounded", return_value=(0, json.dumps(result()).encode())) as transport, \
             contextlib.redirect_stdout(output):
            with self.assertRaisesRegex(m.Blocked, "DIAGNOSTIC_INPUT_CHANGED"):
                m.collect(context)
        transport.assert_called_once()
        self.assertNotIn("COLLECTED", output.getvalue())

    def test_main_returns_zero_for_valid_collected_problem_report(self):
        output = io.StringIO()
        with mock.patch.object(m, "os", types.SimpleNamespace(name="nt")), \
             mock.patch.object(m, "load_inputs", return_value=object()), \
             mock.patch.object(m, "collect", return_value=result(True)), contextlib.redirect_stdout(output):
            self.assertEqual(m.main(["--inspect-environment"]), 0)
        self.assertEqual(json.loads(output.getvalue()), result(True))


if __name__ == "__main__":
    unittest.main()
