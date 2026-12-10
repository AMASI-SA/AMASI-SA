"""Synthetic read-only observation tests; no live host access."""
import contextlib
import datetime as dt
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent
observer = types.ModuleType("retention_observer_under_test")
observer.__file__ = str(ROOT / "inspect267_retention_host.py")
exec(compile((ROOT / "inspect267_retention_host.py").read_bytes(), observer.__file__, "exec"), observer.__dict__)


class RetentionObservationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.patches = []
        # Fixtures belong to the unprivileged test user. Present only ownership
        # as synthetic root; preserve all real mode/link/inode/size/race checks.
        original_lstat = Path.lstat
        original_fstat = os.fstat
        class RootStat:
            st_uid = 0
            def __init__(self, value):
                self.value = value
            def __getattr__(self, name):
                return getattr(self.value, name)
        for patcher in [patch.dict(observer.os.environ, {}, clear=True),
                        patch.object(observer.os, "geteuid", return_value=0),
                        patch.object(Path, "lstat", lambda path: RootStat(original_lstat(path))),
                        patch.object(observer.os, "fstat", lambda fd: RootStat(original_fstat(fd)))]:
            patcher.start()
            self.patches.append(patcher)
        for key, relative in {
            "MACHINE_ID": "etc/machine-id", "HELPER": "usr/lib/old/routine_backup_active.py",
            "SPOOL": "var/lib/backups", "CAPTURE_LOCK": "run/backups/capture.lock",
            "CONTINUATION": "setup/continuation", "SWITCH_JOURNAL": "srv/app/switch",
            "PREPARED_PROFILE": "setup/profile/inactive-manifest.json",
        }.items():
            item = patch.object(observer, key, self.root / relative)
            item.start()
            self.patches.append(item)
        patcher = patch.object(observer, "HOST_SHA256", hashlib.sha256(b"synthetic-host").hexdigest())
        patcher.start()
        self.patches.append(patcher)
        self.write(observer.MACHINE_ID, b"synthetic-host\n")
        self.write(observer.HELPER, (ROOT / "host-source/helpers/routine_backup_active.py").read_bytes())
        self.write(observer.CAPTURE_LOCK, b"")
        self.directory(observer.SPOOL)
        self.directory(observer.SWITCH_JOURNAL.parent)
        self.write(observer.PREPARED_PROFILE, self.json({"source_sha": observer.SOURCE}))
        self.write(observer.CONTINUATION / "lock", b"")
        self.write(observer.CONTINUATION / "begin.json", self.json({"private": "PRIVATE_BEGIN_CANARY"}))
        self.write(observer.CONTINUATION / "begin-complete.json", self.json({"private": "PRIVATE_COMPLETE_CANARY"}))
        self.identifier = "cw-v2open-20261210T000000Z-123456abcdef"
        self.cipher = b"synthetic-encrypted-ciphertext"
        self.metadata = {
            "schema": 1, "scope": observer.OLD_SCOPE, "source_sha": observer.OLD_SOURCE,
            "image_id": observer.OLD_IMAGE, "machine_id_sha256": observer.HOST_SHA256,
            "snapshot_id": self.identifier, "cross_component_atomic": False,
            "cipher_bytes": len(self.cipher), "cipher_sha256": hashlib.sha256(self.cipher).hexdigest(),
            "completed_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "postgres": {"private_customer_value": "PRIVATE_CUSTOMER_CANARY"},
        }
        self.write(observer.SPOOL / (self.identifier + ".tar.age"), self.cipher)
        self.set_metadata(self.metadata)
        self.write(observer.SPOOL / "export.latest.json", self.json({"snapshot_id": self.identifier}))
        self.write(observer.SPOOL / "attempt.latest.json", self.json({
            "success": False, "error": "BACKUP_RETENTION_CAP_REACHED"}))

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def directory(self, path):
        path.mkdir(parents=True, exist_ok=True)
        item = path
        while item != self.root.parent:
            item.chmod(0o700)
            if item == self.root:
                break
            item = item.parent

    def write(self, path, raw):
        self.directory(path.parent)
        path.write_bytes(raw)
        path.chmod(0o600)

    def json(self, value):
        return (json.dumps(value, sort_keys=True) + "\n").encode()

    def set_metadata(self, value):
        self.write(observer.SPOOL / (self.identifier + ".json"), self.json(value))
        self.write(observer.SPOOL / "metadata.latest.json", self.json(value))

    def tree(self):
        return {p.relative_to(self.root).as_posix():
                (observer.signature(p.lstat()), hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None)
                for p in self.root.rglob("*")}

    def test_observation_is_read_only_and_does_not_emit_private_data(self):
        before = self.tree()
        value = observer.observe()
        self.assertEqual(before, self.tree())
        self.assertTrue(value["ok"])
        self.assertTrue(value["latest"]["reusable"])
        self.assertTrue(value["latest"]["cipher_hash_matches"])
        self.assertTrue(value["frontier"]["continuation_exact_base_files"])
        output = json.dumps(value)
        for secret in [self.identifier, "PRIVATE_CUSTOMER_CANARY", "PRIVATE_BEGIN_CANARY", "PRIVATE_COMPLETE_CANARY"]:
            self.assertNotIn(secret, output)

    def test_exact_capacity_count_boundary_and_partial_suffix(self):
        entries = [(str(n) + ".tar.age", 1) for n in range(19)]
        self.assertTrue(observer.summarize_entries(entries)["capacity_gate_passes"])
        value = observer.summarize_entries(entries + [("old.tar.age.partial", 7), ("metadata.json", 10000)])
        self.assertEqual(value["count"], 20)
        self.assertEqual(value["ciphertext_bytes"], 26)
        self.assertEqual(value["partial_count"], 1)
        self.assertFalse(value["capacity_gate_passes"])

    def test_exact_capacity_bytes_boundary(self):
        self.assertTrue(observer.summarize_entries([("a.tar.age", observer.MAX_SPOOL)])["capacity_gate_passes"])
        self.assertTrue(observer.summarize_entries([("a.tar.age", observer.MAX_SPOOL + 1)])["byte_limit_exceeded"])

    def test_full_spool_still_can_have_reusable_latest(self):
        for number in range(19):
            self.write(observer.SPOOL / ("historical-" + str(number) + ".tar.age"), b"x")
        value = observer.observe()
        self.assertFalse(value["spool"]["capacity_gate_passes"])
        self.assertTrue(value["latest"]["reusable"])

    def test_stale_snapshot_exposes_masked_reason_without_hash_claim(self):
        self.metadata["completed_at"] = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)).isoformat()
        self.set_metadata(self.metadata)
        value = observer.observe()["latest"]
        self.assertEqual(value["reuse_reason"], "FRESH_BACKUP_REQUIRED")
        self.assertFalse(value["cipher_hash_checked"])

    def test_wrong_cipher_hash_reports_exact_problem(self):
        self.metadata["cipher_sha256"] = "0" * 64
        self.set_metadata(self.metadata)
        value = observer.observe()["latest"]
        self.assertEqual(value["reuse_reason"], "ARCHIVE_HASH_CHANGED")
        self.assertTrue(value["cipher_hash_checked"])

    def test_unrecognized_private_error_is_redacted(self):
        self.write(observer.SPOOL / "attempt.latest.json", self.json({"success": False, "error": "PRIVATE_TOKEN_CANARY"}))
        value = observer.observe()
        self.assertIsNone(value["anchors"]["last_attempt_error"])
        self.assertTrue(value["anchors"]["last_attempt_error_redacted"])
        self.assertNotIn("PRIVATE_TOKEN_CANARY", json.dumps(value))

    def test_existing_capture_lock_busy_is_not_modified(self):
        fd = os.open(observer.CAPTURE_LOCK, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaisesRegex(observer.Rejected, "BACKUP_CAPTURE_BUSY"):
                observer.observe()
        finally:
            os.close(fd)

    def test_missing_capture_lock_is_not_created(self):
        observer.CAPTURE_LOCK.unlink()
        with self.assertRaises(FileNotFoundError):
            observer.observe()
        self.assertFalse(observer.CAPTURE_LOCK.exists())

    def test_helper_pin_is_enforced_without_executing_helper(self):
        self.write(observer.HELPER, b"raise RuntimeError('must not execute')\n")
        with self.assertRaisesRegex(observer.Rejected, "BACKUP_HELPER_PIN_CHANGED"):
            observer.observe()

    def test_symlink_spool_member_is_rejected(self):
        (observer.SPOOL / "escape.json").symlink_to(observer.MACHINE_ID)
        with self.assertRaisesRegex(observer.Rejected, "FILE_METADATA_REJECTED"):
            observer.observe()

    def test_frontier_changes_are_reported_without_reading_new_contents(self):
        self.write(observer.CONTINUATION / "pair-intent.json", b"PRIVATE_PAIR_CANARY")
        self.directory(observer.SWITCH_JOURNAL)
        result = observer.observe()
        self.assertFalse(result["frontier"]["continuation_exact_base_files"])
        self.assertFalse(result["frontier"]["switch_journal_absent"])
        self.assertNotIn("PRIVATE_PAIR_CANARY", json.dumps(result))

    def test_duplicate_keys_and_changed_file_are_rejected(self):
        with self.assertRaisesRegex(observer.Rejected, "DUPLICATE_JSON_KEY"):
            observer.parse(b'{"x":1,"x":2}')
        reader = observer.Reader()
        reader.read(observer.MACHINE_ID)
        self.write(observer.MACHINE_ID, b"changed")
        with self.assertRaisesRegex(observer.Rejected, "OBSERVATION_CHANGED"):
            reader.unchanged()

    def test_main_unknown_exception_is_sanitized_one_json(self):
        output = io.StringIO()
        with patch.object(observer, "observe", side_effect=RuntimeError("PRIVATE_EXCEPTION_CANARY")), contextlib.redirect_stdout(output):
            code = observer.main([])
        self.assertEqual(code, 2)
        value = json.loads(output.getvalue())
        self.assertEqual(value["reason_code"], "RETENTION_OBSERVATION_REJECTED")
        self.assertNotIn("PRIVATE_EXCEPTION_CANARY", output.getvalue())


if __name__ == "__main__":
    unittest.main()
