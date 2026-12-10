"""Offline transport boundaries only: no SSH, live host, or owner execution."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import signal
import struct
import sys
import tempfile
import time
import types
import unittest

ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("probe267_transport", ROOT / "Inspect-AMASI-267-Backup-Transport.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class TransportBoundaries(unittest.TestCase):
    def command(self, source):
        return [sys.executable, "-I", "-B", "-c", source]

    def test_binary_payload_roundtrip_and_clean_exit(self):
        payload = bytes(range(256)) * 4096
        result = probe.exchange(self.command("import sys;sys.stdout.buffer.write(sys.stdin.buffer.read())"),
                                payload, len(payload), timeout=3)
        self.assertTrue(probe.exchange_ok(result))
        self.assertEqual(result["stdout"], payload)
        self.assertEqual(result["stderr"], b"")

    def test_stalled_child_is_stopped_at_short_deadline(self):
        started = time.monotonic()
        result = probe.exchange(self.command("import time;time.sleep(30)"), b"", 1024, timeout=0.2)
        self.assertTrue(result["timed_out"])
        self.assertIsNotNone(result["exit_code"])
        self.assertLess(time.monotonic() - started, 3)
        self.assertFalse(probe.exchange_ok(result))

    def test_stdout_and_stderr_floods_are_bounded(self):
        for stream, maximum in (("stdout", 1024), ("stderr", probe.MAX_STDERR)):
            with self.subTest(stream=stream):
                code = "import sys;sys." + stream + ".buffer.write(b'x' * 1048576)"
                result = probe.exchange(self.command(code), b"", 1024, timeout=3)
                self.assertTrue(result["output_limit_exceeded"])
                self.assertLessEqual(len(result[stream]), maximum + 1)
                self.assertFalse(probe.exchange_ok(result))

    @unittest.skipIf(os.name == "nt", "POSIX-only inherited-handle fixture; no Windows runtime claim")
    def test_inherited_pipe_does_not_force_cross_thread_close(self):
        code = ("import subprocess,sys;child=subprocess.Popen([sys.executable,'-I','-B','-c',"
                "'import time;time.sleep(30)']);print(child.pid,flush=True)")
        result = probe.exchange(self.command(code), b"", 1024, timeout=0.2)
        child_pid = int(result["stdout"].strip())
        try:
            self.assertTrue(result["timed_out"])
            self.assertTrue(result["incomplete_cleanup"])
            self.assertLess(result["seconds"], 4)
            self.assertFalse(probe.exchange_ok(result))
        finally:
            # Only the child created by this test fixture; no live SSH exists.
            os.kill(child_pid, signal.SIGTERM)

    def test_private_stderr_is_reduced_to_fixed_categories(self):
        raw = b"private-user@private-host: Permission denied (publickey). PRIVATE_VALUE_123"
        result = probe.exchange(self.command("import sys;sys.stderr.buffer.write(" + repr(raw) + ");sys.exit(255)"),
                                b"", 1024, timeout=3)
        public = probe.public_exchange(result)
        self.assertEqual(public["stderr_category"], "SSH_AUTH_REJECTED")
        self.assertNotIn("PRIVATE_VALUE", json.dumps(public))
        self.assertFalse(probe.exchange_ok(result))

    def test_exact_binary_frame_passes_and_tamper_or_trailing_data_fails(self):
        payload = bytes(range(256)) * 4096
        request = {"operation": "sample", "nonce": "b" * 32, "cipher_bytes": len(payload)}
        header = {"schema": "amasi267_backup_transport_host_v1", "operation": "sample", "nonce": request["nonce"],
                  "identity_token": "a" * 64, "sample_bytes": len(payload),
                  "sample_sha256": hashlib.sha256(payload).hexdigest()}
        raw_header = json.dumps(header).encode()
        frame = struct.pack("!I", len(raw_header)) + raw_header + payload
        self.assertEqual(probe.verify_sample(frame, request, header), len(payload))
        for bad in (frame + b"extra", frame[:-1], frame[:-1] + b"changed", b"banner" + frame,
                    frame[:-1] + bytes([frame[-1] ^ 1])):
            with self.subTest(length=len(bad)), self.assertRaises(probe.Blocked):
                probe.verify_sample(bad, request, header)


class OwnerRecordBoundaries(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        binding = {"attempt_id": "1" * 32, "source_sha": probe.SOURCE, "profile_sha256": probe.PROFILE}
        binding_digest = hashlib.sha256(json.dumps(binding, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        common = {"schema": probe.SCHEMA, "source_sha": probe.SOURCE}
        flags = {name: False for name in ("activation_requested", "activation_performed", "activation_outcome_unknown", "retry_permitted")}
        capture = {"schema": "amasi267_rubyopt_continuation_host_v1", "operation": "capture-prior-backup",
                   "source_sha": probe.SOURCE, "profile_sha256": probe.PROFILE, "attempt_id": binding["attempt_id"],
                   "binding_sha256": binding_digest, "ok": True, "controller_result": {"backup_capture_verified": True,
                   "snapshot_id": "cw-v2open-20261210T190000Z-0123456789ab", "cipher_bytes": 107220139, "cipher_sha256": "2" * 64}}
        self.rows = {"begin": dict(common, binding=binding, binding_sha256=binding_digest),
                     "state": dict(common, **flags, binding=binding, phase="prior_offhost_export_requested", **{"capture-prior-backup": capture}),
                     "result": dict(common, **flags, ok=False, reason_code="OFFHOST_BACKUP_EXPORT_REVIEW_REQUIRED",
                                    profile_sha256=probe.PROFILE, original_local_records_untouched=True)}
        self.write()

    def tearDown(self):
        self.temp.cleanup()

    def write(self):
        for name, row in self.rows.items():
            (self.root / (name + ".json")).write_text(json.dumps(row))

    def test_stopped_records_are_read_without_changes(self):
        before = {path.name: path.read_bytes() for path in self.root.iterdir()}
        capture, records = probe.admit(self.root)
        self.assertEqual(capture["cipher_bytes"], 107220139)
        self.assertEqual(len(records), 3)
        self.assertEqual(before, {path.name: path.read_bytes() for path in self.root.iterdir()})

    def test_activation_or_retry_and_wrong_capture_bindings_are_rejected(self):
        for key in ("activation_requested", "activation_performed", "activation_outcome_unknown", "retry_permitted"):
            with self.subTest(key=key):
                self.rows["state"][key] = True
                self.write()
                with self.assertRaises(probe.Blocked):
                    probe.admit(self.root)
                self.rows["state"][key] = False
        self.rows["state"]["capture-prior-backup"]["binding_sha256"] = "f" * 64
        self.write()
        with self.assertRaisesRegex(probe.Blocked, "PROBE_CAPTURE_BINDING_REJECTED"):
            probe.admit(self.root)

    def test_servicing_hardlinks_allowed_only_for_executable(self):
        executable = self.root / "ssh.exe"
        executable.write_bytes(b"test fixture only")
        os.link(executable, self.root / "servicing-link")
        self.assertEqual(probe.executable(executable), executable)
        with self.assertRaisesRegex(probe.Blocked, "PROBE_LOCAL_PATH_REJECTED"):
            probe.read_record(executable)

    def test_duplicate_json_and_symlink_record_are_rejected(self):
        with self.assertRaisesRegex(probe.Blocked, "PROBE_DUPLICATE_JSON_KEY"):
            probe.parse(b'{"x":1,"x":2}')
        path = self.root / "state.json"
        path.rename(self.root / "saved-state")
        path.symlink_to(self.root / "saved-state")
        with self.assertRaises(probe.Blocked):
            probe.admit(self.root)


class RemoteRequestBoundaries(unittest.TestCase):
    def test_inspection_public_projection_rejects_nested_or_inconsistent_fields(self):
        request = {"operation": "inspect", "nonce": "b" * 32, "cipher_bytes": 107220139}
        reply = {"schema": "amasi267_backup_transport_host_v1", "operation": "inspect", "nonce": request["nonce"],
                 "identity_token": "a" * 64, "sample_bytes": probe.SAMPLE_BYTES, "sample_sha256": "c" * 64,
                 "cipher_bytes": request["cipher_bytes"], "cipher_hash_matches": True, "hash_read_seconds": 0.4,
                 "snapshot_completed_at_utc": "2026-12-10T19:25:52+00:00", "snapshot_age_seconds": 30.0,
                 "within_controller_two_hour_age": True, "matches_current_latest": True}
        probe.validate_inspection(reply, request)
        for key, bad in (("hash_read_seconds", {"private": "value"}), ("snapshot_age_seconds", float("nan")),
                         ("matches_current_latest", 1), ("within_controller_two_hour_age", False),
                         ("snapshot_completed_at_utc", "private raw content")):
            with self.subTest(key=key), self.assertRaises(probe.Blocked):
                probe.validate_inspection(dict(reply, **{key: bad}), request)

    def test_embedded_observer_compiles_and_rejects_mutating_operation(self):
        remote = types.ModuleType("read_only_transport_test")
        exec(compile(probe.REMOTE_SOURCE, "<embedded-read-only-observer>", "exec"), remote.__dict__)
        request = {"operation": "inspect", "snapshot_id": "cw-v2open-20261210T190000Z-0123456789ab",
                   "cipher_bytes": 107220139, "cipher_sha256": "2" * 64, "nonce": "3" * 32, "identity_token": None}
        remote.validate_request(request)
        for operation in ("create", "ack", "export", "activate"):
            with self.subTest(operation=operation), self.assertRaises(remote.Rejected):
                remote.validate_request(dict(request, operation=operation))


if __name__ == "__main__":
    unittest.main()
