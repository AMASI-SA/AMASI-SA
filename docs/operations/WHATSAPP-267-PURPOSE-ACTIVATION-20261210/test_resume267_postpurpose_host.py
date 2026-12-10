"""Synthetic post-purpose admission tests; no OVH, network or real credentials.

The existing frontier fixture exercises the frozen 101-file worker/provenance
checks. Only live-host/service adapters and ancestor UID metadata are replaced.
The new journal, private-file modes/inodes, no-follow behavior, flock contention,
cache pins, duplicate JSON handling and private snapshot continuity are real.
"""
import base64
import contextlib
import copy
import fcntl
import io
import json
import os
from pathlib import Path
import socket
import stat
import types
import unittest
from unittest import mock

import diagnose267_prepare_host as diagnostic_functions
import resume267_frontier_host as old
import resume267_postpurpose_host as host
import test_resume267_frontier_host as original_tests


ROOT = Path(__file__).resolve().parent
FRONTIER = (ROOT / "resume267_frontier_host.py").read_bytes()
DIAGNOSTIC = (ROOT / "diagnose267_prepare_host.py").read_bytes()
PROVISION = (ROOT / "provision267_purpose_host.py").read_bytes()
REQUEST = json.loads((ROOT / "AMASI-267-Purpose-Public-Request.json").read_bytes())


def diagnostic_success(module):
    result = module.base_result()
    result["ok"] = True
    result["checks"] = [{"stage": s, "ok": True, "error_code": None, "exception_class": None}
                        for s in module.STAGES]
    fields = ("present", "regular", "root_owner", "mode_ok", "single_link", "no_symlink")
    result["credential_metadata"] = [{"name": n, **{k: True for k in fields}} for n in host.ALL_NAMES]
    return result


def write_json(path, value):
    path.write_bytes(host.canonical(value) + b"\n")
    path.chmod(0o600)


