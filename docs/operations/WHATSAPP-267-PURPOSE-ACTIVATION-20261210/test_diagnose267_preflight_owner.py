"""Offline admission, immutable-record and bounded diagnostic transport tests."""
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


m = imported("tested267_preflight_owner", HERE / "Diagnose-AMASI-267-Preflight.py")
owner = imported("frozen267_preflight_owner_fixture", HERE / m.OWNER_NAME)
CONTRACT = {"stages": ["program_authentication", "host_guard", "diagnostic_guard"],
    "omitted_checks": ["inert_container_rehearsal", "activation"],
    "error_codes": ["uncategorized_exception", "environment_duplicate_or_invalid"],
    "exception_classes": ["Exception", "FileNotFoundError", "HostRejected"],
    "frame_modules": ["activate267_host.py", "meta267_host.py"]}


def report(ok=False):
    rows = [{"stage": "program_authentication", "ok": True, "error_code": None,
             "exception_class": None, "frames": []},
            {"stage": "host_guard", "ok": ok,
             "error_code": None if ok else "uncategorized_exception",
             "exception_class": None if ok else "FileNotFoundError",
             "frames": [] if ok else [{"module": "activate267_host.py", "function": "read", "line": 128}]}]
    return {"schema": m.SCHEMA, "source_sha": m.SOURCE, "read_only": True,
            "activation_performed": False, "provider_called": False, "record_untouched": True,
            "ok": ok, "checks": rows, "omitted_checks": CONTRACT["omitted_checks"][:]}


def fixture_record(original=b"original", continuation=b"continuation", purpose=b"purpose"):
    return {"schema": "amasi267_retention_recovery_owner_v1", "source_sha": m.SOURCE,
        "phase": "preflight_requested", "reason_code": "NO_SWITCH_STARTED",
        "recovery_package_sha256": m.RECOVERY_PACKAGE_SHA256,
        "original_record_sha256": m.sha(original), "failed_record_sha256": m.sha(continuation),
        "purpose_attempt_sha256": m.sha(purpose), "activation_requested": False,
        "activation_performed": False, "activation_outcome_unknown": False, "retry_permitted": False,
        "preflight": {"schema": "amasi-267-owner-stage-v1", "source_sha": m.SOURCE,
            "image_id": m.IMAGE, "stage": "preflight", "ok": False,
            "reason_code": "NO_SWITCH_STARTED", "failure_reason_code": "STAGE_REJECTED_REVIEW_PRIVATE_STATE",
            "safe_to_resume_old_task": True, "activation_performed": False, "partial_state_retained": False},
        "retention_receipt": {"schema": "amasi267_retention_windows_receipt_v1", "ok": True,
            "retention_completed": True, "original_task_restored": True,
            "activation_performed": False, "retry_permitted": False,
            "host_archive_outcome_unknown": False, "local_archive_outcome_unknown": False}}


def encoded(value):
    return json.dumps(value, sort_keys=True).encode()


