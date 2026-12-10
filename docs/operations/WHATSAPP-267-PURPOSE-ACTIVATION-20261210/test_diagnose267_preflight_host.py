"""Synthetic tests: no OVH, Docker, systemd, SSH or provider is used."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

import diagnose267_preflight_host as host

ROOT = Path(__file__).resolve().parent
PREPARE = (ROOT / "diagnose267_prepare_host.py").read_bytes()
PRIVATE = "synthetic-private-customer-and-environment-secret"


@contextlib.contextmanager
def synthetic_flow():
    """Mock host-specific read adapters, preserving actual guard/orchestration."""
    with tempfile.TemporaryDirectory() as temporary, contextlib.ExitStack() as patches:
        root = Path(temporary)
        paths = {name: root / name for name in ("program", "profile", "oldstage", "tools", "oldtools",
                                               "release", "oldrelease", "bundle", "pair")}
        for path in paths.values():
            path.mkdir()
        lock_paths = [root / (str(i) + ".lock") for i in range(4)]
        for path in lock_paths:
            path.write_bytes(b"synthetic-unchanged-lock")
        (paths["pair"] / "lock").write_bytes(b"synthetic-pair-lock")
        runtime_path = paths["release"] / "agentbot_runtime.py"
        runtime_path.write_bytes(b"# accepted synthetic import\n")
        (paths["program"] / "activate267_host.py").write_bytes((ROOT / "activate267_host.py").read_bytes())
        cfg = {"active_since": 10, "active_until": 0, "bot": 3, "private": PRIVATE}
        candidate = json.dumps(cfg).encode()
        activation = b'{"synthetic":"prior-activation"}'
        native_path, backup_path, ownership_path = (root / n for n in ("native.conf", "backup.conf", "ownership.json"))
        runtime_file, activation_file = root / "runtime.json", root / "activation.json"
        for path, raw in ((native_path, b"native"), (backup_path, b"backup"),
                          (ownership_path, b"ownership"), (runtime_file, candidate), (activation_file, activation)):
            path.write_bytes(raw)
        (paths["profile"] / "inactive-manifest.json").write_bytes(b"synthetic-prepared-manifest")
        (paths["profile"] / "runtime-template.json").write_bytes(candidate)
        receipt = {"runtime_files": {runtime_path.name: host.sha(runtime_path.read_bytes())}}
        (paths["release"] / "release-receipt.json").write_text(json.dumps(receipt))
        bank = root / "bank.json"
        bank.write_bytes(b"synthetic-approved-34")
        old_manifest = {"helper_pins": {"monitor_active.py": "m", "host_backup_active.py": "h", "90-v2-profile.conf": "b"}}
        manifest = {"previous_activation_sha256": host.sha(activation),
                    "helper_pins": {"routine_backup_active.py": "n"}}
        old = types.SimpleNamespace(profile_guard=mock.Mock(), OWNERSHIP=ownership_path)
        new = types.SimpleNamespace(verify_native_release=mock.Mock(), capacity=mock.Mock(),
            spool_usage=lambda: (16, 2 * 1024**3), validate_v2_runtime=mock.Mock(), validate_activation=mock.Mock())
        stack = types.SimpleNamespace(host_guard=mock.Mock(), network_guards=mock.Mock(),
            environment_guard=mock.Mock(), fresh_databases=mock.Mock(), ownership=mock.Mock(), absent=mock.Mock(),
            inspect=lambda name: {"synthetic_container": name}, validate_active_app=mock.Mock())
        probe = types.SimpleNamespace(meta=lambda name: {"id": host.sha(name.encode())}, NATIVE_DROP=native_path,
            BACKUP_DROP=backup_path, OWNERSHIP=ownership_path, find_active_source=lambda *a: native_path)
        runtime = types.SimpleNamespace(__file__=str(runtime_path), Config=types.SimpleNamespace(parse=json.loads),
                                        v2_purpose_credentials=object())
        planner = types.SimpleNamespace(plan=lambda *a, **kw: (candidate, {"private": PRIVATE}))
        updater = types.SimpleNamespace(v2_credential_sources=lambda *a: {"key": PRIVATE})
        meta = types.SimpleNamespace(environment_map=mock.Mock())
        roles = (("rails", host.CONTAINERS[0], "owner", "address", "front", False),
                 ("sidekiq", host.CONTAINERS[1], "owner", "address", "front", True))
        def inspect(name):
            return {"Id": host.sha(name.encode()), "Image": host.IMAGES[0], "State": {"Running": True},
                    "Config": {"Env": ["PRIVATE=" + PRIVATE]}, "HostConfig": {"private": PRIVATE}}
        def read(path, pin=None, limit=None):
            return Path(path).read_bytes()
        controller = types.SimpleNamespace(
            PROGRAM=paths["program"], PROFILE=paths["profile"], OLD_STAGE=paths["oldstage"],
            TOOLS=paths["tools"], OLD_TOOLS=paths["oldtools"], RELEASE=paths["release"], OLD_RELEASE=paths["oldrelease"],
            BUNDLE=paths["bundle"], LOCK=lock_paths[0], BACKUP_LOCK=lock_paths[3],
            STACK=root / "stack.py", RUNTIME=runtime_file, ACTIVATION=activation_file, BANK=bank,
            EVENTS=root / "events.db", BUDGET=root / "budget.db", ROLES=roles,
            OLD_IMAGE=host.IMAGES[0], IMAGE=host.IMAGES[1], OLD_SOURCE="a" * 40,
            OLD_CONFIG_PIN="old-runtime-pin", PROBE_PIN="probe-pin", STACK_PIN="stack-pin",
            RECEIPT_PIN="receipt-pin", BANK_PIN="bank-pin", UPDATER_PIN="updater-pin",
            INGRESS=host.UNITS[1], TIMER=host.UNITS[2], BACKUP_UNIT=host.UNITS[3],
            META_TIMER=host.UNITS[6], META_SERVICE=host.UNITS[5],
            host_guard=mock.Mock(), verify_prepared=lambda: manifest,
            old_profile=lambda: (old_manifest, old, None, None, None, candidate, activation),
            need=host.need, read=read, parse=json.loads, config_plan=lambda *a: copy.deepcopy(cfg),
            runtime_encoded=lambda v: json.dumps(v).encode(), state_inode=lambda path: (42, len(str(path))),
            image_identity=mock.Mock(), meta_module=lambda: meta, inspect=inspect,
            preserved_name=lambda role: "preserved-" + role[0], new_native_override=mock.Mock(),
            loaded_runtime=mock.Mock(), activation_config=lambda *a: {"private": PRIVATE},
            profile=lambda row: {"config": row["Config"], "host": row["HostConfig"]},
            latest_backup=lambda *a, **kw: {"cipher_bytes": 100000, "private": PRIVATE})
        controller.running = lambda unit: unit in (controller.INGRESS, controller.TIMER)
        controller.program_module = lambda name: planner
        controller.load = lambda path, *a: {"observe_r7.py": probe, "stack.py": stack,
            "routine_backup_active.py": new, "agentbot_update.py": updater}[Path(path).name]
        for name in ("preflight", "isolated_scan", "rehearse_meta", "owner_current", "event_counts", "execute", "write_new"):
            setattr(controller, name, mock.Mock(side_effect=AssertionError("mutation_or_omitted_probe")))
        for name in ("idle", "current_native", "queue_state"):
            setattr(probe, name, mock.Mock(side_effect=AssertionError("omitted_probe")))
        meta.snapshot_bot_config = mock.Mock(side_effect=AssertionError("omitted_probe"))
        original_dependency = host.dependency(PREPARE, host.Frames())
        diagnostic = types.SimpleNamespace(
            Quiet=original_dependency.Quiet, CONTROLLER_SHA256=original_dependency.CONTROLLER_SHA256,
            authenticate=lambda _members: controller, read_protected=read,
            existing_shared_lock=lambda path: os.open(path, os.O_RDONLY | os.O_NOFOLLOW),
            accepted_runtime=lambda *a: runtime, NAMES={"key"}, need=host.need,
            inspect_credentials=lambda *a: [{"name": str(i), "safe": True} for i in range(10)])
        patches.enter_context(mock.patch.object(host, "dependency", return_value=diagnostic))
        patches.enter_context(mock.patch.object(host, "bind_readonly"))
        patches.enter_context(mock.patch.object(host, "frontier", return_value={"synthetic": "fixed"}))
        patches.enter_context(mock.patch.object(host, "META_LOCK", lock_paths[1]))
        patches.enter_context(mock.patch.object(host, "PAIR", paths["pair"]))
        patches.enter_context(mock.patch.object(host.ReadOnlyCommands, "command", return_value=b"2\n"))
        yield controller, probe, stack, new, meta, root


class PreflightDiagnosticTests(unittest.TestCase):
    def test_dependency_is_exact_and_tampered_source_is_not_executed(self):
        self.assertEqual(host.dependency(PREPARE, host.Frames()).SOURCE_SHA, host.SOURCE_SHA)
        for raw in (PREPARE + b"\n", b"raise Exception('" + PRIVATE.encode() + b"')"):
            with self.assertRaisesRegex(host.DiagnosticRejected, "diagnostic_dependency_changed"):
                host.dependency(raw, host.Frames())

    def test_full_observation_has_no_private_output_writes_or_omitted_calls(self):
        with synthetic_flow() as (controller, probe, _, _, meta, root):
            before = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}
            result = host.diagnose({}, PREPARE)
            after = {str(p): p.read_bytes() for p in root.rglob("*") if p.is_file()}
            for name in ("preflight", "isolated_scan", "rehearse_meta", "owner_current", "event_counts", "execute", "write_new"):
                getattr(controller, name).assert_not_called()
            for name in ("idle", "current_native", "queue_state"):
                getattr(probe, name).assert_not_called()
            meta.snapshot_bot_config.assert_not_called()
        self.assertTrue(result["ok"], result)
        self.assertEqual(tuple(row["stage"] for row in result["checks"]), host.STAGES)
        self.assertEqual(result["omitted_checks"], list(host.OMITTED_CHECKS))
        self.assertEqual(before, after)
        self.assertNotIn(PRIVATE, json.dumps(result))
        self.assertFalse(result["activation_performed"] or result["provider_called"])
        self.assertTrue(result["read_only"] and result["record_untouched"])
        self.assertTrue(all(row["frames"] == [] for row in result["checks"]))

    def test_generic_private_exception_localizes_stage_and_stops(self):
        with synthetic_flow() as (_, _, stack, new, _, _):
            stack.environment_guard.side_effect = AttributeError(PRIVATE)
            result = host.diagnose({}, PREPARE)
            new.verify_native_release.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertEqual(result["checks"][-1], {"stage": "environment_guard", "ok": False,
            "error_code": "unclassified_exception", "exception_class": "AttributeError", "frames": []})
        self.assertNotIn(PRIVATE, json.dumps(result))

    def test_fixed_tokens_preserved_and_arbitrary_messages_redacted(self):
        for code in ("FRESH_BACKUP_REQUIRED", "BACKUP_RETENTION_CAP_REACHED", "CONFIG_PLAN_CHANGED",
                     "credential_metadata_rejected", "environment_duplicate_or_invalid"):
            self.assertEqual(host.safe_error(host.DiagnosticRejected(code))[0], code)
        for exc in (KeyError(PRIVATE), OSError(PRIVATE), ValueError(PRIVATE), RuntimeError(PRIVATE)):
            self.assertNotIn(PRIVATE, json.dumps(host.safe_error(exc)))
            self.assertEqual(host.safe_error(exc)[0], "unclassified_exception")
        self.assertEqual(host.safe_error(FileNotFoundError(PRIVATE))[0], "file_not_found")

    def test_frames_require_authenticated_filename_function_and_line(self):
        frames = host.Frames()
        source = b"def trusted():\n    raise KeyError('private-value')\n"
        filename = "/private/deployed/activate267_host.py"
        frames.add(filename, source)
        namespace = {}
        exec(compile(source, filename, "exec"), namespace)
        try:
            namespace["trusted"]()
        except KeyError as exc:
            rows = frames.project(exc)
        self.assertEqual(rows, [{"module": "activate267_host.py", "function": "trusted", "line": 2}])
        self.assertNotIn("/private", json.dumps(rows))
        self.assertNotIn("private-value", json.dumps(rows))
        for name, raw in ((filename, b"def unregistered():\n    raise KeyError('secret')\n"),
                          ("/private/unknown.py", source)):
            namespace = {}
            exec(compile(raw, name, "exec"), namespace)
            try:
                namespace["unregistered" if name == filename else "trusted"]()
            except KeyError as exc:
                self.assertEqual(frames.project(exc), [])

    def test_frames_are_bounded_to_eight(self):
        frames = host.Frames()
        filename = "/private/activate267_host.py"
        raw = b"def recurse(n):\n    return recurse(n-1) if n else 1/0\n"
        frames.add(filename, raw)
        namespace = {}
        exec(compile(raw, filename, "exec"), namespace)
        try:
            namespace["recurse"](20)
        except ZeroDivisionError as exc:
            self.assertEqual(len(frames.project(exc)), 8)

    def test_command_allowlist_rejects_mutations_exec_and_unobserved_identifiers(self):
        runner = host.ReadOnlyCommands()
        identifier = "a" * 64
        observed = host.DOCKER + ("inspect", "--format", host.OLD_TEMPLATE, identifier)
        self.assertFalse(runner.allowed(observed))
        runner.identifiers.add(identifier)
        self.assertTrue(runner.allowed(observed))
        valid = [host.DOCKER + ("ps", "-q"), host.DOCKER + ("info", "--format", "{{.CgroupVersion}}"),
                 host.DOCKER + ("network", "inspect", host.NETWORKS[0]),
                 host.DOCKER + ("image", "inspect", host.IMAGES[0]),
                 host.DOCKER + ("inspect", host.CONTAINERS[0]),
                 ("/usr/bin/systemctl", "show", host.UNITS[0], "--no-pager", "-pActiveState")]
        for argv in valid:
            self.assertTrue(runner.allowed(argv), argv)
        invalid = [host.DOCKER + (op, host.CONTAINERS[0]) for op in
                   ("run", "create", "exec", "stop", "start", "rm", "update", "cp", "load", "pull")]
        invalid += [host.DOCKER + ("inspect", "--format", "{{.Config.Env}}", identifier),
                    host.DOCKER + ("image", "inspect", "sha256:" + "a" * 64),
                    ("/usr/bin/systemctl", "start", host.UNITS[0]),
                    ("/usr/bin/python3", "-c", "pass"), ("/bin/sh", "-c", "true")]
        for argv in invalid:
            self.assertFalse(runner.allowed(argv), argv)
            with self.assertRaisesRegex(host.DiagnosticRejected, "read_command_forbidden"):
                runner.command(argv)

    def test_audit_blocks_filesystem_socket_sqlite_and_direct_process_bypass(self):
        runner = host.ReadOnlyCommands()
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "must-not-exist"
            actions = [lambda: target.write_text(PRIVATE), lambda: target.mkdir(),
                       lambda: socket.socket(), lambda: sqlite3.connect(":memory:"),
                       lambda: subprocess.Popen(["/bin/true"], cwd="/", env=host.CHILD_ENV),
                       lambda: os.system("true")]
            with runner.guard():
                for action in actions:
                    with self.assertRaises(host.DiagnosticRejected):
                        action()
            self.assertFalse(target.exists())

    def test_audit_rejects_pending_command_argv_cwd_and_environment_drift(self):
        runner = host.ReadOnlyCommands()
        expected = host.DOCKER + ("ps", "-q")
        with runner.guard():
            for actual, cwd, env in ((expected + ("--all",), "/", host.CHILD_ENV),
                                     (expected, "/tmp", host.CHILD_ENV),
                                     (expected, "/", dict(host.CHILD_ENV, PRIVATE=PRIVATE))):
                runner.pending = expected
                with self.assertRaisesRegex(host.DiagnosticRejected, "process_forbidden"):
                    sys.audit("subprocess.Popen", actual[0], actual, cwd, env)
            runner.pending = None
            with self.assertRaisesRegex(host.DiagnosticRejected, "process_forbidden"):
                sys.audit("subprocess.Popen", expected[0], expected, "/", host.CHILD_ENV)

    def test_bounded_pipe_broker_has_no_output_files(self):
        runner = host.ReadOnlyCommands()
        argv = (sys.executable, "-I", "-B", "-c", "import sys;sys.stdout.write('safe');sys.stderr.write('private')")
        with mock.patch.object(runner, "allowed", side_effect=lambda args: tuple(args) == argv):
            with runner.guard():
                self.assertEqual(runner.command(argv), b"safe")
        self.assertEqual(runner.count, 1)
        self.assertEqual(runner.total, len(b"safeprivate"))
        self.assertIsNone(runner.pending)
        self.assertIsNone(runner.child_pid)

    def test_pipe_limits_fail_closed_and_stderr_never_enters_error(self):
        runner = host.ReadOnlyCommands()
        argv = (sys.executable, "-I", "-B", "-c", "import sys;sys.stdout.write('x'*4096);sys.stderr.write('secret')")
        with mock.patch.object(runner, "allowed", side_effect=lambda args: tuple(args) == argv):
            with runner.guard():
                with self.assertRaisesRegex(host.DiagnosticRejected, "read_output_limit"):
                    runner.command(argv, limit=32)
        self.assertIsNone(runner.child_pid)

    def test_nonzero_read_command_never_passes_on_inactive_looking_stdout(self):
        runner = host.ReadOnlyCommands()
        argv = (sys.executable, "-I", "-B", "-c", "print('ActiveState=inactive');raise SystemExit(3)")
        with mock.patch.object(runner, "allowed", side_effect=lambda args: tuple(args) == argv):
            with runner.guard():
                with self.assertRaisesRegex(host.DiagnosticRejected, "read_command_failed"):
                    runner.command(argv)

    def test_deadline_is_reported_without_restarting_or_mutating(self):
        with synthetic_flow() as (_, _, stack, _, _, _):
            stack.network_guards.side_effect = host.DiagnosticDeadline("diagnostic_time_limit")
            result = host.diagnose({}, PREPARE)
        self.assertFalse(result["ok"])
        self.assertEqual(result["checks"][-1]["stage"], "network_guards")
        self.assertEqual(result["checks"][-1]["error_code"], "diagnostic_time_limit")
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0, 0.0))

    def test_deadline_on_guard_exit_cannot_leave_ok_true_with_failed_row(self):
        @contextlib.contextmanager
        def late_deadline(_runner):
            yield
            raise host.DiagnosticDeadline("diagnostic_time_limit")
        with synthetic_flow(), mock.patch.object(host.ReadOnlyCommands, "guard", late_deadline):
            result = host.diagnose({}, PREPARE)
        self.assertEqual(tuple(row["stage"] for row in result["checks"][:-1]), host.STAGES)
        self.assertFalse(result["ok"])
        self.assertEqual(result["checks"][-1]["stage"], "diagnostic_guard")
        self.assertEqual(result["checks"][-1]["error_code"], "diagnostic_time_limit")

    def test_main_returns_one_bounded_json_and_no_exception_details(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = host.main({}, b"changed-dependency")
        self.assertEqual(status, 1)
        self.assertEqual(len(output.getvalue().splitlines()), 1)
        result = json.loads(output.getvalue())
        self.assertEqual(result["checks"][-1]["error_code"], "diagnostic_dependency_changed")
        self.assertEqual(result["omitted_checks"], list(host.OMITTED_CHECKS))


if __name__ == "__main__":
    unittest.main()
