"""Synthetic HTTP, real protected files/flock and exclusive evidence outputs.

Fixture ancestors and root UID are normalized for the executor only. No request
reaches Mezan, no environment file is read, and no deployment lease is created.
"""
import contextlib
import copy
from datetime import datetime, timezone
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import types
import unittest
from unittest import mock

import revalidate267_mezan_readonly as subject


REQUESTS = ["/public-%03d" % index for index in range(772)]
ACCEPTED = {
    "kind": "reviewed-synthetic-runtime", "schema_version": 2,
    "source_git_sha": subject.SOURCE, "source_base_git_sha": subject.BASE,
    "branch": subject.BRANCH, "release_id": subject.RELEASE, "protocol_version": 5,
    "critical_file_hashes": {"synthetic.py": "a" * 64},
    "frontend_build": {"artifact_tree_sha256": subject.TREE},
    "frontend_reproducibility": {"fixture": True},
}
REPORT_KEYS = frozenset({
    "schema", "original_publication_sha256", "original_official_stdout_sha256",
    "source_sha", "deployment_sha", "release_id", "prepared_at", "started_at",
    "completed_at", "boot_started_at_observations", "frontend_artifact_tree_sha256",
    "frontend_checked_requests_per_round", "guard_inactive_before", "guard_inactive_after",
    "guard_source_sha256", "read_only", "configuration_changed", "publication_performed",
    "activation_performed", "ok",
})


def canonical_equal(left, right):
    return subject.canonical(left) == subject.canonical(right)


class SyntheticGuard:
    def __init__(self):
        self.calls = []
        self.health_failure_round = None
        self.frontend_mutator = None
        for name in ("prepare", "prepublish", "verify", "abort", "_verify_locked",
                     "_remove_active_lease", "_release_operation_lock"):
            setattr(self, name, mock.Mock(side_effect=AssertionError("lifecycle called")))

    exact_json_equal = staticmethod(canonical_equal)

    @staticmethod
    def _runtime_source_summaries(_):
        return {"backend": "fixture"}, {"control": "fixture"}

    @staticmethod
    def _validated_production_origin(origin):
        assert origin == subject.ORIGIN
        return origin

    @staticmethod
    def _aware_timestamp(value, _):
        return value, datetime.fromisoformat(value)

    @staticmethod
    def _utc_datetime():
        return datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)

    def _health_payload(self, origin):
        assert origin == subject.ORIGIN
        self.calls.append("health")
        result = healthy(self)
        if self.calls.count("health") == self.health_failure_round:
            result["release"]["frontend_build_verified"] = False
        return result

    def _verify_public_frontend(self, origin, expected):
        assert origin == subject.ORIGIN and expected == ACCEPTED["frontend_build"]
        self.calls.append("frontend")
        result = {"artifact_tree_sha256": subject.TREE,
                  "checked_requests": list(REQUESTS)}
        if self.frontend_mutator:
            self.frontend_mutator(result)
        return result


def healthy(guard):
    return {"ok": True, "release": {
        **subject.expected_health(guard, ACCEPTED), "git_sha": subject.SOURCE,
        "verified_identity_available": True, "backend_runtime_source_verified": True,
        "release_control_source_bound": True, "critical_file_hashes_match": True,
        "frontend_build_verified": True, "boot_started_at": subject.ORIGINAL_BOOT,
    }}


def official_bytes():
    official = {
        "verified": True, "checks": 3, "source_git_sha": subject.SOURCE,
        "git_sha": subject.SOURCE, "source_base_git_sha": subject.BASE,
        "deployment_git_sha": subject.DEPLOYMENT, "release_id": subject.RELEASE,
        "protocol_version": 5, "url": subject.ORIGIN,
        "boot_started_at_observations": [subject.ORIGINAL_BOOT],
        "frontend_artifact_tree_sha256": subject.TREE,
        "frontend_checked_requests": REQUESTS,
    }
    stdout = subject.canonical(official)
    result = {
        "schema": "amasi267_official_mezan_verify_v1", "ok": True, "exit": 0,
        "guard_inactive": True, "verified": True, "checks": 3,
        "source_git_sha": subject.SOURCE, "deployment_git_sha": subject.DEPLOYMENT,
        "release_id": subject.RELEASE, "prepared_at": subject.PREPARED,
        "started_at": subject.ORIGINAL_STARTED, "completed_at": subject.ORIGINAL_COMPLETED,
        "stdout_sha256": subject.sha(stdout),
        "platform_version": subject.ORIGINAL_PUBLICATION["platform_version"],
        "platform_deployment_id": subject.ORIGINAL_PUBLICATION["platform_deployment_id"],
        "boot_started_at_observations": [subject.ORIGINAL_BOOT],
        "frontend_artifact_tree_sha256": subject.TREE,
        "frontend_checked_requests": REQUESTS,
    }
    return subject.canonical(result), stdout