class Admission(unittest.TestCase):
    def test_original_owner_is_exact_and_template_fails_before_read(self):
        raw = (HERE / m.OWNER_NAME).read_bytes()
        self.assertEqual(m.load_owner(raw, HERE / m.OWNER_NAME).PACKAGE_SHA256, m.PACKAGE_SHA256)
        with self.assertRaisesRegex(m.Blocked, "EXACT_ORIGINAL_OWNER_REQUIRED"):
            m.load_owner(raw + b" ", HERE / m.OWNER_NAME)
        with mock.patch.object(m, "read_plain", side_effect=AssertionError("unbound read")):
            with self.assertRaisesRegex(m.Blocked, "REVIEWED_DIAGNOSTIC_BUILD_REQUIRED"):
                m.load_inputs(Path("unused"))

    def test_bound_embedded_sources_and_exact_contract(self):
        host = b"def main(members, prepare):\n return 0\n"
        prepare = (HERE / "diagnose267_prepare_host.py").read_bytes()
        with mock.patch.multiple(m, HOST_SHA256=m.sha(host), HOST_BYTES=len(host),
                HOST_B64=base64.b64encode(host).decode(), PREPARE_B64=base64.b64encode(prepare).decode(),
                REPORT_CONTRACT=CONTRACT):
            self.assertEqual(m.bound_sources(), (host, prepare))
            with mock.patch.object(m, "HOST_B64", base64.b64encode(host + b"# altered").decode()):
                with self.assertRaisesRegex(m.Blocked, "DIAGNOSTIC_HOST_SOURCE_CHANGED"):
                    m.bound_sources()
            with mock.patch.object(m, "PREPARE_B64", base64.b64encode(prepare + b"# altered").decode()):
                with self.assertRaisesRegex(m.Blocked, "DIAGNOSTIC_PREPARE_SOURCE_CHANGED"):
                    m.bound_sources()

    def test_exact_failed_record_and_no_clock_gate(self):
        value = fixture_record(); value["started_at_unix"] = 1
        raw = encoded(value)
        with mock.patch.multiple(m, RECOVERY_SHA256=m.sha(raw), CONTINUATION_SHA256=m.sha(b"continuation")):
            self.assertEqual(m.validate_record(value, raw), value)
            with self.assertRaisesRegex(m.Blocked, "EXACT_STOPPED_RECOVERY_REQUIRED"):
                m.validate_record(value, raw + b" ")

    def test_unsafe_or_different_failure_record_rejected(self):
        changes = [lambda v: v.update(phase="activation_requested"),
            lambda v: v.update(activation_outcome_unknown=True),
            lambda v: v.update(activation_performed=0),
            lambda v: v.update(host_archive_outcome_unknown=True),
            lambda v: v["preflight"].update(failure_reason_code="BACKUP_RETENTION_CAP_REACHED"),
            lambda v: v["preflight"].update(safe_to_resume_old_task=False),
            lambda v: v["preflight"].update(partial_state_retained=True),
            lambda v: v["preflight"].update(image_id="different"),
            lambda v: v["retention_receipt"].update(retention_completed=False),
            lambda v: v["retention_receipt"].update(original_task_restored=False),
            lambda v: v["retention_receipt"].update(local_archive_outcome_unknown=True)]
        for change in changes:
            value = fixture_record(); change(value); raw = encoded(value)
            with self.subTest(change=change), mock.patch.multiple(m,
                    RECOVERY_SHA256=m.sha(raw), CONTINUATION_SHA256=m.sha(b"continuation")):
                with self.assertRaises(m.Blocked):
                    m.validate_record(value, raw)

    def test_load_admits_existing_record_and_binds_every_original_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); local = root / "local"
            parent = local / "AMASI/OVH-Setup/chatwoot-migration"; parent.mkdir(parents=True)
            downloads = root / "downloads"; downloads.mkdir()
            for name in (m.OWNER_NAME, m.PACKAGE_NAME):
                (downloads / name).write_bytes((HERE / name).read_bytes())
            raw_records = {m.ORIGINAL_NAME: b"original", m.CONTINUATION_NAME: b"continuation", m.PURPOSE_NAME: b"purpose"}
            raw = encoded(fixture_record())
            for name, content in dict(raw_records, **{m.RECOVERY_NAME: raw}).items():
                (parent / name).write_bytes(content)
            frozen = {p: p.read_bytes() for p in parent.iterdir()}
            with mock.patch.multiple(m, RECOVERY_SHA256=m.sha(raw), CONTINUATION_SHA256=m.sha(b"continuation")), \
                 mock.patch.object(m, "bound_sources", return_value=(b"# host", b"# prepare")), \
                 mock.patch.object(m, "load_owner", return_value=owner), \
                 mock.patch.object(owner, "WINDOWS_PARENT", parent), \
                 mock.patch.object(owner, "executable", return_value="fixture-ssh"), \
                 mock.patch.object(owner, "main", side_effect=AssertionError("activation entry point")), \
                 mock.patch.object(owner, "host_stage", side_effect=AssertionError("mutating stage")), \
                 mock.patch.dict(m.os.environ, {"LOCALAPPDATA": str(local)}):
                context = m.load_inputs(downloads)
                self.assertEqual(context.ssh, "fixture-ssh")
                context.immutable.unchanged()
                self.assertEqual({p: p.read_bytes() for p in parent.iterdir()}, frozen)
                (parent / m.PURPOSE_NAME).write_bytes(b"changed")
                with self.assertRaisesRegex(m.Blocked, "DIAGNOSTIC_INPUT_CHANGED"):
                    context.immutable.unchanged()
                with self.assertRaisesRegex(m.Blocked, "REFERENCED_PRIVATE_RECORD_CHANGED"):
                    m.load_inputs(downloads)

    def test_symbolic_and_hardlinked_inputs_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); source = root / "source"; source.write_bytes(b"fixture")
            link = root / "link"; link.symlink_to(source)
            with self.assertRaisesRegex(m.Blocked, "UNSAFE_DIAGNOSTIC_INPUT"):
                m.read_plain(link)
            hard = root / "hard"; hard.hardlink_to(source)
            with self.assertRaisesRegex(m.Blocked, "UNSAFE_DIAGNOSTIC_INPUT"):
                m.read_plain(hard)


