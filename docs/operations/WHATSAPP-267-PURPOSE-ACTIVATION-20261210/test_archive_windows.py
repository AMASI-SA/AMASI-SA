"""Independent synthetic Windows archival checks; no real task/SSH/ACL writes.

Temporary POSIX files exercise byte preservation. A no-overwrite rename shim
models the required Windows primitive; this is not a claim of live NTFS testing.
"""
import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("archive_windows_independent", HERE / "retention267_archive_windows.py")
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)
REAL_RENAME = os.rename


def win_rename(source, target):
    if target.exists() or target.is_symlink():
        raise FileExistsError("synthetic Windows destination collision")
    REAL_RENAME(source, target)


@contextlib.contextmanager
def fixture():
    with tempfile.TemporaryDirectory(prefix="archive267-independent-") as temporary:
        root = Path(temporary)
        active = root / "chatwoot-active"; active.mkdir()
        parent = root / "owner-state"; parent.mkdir()
        vault = root / "chatwoot-archive-267-e478f145"
        journal = root / "retention-archive-267-e478f145-v1"
        exporter = types.SimpleNamespace(private_acl=lambda _path: None)
        metadata = {}
        for number in range(5):
            identifier = "cw-v2unified-2026120%dT120000Z-%012x" % (number + 1, number + 1)
            data = ("synthetic-cipher-%d" % number).encode() * 7
            value = {"schema": 1, "snapshot_id": identifier, "machine_id_sha256": m.HOST,
                "source_sha": m.OLD_SOURCE if number == 4 else "1" * 40,
                "cipher_bytes": len(data), "cipher_sha256": hashlib.sha256(data).hexdigest(),
                "completed_at": "2026-12-0%dT12:00:00+00:00" % (number + 1)}
            (active / (identifier + ".tar.age")).write_bytes(data)
            (active / (identifier + ".json")).write_text(json.dumps(value, indent=2))
            metadata[identifier] = value
        latest = list(metadata)[-1]
        success = {**metadata[latest], "success": True, "ciphertext_export_verified": True}
        (active / "success.latest.json").write_text(json.dumps(success))
        (active / "attempt.latest.json").write_text(json.dumps(success))
        partial = active / "cw-v2unified-20261201T000000Z-aaaaaaaaaaaa.partial-retained"
        partial.write_bytes(b"original incomplete ciphertext")
        proof_id = list(metadata)[0]
        proof = {"snapshot_id": proof_id, "cipher_sha256": metadata[proof_id]["cipher_sha256"],
                 "source_sha": metadata[proof_id]["source_sha"]}
        (active / (proof_id + "-active-owner-restore-proof.json")).write_text(json.dumps(proof))
        binding = {"schema": "amasi267_retention_binding_v1", "source_sha": m.SOURCE,
                   "failed_record_sha256": m.FAILED_SHA, "prepared_profile_sha256": m.PROFILE_SHA}
        context = types.SimpleNamespace(binding=binding,
            immutable=types.SimpleNamespace(unchanged=lambda: None))
        with mock.patch.multiple(m, DESTINATION=active, VAULT=vault, PARENT=parent, JOURNAL=journal), \
             mock.patch.object(m.shutil, "disk_usage", return_value=types.SimpleNamespace(free=10 * 1024**3)):
            yield types.SimpleNamespace(root=root, active=active, parent=parent, vault=vault,
                journal=journal, exporter=exporter, context=context, metadata=metadata,
                latest=latest, partial=partial)


