"""Synthetic bounded workspace mutation with real RSA/OpenSSL/Git/dotenv.

Only synthetic files are written. Root UID/ancestor mode normalization follows
the receiver fixture; file inode/content/link/mode checks stay real. Chown is
observed without changing the executor's ownership. Live guard status is an
explicit external seam; no actual platform or application is contacted.
"""
import contextlib
import io
import json
import os
import fcntl
from pathlib import Path
import stat
import types
import unittest
from unittest import mock

from cryptography.hazmat.primitives.asymmetric import rsa
from dotenv import dotenv_values

import apply267_purpose_mezan as apply
import inspect267_purpose_mezan as receiver
import test_inspect267_purpose_mezan as fixtures


@contextlib.contextmanager
def fixture(key):
    with fixtures.file_fixture(key) as f, contextlib.ExitStack() as stack:
        (f.app / "scripts").mkdir(mode=0o700)
        guard_file = f.app / "scripts/production_release_guard.py"
        guard_file.write_bytes((Path(__file__).parent / "mezan-production-release-guard-M.py").read_bytes())
        guard_file.chmod(0o644)
        operation_lock = f.app / ".git" / apply.GUARD_OPERATION_NAME
        operation_lock.write_bytes(b"")
        operation_lock.chmod(0o600)
        original_stat = os.stat
        def normalized_stat(path, *, dir_fd=None, follow_symlinks=True):
            raw = original_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
            if isinstance(path, int):
                actual = Path(os.readlink("/proc/self/fd/" + str(path)))
            elif dir_fd is not None:
                actual = Path(os.readlink("/proc/self/fd/" + str(dir_fd))) / path
            else:
                actual = Path(path)
            fields = ("st_dev", "st_ino", "st_mode", "st_uid", "st_gid", "st_nlink",
                      "st_size", "st_mtime_ns", "st_ctime_ns")
            values = {name: getattr(raw, name) for name in fields}
            values["st_uid"] = 0
            if stat.S_ISDIR(values["st_mode"]) and actual in f.root.parents:
                values["st_mode"] &= ~0o022
            return types.SimpleNamespace(**values)
        stack.enter_context(mock.patch.object(os, "stat", side_effect=normalized_stat))
        stack.enter_context(mock.patch.object(os, "fchown"))
        for name, value in {
            "WORKSPACE": f.app, "ENV_FILE": f.paths["ENV_FILE"], "RECIPIENT": f.recipient,
            "TRANSFER_FILE": f.transfer, "JOURNAL": f.recipient / "apply-workspace-v1",
            "MEZAN_SOURCE": f.request["mezan_source_sha"],
            "GIT_DIR": f.app / ".git", "GUARD_FILE": guard_file,
            "ENV_SHA256": f.request["workspace_env_sha256"],
            "REQUEST_SHA256": fixtures.digest(receiver.canonical(f.request)),
            "TRANSFER_SHA256": fixtures.digest(f.transfer.read_bytes()),
        }.items():
            stack.enter_context(mock.patch.object(apply, name, value))
        stack.enter_context(mock.patch.object(apply.time, "time", return_value=fixtures.NOW))
        yield f


class WorkspaceApplyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=4096)

    def test_real_private_import_preserves_baseline_and_adds_exact_eight_settings(self):
        with fixture(self.key) as f:
            baseline = apply.ENV_FILE.read_bytes()
            original = dotenv_values(stream=io.StringIO(baseline.decode()), interpolate=False)
            before_others = {p: p.read_bytes() for p in f.root.rglob("*") if p.is_file() and p != apply.ENV_FILE}
            result = apply.apply_workspace(receiver)
            self.assertTrue(result["ok"], result)
            actual = apply.ENV_FILE.read_bytes()
            self.assertEqual(actual[:len(baseline)], baseline)
            values = dotenv_values(stream=io.StringIO(actual.decode()), interpolate=False)
            self.assertEqual(set(values).difference(original), set(apply.ADDED_NAMES))
            self.assertEqual({k: values[k] for k in original}, original)
            for purpose, name in apply.SCOPES.items():
                prefix = "AMASI_WHATSAPP_" + name + "_"
                self.assertEqual(values[prefix + "OWNER_ID"], fixtures.OWNER)
                self.assertEqual(values[prefix + "ENABLED"], "1")
                self.assertEqual(bytes.fromhex(values[prefix + "KEY_HEX"]), fixtures.NEW[purpose][0])
                self.assertEqual(values[prefix + "KEY_ID"].encode(), fixtures.NEW[purpose][1])
            self.assertFalse(any(name.startswith("AMASI_WHATSAPP_OUTCOME_") for name in values))
            self.assertEqual((apply.JOURNAL / "baseline.env").read_bytes(), baseline)
            self.assertEqual(json.loads((apply.JOURNAL / "complete.json").read_bytes()), result)
            self.assertFalse(apply.ENV_FILE.with_name(apply.PENDING_NAME).exists())
            self.assertEqual(before_others, {p: p.read_bytes() for p in before_others})
            self.assertEqual(stat.S_IMODE(apply.ENV_FILE.lstat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(apply.JOURNAL.lstat().st_mode), 0o700)
            self.assertEqual(result["added_settings_count"], 8)
            self.assertTrue(result["original_bytes_preserved_in_backup"] and result["existing_settings_preserved"])
            for name in ("provider_called", "publication_performed", "mezan_live_pair_verified", "activation_performed", "retry_permitted"):
                self.assertIs(result[name], False)
            serialized = json.dumps(result)
            self.assertNotIn(fixtures.OWNER, serialized)
            for key, key_id in (*fixtures.NEW.values(), *fixtures.PRIOR.values()):
                self.assertNotIn(key.hex(), serialized)
                self.assertNotIn(key_id.decode(), serialized)

    def test_backup_and_intent_are_durable_before_first_app_file_write(self):
        with fixture(self.key):
            baseline = apply.ENV_FILE.read_bytes()
            actual_write = apply.write_exclusive
            observed = []
            def check(fd, name, raw, **kwargs):
                if name == apply.PENDING_NAME:
                    self.assertEqual(apply.ENV_FILE.read_bytes(), baseline)
                    self.assertEqual((apply.JOURNAL / "baseline.env").read_bytes(), baseline)
                    intent = json.loads((apply.JOURNAL / "intent.json").read_bytes())
                    self.assertEqual(intent["added_names"], list(apply.ADDED_NAMES))
                    self.assertFalse(intent["retry_permitted"])
                    observed.append(name)
                return actual_write(fd, name, raw, **kwargs)
            with mock.patch.object(apply, "write_exclusive", side_effect=check):
                result = apply.apply_workspace(receiver)
            self.assertTrue(result["ok"], result)
            self.assertEqual(observed, [apply.PENDING_NAME])

    def test_second_attempt_never_replaces_or_redecrypts(self):
        with fixture(self.key):
            self.assertTrue(apply.apply_workspace(receiver)["ok"])
            before = {p: p.read_bytes() for p in apply.JOURNAL.rglob("*") if p.is_file()}
            env = apply.ENV_FILE.read_bytes()
            with mock.patch.object(receiver, "inspect_transfer", side_effect=AssertionError("must not decrypt twice")):
                result = apply.apply_workspace(receiver)
            self.assertFalse(result["ok"])
            self.assertEqual(result["reason_code"], "ATTEMPT_EXISTS")
            self.assertEqual(apply.ENV_FILE.read_bytes(), env)
            self.assertEqual(before, {p: p.read_bytes() for p in before})

    def test_wrong_packet_or_baseline_stops_before_private_attempt(self):
        for changed in ("packet", "env"):
            with self.subTest(changed=changed), fixture(self.key):
                target = apply.TRANSFER_FILE if changed == "packet" else apply.ENV_FILE
                target.write_bytes(target.read_bytes() + b"\n")
                before = apply.ENV_FILE.read_bytes()
                result = apply.apply_workspace(receiver)
                self.assertFalse(result["ok"])
                self.assertFalse(result["private_attempt_created"] or result["config_may_have_changed"])
                self.assertFalse(apply.JOURNAL.exists())
                self.assertEqual(apply.ENV_FILE.read_bytes(), before)

    def test_existing_guard_lease_or_incomplete_directory_blocks_import(self):
        for kind in ("lease", "incomplete", "dangling"):
            with self.subTest(kind=kind), fixture(self.key):
                path = apply.GIT_DIR / apply.GUARD_LEASE_NAME
                if kind == "dangling":
                    path.symlink_to(path.with_name("absent-target"))
                else:
                    path.mkdir(mode=0o700)
                    if kind == "lease":
                        (path / "lease.json").write_bytes(b'{"actor":"other-operator"}')
                baseline = apply.ENV_FILE.read_bytes()
                result = apply.apply_workspace(receiver)
                self.assertEqual(result["reason_code"], "RELEASE_GUARD_ACTIVE")
                self.assertFalse(result["private_attempt_created"] or result["config_may_have_changed"])
                self.assertEqual(apply.ENV_FILE.read_bytes(), baseline)
                self.assertFalse(apply.JOURNAL.exists())

    def test_real_guard_mutex_contention_stops_without_creation(self):
        with fixture(self.key):
            fd = os.open(apply.GIT_DIR / apply.GUARD_OPERATION_NAME, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                baseline = apply.ENV_FILE.read_bytes()
                result = apply.apply_workspace(receiver)
                self.assertEqual(result["reason_code"], "EXCLUSIVE_LOCK_BUSY")
                self.assertFalse(result["private_attempt_created"] or result["config_may_have_changed"])
                self.assertEqual(apply.ENV_FILE.read_bytes(), baseline)
                self.assertFalse(apply.JOURNAL.exists())
            finally:
                os.close(fd)

    def test_guard_mutex_stays_held_through_config_write_and_readback(self):
        with fixture(self.key):
            real_write = apply.write_exclusive
            observed = []
            def write(fd, name, raw, **kwargs):
                if name in (apply.PENDING_NAME, "complete.json"):
                    separate = os.open(apply.GIT_DIR / apply.GUARD_OPERATION_NAME, os.O_RDONLY)
                    try:
                        with self.assertRaises(BlockingIOError):
                            fcntl.flock(separate, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    finally:
                        os.close(separate)
                    observed.append(name)
                return real_write(fd, name, raw, **kwargs)
            with mock.patch.object(apply, "write_exclusive", side_effect=write):
                result = apply.apply_workspace(receiver)
            self.assertTrue(result["ok"], result)
            self.assertEqual(observed, [apply.PENDING_NAME, "complete.json"])
            final = os.open(apply.GIT_DIR / apply.GUARD_OPERATION_NAME, os.O_RDONLY)
            try:
                fcntl.flock(final, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(final)

    def test_guard_artifact_or_existing_lock_metadata_changes_are_rejected(self):
        for kind in ("source", "missing", "mode", "hardlink", "symlink"):
            with self.subTest(kind=kind), fixture(self.key):
                lock = apply.GIT_DIR / apply.GUARD_OPERATION_NAME
                if kind == "source":
                    apply.GUARD_FILE.write_bytes(apply.GUARD_FILE.read_bytes() + b"\n")
                elif kind == "missing":
                    lock.unlink()
                elif kind == "mode":
                    lock.chmod(0o644)
                elif kind == "hardlink":
                    os.link(lock, lock.with_name("other-hardlink"))
                else:
                    saved = lock.with_name("original-lock")
                    lock.rename(saved)
                    lock.symlink_to(saved)
                baseline = apply.ENV_FILE.read_bytes()
                result = apply.apply_workspace(receiver)
                self.assertFalse(result["ok"] or result["private_attempt_created"] or result["config_may_have_changed"])
                self.assertEqual(apply.ENV_FILE.read_bytes(), baseline)
                self.assertFalse(apply.JOURNAL.exists())
                if kind == "missing":
                    self.assertFalse(lock.exists())

    def test_frozen_receiver_source_must_match_exact_pin_before_execution(self):
        with fixtures.file_fixture(self.key) as f:
            path = f.recipient / "inspect267_purpose_mezan.py"
            original = (Path(__file__).parent / "inspect267_purpose_mezan.py").read_bytes()
            path.write_bytes(original)
            path.chmod(0o600)
            with mock.patch.object(apply, "INSPECTOR_FILE", path):
                loaded = apply.load_inspector()
                self.assertEqual(loaded.SOURCE, apply.SOURCE)
                path.write_bytes(original + b'\nprint("PRIVATE-UNAPPROVED-CODE")\n')
                out = io.StringIO()
                with contextlib.redirect_stdout(out), self.assertRaisesRegex(apply.ApplyRejected, "^INSPECTOR_REJECTED$"):
                    apply.load_inspector()
                self.assertEqual(out.getvalue(), "")

    def test_source_or_active_guard_stops_before_any_mutation(self):
        for changed in ("source", "guard"):
            with self.subTest(changed=changed), fixture(self.key) as f:
                if changed == "source":
                    (f.app / "tracked-source.txt").write_bytes(b"other reviewed work\n")
                    gate = contextlib.nullcontext()
                else:
                    gate = mock.patch.object(apply, "require_guard_inactive", side_effect=apply.ApplyRejected("RELEASE_GUARD_ACTIVE"))
                before = apply.ENV_FILE.read_bytes()
                with gate:
                    result = apply.apply_workspace(receiver)
                self.assertFalse(result["ok"])
                self.assertFalse(apply.JOURNAL.exists())
                self.assertEqual(apply.ENV_FILE.read_bytes(), before)

    def test_existing_pending_file_or_dangling_link_is_not_overwritten(self):
        for kind in ("file", "symlink"):
            with self.subTest(kind=kind), fixture(self.key):
                path = apply.ENV_FILE.with_name(apply.PENDING_NAME)
                if kind == "file":
                    path.write_bytes(b"another operator")
                else:
                    path.symlink_to(path.with_name("absent"))
                baseline = apply.ENV_FILE.read_bytes()
                result = apply.apply_workspace(receiver)
                self.assertEqual(result["reason_code"], "PENDING_EXISTS")
                self.assertEqual(apply.ENV_FILE.read_bytes(), baseline)
                self.assertFalse(apply.JOURNAL.exists())
                self.assertTrue(path.is_symlink() if kind == "symlink" else path.read_bytes() == b"another operator")

    def test_failed_backup_fsync_never_touches_configuration(self):
        with fixture(self.key):
            baseline = apply.ENV_FILE.read_bytes()
            actual_fsync = os.fsync
            def fail_private_backup(fd):
                if os.readlink("/proc/self/fd/" + str(fd)).endswith("/baseline.env"):
                    raise OSError("synthetic durable-storage failure")
                return actual_fsync(fd)
            with mock.patch.object(os, "fsync", side_effect=fail_private_backup):
                result = apply.apply_workspace(receiver)
            self.assertFalse(result["ok"] or result["config_may_have_changed"])
            self.assertTrue(result["private_attempt_created"])
            self.assertEqual(apply.ENV_FILE.read_bytes(), baseline)
            self.assertFalse(apply.ENV_FILE.with_name(apply.PENDING_NAME).exists())
            self.assertFalse((apply.JOURNAL / "replace-intent.json").exists())

    def test_concurrent_env_change_before_replace_is_preserved(self):
        with fixture(self.key):
            original = apply.ENV_FILE.read_bytes()
            concurrent = original + b"OTHER_OPERATOR_SETTING=preserved\n"
            real_write = apply.write_exclusive
            def update_before_replace(fd, name, raw, **kwargs):
                answer = real_write(fd, name, raw, **kwargs)
                if name == "replace-intent.json":
                    apply.ENV_FILE.write_bytes(concurrent)
                return answer
            with mock.patch.object(apply, "write_exclusive", side_effect=update_before_replace):
                result = apply.apply_workspace(receiver)
            self.assertFalse(result["ok"] or result["config_may_have_changed"])
            self.assertEqual(apply.ENV_FILE.read_bytes(), concurrent)
            self.assertEqual((apply.JOURNAL / "baseline.env").read_bytes(), original)
            self.assertTrue(apply.ENV_FILE.with_name(apply.PENDING_NAME).exists())
            self.assertFalse((apply.JOURNAL / "complete.json").exists())

    def test_failure_after_replace_retains_candidate_and_backup_without_rollback(self):
        with fixture(self.key):
            original = apply.ENV_FILE.read_bytes()
            real_check = apply.check_source
            calls = []
            def check(receiver):
                calls.append(True)
                if len(calls) == 3:
                    raise apply.ApplyRejected("SOURCE_CHANGED")
                return real_check(receiver)
            with mock.patch.object(apply, "check_source", side_effect=check):
                result = apply.apply_workspace(receiver)
            self.assertFalse(result["ok"] or result["workspace_configuration_applied"])
            self.assertTrue(result["config_may_have_changed"])
            self.assertNotEqual(apply.ENV_FILE.read_bytes(), original)
            self.assertEqual(apply.ENV_FILE.read_bytes()[:len(original)], original)
            self.assertEqual((apply.JOURNAL / "baseline.env").read_bytes(), original)
            self.assertTrue((apply.JOURNAL / "replace-intent.json").exists())
            self.assertFalse((apply.JOURNAL / "complete.json").exists())
            self.assertEqual(apply.apply_workspace(receiver)["reason_code"], "ATTEMPT_EXISTS")

    def test_journal_create_race_never_changes_other_attempt(self):
        with fixture(self.key):
            baseline = apply.ENV_FILE.read_bytes()
            real_mkdir = os.mkdir
            def collide(path, mode=0o777, *, dir_fd=None):
                if path == apply.JOURNAL.name:
                    real_mkdir(path, mode, dir_fd=dir_fd)
                    (apply.JOURNAL / "other-owner").write_bytes(b"preserve")
                    raise FileExistsError("synthetic collision")
                return real_mkdir(path, mode, dir_fd=dir_fd)
            with mock.patch.object(os, "mkdir", side_effect=collide):
                result = apply.apply_workspace(receiver)
            self.assertFalse(result["ok"] or result["private_attempt_created"] or result["config_may_have_changed"])
            self.assertEqual(apply.ENV_FILE.read_bytes(), baseline)
            self.assertEqual({p.name for p in apply.JOURNAL.iterdir()}, {"other-owner"})
            self.assertEqual((apply.JOURNAL / "other-owner").read_bytes(), b"preserve")

    def test_guard_rechecked_before_replace_keeps_pending_material_for_review(self):
        with fixture(self.key):
            baseline = apply.ENV_FILE.read_bytes()
            with mock.patch.object(apply, "require_guard_inactive", side_effect=[None, None, apply.ApplyRejected("RELEASE_GUARD_ACTIVE")]):
                result = apply.apply_workspace(receiver)
            self.assertEqual(result["reason_code"], "RELEASE_GUARD_ACTIVE")
            self.assertFalse(result["config_may_have_changed"])
            self.assertEqual(apply.ENV_FILE.read_bytes(), baseline)
            self.assertTrue(apply.ENV_FILE.with_name(apply.PENDING_NAME).exists())
            self.assertTrue((apply.JOURNAL / "baseline.env").exists())
            self.assertFalse((apply.JOURNAL / "replace-intent.json").exists())

    def test_cleanup_failure_never_erases_known_mutation_evidence(self):
        with fixture(self.key):
            baseline = apply.ENV_FILE.read_bytes()
            actual_close = os.close
            def fail_after_owned_lock_close(fd):
                name = os.readlink("/proc/self/fd/" + str(fd))
                actual_close(fd)
                if name == str(apply.JOURNAL / "lock"):
                    raise OSError("synthetic failure after successful close")
            out = io.StringIO()
            with mock.patch.object(apply, "load_inspector", return_value=receiver), \
                 mock.patch.object(os, "close", side_effect=fail_after_owned_lock_close), \
                 contextlib.redirect_stdout(out):
                self.assertEqual(apply.main(["--apply-reviewed-workspace-pairs"]), 1)
            result = json.loads(out.getvalue())
            self.assertNotEqual(apply.ENV_FILE.read_bytes(), baseline)
            self.assertTrue((apply.JOURNAL / "complete.json").exists())
            self.assertTrue(result["config_may_have_changed"])
            self.assertTrue(result["private_attempt_created"])
            self.assertTrue(result["original_bytes_preserved_in_backup"])
            self.assertFalse(result["ok"] or result["retry_permitted"])

    def test_request_expiry_is_rechecked_before_each_mutation_boundary(self):
        for boundary in ("journal", "replace"):
            with self.subTest(boundary=boundary), fixture(self.key) as f:
                baseline = apply.ENV_FILE.read_bytes()
                clock = [fixtures.NOW]
                real_candidate, real_write = apply.candidate_bytes, apply.write_exclusive
                def candidate(*args, **kwargs):
                    answer = real_candidate(*args, **kwargs)
                    if boundary == "journal":
                        clock[0] = f.request["created_at_unix"] + 86401
                    return answer
                def write(fd, name, raw, **kwargs):
                    answer = real_write(fd, name, raw, **kwargs)
                    if boundary == "replace" and name == "replace-intent.json":
                        clock[0] = f.request["created_at_unix"] + 86401
                    return answer
                with mock.patch.object(apply.time, "time", side_effect=lambda: clock[0]), \
                     mock.patch.object(apply, "candidate_bytes", side_effect=candidate), \
                     mock.patch.object(apply, "write_exclusive", side_effect=write):
                    result = apply.apply_workspace(receiver)
                self.assertFalse(result["ok"] or result["config_may_have_changed"])
                self.assertEqual(apply.ENV_FILE.read_bytes(), baseline)
                self.assertEqual(apply.JOURNAL.exists(), boundary == "replace")
                self.assertFalse((apply.JOURNAL / "complete.json").exists())

    def test_cli_never_displays_private_exception_or_untrusted_stdout(self):
        out = io.StringIO()
        def failed_loader():
            print("PRIVATE-OUTPUT")
            raise ValueError("PRIVATE-KEY-DO-NOT-DISPLAY")
        with mock.patch.object(apply, "load_inspector", side_effect=failed_loader), contextlib.redirect_stdout(out):
            self.assertEqual(apply.main(["--apply-reviewed-workspace-pairs"]), 1)
        result = json.loads(out.getvalue())
        self.assertFalse(result["ok"] or result["workspace_configuration_applied"] or result["activation_performed"])
        self.assertNotIn("PRIVATE", out.getvalue())
        self.assertLess(len(out.getvalue()), 8192)


if __name__ == "__main__":
    unittest.main()