@contextlib.contextmanager
def fixture():
    provision = host.load_provision(PROVISION)
    with original_tests.synthetic_host() as (controller, diagnostic, runtime, receipt, root), \
         contextlib.ExitStack() as stack:
        private = root / "private"
        private.mkdir(mode=0o700)
        journal = controller.STAGE / host.JOURNAL_NAME
        journal.mkdir(mode=0o700)
        for index, scope in enumerate(host.SCOPES):
            key = bytes([index + 1]) * 32
            if scope in host.NEW_SCOPES:
                prefix = "wa-pc-" if scope == "product-commercial" else "wa-sh-"
                key_id = (prefix + str(index) * 18).encode("ascii")
            else:
                key_id = ("synthetic-" + scope + "\n").encode("ascii")
            for suffix, data in zip(host.SUFFIXES, (key, key_id)):
                path = private / ("mezan." + scope + suffix)
                path.write_bytes(data)
                path.chmod(0o600)
        (journal / "lock").write_bytes(b"")
        (journal / "lock").chmod(0o600)
        binding = {"source_sha": host.SOURCE, "request_sha256": host.REQUEST_PIN,
                   "recipient_sha256": REQUEST["recipient_sha256"], "nonce_hex": REQUEST["nonce_hex"]}
        cipher = base64.b64encode(bytes(range(256)) * 2).decode("ascii")
        transfer = {"schema": "amasi267_purpose_encrypted_transfer_v1", **binding,
                    "ciphertext_base64": cipher}
        raw_transfer = host.canonical(transfer) + b"\n"
        intent = {"schema": "amasi267_purpose_provisioning_v1", **binding,
                  "issued_at_unix": REQUEST["created_at_unix"] + 10,
                  "new_names": list(host.NEW_NAMES),
                  "prior_file_sha256": {n: host.sha((private / n).read_bytes()) for n in host.PRIOR_NAMES}}
        payload = {"schema": "amasi267_purpose_sealed_payload_v1", **binding,
                   "ciphertext_base64": cipher, "installation_completed": False}
        completed = {"schema": "amasi267_purpose_provisioning_v1", **binding,
                     "ok": True, "activation_performed": False, "provider_called": False,
                     "record_untouched": True, "old_credentials_preserved": True,
                     "new_file_count": 4, "scope_names": list(host.NEW_SCOPES),
                     "provisioning_may_have_started": True, "retry_permitted": False,
                     "reason_code": "PROVISIONED_TRANSFER_READY", "ciphertext_base64": cipher}
        for name, value in (("intent.json", intent), ("sealed-payload.json", payload),
                            ("sealed-transfer.json", completed)):
            write_json(journal / name, value)
        for lock in (controller.LOCK, diagnostic.META_LOCK):
            lock.chmod(0o600)
        provision.STAGE, provision.PRIVATE, provision.JOURNAL = controller.STAGE, private, journal
        diagnostic.PRIVATE = private
        diagnostic.existing_shared_lock = diagnostic_functions.existing_shared_lock
        diagnostic.diagnose = mock.Mock(return_value=diagnostic_success(diagnostic))
        original_lstat, original_stat, original_fstat = Path.lstat, os.stat, os.fstat
        def normalized(info, path):
            names = ("st_dev", "st_ino", "st_mode", "st_uid", "st_gid", "st_nlink",
                     "st_size", "st_mtime_ns", "st_ctime_ns")
            values = {name: getattr(info, name) for name in names}
            values["st_uid"] = 0
            if stat.S_ISDIR(values["st_mode"]) and path in root.parents:
                values["st_mode"] &= ~0o022
            return types.SimpleNamespace(**values)
        def patched_stat(path, *, dir_fd=None, follow_symlinks=True):
            absolute = Path(path)
            if dir_fd is not None:
                absolute = Path(os.readlink("/proc/self/fd/" + str(dir_fd))) / absolute
            return normalized(original_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks), absolute)
        def patched_fstat(fd):
            return normalized(original_fstat(fd), Path(os.readlink("/proc/self/fd/" + str(fd))))
        stack.enter_context(mock.patch.object(Path, "lstat", lambda path: normalized(original_lstat(path), path)))
        stack.enter_context(mock.patch.object(os, "stat", patched_stat))
        stack.enter_context(mock.patch.object(os, "fstat", patched_fstat))
        stack.enter_context(mock.patch.object(host, "TRANSFER_PIN", host.sha(raw_transfer)))
        stack.enter_context(mock.patch.object(host, "TRANSFER_BYTES", len(raw_transfer)))
        stack.enter_context(mock.patch.object(host, "load_dependencies", return_value=(old, diagnostic, provision)))
        stack.enter_context(mock.patch.object(host, "load_provision", return_value=provision))
        owner = host.canonical(original_tests.failure_record())
        yield types.SimpleNamespace(controller=controller, diagnostic=diagnostic, provision=provision,
            root=root, private=private, journal=journal, intent=intent, payload=payload,
            completed=completed, transfer=transfer, raw_transfer=raw_transfer, owner=owner,
            runtime=runtime, receipt=receipt)


def invoke(f):
    return host.admit({}, DIAGNOSTIC, FRONTIER, PROVISION, REQUEST, f.owner, f.raw_transfer)


def unchanged_files(root):
    return {p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()}