def make_plan(f, candidates, entries):
    selected = []
    for row in candidates:
        metadata = f.metadata[row["snapshot_id"]]
        selected.append({"snapshot_id": row["snapshot_id"], "source_sha": metadata["source_sha"],
            "completed_at": metadata["completed_at"], "cipher_sha256": row["cipher_sha256"],
            "cipher_bytes": row["cipher_bytes"], "metadata_sha256": row["metadata_sha256"],
            "metadata_bytes": row["metadata_bytes"],
            "metadata_canonical_sha256": row["metadata_canonical_sha256"],
            "windows_metadata_sha256": row["metadata_sha256"],
            "windows_metadata_bytes": row["metadata_bytes"], "host_files": []})
    return {"schema": "amasi267_retention_plan_v1", "ok": True, "source_sha": m.SOURCE,
        "binding": f.context.binding, "binding_sha256": m.sha(m.canonical(f.context.binding)),
        "candidates_sha256": m.sha(m.canonical(candidates)), "local_candidates": candidates,
        "observed_at": "2026-12-10T12:00:00+00:00", "selected": selected,
        "inventory_sha256": "a" * 64, "active_before": {"count": 20},
        "selected_bytes": sum(row["cipher_bytes"] for row in candidates),
        "active_after": {"count": 16},
        "policy": {"min_groups": 4, "max_groups": 8, "vault_limit_bytes": m.MAX_VAULT,
                   "combined_limit_bytes": m.MAX_COMBINED, "min_free_bytes": m.MIN_FREE},
        "protections": {"current_sources_excluded": True, "latest_anchors_preserved": True,
                        "most_recent_two_preserved": True, "partials_preserved": True}}


class FilesystemChecks(unittest.TestCase):
    def test_actual_40_character_sources_and_canonical_metadata(self):
        with fixture() as f:
            candidates, entries, anchors = m.anchors_and_candidates(f.active, f.exporter)
            self.assertEqual(len(candidates), 4)
            self.assertNotIn(f.latest, {row["snapshot_id"] for row in candidates})
            for row in candidates:
                self.assertEqual(row["metadata_canonical_sha256"],
                    m.sha(m.canonical(f.metadata[row["snapshot_id"]])))
            self.assertIn(f.partial.name, entries)
            self.assertIn("success.latest.json", anchors)

    def test_tampered_copy_or_latest_anchor_rejected(self):
        for latest in (False, True):
            with self.subTest(latest=latest), fixture() as f:
                identifier = f.latest if latest else list(f.metadata)[0]
                cipher = f.active / (identifier + ".tar.age")
                raw = cipher.read_bytes(); cipher.write_bytes(b"X" + raw[1:])
                with self.assertRaises(m.ArchiveRejected):
                    m.anchors_and_candidates(f.active, f.exporter)

    def test_real_file_moves_preserve_all_bytes_proof_partial_and_anchors(self):
        with fixture() as f:
            candidates, entries, anchors = m.anchors_and_candidates(f.active, f.exporter)
            plan = make_plan(f, candidates, entries)
            files = m.validate_plan(plan, candidates, f.context.binding, entries)
            before = {p.name: p.read_bytes() for p in f.active.iterdir()}
            with mock.patch.object(m.os, "name", "nt"), mock.patch.object(m.os, "rename", side_effect=win_rename):
                result = m.local_archive(plan, files, entries, anchors, f.exporter, f.context)
            self.assertTrue(result["ok"])
            after = {p.name: p.read_bytes() for folder in (f.active, f.vault) for p in folder.iterdir()}
            self.assertEqual(after, before)
            self.assertEqual(f.partial.read_bytes(), b"original incomplete ciphertext")
            self.assertEqual((f.active / "success.latest.json").read_bytes(), before["success.latest.json"])
            self.assertEqual(len([p for p in f.vault.iterdir() if p.name.endswith("-active-owner-restore-proof.json")]), 1)
            self.assertTrue((f.journal / "complete.json").is_file())
            with mock.patch.object(m.os, "name", "nt"), self.assertRaisesRegex(m.ArchiveRejected, "ARCHIVE_PRIOR_ATTEMPT_EXISTS"):
                m.local_archive(plan, files, entries, anchors, f.exporter, f.context)

    def test_collision_preserves_source_and_existing_destination(self):
        with fixture() as f:
            candidates, entries, anchors = m.anchors_and_candidates(f.active, f.exporter)
            plan = make_plan(f, candidates, entries)
            files = m.validate_plan(plan, candidates, f.context.binding, entries)
            first = f.active / files[0]["name"]; original = first.read_bytes()
            def collide(source, target):
                target.write_bytes(b"collision owned by another operation")
                win_rename(source, target)
            with mock.patch.object(m.os, "name", "nt"), mock.patch.object(m.os, "rename", side_effect=collide):
                with self.assertRaises(FileExistsError):
                    m.local_archive(plan, files, entries, anchors, f.exporter, f.context)
            self.assertEqual(first.read_bytes(), original)
            self.assertEqual((f.vault / first.name).read_bytes(), b"collision owned by another operation")
            self.assertFalse((f.journal / "complete.json").exists())

    def test_interruption_between_members_retains_disposition_and_refuses_retry(self):
        with fixture() as f:
            candidates, entries, anchors = m.anchors_and_candidates(f.active, f.exporter)
            plan = make_plan(f, candidates, entries)
            files = m.validate_plan(plan, candidates, f.context.binding, entries)
            before = {p.name: p.read_bytes() for p in f.active.iterdir()}
            calls = []
            def interrupted(source, target):
                calls.append(source.name)
                if len(calls) == 2:
                    raise OSError("synthetic interruption")
                win_rename(source, target)
            with mock.patch.object(m.os, "name", "nt"), mock.patch.object(m.os, "rename", side_effect=interrupted):
                with self.assertRaises(OSError):
                    m.local_archive(plan, files, entries, anchors, f.exporter, f.context)
            after = {p.name: p.read_bytes() for folder in (f.active, f.vault) for p in folder.iterdir()}
            self.assertEqual(after, before)
            self.assertEqual(len(calls), 2)
            self.assertTrue((f.journal / "0000-complete.json").exists())
            self.assertTrue((f.journal / "0001-intent.json").exists())
            self.assertFalse((f.journal / "0001-complete.json").exists())
            with mock.patch.object(m.os, "name", "nt"), self.assertRaisesRegex(m.ArchiveRejected, "ARCHIVE_PRIOR_ATTEMPT_EXISTS"):
                m.local_archive(plan, files, entries, anchors, f.exporter, f.context)