class Results(unittest.TestCase):
    def test_report_is_sanitized_and_does_not_claim_omitted_checks(self):
        with mock.patch.object(m, "REPORT_CONTRACT", CONTRACT):
            self.assertEqual(m.validate_report(report(False)), report(False))
            self.assertEqual(m.validate_report(report(True)), report(True))
            changes = [lambda v: v.update(secret="private"),
                lambda v: v.update(activation_performed=True),
                lambda v: v.update(provider_called=True),
                lambda v: v.update(omitted_checks=[]),
                lambda v: v.update(ok=True),
                lambda v: v["checks"][1].update(error_code="unreviewed_private_value"),
                lambda v: v["checks"][1].update(exception_class="unreviewed_class"),
                lambda v: v["checks"][1]["frames"][0].update(module="/private/path.py"),
                lambda v: v["checks"][1]["frames"][0].update(function="secret value"),
                lambda v: v["checks"].pop(0),
                lambda v: v["checks"].reverse()]
            for change in changes:
                value = report(False); change(value)
                with self.subTest(change=change), self.assertRaises(m.Blocked):
                    m.validate_report(value)
            incomplete = report(True); incomplete["checks"].pop()
            with self.assertRaisesRegex(m.Blocked, "DIAGNOSTIC_RESULT_CONTRADICTION"):
                m.validate_report(incomplete)

    def test_failed_check_is_collected_once_without_activation_calls(self):
        immutable = mock.Mock()
        context = types.SimpleNamespace(owner=owner, ssh="fixture-ssh", immutable=immutable)
        with mock.patch.object(m, "REPORT_CONTRACT", CONTRACT), \
             mock.patch.object(m, "bootstrap", return_value=b"authenticated diagnostic"), \
             mock.patch.object(m, "run_bounded", return_value=(1, encoded(report(False)))) as transport, \
             mock.patch.object(owner, "host_stage", side_effect=AssertionError("mutating stage")), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(m.collect(context), report(False))
        self.assertEqual(immutable.unchanged.call_count, 2)
        transport.assert_called_once_with(owner.ssh_args("fixture-ssh") + ["sudo -n /usr/bin/python3 -I -B -"],
                                          b"authenticated diagnostic")

    def test_trailing_diagnostic_guard_preserves_partial_sanitized_report(self):
        value = report(True)
        value["ok"] = False
        value["checks"] = value["checks"][:1] + [{"stage": "diagnostic_guard", "ok": False,
            "error_code": "uncategorized_exception", "exception_class": "Exception", "frames": []}]
        with mock.patch.object(m, "REPORT_CONTRACT", CONTRACT):
            self.assertEqual(m.validate_report(value), value)
            singleton = copy.deepcopy(value); singleton["checks"] = singleton["checks"][1:]
            self.assertEqual(m.validate_report(singleton), singleton)
            value["checks"].reverse()
            with self.assertRaisesRegex(m.Blocked, "DIAGNOSTIC_STAGE_ORDER_REJECTED"):
                m.validate_report(value)

    def test_changed_record_and_transport_failure_do_not_retry(self):
        for changed in (True, False):
            immutable = mock.Mock()
            if changed: immutable.unchanged.side_effect = [None, m.Blocked("DIAGNOSTIC_INPUT_CHANGED")]
            context = types.SimpleNamespace(owner=owner, ssh="fixture-ssh", immutable=immutable)
            with self.subTest(changed=changed), mock.patch.object(m, "bootstrap", return_value=b"diagnostic"), \
                 mock.patch.object(m, "run_bounded", side_effect=m.Blocked("DIAGNOSTIC_TRANSPORT_UNAVAILABLE")) as transport, \
                 contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(m.Blocked, "DIAGNOSTIC_INPUT_CHANGED" if changed else "DIAGNOSTIC_TRANSPORT_UNAVAILABLE"):
                    m.collect(context)
                transport.assert_called_once()
                self.assertEqual(immutable.unchanged.call_count, 2)

    def test_main_returns_success_for_collected_failed_check(self):
        output = io.StringIO()
        with mock.patch.object(m, "os", types.SimpleNamespace(name="nt")), \
             mock.patch.object(m, "load_inputs", return_value=object()), \
             mock.patch.object(m, "collect", return_value=report(False)), contextlib.redirect_stdout(output):
            self.assertEqual(m.main(["--diagnose-preflight"]), 0)
        self.assertEqual(json.loads(output.getvalue()), report(False))

    def test_bounded_transport_kills_oversized_output(self):
        class Process:
            def __init__(self):
                self.stdin = io.BytesIO(); self.stdout = io.BytesIO(b"x" * (m.MAX_OUTPUT + 1))
                self.returncode = None; self.killed = False
            def kill(self): self.killed = True; self.returncode = -9
            def poll(self): return self.returncode
            def wait(self): return self.returncode
        process = Process()
        with mock.patch.object(m.subprocess, "Popen", return_value=process) as popen:
            with self.assertRaisesRegex(m.Blocked, "DIAGNOSTIC_OUTPUT_LIMIT"):
                m.run_bounded(["fixture-ssh"], b"fixture")
        self.assertTrue(process.killed)
        self.assertTrue(process.stdout.closed)
        popen.assert_called_once()


if __name__ == "__main__":
    unittest.main()
