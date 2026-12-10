import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


PATH = Path(__file__).with_name("prepare267_rubyopt_owner_template.py")
spec = importlib.util.spec_from_file_location("rubyopt_owner_under_test", PATH)
owner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(owner)

KEYS = ["schema", "source_sha", "ok", "activation_requested", "activation_performed",
        "provider_called", "retry_permitted", "stage", "reason_code", "prepare_passed",
        "preflight_passed", "old_records_untouched", "safe_to_resume_old_task",
        "profile_sha256", "host_transition_claimed", "partial_preparation_retained"]
CONTRACT = {"keys": KEYS, "stages": ["authenticate", "admission", "install", "prepare", "preflight", "verify"],
            "error_codes": ["PREPARE_PREFLIGHT_PASS", "BACKUP_NOT_FRESH", "HOST_REVIEW_REQUIRED"]}


def report(ok=True):
    return {"schema": owner.HOST_SCHEMA, "source_sha": owner.SOURCE, "ok": ok,
        "activation_requested": False, "activation_performed": False,
        "provider_called": False, "retry_permitted": False,
        "stage": "verify" if ok else "preflight",
        "reason_code": "PREPARE_PREFLIGHT_PASS" if ok else "BACKUP_NOT_FRESH",
        "prepare_passed": True, "preflight_passed": ok, "old_records_untouched": True,
        "safe_to_resume_old_task": True, "profile_sha256": "a" * 64,
        "host_transition_claimed": True, "partial_preparation_retained": not ok}


class OwnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.old = self.root / "old-recovery.json"
        self.old.write_bytes(b'{"immutable":true}\n')
        self.old_hash = hashlib.sha256(self.old.read_bytes()).hexdigest()
        self.assertions = 0
        def unchanged(_):
            self.assertions += 1
            if hashlib.sha256(self.old.read_bytes()).hexdigest() != self.old_hash:
                raise RuntimeError("private input must not be printed")
        original = types.SimpleNamespace(ssh_args=lambda ssh: [ssh, "amasi-ovh"],
            PACKAGE_MEMBERS={"fixed.py": {"sha256": "a" * 64, "bytes": 1}}, HOST_PIN="b" * 64)
        self.context = types.SimpleNamespace(
            dependency=types.SimpleNamespace(unchanged=unchanged),
            prior=types.SimpleNamespace(inputs=types.SimpleNamespace(owner=original, ssh="ssh.exe",
                prepare_source=b"prepare", host_source=b"preflight"), host_source=b"environment"),
            immutable=(), host=b"receiver", package=b"zip", attempt=self.root / owner.ATTEMPT_NAME)
        self.contract = patch.object(owner, "REPORT_CONTRACT", CONTRACT)
        self.contract.start()
        self.output = io.StringIO()

    def tearDown(self):
        self.contract.stop()
        self.temp.cleanup()

    def run_stub(self, code=0, value=None, error=None, action=None):
        def transfer(*args):
            if action:
                action()
            if error:
                raise error
            return code, json.dumps(report() if value is None else value).encode()
        with patch.object(owner, "bootstrap", return_value=b"fixed bootstrap"), \
                patch.object(owner, "run_bounded", side_effect=transfer) as send, \
                contextlib.redirect_stdout(self.output):
            result = owner.run_once(self.context)
        return result, send

    def test_success_is_distinct_prepare_receipt_and_does_not_claim_activation(self):
        result, send = self.run_stub()
        self.assertTrue(result["ok"])
        self.assertFalse(result["activation_requested"])
        self.assertFalse(result["activation_performed"])
        self.assertFalse(result["provider_called"])
        self.assertFalse(result["retry_permitted"])
        self.assertTrue(result["original_local_records_untouched"])
        self.assertEqual(hashlib.sha256(self.old.read_bytes()).hexdigest(), self.old_hash)
        self.assertEqual(json.loads((self.context.attempt / "result.json").read_bytes()), result)
        self.assertEqual(send.call_args.args[0][-1], "sudo -n /usr/bin/python3 -I -B -")
        self.assertEqual(send.call_args.args[1], b"fixed bootstrap")
        self.assertNotIn("--activate", " ".join(send.call_args.args[0]))

    def test_completed_or_partial_attempt_is_never_replayed(self):
        self.context.attempt.mkdir()
        marker = self.context.attempt / "begin.json"
        marker.write_bytes(b"retained")
        result, send = self.run_stub()
        send.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason_code"], "REVISION_ALREADY_ATTEMPTED")
        self.assertEqual(marker.read_bytes(), b"retained")
        self.assertFalse((self.context.attempt / "result.json").exists())

    def test_known_preflight_stop_retains_profile_and_old_records(self):
        value = report(False)
        result, _ = self.run_stub(code=1, value=value)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason_code"], "BACKUP_NOT_FRESH")
        self.assertEqual(result["host_report"], value)
        self.assertFalse(result["host_preparation_outcome_unknown"])
        self.assertTrue(result["original_local_records_untouched"])

    def test_lost_transport_is_unknown_and_cannot_be_retried(self):
        result, _ = self.run_stub(error=owner.Blocked("REVISION_TRANSPORT_TIMEOUT"))
        self.assertTrue(result["host_preparation_outcome_unknown"])
        self.assertFalse(result["ok"])
        self.assertFalse(result["activation_performed"])
        self.assertFalse(result["retry_permitted"])
        again, send = self.run_stub()
        send.assert_not_called()
        self.assertEqual(again["reason_code"], "REVISION_ALREADY_ATTEMPTED")

    def test_private_exception_is_not_in_output_or_receipt(self):
        private = "secret=must-remain-private"
        result, _ = self.run_stub(error=ValueError(private))
        self.assertTrue(result["host_preparation_outcome_unknown"])
        self.assertEqual(result["reason_code"], "REVISION_PREPARATION_REVIEW_REQUIRED")
        self.assertNotIn(private, json.dumps(result) + self.output.getvalue()
                         + (self.context.attempt / "result.json").read_text())

    def test_local_input_drift_prevents_success_even_after_host_pass(self):
        result, _ = self.run_stub(action=lambda: self.old.write_bytes(b"changed by unrelated process"))
        self.assertFalse(result["ok"])
        self.assertFalse(result["original_local_records_untouched"])
        self.assertTrue(result["host_report"]["ok"])
        self.assertFalse(result["host_preparation_outcome_unknown"])
        self.assertEqual(result["reason_code"], "ORIGINAL_INPUT_CHANGED")

    def test_local_result_write_failure_is_explicit_and_preserves_begin(self):
        original = owner.exclusive_json
        def write(path, value):
            if path.name == "result.json":
                raise OSError("disk full")
            return original(path, value)
        with patch.object(owner, "exclusive_json", side_effect=write):
            result, _ = self.run_stub()
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason_code"], "LOCAL_RECEIPT_NOT_SAVED")
        self.assertTrue((self.context.attempt / "begin.json").exists())

    def test_contradictory_or_unbounded_host_reports_are_rejected(self):
        mutations = [
            {"activation_performed": True}, {"activation_requested": True}, {"provider_called": True},
            {"retry_permitted": True}, {"schema": "other"}, {"source_sha": "0" * 40},
            {"stage": "activate"}, {"reason_code": "contains_private_value"},
            {"reason_code": "BACKUP_NOT_FRESH"}, {"ok": 1},
            {"prepare_passed": False}, {"preflight_passed": False}, {"old_records_untouched": False},
            {"safe_to_resume_old_task": False}, {"profile_sha256": None}, {"profile_sha256": "not-a-pin"},
            {"host_transition_claimed": False}, {"partial_preparation_retained": True},
            {"extra_private_data": "never-print"},
        ]
        for mutation in mutations:
            with self.subTest(mutation=mutation), self.assertRaises(owner.Blocked):
                owner.validate_report({**report(), **mutation})
        with self.assertRaises(owner.Blocked):
            owner.validate_report({**report(False), "reason_code": "PREPARE_PREFLIGHT_PASS"})

    def test_exit_mismatch_and_malformed_json_do_not_claim_host_outcome(self):
        result, _ = self.run_stub(code=1)
        self.assertFalse(result["ok"])
        self.assertTrue(result["host_preparation_outcome_unknown"])
        self.assertEqual(result["reason_code"], "REVISION_EXIT_MISMATCH")
        for raw in (b'{"ok":true,"ok":false}', b'{"v":NaN}', b'private non-JSON'):
            with self.subTest(raw=raw), self.assertRaises(owner.Blocked):
                owner.parse(raw)

    def test_exclusive_records_cannot_overwrite_or_follow_links(self):
        path = self.root / "record.json"
        owner.exclusive_json(path, {"one": 1})
        raw = path.read_bytes()
        with self.assertRaises(owner.Blocked):
            owner.exclusive_json(path, {"two": 2})
        self.assertEqual(path.read_bytes(), raw)
        link = self.root / "link.json"
        link.symlink_to(path)
        with self.assertRaises(owner.Blocked):
            owner.exclusive_json(link, {"three": 3})
        with self.assertRaises(owner.Blocked):
            owner.read_plain(link)
        hardlink = self.root / "hardlink.json"
        os.link(path, hardlink)
        with self.assertRaises(owner.Blocked):
            owner.read_plain(path)

    def test_dependency_mismatch_stops_before_loading_its_code(self):
        bad = self.root / owner.DEPENDENCY_NAME
        bad.write_bytes(b"raise RuntimeError('must never execute')")
        with patch.object(owner, "bound_host", return_value=b"host"), self.assertRaisesRegex(
                owner.Blocked, "EXACT_ENVIRONMENT_OBSERVER_REQUIRED"):
            owner.load_inputs(self.root)

    def test_bootstrap_keeps_payload_on_stdin_and_exposes_only_receiver_main(self):
        raw = owner.bootstrap(self.context)
        self.assertIn(b"module.main(PROGRAM_MEMBERS,deps,package)", raw)
        self.assertIn(b"os.umask(0o077)", raw)
        self.assertIn(b"HOST_IDENTITY_SHA256", raw)
        self.assertNotIn(b"runpy", raw)
        self.assertNotIn(b"--activate", raw)
        self.assertNotIn(b"--stage", raw)


class TransportTests(unittest.TestCase):
    def test_real_bounded_stdin_process(self):
        raw = b'{"ok":true}'
        command = [sys.executable, "-B", "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"]
        self.assertEqual(owner.run_bounded(command, raw), (0, raw))

    def test_real_oversized_output_is_rejected_without_returning_bytes(self):
        command = [sys.executable, "-B", "-c", "import sys; sys.stdout.buffer.write(b'x'*70000); sys.stdout.flush()"]
        with self.assertRaisesRegex(owner.Blocked, "REVISION_OUTPUT_LIMIT"):
            owner.run_bounded(command, b"")

    def test_real_timeout_reports_progress_and_stops_local_transport(self):
        progress = []
        command = [sys.executable, "-B", "-c", "import time; time.sleep(10)"]
        with patch.object(owner, "PROCESS_TIMEOUT", 1), patch.object(owner, "PROGRESS_INTERVAL", .1):
            with self.assertRaisesRegex(owner.Blocked, "REVISION_TRANSPORT_TIMEOUT"):
                owner.run_bounded(command, b"", progress.append)
        self.assertTrue(progress)


if __name__ == "__main__":
    unittest.main()