class TaskBarrierChecks(unittest.TestCase):
    def run_failure(self, f, mode):
        class OwnerBlocked(Exception): pass
        class RecoveryBlocked(Exception): pass
        original = {"state": "Ready", "enabled": True, "action": "original"}
        current = copy.deepcopy(original)
        calls = []
        def task(_powershell, operation, prior=None):
            nonlocal current
            calls.append("task:" + operation)
            if operation == "disable":
                current = {**original, "state": "Disabled", "enabled": False}
                if mode == "disable_unknown":
                    raise OwnerBlocked("WINDOWS_TASK_OPERATION_BLOCKED")
            elif operation == "enable":
                current = copy.deepcopy(original)
            return copy.deepcopy(current)
        def equivalent(before, after):
            if before["action"] != after["action"]:
                raise OwnerBlocked("TASK_IDENTITY_DRIFT")
        owner = types.SimpleNamespace(Blocked=OwnerBlocked, task_operation=task,
            task_equivalent=equivalent, exporter_action=lambda *_: None,
            task_enabled=lambda value: value["enabled"], OLD_WINDOWS=f.parent / "old")
        candidates, entries, anchors = m.anchors_and_candidates(f.active, f.exporter)
        plan = make_plan(f, candidates, entries)
        def remote(operation, payload):
            calls.append("remote:" + operation)
            if operation == "plan": return plan
            if operation == "apply":
                raise RecoveryBlocked("RETENTION_TRANSPORT_UNKNOWN_NO_RETRY")
            if mode == "restore_unknown":
                raise RecoveryBlocked("RETENTION_TRANSPORT_UNKNOWN_NO_RETRY")
            return {"ok": True}
        context = f.context
        context.owner = owner; context.original_task = original; context.powershell = "synthetic"
        context.continuation = types.SimpleNamespace(Blocked=OwnerBlocked)
        context.recovery_blocked = RecoveryBlocked
        context.remote_retention = remote
        record = {"phase": "retention_archival_requested"}
        checkpoints = []
        local = {"schema": "amasi267_local_archive_complete_v1", "ok": True, "archived_bytes": 100}
        with mock.patch.object(m.os, "name", "nt"), \
             mock.patch.object(m, "load_exporter", return_value=f.exporter), \
             mock.patch.object(m, "local_archive", return_value=local), \
             contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(m.ArchiveRejected):
                m.archive_for_recovery(context, record, lambda value: checkpoints.append(copy.deepcopy(value)))
        return record, current, calls, checkpoints

    def test_disable_uncertainty_is_inspected_and_original_task_restored(self):
        with fixture() as f:
            record, current, calls, checkpoints = self.run_failure(f, "disable_unknown")
        self.assertEqual(current["state"], "Ready")
        self.assertTrue(record["retention_receipt"]["original_task_restored"])
        self.assertNotIn("remote:apply", calls)
        self.assertIn("task:enable", calls)
        self.assertTrue(any(row["phase"] == "retention_windows_task_disable_requested" for row in checkpoints))

    def test_unknown_host_archive_never_claims_completion_or_retries_apply(self):
        with fixture() as f:
            record, current, calls, _ = self.run_failure(f, "apply_unknown")
        self.assertFalse(record["retention_receipt"]["ok"])
        self.assertFalse(record["retention_receipt"]["retention_completed"])
        self.assertFalse(record["retention_receipt"]["activation_performed"])
        self.assertEqual(calls.count("remote:apply"), 1)
        self.assertEqual(current["state"], "Ready")

    def test_unknown_host_frontier_does_not_enable_task(self):
        with fixture() as f:
            record, current, calls, _ = self.run_failure(f, "restore_unknown")
        self.assertFalse(record["retention_receipt"]["original_task_restored"])
        self.assertEqual(current["state"], "Disabled")
        self.assertNotIn("task:enable", calls)


