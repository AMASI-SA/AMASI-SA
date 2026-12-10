"""Synthetic continuation boundaries; no SSH, live keys, network or task changes."""
import base64
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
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


m = imported("continue267_under_test", HERE / "Continue-AMASI-267.py")
original_tests = imported("continue267_original_fixtures", HERE / "test_activate_amasi_267_owner.py")
purpose_tests = imported("continue267_purpose_fixtures", HERE / "test_prepare267_purpose_owner.py")
owner = original_tests.m
REQUEST = purpose_tests.REQUEST
ATTEMPT = "a" * 32
PUBLICATION_PIN = "f" * 64
NOW = 1796880100
RENEWED_NOW = 1796910000


def iso(value):
    return m.dt.datetime.fromtimestamp(value, m.dt.timezone.utc).isoformat()


def renewed_publication(now=1796910000):
    """Synthetic renewal around the immutable, public original attestation."""
    original = json.loads((HERE / "mezan-publication-proof.json").read_bytes())
    pin = "974e16352ee2d81fb95625889e6303a35a9c00e45dd40384d5497e6094944a65"
    stdout = "95d48d3e55a7406281e39c6df6de2278a5508791bc5f118f7359430ca59af484"
    return {"schema": "amasi267_mezan_purpose_publication_v2", "origin": original["origin"],
        "publication": original, "publication_sha256": pin, "official_stdout_sha256": stdout,
        "owner_capability_verified": True, "owner_capability_observed_at": iso(now - 5),
        "revalidation": {"schema": "amasi267_mezan_readonly_revalidation_v1",
            "original_publication_sha256": pin, "original_official_stdout_sha256": stdout,
            "source_sha": original["mezan_source_sha"], "deployment_sha": original["mezan_deployment_sha"],
            "release_id": original["release_id"], "prepared_at": original["prepared_at"],
            "started_at": iso(now - 100), "completed_at": iso(now - 10),
            "boot_started_at_observations": list(original["boot_started_at_observations"]),
            "frontend_artifact_tree_sha256": "da4a2a3bcd09b40776461ffde38987db711fe9ad679dc7978bd4dd8c4a90b652",
            "frontend_checked_requests_per_round": [772, 772, 772],
            "guard_inactive_before": True, "guard_inactive_after": True,
            "guard_source_sha256": "4e56f1f60f5f79931658b8f95a0aeb2269471025ca84f7e5b651cd284806349a",
            "read_only": True, "configuration_changed": False, "publication_performed": False,
            "activation_performed": False, "ok": True}}


def fresh_publication(now=None):
    now = m.time.time() if now is None else now
    stamp = m.dt.datetime.fromtimestamp(now - 1, m.dt.timezone.utc).isoformat()
    return {"verified_at": stamp, "owner_capability_observed_at": stamp}


def fixture_task(directory, enabled=True):
    value = original_tests.task("true" if enabled else "false")
    value["arguments"] = '-X utf8 -B "' + str(directory / "export_active_backup.py") + '"'
    value["working_directory"] = str(directory)
    value["xml"] = value["xml"].replace("<Arguments>old</Arguments>",
        "<Arguments>" + value["arguments"] + "</Arguments>").replace("<WorkingDirectory>C:\\Old</WorkingDirectory>",
        "<WorkingDirectory>" + str(directory) + "</WorkingDirectory>")
    return value


def owner_failure(task):
    value = purpose_tests.failed_record()
    value["original_task"] = task
    return m.canonical(value) + b"\n"


def purpose_inputs(original_raw):
    host = purpose_tests.host_report()
    transfer = {"schema": "amasi267_purpose_encrypted_transfer_v1", "source_sha": m.SOURCE,
        "request_sha256": m.REQUEST_SHA256, "recipient_sha256": REQUEST["recipient_sha256"],
        "nonce_hex": REQUEST["nonce_hex"], "ciphertext_base64": host["ciphertext_base64"]}
    raw_transfer = m.canonical(transfer) + b"\n"
    attempt = {"schema": "amasi267_purpose_owner_v1", "source_sha": m.SOURCE,
        "original_record_sha256": m.sha(original_raw), "request_sha256": m.REQUEST_SHA256,
        "phase": "complete", "started_at_unix": REQUEST["created_at_unix"] + 5,
        "activation_performed": False, "retry_permitted": False,
        "host_result": host, "fresh_diagnostic": purpose_tests.passing_diagnostic()}
    return m.canonical(attempt) + b"\n", raw_transfer


def pair_receipt(operation, original_sha, attempt=ATTEMPT, *, ok=True):
    return {"schema": "amasi267_live_pair_operation_v1", "operation": operation,
        "source_sha": m.SOURCE, "attempt_id": attempt, "publication_sha256": m.PUBLICATION_SHA256,
        "original_record_sha256": original_sha, "ok": ok,
        "reason_code": {"begin": "JOURNAL_STARTED", "pair": "LIVE_PAIRS_VERIFIED",
            "mounted": "MOUNTED_PAIRS_VERIFIED"}[operation] if ok else "SOURCE_CREDENTIALS_CHANGED",
        "private_journal_bound": True, "journal_created": operation == "begin",
        "mezan_network_called": operation == "pair", "http_requests_attempted": 5 if operation == "pair" else 0,
        "checks_passed": {"begin": 0, "pair": 5, "mounted": 1}[operation] if ok else 0,
        "purpose_pairing_verified": ok and operation != "begin", "purpose_credentials_unchanged": ok,
        "loaded_credentials_verified": ok and operation == "mounted", "business_writes_performed": False,
        "security_bookkeeping_may_have_occurred": operation == "pair", "retry_permitted": False,
        "started_at_unix": 1796880000, "completed_at_unix": 1796880001}