class PostPurposeTests(unittest.TestCase):
    def test_dependencies_are_exact_and_original_failure_gate_is_reused(self):
        modules = host.load_dependencies(FRONTIER, DIAGNOSTIC, PROVISION)
        self.assertEqual(modules[0].SOURCE, host.SOURCE)
        for index in range(3):
            inputs = [FRONTIER, DIAGNOSTIC, PROVISION]
            inputs[index] += b"\n"
            with self.assertRaisesRegex(host.PostPurposeRejected, "frozen_dependency_changed"):
                host.load_dependencies(*inputs)
        raw = host.canonical(original_tests.failure_record())
        self.assertEqual(host.validate_owner_failure(raw, FRONTIER)["sha256"], host.sha(raw))
        value = original_tests.failure_record()
        value["prepare"]["partial_state_retained"] = True
        with self.assertRaises(Exception):
            host.validate_owner_failure(host.canonical(value), FRONTIER)

    def test_whole_frontier_accepts_completed_journal_without_writes_or_secrets(self):
        with fixture() as f:
            before = unchanged_files(f.root)
            public, snapshot = invoke(f)
            self.assertTrue(public["ok"], public)
            self.assertIsNotNone(snapshot)
            self.assertEqual([r["stage"] for r in public["checks"]], list(host.STAGES))
            self.assertEqual(public["summary"]["stage_entries_verified"], 6)
            self.assertEqual(public["summary"]["purpose_files_verified"], 10)
            self.assertTrue(public["credential_readiness_checked"])
            self.assertFalse(public["live_pair_verified"] or public["activation_performed"])
            self.assertEqual(snapshot.private_pair("product-commercial")[0], bytes([4]) * 32)
            self.assertEqual(snapshot.private_pair("sales-handoff")[1], b"wa-sh-" + b"4" * 18)
            self.assertEqual(unchanged_files(f.root), before)
            safe = host.canonical(public)
            for name in host.ALL_NAMES:
                raw = (f.private / name).read_bytes().strip()
                self.assertNotIn(raw, safe)
                self.assertNotIn(host.sha((f.private / name).read_bytes()).encode(), safe)
            self.assertNotIn(b"synthetic-private-owner", safe)
            for name in ("prepare", "preflight", "activate", "finalize", "extract_release", "install_tree", "execute"):
                getattr(f.controller, name).assert_not_called()
            for path in (f.controller.LOCK, f.diagnostic.META_LOCK, f.journal / "lock"):
                fd = os.open(path, os.O_RDONLY)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(fd)

    def test_preexisting_frontier_rejects_the_legitimate_sixth_entry(self):
        with fixture() as f:
            with self.assertRaisesRegex(old.FrontierRejected, "stage_inventory_changed"):
                old.absent_frontier(f.controller)
            self.assertTrue(invoke(f)[0]["ok"])

    def test_partial_extra_and_missing_journal_entries_are_rejected(self):
        for change in ("missing-result", "extra", "absent-journal", "extra-stage"):
            with self.subTest(change=change), fixture() as f:
                if change == "missing-result":
                    (f.journal / "sealed-transfer.json").unlink()
                elif change == "extra":
                    (f.journal / "unexpected").write_bytes(b"extra")
                elif change == "absent-journal":
                    f.journal.rename(f.root / "moved-journal")
                else:
                    (f.controller.STAGE / "unexpected").write_bytes(b"extra")
                public, snapshot = invoke(f)
                self.assertFalse(public["ok"], public)
                self.assertIsNone(snapshot)
                self.assertEqual(f.runtime["old_calls"], 0)

    def test_payload_false_is_intentional_and_every_success_field_is_strict(self):
        changes = (
            ("sealed-payload.json", "installation_completed", True),
            ("sealed-payload.json", "installation_completed", 0),
            ("sealed-transfer.json", "ok", False),
            ("sealed-transfer.json", "new_file_count", 3),
            ("sealed-transfer.json", "provider_called", True),
            ("sealed-transfer.json", "retry_permitted", True),
            ("sealed-transfer.json", "record_untouched", False),
        )
        for name, key, value in changes:
            with self.subTest(name=name, key=key, value=value), fixture() as f:
                target = f.journal / name
                parsed = json.loads(target.read_bytes())
                parsed[key] = value
                write_json(target, parsed)
                public, snapshot = invoke(f)
                self.assertFalse(public["ok"])
                self.assertIsNone(snapshot)
                self.assertEqual(public["checks"][-1]["error_code"], "purpose_journal_partial")

    def test_cipher_request_nonce_issue_window_and_old_six_bindings_are_checked(self):
        changes = (
            ("intent.json", "request_sha256", "0" * 64),
            ("intent.json", "nonce_hex", "0" * 32),
            ("intent.json", "issued_at_unix", REQUEST["created_at_unix"] - 1),
            ("intent.json", "issued_at_unix", REQUEST["created_at_unix"] + 86401),
            ("intent.json", "new_names", list(reversed(host.NEW_NAMES))),
            ("sealed-payload.json", "ciphertext_base64", base64.b64encode(b"x" * 512).decode()),
        )
        for name, key, value in changes:
            with self.subTest(key=key, value=str(value)[:30]), fixture() as f:
                target = f.journal / name
                parsed = json.loads(target.read_bytes())
                parsed[key] = value
                write_json(target, parsed)
                self.assertFalse(invoke(f)[0]["ok"])
        with fixture() as f:
            path = f.private / host.PRIOR_NAMES[0]
            path.write_bytes(b"z" * 32)
            public, snapshot = invoke(f)
            self.assertFalse(public["ok"])
            self.assertIsNone(snapshot)
            self.assertEqual(public["checks"][-1]["error_code"], "prior_credential_changed")

    def test_duplicate_json_and_noncanonical_journal_are_rejected(self):
        for raw in (b'{"ok":true,"ok":false}', b'{"x":NaN}', b'{"x":1}\n '):
            with self.subTest(raw=raw), fixture() as f:
                (f.journal / "sealed-transfer.json").write_bytes(raw)
                public, snapshot = invoke(f)
                self.assertFalse(public["ok"])
                self.assertIsNone(snapshot)

    def test_journal_credential_and_later_path_links_modes_and_hardlinks_are_rejected(self):
        for kind in ("journal-link", "credential-link", "credential-hardlink", "credential-mode",
                     "journal-mode", "later-dangling", "lock-nonempty"):
            with self.subTest(kind=kind), fixture() as f:
                path = f.private / host.NEW_NAMES[0]
                if kind == "journal-link":
                    saved = f.root / "saved-journal"
                    f.journal.rename(saved)
                    f.journal.symlink_to(saved)
                elif kind == "credential-link":
                    saved = f.root / "saved-key"
                    path.rename(saved)
                    path.symlink_to(saved)
                elif kind == "credential-hardlink":
                    os.link(path, f.root / "key-link")
                elif kind == "credential-mode":
                    path.chmod(0o640)
                elif kind == "journal-mode":
                    f.journal.chmod(0o755)
                elif kind == "later-dangling":
                    f.controller.PROFILE.symlink_to(f.root / "missing")
                else:
                    (f.journal / "lock").write_bytes(b"nonempty")
                public, snapshot = invoke(f)
                self.assertFalse(public["ok"], public)
                self.assertIsNone(snapshot)

    def test_existing_activation_meta_and_purpose_locks_are_nonblocking(self):
        for name in ("activation", "meta", "purpose"):
            with self.subTest(name=name), fixture() as f:
                path = {"activation": f.controller.LOCK, "meta": f.diagnostic.META_LOCK,
                        "purpose": f.journal / "lock"}[name]
                fd = os.open(path, os.O_RDONLY)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    public, snapshot = invoke(f)
                finally:
                    os.close(fd)
                self.assertFalse(public["ok"])
                self.assertIsNone(snapshot)
                self.assertEqual(public["checks"][-1]["error_code"], "lock_busy")

    def test_candidate_diagnostic_must_pass_all_fourteen_stages(self):
        with fixture() as f:
            report = diagnostic_success(f.diagnostic)
            report["checks"][-1]["ok"] = False
            report["ok"] = False
            f.diagnostic.diagnose.return_value = report
            public, snapshot = invoke(f)
            self.assertFalse(public["ok"])
            self.assertIsNone(snapshot)
            failed = [r for r in public["checks"] if not r["ok"]]
            self.assertEqual(failed[0]["error_code"], "accepted_diagnostic_rejected")

    def test_cached_bundle_worker_and_prior_process_still_use_original_guards(self):
        for kind in ("cache", "worker", "process"):
            with self.subTest(kind=kind), fixture() as f:
                if kind == "cache":
                    (f.controller.STAGE / ("csa-accepted-" + host.SOURCE + ".zip")).write_bytes(b"tampered")
                elif kind == "worker":
                    (f.controller.RELEASE / sorted(f.receipt["runtime_files"])[0]).write_bytes(b"tampered")
                else:
                    original = f.diagnostic.diagnose
                    def changed(_members):
                        f.runtime["ticks"] += 1
                        return original(_members)
                    f.diagnostic.diagnose = changed
                public, snapshot = invoke(f)
                self.assertFalse(public["ok"])
                self.assertIsNone(snapshot)
                self.assertEqual(f.runtime["old_calls"], 2)

    def test_private_snapshot_exports_no_keys_and_rebinds_only_exact_current_files(self):
        with fixture() as f:
            public, snapshot = invoke(f)
            self.assertTrue(public["ok"], public)
            exported = snapshot.private_export()
            self.assertEqual(exported["schema"], host.PRIVATE_SCHEMA)
            self.assertEqual(set(exported["credentials"]), set(host.ALL_NAMES))
            for n in host.ALL_NAMES:
                self.assertNotIn((f.private / n).read_bytes().strip(), host.canonical(exported))
            restored = host.rebind_snapshot(exported, PROVISION)
            self.assertEqual(restored.private_pair("sales-handoff"), snapshot.private_pair("sales-handoff"))
            restored.assert_unchanged()
            with self.assertRaisesRegex(host.PostPurposeRejected, "private_scope_invalid"):
                restored.private_pair("commercial")
            with self.assertRaises(TypeError):
                json.dumps(restored)
            self.assertEqual(repr(restored), "<CredentialSnapshot private state redacted>")
            exported["credentials"][host.NEW_NAMES[0]]["sha256"] = "0" * 64
            with self.assertRaisesRegex(host.PostPurposeRejected, "private_snapshot_changed"):
                host.rebind_snapshot(exported, PROVISION)
            snapshot.assert_unchanged()  # External state changes never mutate the original.

    def test_snapshot_rejects_replacement_of_every_old_or_new_file_and_journal_change(self):
        for name in (*host.ALL_NAMES, "journal"):
            with self.subTest(name=name), fixture() as f:
                public, snapshot = invoke(f)
                self.assertTrue(public["ok"], public)
                exported = snapshot.private_export()
                path = f.journal / "intent.json" if name == "journal" else f.private / name
                saved = path.read_bytes()
                path.unlink()
                path.write_bytes(saved)  # Same bytes with a different inode must fail.
                path.chmod(0o600)
                with self.assertRaisesRegex(host.PostPurposeRejected, "private_snapshot_changed"):
                    snapshot.assert_unchanged()
                with self.assertRaisesRegex(host.PostPurposeRejected, "private_snapshot_changed"):
                    host.rebind_snapshot(exported, PROVISION)

    def test_private_state_shape_is_closed_and_never_accepts_bool_metadata(self):
        with fixture() as f:
            public, snapshot = invoke(f)
            self.assertTrue(public["ok"], public)
            exported = snapshot.private_export()
            for mutate in (lambda v: v.update(extra="forbidden"),
                           lambda v: v["credentials"].pop(host.NEW_NAMES[0]),
                           lambda v: v["credential_directory"].__setitem__(3, False),
                           lambda v: v["journal"]["lock"].update(sha256="not-a-hash")):
                value = copy.deepcopy(exported)
                mutate(value)
                with self.assertRaisesRegex(host.PostPurposeRejected, "private_snapshot_invalid"):
                    host.rebind_snapshot(value, PROVISION)

    def test_mutation_and_network_are_blocked_and_raw_exception_text_is_hidden(self):
        for kind in ("write", "network", "message"):
            with self.subTest(kind=kind), fixture() as f:
                def invalid(_members):
                    if kind == "write":
                        (f.root / "forbidden-output").write_text("must not write")
                    elif kind == "network":
                        socket.socket()
                    else:
                        raise RuntimeError("SYNTHETIC_PRIVATE_CREDENTIAL_MUST_NOT_ESCAPE")
                f.diagnostic.diagnose = invalid
                public, snapshot = invoke(f)
                self.assertFalse(public["ok"])
                self.assertIsNone(snapshot)
                self.assertNotIn("SYNTHETIC_PRIVATE_CREDENTIAL", json.dumps(public))
                self.assertFalse((f.root / "forbidden-output").exists())

    def test_main_emits_only_bounded_public_report(self):
        with fixture() as f, contextlib.redirect_stdout(io.StringIO()) as output:
            status = host.main({}, DIAGNOSTIC, FRONTIER, PROVISION, REQUEST, f.owner, f.raw_transfer)
            raw = output.getvalue()
            self.assertEqual(status, 0, raw)
            self.assertLess(len(raw), host.MAX_REPORT)
            report = json.loads(raw)
            self.assertTrue(report["ok"])
            self.assertNotIn("credential_directory", raw)
            self.assertNotIn("synthetic-private-owner", raw)

    def test_cleanup_error_never_returns_success_or_private_handle(self):
        with fixture() as f:
            original_close = os.close
            def failing_close(fd):
                path = os.readlink("/proc/self/fd/" + str(fd))
                original_close(fd)
                if path == str(f.diagnostic.META_LOCK):
                    raise OSError("SYNTHETIC_PRIVATE_CLEANUP_MESSAGE")
            with mock.patch.object(os, "close", side_effect=failing_close):
                public, snapshot = invoke(f)
            self.assertFalse(public["ok"])
            self.assertIsNone(snapshot)
            self.assertNotIn("SYNTHETIC_PRIVATE_CLEANUP_MESSAGE", json.dumps(public))
            for path in (f.controller.LOCK, f.diagnostic.META_LOCK):
                fd = os.open(path, os.O_RDONLY)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    os.close(fd)


if __name__ == "__main__":
    unittest.main()