class CrossModuleChecks(unittest.TestCase):
    def test_real_host_plan_is_accepted_and_same_groups_move_on_both_sides(self):
        spec = importlib.util.spec_from_file_location("archive_host_cross_fixture", HERE / "test_retention267_archive_host.py")
        host_tests = importlib.util.module_from_spec(spec); spec.loader.exec_module(host_tests)
        case = host_tests.ArchivalTests(methodName="test_plan_is_read_only_oldest_eight_and_serialization_independent")
        case.setUp()
        try:
            h = host_tests.archive
            root = case.root / "windows"; root.mkdir()
            active = root / "chatwoot-active"; active.mkdir()
            vault = root / "chatwoot-archive-267-e478f145"
            journal = root / "retention-archive-267-e478f145-v1"
            parent = root / "owner"; parent.mkdir()
            for identifier in case.ids:
                metadata = json.loads((h.SPOOL / (identifier + ".json")).read_bytes())
                (active / (identifier + ".json")).write_text(json.dumps(metadata, sort_keys=True, indent=2) + "\n")
                (active / (identifier + ".tar.age")).write_bytes((h.SPOOL / (identifier + ".tar.age")).read_bytes())
            latest = json.loads((active / (case.ids[-1] + ".json")).read_bytes())
            success = {**latest, "success": True, "ciphertext_export_verified": True}
            (active / "success.latest.json").write_text(json.dumps(success))
            (active / "attempt.latest.json").write_text(json.dumps(success))
            (active / "retained.partial-test").write_bytes(b"original partial")
            exporter = types.SimpleNamespace(private_acl=lambda _path: None)
            context = types.SimpleNamespace(binding=case.binding, immutable=types.SimpleNamespace(unchanged=lambda: None))
            with mock.patch.multiple(m, DESTINATION=active, VAULT=vault, JOURNAL=journal, PARENT=parent, HOST=h.HOST_SHA256), \
                 mock.patch.object(m.shutil, "disk_usage", return_value=types.SimpleNamespace(free=10 * 1024**3)):
                candidates, entries, anchors = m.anchors_and_candidates(active, exporter)
                plan = h.plan(candidates, case.binding)
                files = m.validate_plan(plan, candidates, case.binding, entries)
                before_windows = {p.name: p.read_bytes() for p in active.iterdir()}
                before_host = case.payloads()
                with mock.patch.object(m.os, "name", "nt"), mock.patch.object(m.os, "rename", side_effect=win_rename):
                    local = m.local_archive(plan, files, entries, anchors, exporter, context)
                host = h.apply(plan, case.binding)
                self.assertTrue(local["ok"] and host["ok"])
                self.assertEqual(local["plan_sha256"], host["plan_sha256"])
                self.assertEqual(local["groups"], host["groups_archived"])
                self.assertEqual({p.name for p in vault.iterdir() if p.name.endswith(".tar.age")},
                                 {p.name for p in h.VAULT.iterdir() if p.name.endswith(".tar.age")})
                self.assertEqual(before_windows, {p.name: p.read_bytes() for folder in (active, vault) for p in folder.iterdir()})
                self.assertEqual(before_host, case.payloads())
        finally:
            case.tearDown()


if __name__ == "__main__":
    unittest.main()