def protected_write(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    path.chmod(0o600)


@contextlib.contextmanager
def host_fixture():
    with tempfile.TemporaryDirectory(prefix="revalidate267-test-", dir=Path(__file__).parent) as raw:
        root = Path(raw).absolute()
        repo = root / "app"
        private = root / "private"
        repo.mkdir(mode=0o700)
        private.mkdir(mode=0o700)
        original = private / "publication-preflight-v1/official-verify-v1"
        result, stdout = official_bytes()
        protected_write(original / "result.json", result)
        protected_write(original / "stdout.json", stdout)
        mutex = repo / ".git/.mezan-production-release.lock.operation.lock"
        protected_write(mutex, b"")
        pins = {}
        for relative in subject.SOURCE_INPUTS:
            content = (relative + "\n").encode()
            protected_write(repo / relative, content)
            if relative in subject.PINS:
                pins[relative] = subject.sha(content)
        guard = SyntheticGuard()

        def fake_git(*args):
            if args == ("rev-parse", "HEAD"):
                return (subject.DEPLOYMENT + "\n").encode()
            if args == ("branch", "--show-current"):
                return (subject.BRANCH + "\n").encode()
            if args == ("status", "--porcelain=v1", "--untracked-files=no", "--ignore-submodules=none"):
                return b""
            if args == ("ls-files", "--others", "--exclude-standard", "-z"):
                return b"preserved-untracked-fixture\0"
            raise AssertionError("unexpected Git command")

        with contextlib.ExitStack() as stack:
            for name, value in {
                "REPO": repo, "PRIVATE_ROOT": private, "ORIGINAL_DIRECTORY": original,
                "MUTEX": mutex, "LEASE": repo / ".git/mezan-production-release.lock",
                "PINS": pins, "STDOUT_SHA": subject.sha(stdout), "EXPECTED_UID": os.geteuid(),
            }.items():
                stack.enter_context(mock.patch.object(subject, name, value))
            stack.enter_context(mock.patch.object(subject, "directories_safe"))
            stack.enter_context(mock.patch.object(subject, "git", side_effect=fake_git))
            stack.enter_context(mock.patch.object(subject, "load_authenticated_guard", return_value=guard))
            stack.enter_context(mock.patch.object(subject, "accepted_identity", return_value=copy.deepcopy(ACCEPTED)))
            stack.enter_context(mock.patch.object(subject.time, "sleep"))
            yield types.SimpleNamespace(root=root, repo=repo, private=private,
                                        original=original, mutex=mutex, guard=guard)


class OriginalEvidenceTests(unittest.TestCase):
    def test_original_embedded_publication_is_exact_715_bytes_and_original_pin(self):
        proof = subject.canonical(subject.ORIGINAL_PUBLICATION)
        self.assertEqual(len(proof), 715)
        self.assertEqual(subject.sha(proof), subject.PUBLICATION_SHA)
        self.assertEqual(proof, (Path(__file__).parent / "mezan-publication-proof.json").read_bytes())

    def test_original_actual_contract_18_fields_with_request_list_is_accepted(self):
        result, stdout = official_bytes()
        self.assertEqual(len(json.loads(result)), 18)
        with mock.patch.object(subject, "STDOUT_SHA", subject.sha(stdout)):
            observed = subject.authenticate_original(result, stdout,
                                                       subject.canonical(subject.ORIGINAL_PUBLICATION))
        self.assertEqual(observed["checks"], 3)
        self.assertEqual(len(observed["frontend_checked_requests"]), 772)

    def test_edited_original_timestamp_or_extra_field_or_bool_count_rejected(self):
        raw, stdout = official_bytes()
        for change in ({"completed_at": "2026-12-10T13:00:00+00:00"},
                       {"unreviewed": True}, {"checks": True},
                       {"frontend_checked_requests": 772}):
            with self.subTest(change=tuple(change)):
                result = {**json.loads(raw), **change}
                with mock.patch.object(subject, "STDOUT_SHA", subject.sha(stdout)):
                    with self.assertRaises(subject.ObservationBlocked):
                        subject.authenticate_original(subject.canonical(result), stdout)

    def test_stdout_and_supplied_proof_must_match_exact_original_bytes(self):
        result, stdout = official_bytes()
        with mock.patch.object(subject, "STDOUT_SHA", subject.sha(stdout)):
            with self.assertRaisesRegex(subject.ObservationBlocked, "STDOUT_REJECTED"):
                subject.authenticate_original(result, stdout + b" ")
            with self.assertRaisesRegex(subject.ObservationBlocked, "PUBLICATION_REJECTED"):
                subject.authenticate_original(result, stdout, subject.canonical(subject.ORIGINAL_PUBLICATION) + b" ")

    def test_duplicate_and_nonfinite_json_rejected(self):
        for raw in (b'{"ok":true,"ok":false}', b'{"value":NaN}'):
            with self.subTest(raw=raw):
                with self.assertRaises(subject.ObservationBlocked):
                    subject.strict_json(raw)


class FilesystemTests(unittest.TestCase):
    def test_reader_refuses_symlink_hardlink_and_unsafe_mode(self):
        with host_fixture() as fixture:
            original = fixture.original / "result.json"
            link = fixture.private / "symlink"
            link.symlink_to(original)
            with self.assertRaises(subject.ObservationBlocked):
                subject.read_plain(link)
            link.unlink()
            os.link(original, link)
            with self.assertRaises(subject.ObservationBlocked):
                subject.read_plain(original)
            link.unlink()
            original.chmod(0o666)
            with self.assertRaises(subject.ObservationBlocked):
                subject.read_plain(original)

    def test_mutex_missing_is_never_created(self):
        with host_fixture() as fixture:
            fixture.mutex.unlink()
            with self.assertRaises(FileNotFoundError):
                with subject.existing_operation_mutex():
                    self.fail("missing mutex acquired")
            self.assertFalse(fixture.mutex.exists())

    def test_mutex_busy_fails_nonblocking_and_preserves_original(self):
        with host_fixture() as fixture:
            descriptor = os.open(fixture.mutex, os.O_RDONLY)
            before = subject.identity(fixture.mutex.lstat())
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaisesRegex(subject.ObservationBlocked, "MUTEX_BUSY"):
                    with subject.existing_operation_mutex():
                        self.fail("busy mutex acquired")
            finally:
                os.close(descriptor)
            self.assertEqual(subject.identity(fixture.mutex.lstat()), before)

    def test_mutex_replacement_detected(self):
        with host_fixture() as fixture:
            with self.assertRaisesRegex(subject.ObservationBlocked, "MUTEX_CHANGED"):
                with subject.existing_operation_mutex() as unchanged:
                    fixture.mutex.rename(fixture.mutex.with_suffix(".previous"))
                    protected_write(fixture.mutex, b"")
                    unchanged()

    def test_existing_lease_even_dangling_symlink_rejected_unchanged(self):
        with host_fixture():
            subject.LEASE.symlink_to("/absent-synthetic-target")
            with self.assertRaisesRegex(subject.ObservationBlocked, "LEASE_PRESENT"):
                subject.guard_inactive()
            self.assertTrue(subject.LEASE.is_symlink())

    def test_output_outside_bound_parent_and_existing_attempt_rejected(self):
        with host_fixture() as fixture:
            with self.assertRaises(subject.ObservationBlocked):
                subject.create_output(fixture.repo / "revalidation-267-wrong")
            output = fixture.private / "revalidation-267-first"
            subject.create_output(output)
            with self.assertRaises(FileExistsError):
                subject.create_output(output)
            self.assertEqual(stat.S_IMODE(output.lstat().st_mode), 0o700)


class HealthTests(unittest.TestCase):
    def test_identity_alias_boolean_and_backend_proof_drift_rejected(self):
        guard = SyntheticGuard()
        expected = subject.expected_health(guard, ACCEPTED)
        for field, value in (
            ("git_sha", "f" * 40), ("source_git_sha", "f" * 40),
            ("verified_identity_available", 1), ("frontend_build_verified", False),
            ("backend_runtime_source", {"backend": "different"}),
            ("protocol_version", True), ("release_id", "rg5-" + "a" * 64),
        ):
            with self.subTest(field=field):
                payload = healthy(guard)
                payload["release"][field] = value
                with self.assertRaises(subject.ObservationBlocked):
                    subject.check_health(guard, payload, expected)

    def test_original_boot_allowed_but_before_preparation_or_future_rejected(self):
        guard = SyntheticGuard()
        expected = subject.expected_health(guard, ACCEPTED)
        self.assertEqual(subject.check_health(guard, healthy(guard), expected), subject.ORIGINAL_BOOT)
        for boot in ("2026-12-09T23:00:00+00:00", "2026-12-10T16:00:00+00:00"):
            payload = healthy(guard)
            payload["release"]["boot_started_at"] = boot
            with self.assertRaisesRegex(subject.ObservationBlocked, "BOOT_REJECTED"):
                subject.check_health(guard, payload, expected)

    def test_frontend_tree_request_count_duplicates_and_int_rejected(self):
        for mutation in (
            lambda value: value.update(artifact_tree_sha256="a" * 64),
            lambda value: value.update(checked_requests=REQUESTS[:-1]),
            lambda value: value.update(checked_requests=["duplicate"] * 772),
            lambda value: value.update(checked_requests=772),
        ):
            guard = SyntheticGuard()
            guard.frontend_mutator = mutation
            with self.subTest(mutation=mutation):
                with self.assertRaises(subject.ObservationBlocked):
                    subject.rounds(guard, ACCEPTED, subject.new_report("synthetic"), lambda: None, lambda _: None)
                self.assertEqual(guard.calls, ["health", "frontend"])


class ObservationTests(unittest.TestCase):
    def test_three_rounds_use_only_read_helpers_preserve_inputs_and_exact_report(self):
        with host_fixture() as fixture:
            before = {path.relative_to(fixture.root):
                      (subject.identity(path.lstat()), path.read_bytes())
                      for path in fixture.root.rglob("*") if path.is_file()}
            output = fixture.private / "revalidation-267-success"
            progress = []
            with mock.patch.object(subject.os, "open", wraps=os.open) as opened:
                result = subject.observe(output, progress=progress.append)
            self.assertEqual(result, 0)
            report = json.loads((output / "result.json").read_bytes())
            self.assertEqual(set(report), REPORT_KEYS)
            self.assertEqual(report["frontend_checked_requests_per_round"], [772, 772, 772])
            self.assertEqual(report["boot_started_at_observations"], [subject.ORIGINAL_BOOT])
            for field in ("ok", "read_only", "guard_inactive_before", "guard_inactive_after"):
                self.assertIs(report[field], True)
            for field in ("configuration_changed", "publication_performed", "activation_performed"):
                self.assertIs(report[field], False)
            self.assertEqual(report["prepared_at"], subject.PREPARED)
            self.assertEqual(fixture.guard.calls, ["health", "frontend"] * 3)
            self.assertEqual(sum("PASS_772_REQUESTS" in line for line in progress), 3)
            self.assertFalse(subject.LEASE.exists())
            self.assertEqual(stat.S_IMODE((output / "result.json").lstat().st_mode), 0o600)
            for relative, state in before.items():
                path = fixture.root / relative
                self.assertEqual((subject.identity(path.lstat()), path.read_bytes()), state)
            mutex_opens = [call for call in opened.call_args_list if call.args[0] == fixture.mutex]
            self.assertTrue(mutex_opens)
            self.assertTrue(all(not call.args[1] & os.O_CREAT for call in mutex_opens))

    def test_second_round_failure_never_retries_or_emits_success(self):
        with host_fixture() as fixture:
            fixture.guard.health_failure_round = 2
            output = fixture.private / "revalidation-267-second-failure"
            with contextlib.redirect_stderr(io.StringIO()):
                result = subject.observe(output, progress=lambda _: None)
            self.assertEqual(result, 1)
            self.assertEqual(fixture.guard.calls, ["health", "frontend", "health"])
            self.assertFalse((output / "result.json").exists())
            report = json.loads((output / "failure.json").read_bytes())
            self.assertIs(report["ok"], False)
            self.assertEqual(report["frontend_checked_requests_per_round"], [772])
            self.assertEqual(set(report), REPORT_KEYS)

    def test_original_evidence_change_during_round_fails_before_success(self):
        with host_fixture() as fixture:
            def mutate(_):
                path = fixture.original / "result.json"
                path.write_bytes(path.read_bytes() + b" ")
            fixture.guard.frontend_mutator = mutate
            output = fixture.private / "revalidation-267-evidence-drift"
            with contextlib.redirect_stderr(io.StringIO()):
                result = subject.observe(output, progress=lambda _: None)
            self.assertEqual(result, 1)
            self.assertFalse((output / "result.json").exists())
            self.assertEqual((output / "error-code.txt").read_text(), "ORIGINAL_EVIDENCE_CHANGED\n")

    def test_tracked_source_dirty_blocks_before_requests_and_output(self):
        with host_fixture() as fixture:
            original_git = subject.git.side_effect
            def dirty_git(*args):
                return b" M backend/changed.py\n" if args[0] == "status" else original_git(*args)
            subject.git.side_effect = dirty_git
            output = fixture.private / "revalidation-267-dirty"
            with contextlib.redirect_stderr(io.StringIO()):
                result = subject.observe(output, progress=lambda _: None)
            self.assertEqual(result, 1)
            self.assertFalse(output.exists())
            self.assertEqual(fixture.guard.calls, [])

    def test_wrong_source_pin_blocks_before_requests(self):
        with host_fixture() as fixture:
            path = fixture.repo / "backend/frontend_build_identity.py"
            path.write_bytes(b"changed authenticated dependency")
            output = fixture.private / "revalidation-267-bad-pin"
            with contextlib.redirect_stderr(io.StringIO()):
                result = subject.observe(output, progress=lambda _: None)
            self.assertEqual(result, 1)
            self.assertFalse(output.exists())
            self.assertEqual(fixture.guard.calls, [])


if __name__ == "__main__":
    unittest.main()
