"""Offline recovery admission and ordering; no SSH, live keys or task writes."""
import ast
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
import zipfile

HERE = Path(__file__).resolve().parent


def imported(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


m = imported("retention267_recovery_tested", HERE / "Recover-AMASI-267-After-Retention.py")
f = imported("retention267_recovery_fixtures", HERE / "test_continue_amasi267_owner.py")
r = imported("retention267_frozen_renewed", HERE.parent / "delivery-renewed" / m.RENEWED_NAME)
owner = f.owner
NOW = 1796916600
ATTEMPT = "a" * 32


def failed_record(context):
    with mock.patch.object(f.m, "PUBLICATION_SHA256", m.PUBLICATION_SHA256):
        begin = f.control_receipt(context, "begin", ATTEMPT)
    return {"schema": r.SCHEMA, "source_sha": m.SOURCE,
        "supplement_package_sha256": r.PACKAGE_SHA256, "publication_sha256": m.PUBLICATION_SHA256,
        "original_record_sha256": m.sha(context.original_raw),
        "purpose_attempt_sha256": m.sha(context.purpose_raw), "transfer_sha256": r.TRANSFER_SHA256,
        "attempt_id": ATTEMPT, "started_at_unix": NOW - 1000,
        "phase": "capture-prior-backup_requested", "activation_requested": False,
        "activation_performed": False, "retry_permitted": False, "host_begin": begin,
        "prepare": dict(f.original_tests.stage_value("prepare", safe=True, reason="PREPARE_PASS"),
                        image_id=owner.IMAGE, profile_sha256=m.PREPARED_SHA256),
        "capture-prior-backup": dict(f.original_tests.stage_value("capture-prior-backup", ok=False,
                        safe=True, reason="NO_SWITCH_STARTED"), image_id=owner.IMAGE,
                        failure_reason_code="BACKUP_RETENTION_CAP_REACHED", partial_state_retained=False),
        "reason_code": "NO_SWITCH_STARTED", "prior_windows_task_resumed": False,
        "activation_outcome_unknown": False}


def fixture_context():
    task = f.fixture_task(Path("old"))
    original = f.owner_failure(task)
    purpose, transfer = f.purpose_inputs(original)
    return types.SimpleNamespace(owner=owner, continuation=r, recovery_blocked=m.Blocked, original_raw=original,
                                 purpose_raw=purpose, transfer_raw=transfer)


class Admission(unittest.TestCase):
    def test_exact_frozen_dependency_matches(self):
        raw = (HERE.parent / "delivery-renewed" / m.RENEWED_NAME).read_bytes()
        self.assertEqual(m.sha(raw), m.RENEWED_SHA256)
        self.assertEqual(len(raw), m.RENEWED_BYTES)
        self.assertEqual(r.PUBLICATION_SHA256, m.PUBLICATION_SHA256)

    def test_unbound_package_refuses_before_read(self):
        with mock.patch.object(m, "PACKAGE_SHA256", "UNBUILT"), \
             mock.patch.object(m, "read_plain", side_effect=AssertionError("unapproved read")):
            with self.assertRaisesRegex(m.Blocked, "REVIEWED_RETENTION_BUILD_REQUIRED"):
                m.load_inputs(Path("not-used"))

    def test_known_failed_record_shape_and_original_binding(self):
        context = fixture_context()
        value = failed_record(context)
        raw = json.dumps(value, sort_keys=True).encode()
        with mock.patch.object(m, "FAILED_SHA256", m.sha(raw)), mock.patch.object(m.time, "time", return_value=NOW):
            self.assertEqual(m.validate_failed_record(context, raw), value)
            with self.assertRaisesRegex(m.Blocked, "OBSERVED_STOPPED_RECORD_CHANGED"):
                m.validate_failed_record(context, raw + b" ")

    def test_later_phase_unknown_flags_extra_fields_and_changed_proof_rejected(self):
        context = fixture_context()
        changes = [lambda v: v.update(phase="activation_requested"),
                   lambda v: v.update(activation_outcome_unknown=True),
                   lambda v: v.update(activation_performed=0),
                   lambda v: v.update(started_at_unix=True),
                   lambda v: v.update(unexpected="field"),
                   lambda v: v.update(original_record_sha256="0" * 64),
                   lambda v: v["prepare"].update(profile_sha256="0" * 64),
                   lambda v: v["capture-prior-backup"].update(failure_reason_code="OTHER_FAILURE"),
                   lambda v: v["capture-prior-backup"].update(partial_state_retained=True),
                   lambda v: v["host_begin"].update(ok=False)]
        for change in changes:
            value = failed_record(context); change(value)
            raw = json.dumps(value, sort_keys=True).encode()
            with self.subTest(change=change), mock.patch.object(m, "FAILED_SHA256", m.sha(raw)), \
                 mock.patch.object(m.time, "time", return_value=NOW):
                with self.assertRaises((m.Blocked, r.Blocked, owner.Blocked)):
                    m.validate_failed_record(context, raw)

    def test_exact_package_inventory_and_tamper(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / m.PACKAGE_NAME
            files = {m.WINDOWS_MODULE: b"# windows fixture\n", m.HOST_MODULE: b"# host fixture\n"}
            with zipfile.ZipFile(path, "w") as z:
                for name, raw in files.items(): z.writestr(name, raw)
            raw = path.read_bytes()
            with mock.patch.multiple(m, PACKAGE_SHA256=m.sha(raw), PACKAGE_BYTES=len(raw),
                                     PACKAGE_MEMBERS={n: m.sha(v) for n, v in files.items()}):
                loaded, observed = m.load_recovery_package(path)
                self.assertEqual(loaded, files); self.assertEqual(observed, raw)
                path.write_bytes(raw + b"tamper")
                with self.assertRaisesRegex(m.Blocked, "RECOVERY_PACKAGE_HASH_MISMATCH"):
                    m.load_recovery_package(path)


class Sequence(unittest.TestCase):
    def run_case(self, folder, outcome="success", *, preexisting=False):
        parent = folder / "parent"; parent.mkdir()
        old, new = parent / "old", parent / "new"
        original_task = f.fixture_task(old)
        context = fixture_context()
        context.original_raw = f.owner_failure(original_task)
        context.purpose_raw, context.transfer_raw = f.purpose_inputs(context.original_raw)
        failed = failed_record(context)
        failed_raw = json.dumps(failed, sort_keys=True).encode()
        paths = {name: parent / name for name in ("original.json", "purpose.json", "failed.json")}
        paths["original.json"].write_bytes(context.original_raw)
        paths["purpose.json"].write_bytes(context.purpose_raw)
        paths["failed.json"].write_bytes(failed_raw)
        attempt = parent / m.RECORD_NAME
        if preexisting: attempt.write_bytes(b"prior recovery retained")
        context.original_task = original_task
        context.failed_record = failed; context.failed_raw = failed_raw
        context.attempt_path = attempt
        context.immutable = r.ImmutableInputs([(paths["original.json"], context.original_raw),
            (paths["purpose.json"], context.purpose_raw), (paths["failed.json"], failed_raw)])
        context.powershell = "not-a-real-shell"; context.ssh = "not-real-ssh"
        context.publication = f.fresh_publication(NOW - 21601 if outcome == "expired" else NOW)
        current = copy.deepcopy(original_task)
        calls, phases = [], []
        windows = dict(f.original_tests.stage_value("windows-bundle", safe=True),
            profile_sha256="a" * 64,
            files={n: base64.b64encode(("# " + n + "\n").encode()).decode() for n in owner.WINDOWS_PINS},
            windows_pins={n: m.sha(("# " + n + "\n").encode()) for n in owner.WINDOWS_PINS})
        def event(name):
            calls.append(name)
            if attempt.exists() and not preexisting:
                phases.append(json.loads(attempt.read_bytes())["phase"])
            self.assertEqual(paths["original.json"].read_bytes(), context.original_raw)
            if outcome != "failed_record_changed":
                self.assertEqual(paths["failed.json"].read_bytes(), failed_raw)
        def remote(operation, payload):
            event("retention:" + operation)
            self.assertEqual(operation, "admit")
            if outcome == "admission_unknown": raise m.Blocked("RETENTION_TRANSPORT_UNKNOWN_NO_RETRY")
            return {"schema": "amasi267_prepared_retention_admission_v1", "ok": True}
        context.remote_retention = remote
        def archival(_context, record, save):
            nonlocal current
            event("archive")
            record["archival_evidence"] = "synthetic"; save(record)
            if outcome in {"archive_unknown", "local_archive_unknown"}:
                record["retention_receipt"] = {"retention_completed": False,
                    "original_task_restored": True,
                    "host_archive_outcome_unknown": outcome == "archive_unknown",
                    "local_archive_outcome_unknown": outcome == "local_archive_unknown"}
                save(record)
                raise m.Blocked("RETENTION_TRANSPORT_UNKNOWN_NO_RETRY")
            if outcome == "failed_record_changed": paths["failed.json"].write_bytes(b"changed by concurrent process")
            if outcome == "task_not_restored": current = f.fixture_task(old, False)
            return {"schema": "amasi267_retention_windows_receipt_v1", "ok": True,
                "retention_completed": outcome != "archive_incomplete", "original_task_restored": True,
                "host_archive_outcome_unknown": outcome == "archive_false_success",
                "local_archive_outcome_unknown": False,
                "activation_performed": False, "retry_permitted": False}
        context.archival = types.SimpleNamespace(archive_for_recovery=archival)
        def task(_powershell, operation, prior=None):
            nonlocal current
            event("task:" + operation)
            if operation == "disable": current = f.fixture_task(old, False)
            elif operation == "switch": current = f.fixture_task(new, False)
            elif operation == "enable":
                current = f.fixture_task(new if current["working_directory"] == str(new) else old, True)
            return copy.deepcopy(current)
        def stage(_ssh, name):
            event("host:" + name)
            self.assertNotEqual(name, "prepare")
            if name == "capture-prior-backup" and outcome == "capture_failed":
                return dict(f.original_tests.stage_value(name, ok=False, safe=True, reason="NO_SWITCH_STARTED"),
                            failure_reason_code="BACKUP_RETENTION_CAP_REACHED")
            if name == "windows-bundle": return copy.deepcopy(windows)
            if name == "finalize":
                value = f.original_tests.finalized_fixture()
                if outcome == "bank_missing": value["loaded_runtime"]["bank_entries"] = 33
                return value
            return f.original_tests.stage_value(name, safe=True)
        def control(_context, operation, attempt_id):
            event("control:" + operation)
            self.assertEqual(attempt_id, ATTEMPT)
            self.assertNotEqual(operation, "begin")
            if outcome == operation + "_unknown": raise r.Blocked("HOST_CONTROL_CONNECTION_UNKNOWN_NO_RETRY")
            mode = outcome if operation == "activate" and outcome in {"pregate", "postgate", "rollback"} else "success"
            value = f.control_receipt(context, operation, attempt_id, outcome=mode)
            return r.validate_control(context, value, operation, attempt_id)
        def export(_python, directory, pins, scope):
            kind = "old" if directory == old else "new"
            event("export:" + kind)
            if kind == "new" and outcome == "new_export_failed":
                raise owner.Blocked("OFFHOST_BACKUP_EXPORT_REVIEW_REQUIRED")
            return {"snapshot_id": "synthetic", "remote_export_acknowledged": True}
        def install(*_): event("install")
        with mock.patch.object(m, "FAILED_SHA256", m.sha(failed_raw)), \
             mock.patch.object(m.time, "time", return_value=NOW), \
             mock.patch.object(f.m, "PUBLICATION_SHA256", m.PUBLICATION_SHA256), \
             mock.patch.multiple(owner, WINDOWS_PARENT=parent, OLD_WINDOWS=old, NEW_WINDOWS=new), \
             mock.patch.object(owner, "task_operation", side_effect=task), \
             mock.patch.object(owner, "host_stage", side_effect=stage), \
             mock.patch.object(r, "remote_control", side_effect=control), \
             mock.patch.object(owner, "export_backup", side_effect=export), \
             mock.patch.object(owner, "install_windows_sources", side_effect=install), \
             mock.patch.object(r, "load_inputs", side_effect=AssertionError("old admission")), \
             mock.patch.object(r, "execute_continuation", side_effect=AssertionError("old execution")), \
             mock.patch.object(owner, "download_asset", side_effect=AssertionError("download")), \
             mock.patch.object(owner, "transfer", side_effect=AssertionError("transfer")), \
             contextlib.redirect_stdout(io.StringIO()):
            report = m.execute_recovery(context)
            first_raw = attempt.read_bytes() if attempt.exists() else None
            second = m.execute_recovery(context) if outcome.endswith("unknown") else None
        return types.SimpleNamespace(report=report, second=second, calls=calls, phases=phases,
            raw=attempt.read_bytes() if attempt.exists() else None, first_raw=first_raw,
            record=json.loads(attempt.read_bytes()) if attempt.exists() and not preexisting else None,
            original_unchanged=paths["original.json"].read_bytes() == context.original_raw,
            failed_unchanged=paths["failed.json"].read_bytes() == failed_raw, current=current)

    def test_success_keeps_original_tail_and_old_records(self):
        with tempfile.TemporaryDirectory() as td: result = self.run_case(Path(td))
        self.assertTrue(result.report["ok"], result.report)
        major = [x for x in result.calls if x != "task:inspect"]
        self.assertEqual(major, ["retention:admit", "archive", "host:capture-prior-backup", "export:old",
            "host:windows-bundle", "host:preflight", "control:pair", "task:disable", "control:activate",
            "control:mounted", "install", "task:switch", "export:new", "host:finalize", "task:enable"])
        self.assertTrue(result.original_unchanged and result.failed_unchanged)
        self.assertTrue(result.report["knowledge34_loaded"])
        self.assertFalse(result.report["handset_verified"])
        self.assertEqual(result.record["phase"], "complete")

    def test_existing_recovery_record_never_overwritten(self):
        with tempfile.TemporaryDirectory() as td: result = self.run_case(Path(td), preexisting=True)
        self.assertEqual(result.report["reason_code"], "RECOVERY_ATTEMPT_EXISTS_NO_RETRY")
        self.assertEqual(result.raw, b"prior recovery retained")
        self.assertEqual(result.calls, [])

    def test_expired_publication_stops_before_attempt_or_remote(self):
        with tempfile.TemporaryDirectory() as td: result = self.run_case(Path(td), "expired")
        self.assertFalse(result.report["ok"])
        self.assertIsNone(result.raw)
        self.assertEqual(result.calls, [])

    def test_archive_or_capture_failure_cannot_disable_or_activate(self):
        for outcome in ("archive_incomplete", "archive_false_success", "task_not_restored", "capture_failed", "failed_record_changed"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as td:
                result = self.run_case(Path(td), outcome)
            self.assertFalse(result.report["ok"])
            self.assertNotIn("task:disable", result.calls)
            self.assertNotIn("control:activate", result.calls)
            self.assertFalse(result.report["activation_requested"])

    def test_unknown_outcomes_are_retained_and_never_retried(self):
        for outcome in ("admission_unknown", "archive_unknown", "pair_unknown", "activate_unknown", "mounted_unknown"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as td:
                result = self.run_case(Path(td), outcome)
            self.assertFalse(result.report["ok"])
            self.assertEqual(result.second["reason_code"], "RECOVERY_ATTEMPT_EXISTS_NO_RETRY")
            self.assertEqual(result.raw, result.first_raw)
            self.assertEqual(result.calls.count("control:activate"), 1 if outcome in ("activate_unknown", "mounted_unknown") else 0)
            self.assertFalse(result.report["retry_permitted"])
            if outcome == "activate_unknown":
                self.assertTrue(result.report["activation_outcome_unknown"])
                self.assertEqual(result.current["state"], "Disabled")

    def test_new_export_or_bank_proof_failure_never_enables_successor(self):
        for outcome in ("new_export_failed", "bank_missing"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as td:
                result = self.run_case(Path(td), outcome)
            self.assertFalse(result.report["ok"])
            self.assertNotIn("task:enable", result.calls)
            self.assertTrue(result.report["activation_performed"])
            self.assertEqual(result.current["state"], "Disabled")

    def test_retention_outcome_is_reported_separately_from_activation(self):
        for outcome, host_unknown, local_unknown in (("archive_unknown", True, False),
                ("local_archive_unknown", False, True), ("capture_failed", False, False)):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as td:
                result = self.run_case(Path(td), outcome)
            self.assertFalse(result.report["activation_requested"])
            self.assertFalse(result.report["activation_outcome_unknown"])
            self.assertEqual(result.report["retention_completed"], outcome == "capture_failed")
            self.assertTrue(result.report["original_task_restored"])
            self.assertEqual(result.report["host_archive_outcome_unknown"], host_unknown)
            self.assertEqual(result.report["local_archive_outcome_unknown"], local_unknown)
            if outcome.endswith("unknown"):
                self.assertEqual(result.report["reason_code"], "RETENTION_TRANSPORT_UNKNOWN_NO_RETRY")
                self.assertEqual(result.second["reason_code"], "RECOVERY_ATTEMPT_EXISTS_NO_RETRY")

    def test_only_original_controller_verified_rollback_restores_old_task(self):
        for outcome, expected in (("rollback", True), ("pregate", False), ("postgate", False)):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as td:
                result = self.run_case(Path(td), outcome)
            self.assertFalse(result.report["ok"])
            self.assertEqual(result.report["prior_windows_task_resumed"], expected)
            self.assertEqual("task:enable" in result.calls, expected)


class HostControl(unittest.TestCase):
    def test_embedded_control_is_prepared_frontier_not_old_begin_or_activation(self):
        ast.parse(m.HOST_CONTROL)
        self.assertIn("controller.old_profile();controller.verify_prepared()", m.HOST_CONTROL)
        self.assertIn("pair.Journal(publication,PUBLICATION_SHA,ORIGINAL_SHA,ATTEMPT_ID,pair.BASE_FILES)", m.HOST_CONTROL)
        self.assertIn("pair.rebound", m.HOST_CONTROL)
        for forbidden in ("pair.begin(", "frontier.admit(", "controller.main(", "os.O_CREAT", "os.unlink", "rmtree"):
            self.assertNotIn(forbidden, m.HOST_CONTROL)


if __name__ == "__main__":
    unittest.main()
