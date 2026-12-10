"""Offline state/receipt contracts for the unbound rubyopt activation owner.

Fixtures are test inputs only. No reviewed publication proof is synthesized or
written for delivery. No host, SSH, scheduled task or external request runs.
"""
import base64
import contextlib
import copy
import datetime as dt
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import Mock, patch

import test_activate_amasi_267_owner as original_fixture
import resume267_rubyopt_host as host


ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("rubyopt_continuation_owner_under_test", ROOT / "Continue-AMASI-267-Rubyopt.py")
owner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(owner)
original = original_fixture.m
REPORT_CONTRACT = {"host_reason_codes": sorted(host.REASONS),
    "pair_reason_codes": ["JOURNAL_STARTED", "LIVE_PAIRS_VERIFIED", "MOUNTED_PAIRS_VERIFIED", "PAIR_PROOF_EXPIRED"],
    "pair_schema": "amasi267_live_pair_operation_v1"}


def task(directory, enabled=True):
    arguments = '-X utf8 -B "' + str(directory / "export_active_backup.py").replace("/", "\\") + '"'
    value = original_fixture.task(enabled="true" if enabled else "false", argument=arguments)
    value["xml"] = value["xml"].replace("C:\\Old", str(directory))
    value["working_directory"] = str(directory)
    return value


def stage(operation, *, active=False, ok=True, safe=False):
    return dict(original_fixture.stage_value(operation, ok=ok, active=active, safe=safe,
        reason="PASS" if ok else "NO_SWITCH_STARTED"), image_id=owner.IMAGE)


def pair_proof(binding, operation):
    reasons = {"begin": "JOURNAL_STARTED", "pair": "LIVE_PAIRS_VERIFIED", "mounted": "MOUNTED_PAIRS_VERIFIED"}
    return {"schema": REPORT_CONTRACT["pair_schema"], "operation": operation, "source_sha": owner.SOURCE,
        "attempt_id": binding["attempt_id"], "publication_sha256": binding["publication_sha256"],
        "original_record_sha256": binding["original_record_sha256"], "ok": True, "reason_code": reasons[operation],
        "private_journal_bound": True, "journal_created": operation == "begin", "mezan_network_called": operation == "pair",
        "http_requests_attempted": 5 if operation == "pair" else 0, "checks_passed": {"begin": 0, "pair": 5, "mounted": 1}[operation],
        "purpose_pairing_verified": operation != "begin", "purpose_credentials_unchanged": True,
        "loaded_credentials_verified": operation == "mounted", "business_writes_performed": False,
        "security_bookkeeping_may_have_occurred": operation == "pair", "retry_permitted": False,
        "started_at_unix": int(time.time()), "completed_at_unix": int(time.time())}


class OwnerContinuationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.old_file = self.root / "retained-prior-record.json"
        self.old_file.write_bytes(b'{"fixture":"unchanged prior receipt"}\n')
        self.old_raw = self.old_file.read_bytes()
        self.old = self.root / "old-windows"
        self.old.mkdir()
        self.target = self.root / owner.WINDOWS_NAME
        self.files = {name: b"# source-only fixture; no action\n" for name in original.WINDOWS_PINS}
        self.pins = {name: owner.sha(raw) for name, raw in self.files.items()}
        for name, raw in self.files.items():
            (self.old / name).write_bytes(raw)
        self.original_task = task(self.old)
        self.current_task = copy.deepcopy(self.original_task)
        self.events = []
        self.disable_error = None
        self.host_error = None
        self.host_mutation = None
        self.activation_report = None
        self.exports = []
        self.original_ops = types.SimpleNamespace(
            Blocked=original.Blocked, HOST_PIN=original.HOST_PIN, WINDOWS_PARENT=self.root,
            OLD_WINDOWS=self.old, NEW_WINDOWS=self.root / "unversioned", WINDOWS_PINS=self.pins,
            task_operation=self.task_operation, task_enabled=original.task_enabled,
            task_equivalent=original.task_equivalent, exporter_action=original.exporter_action,
            validate_stage=original.validate_stage, validate_windows_bundle=original.validate_windows_bundle,
            final_proof=original.final_proof, pinned_file=original.pinned_file,
            export_backup=self.export_backup, command=self.switch_command,
            ssh_args=lambda ssh: [ssh, "fixture-host"])
        observed = dt.datetime.fromtimestamp(time.time() - 20, dt.timezone.utc).isoformat()
        binding = {"schema": owner.BINDING_SCHEMA, "source_sha": owner.SOURCE, "revision": owner.REVISION,
            "attempt_id": "a" * 32, "profile_sha256": owner.PROFILE_SHA256,
            "controller_sha256": owner.CONTROLLER_SHA256, "revision_package_sha256": owner.REVISION_PACKAGE_SHA256,
            "publication_sha256": "b" * 64, "prepare_begin_sha256": "c" * 64,
            "prepare_result_sha256": owner.PREPARE_RESULT_SHA256, "original_record_sha256": "d" * 64,
            "failed_continuation_sha256": owner.FAILED_SHA256, "recovery_record_sha256": owner.RECOVERY_SHA256,
            "purpose_attempt_sha256": "e" * 64}
        self.context = types.SimpleNamespace(owner=self.original_ops,
            preparer=types.SimpleNamespace(unchanged=lambda _: None), prepared_inputs=None,
            host=b"# source-only fixture\n", input_sources={"fixture.py": b"# input\n"},
            contract={"publication_verified_at": observed, "owner_capability_observed_at": observed},
            binding=binding, powershell="fixture-powershell", ssh="fixture-ssh", immutable=((self.old_file, owner.sha(self.old_raw)),),
            original_task=self.original_task, target=self.target, attempt=self.root / owner.ATTEMPT_NAME,
            begin_pin=None, state_pin=None)
        self.report_patch = patch.object(owner, "REPORT_CONTRACT", REPORT_CONTRACT)
        self.target_patch = patch.object(owner, "WINDOWS_TARGET", str(self.target))
        self.report_patch.start()
        self.target_patch.start()

    def tearDown(self):
        self.target_patch.stop()
        self.report_patch.stop()
        self.temporary.cleanup()

    def task_operation(self, _powershell, mode, prior=None):
        self.events.append("task:" + mode)
        if mode == "inspect":
            return copy.deepcopy(self.current_task)
        self.assertEqual(prior, self.current_task)
        if mode == "disable":
            self.current_task = task(self.old, False)
            if self.disable_error is not None:
                raise self.disable_error
        elif mode == "enable":
            self.current_task = task(Path(self.current_task["working_directory"]), True)
        else:
            self.fail("The original unversioned switch must not be called")
        return copy.deepcopy(self.current_task)

    def switch_command(self, argv, **kwargs):
        self.events.append("task:versioned-switch")
        script = base64.b64decode(argv[-1]).decode("utf-16le")
        self.assertIn("chatwoot-v2-267-e478f145-rubyopt-v1", script)
        self.assertIn("Get-FileHash -LiteralPath", script)
        self.assertNotIn("Enable-ScheduledTask", script)
        self.assertNotIn("Register-ScheduledTask", script)
        self.current_task = task(self.target, False)
        return owner.encoded(self.current_task)

    def export_backup(self, python, directory, pins, scope):
        self.events.append("export:new" if directory == self.target else "export:old")
        self.exports.append((directory, dict(pins), scope))
        return {"snapshot_id": "fixture-private-reference", "cipher_bytes": 10,
                "cipher_sha256": "f" * 64, "remote_export_acknowledged": True}

    def host_report(self, operation):
        value = host.result(operation, self.context.binding)
        value.update(binding_sha256=owner.sha(owner.canonical(self.context.binding)),
            ok=True, reason_code="HOST_OPERATION_PASS", old_records_untouched=True)
        if operation in {"begin", "pair", "mounted"}:
            value["proof"] = pair_proof(self.context.binding, operation)
            value["journal_created"] = operation == "begin"
        elif operation == "safe-old":
            value["safe_to_resume_old_task"] = True
        else:
            data = stage(operation, safe=operation not in {"activate", "finalize"}, active=operation in {"activate", "finalize"})
            if operation == "windows-bundle":
                data.update(profile_sha256=owner.PROFILE_SHA256, windows_pins=self.pins,
                    files={name: base64.b64encode(raw).decode() for name, raw in self.files.items()})
            elif operation == "activate":
                data.update(backup_capture_verified=True, backup_scope="chatwoot-active-v2-267-owner-test")
            elif operation == "finalize":
                data = original_fixture.finalized_fixture()
            value.update(controller_invoked=True, controller_result=data, controller_exit=0,
                safe_to_resume_old_task=data["safe_to_resume_old_task"],
                activation_may_have_started=operation == "activate", gate_completed=operation in {"activate", "finalize"})
        return value

    def remote(self, context, operation):
        self.events.append("host:" + operation)
        owner.unchanged(context)
        if self.host_error is not None and operation == self.host_error[0]:
            raise self.host_error[1]
        value = copy.deepcopy(self.activation_report) if operation == "activate" and self.activation_report is not None else self.host_report(operation)
        value = owner.validate_host(context, owner.parse(owner.encoded(value)), operation)
        if self.host_mutation is not None:
            self.host_mutation(operation)
        return value

    def run_owner(self):
        with patch.object(owner, "remote", side_effect=self.remote), contextlib.redirect_stdout(io.StringIO()):
            return owner.execute(self.context)

    def test_success_order_uses_versioned_export_and_saves_separate_complete_records(self):
        result = self.run_owner()
        self.assertTrue(result["ok"])
        self.assertTrue(result["activation_performed"])
        self.assertFalse(result["activation_outcome_unknown"])
        self.assertFalse(result["windows_task_outcome_unknown"])
        self.assertTrue(result["original_local_records_untouched"])
        self.assertFalse(result["retry_permitted"])
        self.assertFalse(result["handset_verified"])
        relevant = [item for item in self.events if item != "task:inspect"]
        self.assertEqual(relevant, ["host:begin", "host:capture-prior-backup", "export:old", "host:windows-bundle",
            "host:preflight", "host:pair", "task:disable", "host:activate", "host:mounted",
            "task:versioned-switch", "export:new", "host:finalize", "task:enable"])
        self.assertEqual(self.old_file.read_bytes(), self.old_raw)
        self.assertEqual({path.name for path in self.context.attempt.iterdir()}, {"begin.json", "state.json", "result.json"})
        self.assertEqual(owner.parse((self.context.attempt / "result.json").read_bytes()), result)
        self.assertEqual(owner.parse((self.context.attempt / "state.json").read_bytes())["phase"], "complete")
        self.assertEqual({path.name for path in self.target.iterdir()}, set(self.files))
        self.assertEqual(self.current_task, task(self.target, True))
        self.assertEqual(self.exports[-1][0], self.target)
        self.assertEqual(self.exports[-1][2], "chatwoot-active-v2-267-owner-test")

    def test_lost_activation_response_retains_unknown_and_never_enables_old_task(self):
        self.host_error = ("activate", owner.Blocked("HOST_TRANSPORT_TIMEOUT_UNKNOWN"))
        result = self.run_owner()
        self.assertFalse(result["ok"])
        self.assertTrue(result["activation_requested"])
        self.assertTrue(result["activation_outcome_unknown"])
        self.assertFalse(result["prior_windows_task_resumed"])
        self.assertNotIn("task:enable", self.events)
        self.assertNotIn("host:safe-old", self.events)
        self.assertNotIn("host:mounted", self.events)
        self.assertEqual(self.current_task["state"], "Disabled")
        prior = (self.context.attempt / "result.json").read_bytes()
        self.events.clear()
        again = self.run_owner()
        self.assertEqual(again["reason_code"], "ACTIVATION_ATTEMPT_EXISTS_NO_RETRY")
        self.assertFalse(self.events)
        self.assertEqual((self.context.attempt / "result.json").read_bytes(), prior)

    def test_known_activation_survives_local_input_drift_without_old_resume(self):
        self.host_mutation = lambda operation: self.old_file.write_bytes(b"unrelated modification") if operation == "activate" else None
        result = self.run_owner()
        self.assertFalse(result["ok"])
        self.assertTrue(result["activation_performed"])
        self.assertFalse(result["activation_outcome_unknown"])
        self.assertFalse(result["original_local_records_untouched"])
        self.assertNotIn("task:enable", self.events)
        self.assertNotIn("host:safe-old", self.events)

    def test_disable_lost_response_is_reconciled_only_with_safe_old_host_proof(self):
        self.disable_error = original.Blocked("WINDOWS_TASK_OPERATION_BLOCKED")
        result = self.run_owner()
        self.assertFalse(result["ok"])
        self.assertFalse(result["activation_requested"])
        self.assertFalse(result["activation_outcome_unknown"])
        self.assertFalse(result["windows_task_outcome_unknown"])
        self.assertTrue(result["prior_windows_task_resumed"])
        self.assertNotIn("host:activate", self.events)
        self.assertLess(self.events.index("host:safe-old"), self.events.index("task:enable"))
        self.assertEqual(self.current_task, self.original_task)
        saved = owner.parse((self.context.attempt / "state.json").read_bytes())
        self.assertTrue(saved["prior_task_restore_requested"])

    def test_unverified_old_state_blocks_task_restore_after_disable_ambiguity(self):
        self.disable_error = original.Blocked("WINDOWS_TASK_OPERATION_BLOCKED")
        self.host_error = ("safe-old", owner.Blocked("HOST_TRANSPORT_FAILED_UNKNOWN"))
        result = self.run_owner()
        self.assertFalse(result["prior_windows_task_resumed"])
        self.assertTrue(result["windows_task_outcome_unknown"])
        self.assertNotIn("task:enable", self.events)

    def test_known_prestart_controller_failure_may_restore_only_verified_original_action(self):
        value = self.host_report("activate")
        value.update(ok=False, reason_code="HOST_OPERATION_REVIEW_REQUIRED", controller_exit=1,
                     safe_to_resume_old_task=True)
        value["controller_result"] = stage("activate", ok=False, safe=True)
        self.activation_report = value
        result = self.run_owner()
        self.assertFalse(result["ok"])
        self.assertTrue(result["activation_requested"])
        self.assertFalse(result["activation_performed"])
        self.assertFalse(result["activation_outcome_unknown"])
        self.assertTrue(result["prior_windows_task_resumed"])
        self.assertEqual(self.current_task, self.original_task)

    def test_post_activation_mounted_failure_keeps_known_activation_and_disabled_task(self):
        self.host_error = ("mounted", owner.Blocked("HOST_TRANSPORT_FAILED_UNKNOWN"))
        result = self.run_owner()
        self.assertTrue(result["activation_performed"])
        self.assertFalse(result["activation_outcome_unknown"])
        self.assertFalse(result["ok"])
        self.assertNotIn("task:enable", self.events)
        self.assertNotIn("host:finalize", self.events)

    def test_final_completion_checkpoint_failure_cannot_report_success(self):
        checkpoint = owner.checkpoint
        failed = []
        def fail_once(context, record):
            if record["phase"] == "complete" and not failed:
                failed.append(True)
                raise owner.Blocked("OWNER_RECORD_WRITE_FAILED")
            return checkpoint(context, record)
        with patch.object(owner, "checkpoint", side_effect=fail_once):
            result = self.run_owner()
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason_code"], "OWNER_RECORD_WRITE_FAILED")
        self.assertTrue(result["activation_performed"])
        self.assertFalse(result["activation_outcome_unknown"])
        self.assertEqual(self.current_task, task(self.target, True))
        self.assertEqual(owner.parse((self.context.attempt / "result.json").read_bytes())["ok"], False)

    def test_serialized_host_finalize_receipt_passes_owner_gate_and_real_final_proof(self):
        report = host.result("finalize", self.context.binding)
        controller = types.SimpleNamespace(perform_stage=lambda operation: original_fixture.finalized_fixture())
        self.assertTrue(host.dispatch_stage(types.SimpleNamespace(controller=controller), "finalize", report))
        report.update(binding_sha256=owner.sha(owner.canonical(self.context.binding)), ok=True,
            reason_code="HOST_OPERATION_PASS", gate_completed=True, old_records_untouched=True)
        output = io.StringIO()
        with patch.object(host, "execute", return_value=report), contextlib.redirect_stdout(output):
            self.assertEqual(host.main("finalize", self.context.binding, {}), 0)
        value = owner.validate_host(self.context, owner.parse(output.getvalue()), "finalize")
        self.assertTrue(value["gate_completed"])
        self.assertFalse(value["activation_may_have_started"])
        self.assertFalse(value["activation_outcome_unknown"])
        self.assertTrue(original.final_proof(value["controller_result"])["knowledge34_loaded"])

    def test_finalize_and_activation_contradictions_are_rejected(self):
        for operation, change in (
            ("finalize", {"gate_completed": False}),
            ("finalize", {"activation_may_have_started": True}),
            ("preflight", {"gate_completed": True}),
            ("activate", {"activation_outcome_unknown": True}),
            ("activate", {"safe_to_resume_old_task": True}),
            ("activate", {"binding_sha256": "0" * 64}),
            ("pair", {"controller_invoked": True}),
            ("mounted", {"extra_private_key": "must not escape"}),
        ):
            value = self.host_report(operation)
            value.update(change)
            with self.subTest(operation=operation, change=change), self.assertRaises(owner.Blocked):
                owner.validate_host(self.context, value, operation)

    def test_template_is_unbound_before_any_admission_file_read_or_effect(self):
        with patch.object(owner, "read_plain") as read, self.assertRaisesRegex(owner.Blocked, "REVIEWED_CONTINUATION_BUILD_REQUIRED"):
            owner.load_inputs(self.root)
        read.assert_not_called()
        self.assertFalse(self.context.attempt.exists())
        self.assertFalse(self.target.exists())

    def test_bootstrap_is_stdin_only_and_invokes_only_reviewed_host_api(self):
        raw = owner.bootstrap(self.context, "activate")
        self.assertIn(b"module.main(OPERATION,BINDING,sources)", raw)
        self.assertIn(b"os.umask(0o077)", raw)
        self.assertNotIn(b"controller.main", raw)
        self.assertNotIn(b"runpy", raw)
        with patch.object(owner, "run_bounded", return_value=(0, owner.encoded(self.host_report("begin")))) as run:
            value = owner.remote(self.context, "begin")
        self.assertTrue(value["ok"])
        argv = run.call_args.args[0]
        self.assertEqual(argv[-1], "sudo -n /usr/bin/python3 -I -B -")
        self.assertNotIn("-c ", " ".join(argv))

    def test_versioned_install_never_overwrites_partial_target_or_existing_original(self):
        before = {path.name: path.read_bytes() for path in self.old.iterdir()}
        owner.install_windows_sources(self.context, self.files, self.pins)
        self.assertEqual({path.name: path.read_bytes() for path in self.old.iterdir()}, before)
        first = {path.name: path.read_bytes() for path in self.target.iterdir()}
        with self.assertRaisesRegex(owner.Blocked, "VERSIONED_WINDOWS_TARGET_EXISTS_OR_CHANGED"):
            owner.install_windows_sources(self.context, self.files, self.pins)
        self.assertEqual({path.name: path.read_bytes() for path in self.target.iterdir()}, first)
        self.assertFalse(self.original_ops.NEW_WINDOWS.exists())