def admission_receipt(original_sha):
    stages = ("frozen_dependencies", "original_owner_failure", "transfer_packet", "program_authentication",
        "existing_shared_locks", "expected_frontier_before", "completed_purpose_journal", "prior_runtime_before",
        "cached_artifacts", "accepted_worker_101", "accepted_prepare_diagnostic", "expected_frontier_after",
        "prior_runtime_after", "private_snapshot_unchanged", "stable_observation")
    return {"schema": "amasi267_postpurpose_admission_v1", "source_sha": m.SOURCE, "ok": True,
        "read_only": True, "activation_performed": False, "provider_called": False,
        "transfer_performed": False, "live_pair_verified": False, "original_record_untouched": True,
        "windows_record_checked": True, "credential_readiness_checked": True,
        "checks": [{"stage": stage, "ok": True, "error_code": None} for stage in stages],
        "summary": {"program_files_verified": 20, "worker_files_verified": 101,
            "prior_worker_files_verified": 90, "prior_source_sha": "51ddec9ea34dfd6de98c1a4e4007ec9753b0029c",
            "prior_runtime_sha256": "53ced3811f6d4f7132679783bd2acd69bef8a84bd0ffa60f57a8d7a1761ffef0",
            "original_owner_record_sha256": original_sha, "transfer_sha256": m.TRANSFER_SHA256,
            "stage_entries_verified": 6, "purpose_journal_files_verified": 4, "purpose_files_verified": 10,
            "prior_credentials_preserved": True, "completed_purpose_journal_verified": True,
            "accepted_diagnostic_checks": 14, "prior_services_stable": True, "prior_loaded_runtime_verified": True,
            "later_paths_absent": True, "cached_assets_verified": True, "activation_stages_called": False,
            "local_read_commands": 36}}


def control_receipt(context, operation, attempt=ATTEMPT, *, outcome="success"):
    original_sha = m.sha(context.original_raw)
    value = {"schema": m.CONTROL_SCHEMA, "operation": operation, "source_sha": m.SOURCE,
        "attempt_id": attempt, "publication_sha256": m.PUBLICATION_SHA256,
        "original_record_sha256": original_sha, "ok": outcome == "success", "reason_code": "CONTROL_COMPLETE",
        "proof": None, "admission": None, "controller_invoked": False, "controller_result": None,
        "controller_exit": None, "gate_completed": False, "activation_may_have_started": False}
    if outcome != "success":
        value["reason_code"] = "HOST_OPERATION_REJECTED"
    if operation != "activate":
        value["proof"] = pair_receipt(operation, original_sha, attempt, ok=outcome == "success")
        if operation == "begin":
            value["admission"] = admission_receipt(original_sha)
        return value
    if outcome == "pregate":
        value["reason_code"] = "ACTIVATION_GATE_REJECTED_BEFORE_CONTROLLER"
        return value
    value.update(controller_invoked=True, activation_may_have_started=True,
        gate_completed=outcome != "postgate", controller_exit=0)
    value["controller_result"] = dict(original_tests.stage_value("activate", active=True),
        backup_capture_verified=True, backup_scope="chatwoot-active-v2-267-owner-test")
    if outcome in {"rollback", "rollback_task_drift"}:
        value["controller_exit"] = 1
        value["controller_result"] = original_tests.stage_value("activate", ok=False, safe=True,
            reason="PRESTART_ROLLBACK_VERIFIED")
    elif outcome == "postgate":
        value["reason_code"] = "ACTIVATION_POST_GATE_REJECTED"
    return value


@contextlib.contextmanager
def supplementary_package(folder, *, publication=None):
    sources = {name: (HERE / name).read_bytes() for name in m.EXPECTED_MEMBERS if name != m.PUBLICATION_NAME}
    publication = fresh_publication() if publication is None else publication
    sources[m.PUBLICATION_NAME] = m.canonical(publication) + b"\n"
    path = folder / m.PACKAGE_NAME
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, raw in sources.items():
            archive.writestr(name, raw)
    raw = path.read_bytes()
    with mock.patch.multiple(m, PACKAGE_SHA256=m.sha(raw), PACKAGE_BYTES=len(raw),
            PACKAGE_MEMBERS={k: m.sha(v) for k, v in sources.items()},
            PUBLICATION_SHA256=m.sha(m.canonical(publication) + b"\n")):
        yield path, sources


