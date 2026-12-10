"""Synthetic archival safety tests; never touches a live backup or service."""
import contextlib
import copy
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent
archive = types.ModuleType("archive_under_test")
archive.__file__ = str(ROOT / "retention267_archive_host.py")
exec(compile(Path(archive.__file__).read_bytes(), archive.__file__, "exec"), archive.__dict__)


class ArchivalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.patches = []
        original_lstat, original_fstat = Path.lstat, os.fstat
        class RootStat:
            st_uid = 0
            def __init__(self, value):
                self.value = value
            def __getattr__(self, name):
                return getattr(self.value, name)
        changes = [patch.dict(archive.os.environ, {}, clear=True),
            patch.object(archive.os, "geteuid", return_value=0),
            patch.object(Path, "lstat", lambda path: RootStat(original_lstat(path))),
            patch.object(archive.os, "fstat", lambda fd: RootStat(original_fstat(fd))),
            patch.object(archive.os, "statvfs", return_value=types.SimpleNamespace(f_bavail=32*1024**3, f_frsize=1))]
        for key, relative in {
            "MACHINE_ID": "etc/machine-id", "HELPER": "usr/lib/old/routine_backup_active.py",
            "SPOOL": "var/lib/active", "VAULT": "var/lib/archive", "JOURNAL": "setup/retention",
            "CAPTURE_LOCK": "run/backup/capture.lock", "PAIR_JOURNAL": "setup/pair",
            "SWITCH_JOURNAL": "srv/app/switch", "PREPARED_PROFILE": "setup/profile/inactive-manifest.json",
        }.items():
            changes.append(patch.object(archive, key, self.root / relative))
        profile = self.encode({"source_sha": archive.SOURCE, "private": "PRIVATE_PROFILE_CANARY"})
        changes += [patch.object(archive, "HOST_SHA256", archive.sha(b"synthetic-host")),
                    patch.object(archive, "PREPARED_PROFILE_SHA256", archive.sha(profile))]
        for item in changes:
            item.start()
            self.patches.append(item)
        self.write(archive.MACHINE_ID, b"synthetic-host\n")
        self.write(archive.HELPER, (ROOT / "host-source/helpers/routine_backup_active.py").read_bytes())
        self.write(archive.CAPTURE_LOCK, b"")
        self.directory(archive.SPOOL)
        self.directory(archive.SWITCH_JOURNAL.parent)
        self.write(archive.PREPARED_PROFILE, profile)
        for name in archive.BASE_FILES:
            self.write(archive.PAIR_JOURNAL / name, b"" if name == "lock" else self.encode({"private": "PAIR_CANARY"}))
        self.binding = {"schema": "amasi267_retention_binding_v1", "source_sha": archive.SOURCE,
            "failed_record_sha256": archive.FAILED_RECORD_SHA256,
            "prepared_profile_sha256": archive.PREPARED_PROFILE_SHA256}
        self.local = []
        self.ids = []
        current = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)
        for number in range(20):
            completed = current - dt.timedelta(hours=20-number)
            identifier = "cw-" + ("v2unified" if number < 18 else "v2open") + "-" + completed.strftime("%Y%m%dT%H%M%SZ") + "-%012x" % number
            self.ids.append(identifier)
            cipher = ("ciphertext-%02d" % number).encode()
            metadata = {"schema": 1, "snapshot_id": identifier,
                "source_sha": ("a"*40 if number < 18 else archive.OLD_SOURCE),
                "machine_id_sha256": archive.HOST_SHA256, "cipher_sha256": archive.sha(cipher),
                "cipher_bytes": len(cipher), "completed_at": completed.isoformat(),
                "scope": "synthetic-owner-test", "private": "PRIVATE_CUSTOMER_CANARY"}
            host_raw = self.encode(metadata)
            local_raw = (json.dumps(metadata, sort_keys=True, indent=2) + "\n").encode()
            ack = {"schema": 1, "snapshot_id": identifier, "cipher_sha256": metadata["cipher_sha256"],
                "cipher_bytes": len(cipher), "snapshot_completed_at": metadata["completed_at"],
                "export_acknowledged_at": (completed + dt.timedelta(seconds=10)).isoformat(),
                "meaning": "owner_device_verified_ciphertext_not_decryption_or_restore_proof"}
            self.write(archive.SPOOL / (identifier + ".tar.age"), cipher)
            self.write(archive.SPOOL / (identifier + ".json"), host_raw)
            self.write(archive.SPOOL / (identifier + ".export.json"), self.encode(ack))
            if number < 18:
                self.local.append({"snapshot_id": identifier, "cipher_sha256": metadata["cipher_sha256"],
                    "cipher_bytes": len(cipher), "metadata_sha256": archive.sha(local_raw),
                    "metadata_bytes": len(local_raw), "metadata_canonical_sha256": archive.sha(archive.canonical(metadata))})
        self.write(archive.SPOOL / "metadata.latest.json", self.encode({"snapshot_id": self.ids[-1]}))
        self.write(archive.SPOOL / "export.latest.json", self.encode({"snapshot_id": self.ids[-1]}))
        self.write(archive.SPOOL / "attempt.latest.json", self.encode({"success": False, "error": "BACKUP_RETENTION_CAP_REACHED"}))

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def directory(self, path):
        path.mkdir(parents=True, exist_ok=True)
        for item in [path, *path.parents]:
            if item == self.root.parent:
                break
            item.chmod(0o700)

    def write(self, path, raw):
        self.directory(path.parent)
        path.write_bytes(raw)
        path.chmod(0o600)

    def encode(self, value):
        return archive.canonical(value) + b"\n"

    def payloads(self):
        result = {}
        for parent in (archive.SPOOL, archive.VAULT):
            if parent.exists():
                for path in parent.iterdir():
                    self.assertNotIn(path.name, result)
                    result[path.name] = path.read_bytes()
        return result

    def plan(self):
        return archive.plan(self.local, self.binding)

    def test_plan_is_read_only_oldest_eight_and_serialization_independent(self):
        before = self.payloads()
        result = self.plan()
        self.assertEqual([row["snapshot_id"] for row in result["selected"]], self.ids[:8])
        self.assertEqual(result["active_before"]["count"], 20)
        self.assertEqual(result["active_after"]["count"], 12)
        self.assertEqual(result["selected"][0]["source_sha"], "a"*40)
        self.assertNotEqual(result["selected"][0]["metadata_sha256"], result["selected"][0]["windows_metadata_sha256"])
        self.assertFalse(archive.JOURNAL.exists())
        self.assertFalse(archive.VAULT.exists())
        self.assertEqual(before, self.payloads())
        self.assertNotIn("PRIVATE_CUSTOMER_CANARY", json.dumps(result))

    def test_apply_preserves_all_bytes_and_root_anchors_with_real_noreplace(self):
        before = self.payloads()
        result = archive.apply(self.plan(), self.binding)
        self.assertTrue(result["ok"] and result["complete"] and result["no_deleted"])
        self.assertEqual(result["groups_archived"], 8)
        self.assertEqual(result["files_archived"], 24)
        self.assertEqual(before, self.payloads())
        self.assertTrue((archive.JOURNAL / "complete.json").exists())
        self.assertTrue((archive.SPOOL / (self.ids[-1] + ".tar.age")).exists())
        self.assertTrue((archive.SPOOL / (self.ids[-2] + ".tar.age")).exists())
        self.assertEqual(len(list(archive.VAULT.iterdir())), 24)

    def test_prior_operation_blocks_plan_and_apply_no_retry(self):
        value = self.plan()
        archive.apply(value, self.binding)
        for call in (self.plan, lambda: archive.apply(value, self.binding)):
            with self.assertRaisesRegex(archive.ArchiveRejected, "ARCHIVE_PRIOR_OPERATION_EXISTS_NO_RETRY"):
                call()

    def test_unknown_group_suffix_and_unexported_group_are_preserved(self):
        self.write(archive.SPOOL / (self.ids[0] + ".unknown"), b"preserve")
        (archive.SPOOL / (self.ids[1] + ".export.json")).unlink()
        before = self.payloads()
        value = self.plan()
        selected = {row["snapshot_id"] for row in value["selected"]}
        self.assertNotIn(self.ids[0], selected)
        self.assertNotIn(self.ids[1], selected)
        archive.apply(value, self.binding)
        self.assertEqual(before, self.payloads())

    def test_anchor_to_oldest_candidate_and_partials_are_kept(self):
        self.write(archive.SPOOL / "export.latest.json", self.encode({"snapshot_id": self.ids[0]}))
        self.write(archive.SPOOL / "orphan.tar.age.partial", b"partial-preserve")
        before = self.payloads()
        value = self.plan()
        self.assertNotIn(self.ids[0], {row["snapshot_id"] for row in value["selected"]})
        archive.apply(value, self.binding)
        self.assertTrue((archive.SPOOL / "orphan.tar.age.partial").exists())
        self.assertEqual(before, self.payloads())

    def test_namespace_change_refused_before_any_claim(self):
        value = self.plan()
        self.write(archive.SPOOL / "new-file.json", b"keep")
        with self.assertRaisesRegex(archive.ArchiveRejected, "ARCHIVE_PLAN_OR_NAMESPACE_CHANGED"):
            archive.apply(value, self.binding)
        self.assertFalse(archive.JOURNAL.exists())
        self.assertFalse(archive.VAULT.exists())

    def test_forged_plan_and_binding_are_rejected(self):
        value = self.plan()
        value["selected"][0]["host_files"][0]["sha256"] = "0"*64
        with self.assertRaisesRegex(archive.ArchiveRejected, "ARCHIVE_PLAN_OR_NAMESPACE_CHANGED"):
            archive.apply(value, self.binding)
        binding = dict(self.binding, failed_record_sha256="0"*64)
        with self.assertRaisesRegex(archive.ArchiveRejected, "ARCHIVE_BINDING_REJECTED"):
            archive.plan(self.local, binding)
        self.assertFalse(archive.JOURNAL.exists())

    def test_tampered_selected_cipher_fails_before_mutation(self):
        self.write(archive.SPOOL / (self.ids[0] + ".tar.age"), b"changed-size")
        # Same sized tampering is caught by hashing; a size mismatch makes the
        # whole group unknown and preserved, never an eligible candidate.
        original = (archive.SPOOL / (self.ids[0] + ".json")).read_bytes()
        value = json.loads(original)
        self.write(archive.SPOOL / (self.ids[0] + ".tar.age"), b"x"*value["cipher_bytes"])
        with self.assertRaisesRegex(archive.ArchiveRejected, "ARCHIVE_CIPHERTEXT_HASH_CHANGED"):
            self.plan()
        self.assertFalse(archive.JOURNAL.exists())

    def test_real_noreplace_collision_preserves_both_existing_files(self):
        source, destination = self.root / "move-source", self.root / "move-destination"
        self.write(source, b"source")
        self.write(destination, b"destination")
        with self.assertRaisesRegex(archive.ArchiveRejected, "ARCHIVE_DESTINATION_COLLISION"):
            archive.no_replace_renamer()(source, destination)
        self.assertEqual(source.read_bytes(), b"source")
        self.assertEqual(destination.read_bytes(), b"destination")

    def test_crash_between_group_members_retains_bytes_and_disallows_retry(self):
        before = self.payloads()
        value = self.plan()
        real = archive.no_replace_renamer()
        calls = 0
        def interrupted(source, destination):
            nonlocal calls
            if calls == 2:
                raise archive.ArchiveRejected("SYNTHETIC_INTERRUPTION")
            real(source, destination)
            calls += 1
        with patch.object(archive, "no_replace_renamer", return_value=interrupted):
            with self.assertRaisesRegex(archive.ArchiveRejected, "SYNTHETIC_INTERRUPTION"):
                archive.apply(value, self.binding)
        self.assertEqual(before, self.payloads())
        self.assertTrue((archive.JOURNAL / "step-002-intent.json").exists())
        self.assertFalse((archive.JOURNAL / "complete.json").exists())
        with self.assertRaisesRegex(archive.ArchiveRejected, "ARCHIVE_PRIOR_OPERATION_EXISTS_NO_RETRY"):
            archive.apply(value, self.binding)

    def test_crash_after_rename_retains_intent_and_destination(self):
        before = self.payloads()
        value = self.plan()
        writer = archive.exclusive_json
        def fail_complete(path, record):
            if path.name == "step-000-complete.json":
                raise OSError("synthetic-journal-failure")
            return writer(path, record)
        with patch.object(archive, "exclusive_json", side_effect=fail_complete):
            with self.assertRaises(OSError):
                archive.apply(value, self.binding)
        self.assertEqual(before, self.payloads())
        self.assertTrue((archive.JOURNAL / "step-000-intent.json").exists())
        self.assertFalse((archive.JOURNAL / "step-000-complete.json").exists())
        self.assertEqual(len(list(archive.VAULT.iterdir())), 1)

    def test_stale_plan_missing_lock_symlink_and_low_space_reject(self):
        value = self.plan()
        value["observed_at"] = (dt.datetime.now(dt.timezone.utc)-dt.timedelta(hours=1)).isoformat()
        with self.assertRaisesRegex(archive.ArchiveRejected, "ARCHIVE_PLAN_EXPIRED_OR_FUTURE"):
            archive.apply(value, self.binding)
        with patch.object(archive.os, "statvfs", return_value=types.SimpleNamespace(f_bavail=1, f_frsize=1)):
            with self.assertRaisesRegex(archive.ArchiveRejected, "ARCHIVE_FREE_SPACE_REQUIRED"):
                self.plan()
        archive.CAPTURE_LOCK.unlink()
        with self.assertRaises(FileNotFoundError):
            self.plan()
        self.assertFalse(archive.CAPTURE_LOCK.exists())
        self.write(archive.CAPTURE_LOCK, b"")
        (archive.SPOOL / "unsafe.json").symlink_to(archive.MACHINE_ID)
        with self.assertRaisesRegex(archive.ArchiveRejected, "ARCHIVE_FILE_REJECTED"):
            self.plan()

    def test_vault_limit_requires_four_complete_oldest_groups(self):
        value = self.plan()
        first_three_size = sum(row["bytes"] for group in value["selected"][:3] for row in group["host_files"])
        with patch.dict(archive.POLICY, {"vault_limit_bytes": first_three_size}):
            with self.assertRaisesRegex(archive.ArchiveRejected, "ARCHIVE_ELIGIBLE_GROUPS_INSUFFICIENT"):
                self.plan()
        self.assertFalse(archive.VAULT.exists())


if __name__ == "__main__":
    unittest.main()