class AdmissionAndTransportTests(unittest.TestCase):
    def test_unexpected_execution_escape_is_unknown_not_a_false_admission_receipt(self):
        output = io.StringIO()
        with patch.object(owner.os, "name", "nt"), patch.object(owner, "Path"), \
                patch.object(owner, "load_inputs", return_value=object()) as load, \
                patch.object(owner, "execute", side_effect=RuntimeError("private transport detail")) as execute, \
                contextlib.redirect_stdout(output):
            self.assertEqual(owner.main(["--continue-reviewed-rubyopt-release"]), 2)
        load.assert_called_once()
        execute.assert_called_once()
        self.assertEqual(output.getvalue(), "AMASI267_RUBYOPT_ACTIVATION_OUTCOME_UNKNOWN_NO_RETRY\n")
        self.assertNotIn("activation_performed", output.getvalue())
        self.assertNotIn("private transport detail", output.getvalue())

    def test_actual_success_record_readback_hash_and_begin_binding_are_required(self):
        path = ROOT.parent / "delivery-rubyopt/Prepare-AMASI-267-Rubyopt-Revision.py"
        spec = importlib.util.spec_from_file_location("frozen_preparer_read_only", path)
        preparer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(preparer)
        report = json.loads((ROOT / "ACTUAL-RUBYOPT-267-PREPARE-PASS.json").read_bytes())
        raw = owner.encoded(report)
        self.assertEqual(owner.sha(raw), owner.PREPARE_RESULT_SHA256)
        begin = {"schema": preparer.SCHEMA, "source_sha": owner.SOURCE, "phase": "prepare_preflight_requested",
            "owner_revision": owner.REVISION, "package_sha256": owner.REVISION_PACKAGE_SHA256,
            "host_sha256": owner.PREPARE_HOST_SHA256, "manifest_sha256": owner.REVISION_MANIFEST_SHA256,
            "started_at_unix": int(time.time()) - 1, "activation_requested": False, "activation_performed": False,
            "retry_permitted": False}
        context = types.SimpleNamespace(attempt=Path(owner.PREPARE_ATTEMPT_NAME))
        self.assertEqual(owner.validate_prepare(preparer, context, owner.encoded(begin), raw), report)
        for changed_begin, changed_result in ((owner.encoded(begin), raw + b"\n"),
            (owner.encoded(dict(begin, package_sha256="0" * 64)), raw),
            (owner.encoded(dict(begin, activation_requested=True)), raw),
            (owner.encoded(dict(begin, started_at_unix=int(time.time()) + 100)), raw)):
            with self.assertRaises(owner.Blocked):
                owner.validate_prepare(preparer, context, changed_begin, changed_result)

    def test_publication_expiry_and_future_dates_are_not_reset(self):
        now = time.time()
        stamp = lambda seconds: dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat()
        valid = {"publication_verified_at": stamp(now - 100), "owner_capability_observed_at": stamp(now - 50)}
        owner.publication_freshness(valid)
        for changed in ({**valid, "publication_verified_at": stamp(now - 21601)},
                        {**valid, "owner_capability_observed_at": stamp(now + 30)},
                        {**valid, "publication_verified_at": "2026-12-10T00:00:00"}):
            with self.assertRaises(owner.Blocked):
                owner.publication_freshness(changed)

    def test_exclusive_plain_records_reject_replacement_symlink_and_hardlink(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "record.json"
            owner.exclusive_json(path, {"fixture": True})
            before = path.read_bytes()
            with self.assertRaises(owner.Blocked):
                owner.exclusive_json(path, {"replacement": True})
            self.assertEqual(path.read_bytes(), before)
            link = path.with_name("link.json")
            link.symlink_to(path)
            with self.assertRaises(owner.Blocked):
                owner.read_plain(link)
            os.link(path, path.with_name("hardlink.json"))
            with self.assertRaises(owner.Blocked):
                owner.read_plain(path)

    def test_bounded_transport_accepts_only_small_complete_stdout(self):
        argv = [sys.executable, "-B", "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"]
        self.assertEqual(owner.run_bounded(argv, b"fixture", 5), (0, b"fixture"))
        argv = [sys.executable, "-B", "-c", "import sys; sys.stdout.write('x'*10000)"]
        with patch.object(owner, "MAX_OUTPUT", 100), self.assertRaisesRegex(owner.Blocked, "HOST_OUTPUT_LIMIT"):
            owner.run_bounded(argv, b"", 5)


if __name__ == "__main__":
    unittest.main()