class LocalAdmission(unittest.TestCase):
    def test_unbuilt_refuses_before_read_write_process_or_network(self):
        with mock.patch.object(m, "PACKAGE_SHA256", "UNBUILT"), \
             mock.patch.object(m, "read_plain", side_effect=AssertionError("read")) as read, \
             mock.patch.object(m.subprocess, "run", side_effect=AssertionError("process")) as process:
            with self.assertRaisesRegex(m.Blocked, "FINAL_REVIEWED_CONTINUATION_BUILD_REQUIRED"):
                m.load_inputs(Path("unaccessed"))
        read.assert_not_called(); process.assert_not_called()

    def test_original_reviewed_sources_and_all_seven_package_members_authenticate(self):
        self.assertEqual(m.sha((HERE / m.OWNER_NAME).read_bytes()), m.OWNER_SHA256)
        self.assertEqual(len((HERE / m.OWNER_NAME).read_bytes()), m.OWNER_BYTES)
        owner.inspect_program(HERE / owner.PACKAGE_NAME)
        with tempfile.TemporaryDirectory() as td, supplementary_package(Path(td)) as (path, sources):
            loaded, request, publication, _ = m.load_package(path)
            self.assertEqual(loaded, sources)
            self.assertEqual(request, REQUEST)
            self.assertEqual(publication, m.parse(sources[m.PUBLICATION_NAME]))
            for name, pin in m.FROZEN_SOURCES.items():
                self.assertEqual(m.sha(loaded[name]), pin)

    def test_package_tampering_and_unapproved_inventory_fail_before_loading_code(self):
        with tempfile.TemporaryDirectory() as td, supplementary_package(Path(td)) as (path, sources):
            raw = path.read_bytes()
            path.write_bytes(raw + b"unreviewed")
            with self.assertRaisesRegex(m.Blocked, "CONTINUATION_PACKAGE_HASH_MISMATCH"):
                m.load_package(path)
            path.write_bytes(raw)
            pins = dict(m.PACKAGE_MEMBERS, **{"unexpected.py": "a" * 64})
            with mock.patch.object(m, "PACKAGE_MEMBERS", pins), self.assertRaises(m.Blocked):
                m.load_package(path)
            pins = dict(m.PACKAGE_MEMBERS)
            pins["diagnose267_prepare_host.py"] = "a" * 64
            with mock.patch.object(m, "PACKAGE_MEMBERS", pins), self.assertRaises(m.Blocked):
                m.load_package(path)

    def test_package_member_hash_is_not_replaced_by_outer_zip_pin(self):
        with tempfile.TemporaryDirectory() as td, supplementary_package(Path(td)) as (path, sources):
            sources[m.PAIR_NAME] += b"\n# unreviewed\n"
            with zipfile.ZipFile(path, "w") as archive:
                for name, raw in sources.items():
                    archive.writestr(name, raw)
            raw = path.read_bytes()
            with mock.patch.multiple(m, PACKAGE_SHA256=m.sha(raw), PACKAGE_BYTES=len(raw)), \
                 self.assertRaisesRegex(m.Blocked, "CONTINUATION_MEMBER_HASH_MISMATCH"):
                m.load_package(path)

    def test_purpose_completion_binds_exact_failure_ciphertext_and_all_fourteen_checks(self):
        original = owner_failure(fixture_task(Path("C:/old")))
        raw, transfer = purpose_inputs(original)
        with mock.patch.object(m, "TRANSFER_SHA256", m.sha(transfer)):
            m.validate_completed_purpose(raw, original, transfer, REQUEST)
            changes = ({"phase": "host_requested"}, {"activation_performed": True}, {"retry_permitted": True},
                {"started_at_unix": True}, {"original_record_sha256": "0" * 64}, {"unexpected": "secret"})
            for change in changes:
                altered = m.parse(raw); altered.update(change)
                with self.subTest(change=change), self.assertRaises(m.Blocked):
                    m.validate_completed_purpose(m.canonical(altered), original, transfer, REQUEST)
            for target in ("checks", "credential_metadata"):
                altered = m.parse(raw)
                altered["fresh_diagnostic"][target][-1] = copy.deepcopy(altered["fresh_diagnostic"][target][0])
                with self.subTest(target=target), self.assertRaises(m.Blocked):
                    m.validate_completed_purpose(m.canonical(altered), original, transfer, REQUEST)
            altered = m.parse(raw); altered["host_result"]["old_credentials_preserved"] = False
            with self.assertRaises(m.Blocked):
                m.validate_completed_purpose(m.canonical(altered), original, transfer, REQUEST)
            with self.assertRaisesRegex(m.Blocked, "PURPOSE_TRANSFER_HASH_MISMATCH"):
                m.validate_completed_purpose(raw, original, transfer + b" ", REQUEST)

    def test_retained_failure_uses_the_original_strict_validator(self):
        frontier = m.module_from((HERE / "resume267_frontier_host.py").read_bytes(), "frozen_frontier", "<fixture>")
        raw = owner_failure(fixture_task(Path("C:/old")))
        frontier.validate_owner_failure(raw)
        for change in ({"activation_requested": True}, {"phase": "activate"}, {"prior_windows_task_resumed": True},
                       {"capture-prior-backup": {}}, {"reason_code": "SOMETHING_ELSE"}):
            altered = m.parse(raw); altered.update(change)
            with self.subTest(change=change), self.assertRaises(Exception):
                frontier.validate_owner_failure(m.canonical(altered))

    def test_immutable_records_reject_changes_symlinks_and_hardlinks(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "original.json"; path.write_bytes(b"original")
            immutable = m.ImmutableInputs([(path, b"original")]); immutable.unchanged()
            path.write_bytes(b"modified")
            with self.assertRaises(m.Blocked):
                immutable.unchanged()
            path.unlink(); path.symlink_to(Path(td) / "missing")
            self.assertFalse(m.absent(path))
            with self.assertRaises(m.Blocked):
                m.read_plain(path)
            path.unlink(); path.write_bytes(b"original"); os.link(path, Path(td) / "second")
            with self.assertRaises(m.Blocked):
                m.read_plain(path)

    def test_json_does_not_accept_duplicate_or_nonfinite_evidence(self):
        for raw in (b'{"ok":false,"ok":true}', b'{"value":NaN}', b'{"value":Infinity}'):
            with self.subTest(raw=raw), self.assertRaises(m.Blocked):
                m.parse(raw)

    def test_missing_original_owner_has_readable_failure_and_no_attempt(self):
        with tempfile.TemporaryDirectory() as td, supplementary_package(Path(td)), \
             mock.patch.object(m.subprocess, "run", side_effect=AssertionError("unexpected process")):
            with self.assertRaisesRegex(m.Blocked, "ORIGINAL_REVIEWED_OWNER_FILE_MISSING"):
                m.load_inputs(Path(td))
            self.assertEqual({p.name for p in Path(td).iterdir()}, {m.PACKAGE_NAME})

    def test_publication_freshness_requires_utc_both_clocks_and_exact_six_hour_bound(self):
        with mock.patch.object(m.time, "time", return_value=NOW):
            m.validate_publication_freshness(fresh_publication(NOW))
            boundary = m.dt.datetime.fromtimestamp(NOW - 21600, m.dt.timezone.utc).isoformat()
            m.validate_publication_freshness({"verified_at": boundary, "owner_capability_observed_at": boundary})
            for key in ("verified_at", "owner_capability_observed_at"):
                for stamp in (NOW - 21601, NOW + 1):
                    value = fresh_publication(NOW)
                    value[key] = m.dt.datetime.fromtimestamp(stamp, m.dt.timezone.utc).isoformat()
                    with self.subTest(key=key, stamp=stamp), self.assertRaises(m.Blocked):
                        m.validate_publication_freshness(value)
            for text in ("2026-12-10T00:00:00", "2026-12-10T00:00:00+03:00", "bad"):
                value = fresh_publication(NOW); value["verified_at"] = text
                with self.subTest(text=text), self.assertRaises(m.Blocked):
                    m.validate_publication_freshness(value)

    def test_renewal_keeps_original_expired_attestation_and_enforces_fresh_six_hour_boundary(self):
        value = renewed_publication()
        original_raw = m.canonical(value["publication"]) + b"\n"
        self.assertEqual(m.sha(original_raw), m.ORIGINAL_PUBLICATION_SHA256)
        with mock.patch.object(m.time, "time", return_value=RENEWED_NOW):
            with self.assertRaisesRegex(m.Blocked, "REVIEWED_PUBLICATION_EXPIRED_OR_FUTURE"):
                m.validate_publication_freshness(value["publication"])
            m.validate_publication_freshness(value)
        self.assertEqual(m.canonical(value["publication"]) + b"\n", original_raw)
        boundary = renewed_publication(RENEWED_NOW - 21600 + 10)
        with mock.patch.object(m.time, "time", return_value=RENEWED_NOW):
            m.validate_publication_freshness(boundary)
        with mock.patch.object(m.time, "time", return_value=RENEWED_NOW + 1), \
             self.assertRaisesRegex(m.Blocked, "REVIEWED_PUBLICATION_EXPIRED_OR_FUTURE"):
            m.validate_publication_freshness(boundary)

    def test_renewal_rejects_original_rewrite_fake_hashes_and_contradictory_observations(self):
        changes = (
            ((), {"publication_sha256": "0" * 64}),
            ((), {"official_stdout_sha256": "0" * 64}),
            ((), {"owner_capability_verified": 1}),
            ((), {"schema": "amasi267_mezan_purpose_publication_v3"}),
            ((), {"unexpected": True}),
            (("publication",), {"verified_at": iso(RENEWED_NOW - 1)}),
            (("publication",), {"platform_version": "abcdef0"}),
            (("revalidation",), {"original_publication_sha256": "0" * 64}),
            (("revalidation",), {"original_official_stdout_sha256": "0" * 64}),
            (("revalidation",), {"read_only": False}),
            (("revalidation",), {"publication_performed": True}),
            (("revalidation",), {"activation_performed": True}),
            (("revalidation",), {"configuration_changed": True}),
            (("revalidation",), {"guard_inactive_after": False}),
            (("revalidation",), {"frontend_checked_requests_per_round": [772, 772, 771]}),
            (("revalidation",), {"frontend_checked_requests_per_round": [772, True, 772]}),
            (("revalidation",), {"started_at": "2026-12-10T13:00:00"}),
            (("revalidation",), {"started_at": iso(RENEWED_NOW - 1)}),
            (("revalidation",), {"boot_started_at_observations": []}),
            (("revalidation",), {"boot_started_at_observations": [iso(RENEWED_NOW + 400)]}),
        )
        for path, change in changes:
            value = renewed_publication(); target = value
            for name in path:
                target = target[name]
            target.update(change)
            with self.subTest(path=path, change=change), \
                 mock.patch.object(m.time, "time", return_value=RENEWED_NOW), self.assertRaises(m.Blocked):
                m.validate_publication_freshness(value)

    def test_invalid_renewal_or_expired_original_is_rejected_by_admission_before_task_or_attempt(self):
        invalid = renewed_publication(); invalid["publication"]["verified_at"] = iso(RENEWED_NOW - 1)
        future = renewed_publication(RENEWED_NOW + 60)
        old = renewed_publication(RENEWED_NOW - 21601)
        cases = (renewed_publication()["publication"], old, future, invalid)
        for value in cases:
            with self.subTest(schema=value["schema"]), tempfile.TemporaryDirectory() as td:
                folder = Path(td); parent = folder / "AMASI/OVH-Setup/chatwoot-migration"
                parent.mkdir(parents=True)
                original = owner_failure(fixture_task(parent / "old"))
                original_path = parent / m.ORIGINAL_NAME; original_path.write_bytes(original)
                (folder / m.OWNER_NAME).write_bytes((HERE / m.OWNER_NAME).read_bytes())
                with supplementary_package(folder, publication=value), \
                     mock.patch.object(owner, "WINDOWS_PARENT", parent), \
                     mock.patch.dict(m.os.environ, {"LOCALAPPDATA": str(folder)}), \
                     mock.patch.object(m.time, "time", return_value=RENEWED_NOW), \
                     mock.patch.object(m, "module_from", return_value=owner), \
                     mock.patch.object(owner, "task_operation", side_effect=AssertionError("task mutation")) as task, \
                     mock.patch.object(m.subprocess, "run", side_effect=AssertionError("process")) as process, \
                     self.assertRaises(m.Blocked):
                    m.load_inputs(folder)
                task.assert_not_called(); process.assert_not_called()
                self.assertFalse((parent / m.ATTEMPT_NAME).exists())
                self.assertEqual(original_path.read_bytes(), original)

    def test_admission_reuses_cache_with_no_download_transfer_or_original_main(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td); parent = folder / "AMASI/OVH-Setup/chatwoot-migration"
            parent.mkdir(parents=True); old = parent / "old"; old.mkdir(); new = parent / "new"
            (folder / m.OWNER_NAME).write_bytes((HERE / m.OWNER_NAME).read_bytes())
            (folder / owner.PACKAGE_NAME).write_bytes((HERE / owner.PACKAGE_NAME).read_bytes())
            task = fixture_task(old); original = owner_failure(task); purpose, transfer = purpose_inputs(original)
            (parent / m.ORIGINAL_NAME).write_bytes(original)
            (parent / m.PURPOSE_ATTEMPT_NAME).write_bytes(purpose)
            (folder / m.TRANSFER_NAME).write_bytes(transfer)
            cache = folder / "AMASI-267-Verified-Inputs"; cache.mkdir()
            (cache / owner.MANIFEST_NAME).write_bytes((HERE.parent / "published-267-manifest-reconstructed.json").read_bytes())
            (cache / owner.BUNDLE_NAME).write_bytes(b"synthetic cached bundle, inspected by a stub")
            for directory, pins in ((parent, owner.PARENT_PINS), (old, owner.WINDOWS_PINS)):
                for name in pins:
                    (directory / name).write_bytes(b"synthetic pinned helper, authenticated by a stub")
            real_module_from = m.module_from
            def modules(raw, name, path):
                return owner if name == "original267_owner_continuation" else real_module_from(raw, name, path)
            with supplementary_package(folder), \
                 mock.patch.multiple(owner, WINDOWS_PARENT=parent, OLD_WINDOWS=old, NEW_WINDOWS=new), \
                 mock.patch.dict(m.os.environ, {"LOCALAPPDATA": str(folder)}), \
                 mock.patch.object(m, "TRANSFER_SHA256", m.sha(transfer)), \
                 mock.patch.object(m, "module_from", side_effect=modules), \
                 mock.patch.object(owner, "pinned_file"), \
                 mock.patch.object(owner, "inspect_release_zip") as cached, \
                 mock.patch.object(owner, "executable", side_effect=lambda x: x), \
                 mock.patch.object(owner, "task_operation", return_value=task), \
                 mock.patch.object(owner, "download_asset", side_effect=AssertionError("redownload")) as download, \
                 mock.patch.object(owner, "transfer", side_effect=AssertionError("retransfer")) as retransmit, \
                 mock.patch.object(owner, "main", side_effect=AssertionError("old main")) as oldmain, \
                 mock.patch.object(owner, "command", side_effect=AssertionError("network")) as network:
                context = m.load_inputs(folder)
                self.assertEqual(context.original_raw, original)
                self.assertFalse(context.attempt_path.exists())
                cached.assert_called_once_with(cache / owner.BUNDLE_NAME)
                download.assert_not_called(); retransmit.assert_not_called(); oldmain.assert_not_called(); network.assert_not_called()
                self.assertEqual((parent / m.ORIGINAL_NAME).read_bytes(), original)
                with mock.patch.object(owner, "inspect_release_zip", side_effect=owner.Blocked("CACHED_BUNDLE_REJECTED")), \
                     self.assertRaisesRegex(owner.Blocked, "CACHED_BUNDLE_REJECTED"):
                    m.load_inputs(folder)
                self.assertFalse(context.attempt_path.exists())
                (cache / owner.BUNDLE_NAME).unlink()
                with self.assertRaisesRegex(m.Blocked, "VERIFIED_RELEASE_BUNDLE_MISSING"):
                    m.load_inputs(folder)
                self.assertFalse(context.attempt_path.exists())


class ReceiptAndTransport(unittest.TestCase):
    def setUp(self):
        self.publication = mock.patch.object(m, "PUBLICATION_SHA256", PUBLICATION_PIN)
        self.publication.start(); self.addCleanup(self.publication.stop)
        self.context = types.SimpleNamespace(original_raw=b"synthetic original", owner=owner,
            immutable=types.SimpleNamespace(unchanged=lambda: None), ssh="synthetic-ssh")

    def test_complete_peer_receipts_accepted_without_private_fields(self):
        for operation in ("begin", "pair", "mounted", "activate"):
            m.validate_control(self.context, control_receipt(self.context, operation), operation, ATTEMPT)

    def test_partial_pair_evidence_or_secret_extra_fields_rejected(self):
        mutations = ({"checks_passed": 4}, {"http_requests_attempted": 4}, {"purpose_credentials_unchanged": False},
            {"purpose_pairing_verified": False}, {"loaded_credentials_verified": True}, {"retry_permitted": True},
            {"business_writes_performed": True}, {"private_key": "synthetic-secret"}, {"attempt_id": "b" * 32},
            {"publication_sha256": "e" * 64}, {"security_bookkeeping_may_have_occurred": False})
        for change in mutations:
            value = pair_receipt("pair", m.sha(self.context.original_raw)); value.update(change)
            with self.subTest(change=change), self.assertRaises(m.Blocked):
                m.validate_pair_receipt(value, "pair", ATTEMPT, m.sha(self.context.original_raw))

    def test_admission_counts_and_all_fifteen_stage_order_are_required(self):
        valid = admission_receipt(m.sha(self.context.original_raw))
        for key, number in (("worker_files_verified", 100), ("purpose_files_verified", 6),
                            ("stage_entries_verified", 5), ("accepted_diagnostic_checks", 13)):
            altered = copy.deepcopy(valid); altered["summary"][key] = number
            with self.subTest(key=key), self.assertRaises(m.Blocked):
                m.validate_admission(altered, m.sha(self.context.original_raw))
        altered = copy.deepcopy(valid); altered["checks"].reverse()
        with self.assertRaises(m.Blocked):
            m.validate_admission(altered, m.sha(self.context.original_raw))

    def test_original_success_cannot_hide_a_failed_post_gate(self):
        value = control_receipt(self.context, "activate", outcome="postgate")
        m.validate_control(self.context, value, "activate", ATTEMPT)
        value["ok"] = True; value["reason_code"] = "CONTROL_COMPLETE"
        with self.assertRaisesRegex(m.Blocked, "ACTIVATION_GATE_NOT_COMPLETED"):
            m.validate_control(self.context, value, "activate", ATTEMPT)

    def test_transport_checks_exit_shape_and_output_bound_without_retry(self):
        good = m.canonical(control_receipt(self.context, "pair"))
        cases = ((255, good), (1, good), (0, b"not-json"), (0, b"x" * (m.MAX_CONTROL + 1)))
        for code, raw in cases:
            with self.subTest(code=code, size=len(raw)), mock.patch.object(m, "host_bootstrap", return_value=b"fixed"), \
                 mock.patch.object(owner, "ssh_args", return_value=["ssh"]), \
                 mock.patch.object(m.subprocess, "run", return_value=types.SimpleNamespace(returncode=code, stdout=raw)) as run:
                with self.assertRaises(Exception):
                    m.remote_control(self.context, "pair", ATTEMPT)
                self.assertEqual(run.call_count, 1)
        with mock.patch.object(m, "host_bootstrap", return_value=b"fixed"), \
             mock.patch.object(owner, "ssh_args", return_value=["ssh"]), \
             mock.patch.object(m.subprocess, "run", side_effect=subprocess.TimeoutExpired("ssh", 240)) as run:
            with self.assertRaisesRegex(m.Blocked, "HOST_CONTROL_CONNECTION_UNKNOWN_NO_RETRY"):
                m.remote_control(self.context, "pair", ATTEMPT)
            self.assertEqual(run.call_count, 1)


class Sequence(unittest.TestCase):
    def run_case(self, directory, outcome="success", *, preexisting=False, publication=None, now=NOW):
        parent = directory / "parent"; parent.mkdir()
        old, new = parent / "old", parent / "new"
        original_task = fixture_task(old)
        original = owner_failure(original_task)
        purpose, transfer = purpose_inputs(original)
        original_path = parent / m.ORIGINAL_NAME; original_path.write_bytes(original)
        purpose_path = parent / m.PURPOSE_ATTEMPT_NAME; purpose_path.write_bytes(purpose)
        transfer_path = parent / m.TRANSFER_NAME; transfer_path.write_bytes(transfer)
        attempt_path = parent / m.ATTEMPT_NAME
        if preexisting:
            attempt_path.write_bytes(b"retain prior continuation exactly")
        context = types.SimpleNamespace(owner=owner, original_task=original_task,
            original_raw=original, purpose_raw=purpose, transfer_raw=transfer, attempt_path=attempt_path,
            powershell="synthetic-powershell", ssh="synthetic-ssh",
            publication=publication if publication is not None else fresh_publication(
                now - 21601 if outcome == "publication_expired" else now + 2 if outcome == "publication_future" else now),
            immutable=m.ImmutableInputs([(original_path, original), (purpose_path, purpose), (transfer_path, transfer)]))
        current = dict(original_task); calls = []; intents = []
        windows = dict(original_tests.stage_value("windows-bundle", safe=True), profile_sha256="a" * 64,
            files={name: base64.b64encode(("# " + name + "\n").encode()).decode() for name in owner.WINDOWS_PINS},
            windows_pins={name: m.sha(("# " + name + "\n").encode()) for name in owner.WINDOWS_PINS})
        def observed(label, phase=None):
            calls.append(label)
            state = m.parse(attempt_path.read_bytes())
            intents.append(state["phase"])
            if phase is not None:
                self.assertEqual(state["phase"], phase)
            self.assertEqual(original_path.read_bytes(), original)
        def task(_powershell, operation, prior=None):
            nonlocal current
            phase = {"disable": "disable_windows_backup_requested", "switch": "windows_task_switch_requested"}.get(operation)
            observed("task:" + operation, phase)
            if operation == "disable":
                self.assertEqual(prior, current)
                current = fixture_task(old, False)
            elif operation == "switch":
                self.assertEqual(prior, current)
                current = fixture_task(new, False)
            elif operation == "enable":
                self.assertEqual(prior, current)
                current = fixture_task(new if current["working_directory"] == str(new) else old, True)
            return dict(current)
        def stages(_ssh, stage):
            phase = {"windows-bundle": "windows_bundle_requested", "preflight": "preflight_requested",
                     "finalize": "finalize_requested"}.get(stage, stage + "_requested")
            observed("host:" + stage, phase)
            if stage == "prepare" and outcome == "prepare_unknown":
                raise owner.Blocked("HOST_STAGE_CONNECTION_UNKNOWN_NO_RETRY")
            if stage == "windows-bundle":
                return copy.deepcopy(windows)
            if stage == "finalize":
                value = original_tests.finalized_fixture()
                if outcome == "bank_missing":
                    value["loaded_runtime"]["bank_entries"] = 33
                return value
            return original_tests.stage_value(stage, safe=True)
        def control(_context, operation, attempt):
            nonlocal current
            phase = {"begin": "host_begin_requested", "pair": "live_pairing_requested",
                "activate": "activation_requested", "mounted": "mounted_pair_proof_requested"}[operation]
            observed("control:" + operation, phase)
            if outcome == operation + "_unknown":
                raise m.Blocked("HOST_CONTROL_CONNECTION_UNKNOWN_NO_RETRY")
            if operation == "activate" and outcome in {"pregate", "postgate", "rollback", "rollback_task_drift"}:
                if outcome == "rollback_task_drift":
                    current = dict(current, state="Unknown")
                return m.validate_control(context, control_receipt(context, operation, attempt, outcome=outcome), operation, attempt)
            value = control_receipt(context, operation, attempt,
                outcome="failure" if outcome == operation + "_failed" else "success")
            if operation == "pair" and outcome == "original_changed":
                original_path.write_bytes(b"changed original by another process")
            return m.validate_control(context, value, operation, attempt)
        def exported(_python, directory, pins, scope):
            kind = "old" if directory == old else "new"
            observed("export:" + kind, "prior_offhost_export_requested" if kind == "old" else "new_offhost_export_requested")
            if kind == "new" and outcome == "new_export_failed":
                raise owner.Blocked("OFFHOST_BACKUP_EXPORT_REVIEW_REQUIRED")
            return {"snapshot_id": "synthetic", "cipher_bytes": 123, "cipher_sha256": "e" * 64,
                    "remote_export_acknowledged": True}
        def install(*_):
            observed("install:windows", "windows_helpers_install_requested")
        stream = io.StringIO()
        with mock.patch.multiple(owner, WINDOWS_PARENT=parent, OLD_WINDOWS=old, NEW_WINDOWS=new), \
             mock.patch.object(m, "PUBLICATION_SHA256", PUBLICATION_PIN), \
             mock.patch.object(m.time, "time", return_value=now), \
             mock.patch.object(m, "remote_control", side_effect=control), \
             mock.patch.object(owner, "task_operation", side_effect=task), \
             mock.patch.object(owner, "host_stage", side_effect=stages), \
             mock.patch.object(owner, "export_backup", side_effect=exported), \
             mock.patch.object(owner, "install_windows_sources", side_effect=install), \
             mock.patch.object(owner, "download_asset", side_effect=AssertionError("redownload")), \
             mock.patch.object(owner, "transfer", side_effect=AssertionError("retransfer")), \
             mock.patch.object(owner, "main", side_effect=AssertionError("old-main")), \
             contextlib.redirect_stdout(stream):
            report = m.execute_continuation(context)
            second = m.execute_continuation(context) if outcome.endswith("_unknown") else None
        raw = attempt_path.read_bytes() if attempt_path.exists() else b""
        record = m.parse(raw) if raw and not preexisting else None
        return types.SimpleNamespace(report=report, calls=calls, intents=intents, record=record,
            raw=raw, task=current, output=stream.getvalue(), original=original,
            original_after=original_path.read_bytes(), purpose=purpose, purpose_after=purpose_path.read_bytes(), second=second)

    def test_full_sequence_uses_original_stages_and_preserves_records_task_and_handset_limit(self):
        with tempfile.TemporaryDirectory() as td:
            result = self.run_case(Path(td))
        self.assertTrue(result.report["ok"], result.report)
        expected = ["control:begin", "host:prepare", "host:capture-prior-backup", "export:old",
            "host:windows-bundle", "host:preflight", "control:pair", "task:disable", "control:activate",
            "control:mounted", "install:windows", "task:switch", "export:new", "host:finalize", "task:enable"]
        self.assertEqual([x for x in result.calls if x != "task:inspect"], expected)
        self.assertEqual(result.record["phase"], "complete")
        self.assertEqual(result.original_after, result.original)
        self.assertEqual(result.purpose_after, result.purpose)
        self.assertEqual(result.report["bank_entries"], 34)
        self.assertTrue(result.report["knowledge34_loaded"])
        self.assertFalse(result.report["handset_verified"])
        self.assertTrue(owner.task_enabled(result.task))
        self.assertIn("AMASI267_CONTINUE_LIVE_PAIRING_RUNNING", result.output)
        self.assertIn("AMASI267_CONTINUE_ACTIVATION_AND_BACKUP_VERIFIED", result.output)

    def test_existing_continuation_is_not_overwritten_or_retried(self):
        with tempfile.TemporaryDirectory() as td:
            result = self.run_case(Path(td), preexisting=True)
        self.assertEqual(result.raw, b"retain prior continuation exactly")
        self.assertEqual(result.calls, [])
        self.assertFalse(result.report["ok"])
        self.assertEqual(result.report["reason_code"], "CONTINUATION_ATTEMPT_EXISTS_NO_RETRY")

    def test_fresh_renewal_completes_existing_sequence_without_changing_record_names(self):
        value = renewed_publication()
        original = copy.deepcopy(value["publication"])
        with tempfile.TemporaryDirectory() as td:
            result = self.run_case(Path(td), publication=value, now=RENEWED_NOW)
        self.assertTrue(result.report["ok"], result.report)
        self.assertEqual(result.record["phase"], "complete")
        self.assertEqual(result.original_after, result.original)
        self.assertEqual(result.purpose_after, result.purpose)
        self.assertEqual(value["publication"], original)
        self.assertEqual(m.ATTEMPT_NAME, "activation-267-e478f145-continuation-v1.json")
        self.assertEqual(m.PACKAGE_NAME, "AMASI-267-Continuation-Renewed.zip")
        self.assertEqual(m.MAX_PUBLICATION_AGE, 21600)

    def test_stale_future_or_forged_renewal_stops_before_record_and_any_ssh(self):
        altered = renewed_publication(); altered["publication"]["verified_at"] = iso(RENEWED_NOW - 1)
        for value in (renewed_publication(RENEWED_NOW - 21601), renewed_publication(RENEWED_NOW + 60), altered):
            with self.subTest(value=value["revalidation"]["completed_at"]), tempfile.TemporaryDirectory() as td:
                result = self.run_case(Path(td), publication=value, now=RENEWED_NOW)
            self.assertFalse(result.report["ok"])
            self.assertFalse(result.report["activation_requested"])
            self.assertFalse(result.report["activation_performed"])
            self.assertEqual(result.calls, [])
            self.assertEqual(result.raw, b"")
            self.assertEqual(result.original_after, result.original)
            self.assertEqual(result.purpose_after, result.purpose)

    def test_expired_or_future_publication_stops_before_record_and_any_ssh(self):
        for outcome in ("publication_expired", "publication_future"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as td:
                result = self.run_case(Path(td), outcome)
            self.assertFalse(result.report["ok"])
            self.assertEqual(result.report["reason_code"], "REVIEWED_PUBLICATION_EXPIRED_OR_FUTURE")
            self.assertEqual(result.calls, [])
            self.assertEqual(result.raw, b"")
            self.assertEqual(result.original_after, result.original)

    def test_uncertain_ssh_retains_intent_without_retry_or_task_resume(self):
        for outcome in ("begin_unknown", "prepare_unknown", "pair_unknown", "activate_unknown", "mounted_unknown"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as td:
                result = self.run_case(Path(td), outcome)
            self.assertFalse(result.report["ok"])
            self.assertFalse(result.second["ok"])
            self.assertEqual(result.second["reason_code"], "CONTINUATION_ATTEMPT_EXISTS_NO_RETRY")
            self.assertNotIn("task:enable", result.calls)
            self.assertNotIn("host:finalize", result.calls)
            self.assertEqual(result.original_after, result.original)
            if outcome == "activate_unknown":
                self.assertTrue(result.report["activation_outcome_unknown"])
                self.assertEqual(result.task["state"], "Disabled")

    def test_pairing_failure_precedes_task_disable_and_activation(self):
        with tempfile.TemporaryDirectory() as td:
            result = self.run_case(Path(td), "pair_failed")
        self.assertFalse(result.report["ok"])
        self.assertNotIn("task:disable", result.calls)
        self.assertNotIn("control:activate", result.calls)
        self.assertTrue(owner.task_enabled(result.task))

    def test_gate_rejection_before_controller_is_distinct_and_leaves_conservative_task(self):
        with tempfile.TemporaryDirectory() as td:
            result = self.run_case(Path(td), "pregate")
        self.assertFalse(result.report["ok"])
        self.assertFalse(result.report["activation_performed"])
        self.assertFalse(result.report["activation_outcome_unknown"])
        self.assertFalse(result.record["activation_control"]["controller_invoked"])
        self.assertNotIn("task:enable", result.calls)
        self.assertEqual(result.task["state"], "Disabled")

    def test_post_gate_failure_retains_original_activation_receipt_without_success(self):
        with tempfile.TemporaryDirectory() as td:
            result = self.run_case(Path(td), "postgate")
        self.assertFalse(result.report["ok"])
        self.assertTrue(result.report["activation_performed"])
        self.assertFalse(result.report["activation_outcome_unknown"])
        self.assertTrue(result.record["activate"]["ok"])
        self.assertFalse(result.record["activation_control"]["gate_completed"])
        self.assertNotIn("task:enable", result.calls)
        self.assertNotIn("control:mounted", result.calls)

    def test_only_original_safe_rollback_and_unchanged_task_allow_old_resume(self):
        for outcome in ("rollback", "rollback_task_drift"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as td:
                result = self.run_case(Path(td), outcome)
            self.assertFalse(result.report["ok"])
            self.assertEqual(result.report["prior_windows_task_resumed"], outcome == "rollback")
            self.assertEqual("task:enable" in result.calls, outcome == "rollback")
            self.assertNotIn("task:switch", result.calls)

    def test_original_record_changed_during_pairing_blocks_next_mutation(self):
        with tempfile.TemporaryDirectory() as td:
            result = self.run_case(Path(td), "original_changed")
        self.assertFalse(result.report["ok"])
        self.assertEqual(result.report["reason_code"], "ORIGINAL_OR_REVIEWED_INPUT_CHANGED")
        self.assertNotIn("task:disable", result.calls)
        self.assertEqual(result.original_after, b"changed original by another process")

    def test_new_export_or_loaded_bank_failure_never_enables_successor_task(self):
        for outcome in ("new_export_failed", "bank_missing"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as td:
                result = self.run_case(Path(td), outcome)
            self.assertFalse(result.report["ok"])
            self.assertTrue(result.report["activation_performed"])
            self.assertNotIn("task:enable", result.calls)
            self.assertEqual(result.task["state"], "Disabled")
            if outcome == "new_export_failed":
                self.assertNotIn("host:finalize", result.calls)


class HostBootstrap(unittest.TestCase):
    def run_bootstrap(self, operation, *, gate="success", source_tamper=False):
        context = types.SimpleNamespace(original_raw=b"synthetic original", owner=owner)
        activation = control_receipt(context, "activate")["controller_result"]
        proof = pair_receipt("begin" if operation == "begin" else operation if operation != "activate" else "pair",
                             m.sha(context.original_raw))
        admission = admission_receipt(m.sha(context.original_raw))
        frontier_raw = ("class Snapshot: pass\n"
            "def admit(*args): return " + repr(admission) + ",Snapshot()\n").encode()
        pair_raw = ("import contextlib\n"
            "def begin(snapshot,*args):\n assert type(snapshot).__name__=='Snapshot'\n return " + repr(proof) + "\n"
            "def run_pairing(*args):return " + repr(proof) + "\n"
            "def verify_mounted(*args):return " + repr(proof) + "\n"
            "@contextlib.contextmanager\ndef activation_gate(*args):\n"
            + (" raise RuntimeError('synthetic private secret')\n" if gate == "pregate" else "")
            + " yield\n" + (" raise RuntimeError('synthetic private secret')\n" if gate == "postgate" else "")).encode()
        diag_raw = ("import json,types\n"
            "def main(args):\n assert args==['--stage','activate']\n print(json.dumps(" + repr(activation) + "))\n return 0\n"
            "def authenticate(members):return types.SimpleNamespace(main=main)\n").encode()
        sources = {m.NEW_FRONTIER_NAME: frontier_raw, m.PAIR_NAME: pair_raw,
            "diagnose267_prepare_host.py": diag_raw, "resume267_frontier_host.py": b"# original frozen source fixture\n",
            "provision267_purpose_host.py": b"# provision fixture\n", m.PUBLICATION_NAME: b"{}",
            m.REQUEST_NAME: b"{}"}
        pins = {k: m.sha(v) for k, v in sources.items()}
        if source_tamper:
            sources[m.PAIR_NAME] += b"# modified\n"
        globals_ = {"OPERATION": operation, "ATTEMPT_ID": ATTEMPT, "SOURCE": m.SOURCE,
            "PUBLICATION_SHA": m.PUBLICATION_SHA256, "ORIGINAL_SHA": m.sha(context.original_raw),
            "HOST_PIN": m.sha(b"synthetic-machine"), "MEMBERS": {}, "SOURCE_PINS": pins,
            "SOURCE_B64": {k: base64.b64encode(v).decode() for k, v in sources.items()},
            "ORIGINAL_B64": base64.b64encode(context.original_raw).decode(),
            "TRANSFER_B64": base64.b64encode(b"synthetic ciphertext").decode()}
        stream = io.StringIO()
        with mock.patch.object(os, "geteuid", return_value=0), \
             mock.patch.object(Path, "read_bytes", return_value=b"synthetic-machine\n"), \
             contextlib.redirect_stdout(stream), self.assertRaises(SystemExit) as exited:
            exec(compile(m.HOST_CONTROL, "<synthetic-bootstrap>", "exec"), globals_)
        return exited.exception.code, m.parse(stream.getvalue()), stream.getvalue()

    def test_same_process_begin_uses_original_admission_snapshot(self):
        code, report, _ = self.run_bootstrap("begin")
        self.assertEqual(code, 0)
        self.assertTrue(report["ok"])
        self.assertTrue(report["admission"]["ok"])
        self.assertTrue(report["proof"]["journal_created"])

    def test_post_yield_gate_failure_preserves_controller_receipt_and_nonzero_exit(self):
        code, report, output = self.run_bootstrap("activate", gate="postgate")
        self.assertEqual(code, 1)
        self.assertFalse(report["ok"])
        self.assertTrue(report["controller_invoked"])
        self.assertTrue(report["controller_result"]["activation_performed"])
        self.assertFalse(report["gate_completed"])
        self.assertEqual(report["reason_code"], "ACTIVATION_POST_GATE_REJECTED")
        self.assertNotIn("synthetic private secret", output)

    def test_pre_gate_failure_never_calls_original_controller(self):
        code, report, output = self.run_bootstrap("activate", gate="pregate")
        self.assertEqual(code, 1)
        self.assertFalse(report["controller_invoked"])
        self.assertIsNone(report["controller_result"])
        self.assertFalse(report["activation_may_have_started"])
        self.assertNotIn("synthetic private secret", output)

    def test_tampered_stdin_source_rejected_before_any_controller(self):
        code, report, _ = self.run_bootstrap("activate", source_tamper=True)
        self.assertEqual(code, 1)
        self.assertFalse(report["controller_invoked"])


if __name__ == "__main__":
    unittest.main()
