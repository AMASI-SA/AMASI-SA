"""Receiver tests with real exclusive writes/locks and synthetic host adapters.

The original controller source comes from the pinned ZIP. No live host,
Docker, systemd, provider, database, SSH, or activation operation is used.
"""
import ast
import contextlib
import copy
import fcntl
import io
import json
import os
from pathlib import Path
import signal
import stat
import sys
import tempfile
import types
import unittest
from unittest import mock
import zipfile

import build_rubyopt267_revision as builder
import prepare267_rubyopt_host as host

ROOT = Path(__file__).resolve().parent
ORIGINAL_ZIP = (ROOT / "AMASI-267-Activation-Package.zip").read_bytes()
SOURCES = {name: (ROOT / name).read_bytes() for name in host.DEPENDENCIES}
BUILD = builder.build(ORIGINAL_ZIP, (ROOT / "rubyopt-compat/meta267_host.py").read_bytes())
with zipfile.ZipFile(io.BytesIO(ORIGINAL_ZIP)) as archive:
    ORIGINAL_MEMBERS = {name: host.sha(archive.read(name)) for name in archive.namelist()}
    ORIGINAL_CONTROLLER = archive.read("activate267_host.py")


class RootInfo:
    """Represent protected root ownership without needing root in scratch."""
    def __init__(self, original):
        self.original = original
    def __getattr__(self, name):
        if name == "st_uid":
            return 0
        if name == "st_mode" and stat.S_ISDIR(self.original.st_mode):
            return self.original.st_mode & ~0o022
        return getattr(self.original, name)


@contextlib.contextmanager
def synthetic_host():
    environment, preflight, diagnostic, frames = host.dependencies(SOURCES)
    original_lstat, original_fstat = Path.lstat, os.fstat
    with tempfile.TemporaryDirectory(dir=ROOT) as temporary, contextlib.ExitStack() as patches:
        root = Path(temporary)
        parent = root / "original"
        parent.mkdir(mode=0o700)
        for directory in ("program", "profile", "pair", "env", "release", "tools"):
            (parent / directory).mkdir(mode=0o700)
        def put(path, raw):
            path.write_bytes(raw)
            path.chmod(0o600)
        put(parent / "program/activate267_host.py", ORIGINAL_CONTROLLER)
        for name in ("lock", "begin.json", "begin-complete.json"):
            put(parent / "pair" / name, b"" if name == "lock" else b'{"private":"synthetic"}')
        for name in ("stage.lock", "meta.lock", "capture.lock"):
            put(parent / name, b"")
        runtime, activation = b'{"synthetic":"runtime"}', b'{"synthetic":"activation"}'
        put(parent / "runtime.json", runtime)
        put(parent / "activation.json", activation)
        manifest = {"previous_activation_sha256": host.sha(activation)}
        put(parent / "profile/inactive-manifest.json", host.canonical(manifest))
        active = {"RUBYOPT": environment.REVIEWED_RUBYOPT, "RAILS_ENV": "production"}
        active.update({"KEY_" + str(i): "synthetic-private-value" for i in range(51)})
        envraw = "".join(key + "=" + value + "\n" for key, value in active.items()).encode()
        put(parent / "env/chatwoot-active.env", envraw)
        roles = (("rails", "amasi-cw-migration-rails", "owner", "addr", "front", False),
                 ("sidekiq", "amasi-cw-active-sidekiq", "owner", "addr", "front", True))
        old_image = environment.load_preflight(SOURCES["diagnose267_preflight_host.py"]).IMAGES[0]
        state = {"drift": False, "safe": True, "phase": [], "env_override": None, "locks_verified": []}
        def inspect(name):
            values = [key + "=" + value for key, value in active.items()] + ["RUBYOPT=" + environment.REVIEWED_RUBYOPT]
            if state["env_override"] is not None:
                values = state["env_override"]
            row = {"Id": host.sha(name.encode()), "Name": "/" + name, "Image": old_image,
                "State": {"Running": True, "Pid": 111, "StartedAt": "2026-12-10T01:02:03.000Z"},
                "RestartCount": 0, "Config": {"Env": values, "User": "1000:1000"},
                "HostConfig": {"ReadonlyRootfs": True}, "NetworkSettings": {"Networks": {}}, "Mounts": []}
            if state["drift"]:
                row["HostConfig"]["drift"] = True
            return row
        old = types.SimpleNamespace(profile_guard=mock.Mock(), capacity=mock.Mock(),
                                    spool_usage=mock.Mock(return_value=(16, 1800000000)))
        stack = types.SimpleNamespace(OLD_CONFIG=parent / "env", host_guard=mock.Mock(),
            environment_guard=mock.Mock(), parse_env=lambda p: dict(line.split("=", 1) for line in p.read_text().splitlines()),
            inspect=lambda name: {}, validate_active_app=mock.Mock())
        original = types.SimpleNamespace(PROGRAM=parent / "program", PROFILE=parent / "profile",
            LOCK=parent / "stage.lock", BACKUP_LOCK=parent / "capture.lock", JOURNAL=parent / "absent-switch",
            RUNTIME=parent / "runtime.json", ACTIVATION=parent / "activation.json", OLD_CONFIG_PIN=host.sha(runtime),
            OLD_IMAGE=old_image, IMAGE=host.IMAGE_ID, OLD_SOURCE="a" * 40, ROLES=roles,
            STACK=parent / "stack.py", STACK_PIN="p", DOCKER=list(preflight.DOCKER),
            META_SERVICE="old-meta.service", META_TIMER="old-meta.timer", BACKUP_UNIT="backup.service",
            host_guard=mock.Mock(), verify_prepared=mock.Mock(return_value=manifest),
            old_profile=mock.Mock(return_value=({}, old, None, None, None, runtime, activation)),
            safe_prior_task=mock.Mock(side_effect=lambda: state["safe"]), running=mock.Mock(return_value=False),
            load=mock.Mock(return_value=stack), inspect=inspect, parse=json.loads,
            latest_backup=mock.Mock(return_value={"snapshot_id": "synthetic", "cipher_bytes": 100}),
            read=diagnostic.read_protected, safe_dir=diagnostic.safe_dir)
        def command(argv, **kwargs):
            self_ok = preflight.ReadOnlyCommands().allowed(argv)
            assert self_ok and kwargs == {}
            assert argv[3:5] == ["image", "inspect"]
            image = argv[-1]
            return json.dumps([{"Id": image, "Os": "linux", "Architecture": "amd64",
                "Config": {"Env": ["IMAGE_KEY_" + str(i) + "=v" for i in range(19)]}}]).encode()
        original.command = command
        for name in ("main", "perform_stage", "prepare", "preflight", "activate", "finalize", "capture_prior"):
            setattr(original, name, mock.Mock(side_effect=AssertionError("forbidden original stage")))
        revision = copy.deepcopy(BUILD["manifest"])
        for key in ("stage", "profile", "tools", "meta_tools"):
            revision["paths"][key] = str(root / ("new-" + key))
        revision["paths"]["program"] = str(Path(revision["paths"]["stage"]) / "program")
        new = types.SimpleNamespace(MODULE_PINS={name: info["sha256"] for name, info in revision["program_members"].items()
                                              if name != "activate267_host.py"}, SOURCE=host.SOURCE_SHA, IMAGE=host.IMAGE_ID,
            OPERATIONS_REVISION="rubyopt-v1", ORIGINAL_PREPARED_SHA256=host.PARENT_PROFILE_SHA256,
            ORIGINAL_CONTROLLER_SHA256=diagnostic.CONTROLLER_SHA256, host_guard=mock.Mock(), verify_prepared=mock.Mock())
        for attribute, key in (("STAGE", "stage"), ("PROGRAM", "program"), ("PROFILE", "profile"), ("TOOLS", "tools"),
                              ("META_TOOLS", "meta_tools"), ("BUNDLE", "bundle"), ("RELEASE", "release"),
                              ("JOURNAL", "switch_journal"), ("META_SERVICE", "meta_service"), ("META_TIMER", "meta_timer"),
                              ("RELEASE_CACHE", "release_cache")):
            setattr(new, attribute, revision["paths"][key] if key.startswith("meta_") and key != "meta_tools" else Path(revision["paths"][key]))
        def verify_existing_locks():
            for path in (parent / "stage.lock", parent / "meta.lock", parent / "pair/lock", parent / "capture.lock"):
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
                try:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        pass
                    else:
                        raise AssertionError("required lock was not held")
                finally:
                    os.close(fd)
            state["locks_verified"].append(state["phase"][-1])
        def prepare():
            state["phase"].append("prepare")
            assert signal.getitimer(signal.ITIMER_REAL)[0] > 0
            verify_existing_locks()
            new.PROFILE.mkdir(mode=0o700)
            value = {"operations_revision": "rubyopt-v1", "source_sha": host.SOURCE_SHA}
            put(new.PROFILE / "inactive-manifest.json", host.canonical(value))
            return value
        def preflight_call():
            state["phase"].append("preflight")
            assert signal.getitimer(signal.ITIMER_REAL)[0] > 0
            verify_existing_locks()
            return {"proof": {"source_sha": host.SOURCE_SHA, "activation_performed": False,
                              "private": "synthetic-private-value"}}
        new.prepare, new.preflight = mock.Mock(side_effect=prepare), mock.Mock(side_effect=preflight_call)
        for name in ("main", "perform_stage", "activate", "finalize", "capture_prior", "acquire"):
            setattr(new, name, mock.Mock(side_effect=AssertionError("forbidden dispatch or relock")))
        diagnostic.authenticate = mock.Mock(return_value=original)
        diagnostic.module_from_bytes = mock.Mock(return_value=new)
        patches.enter_context(mock.patch.object(host, "contract", return_value=revision))
        patches.enter_context(mock.patch.object(host, "dependencies", return_value=(environment, preflight, diagnostic, frames)))
        patches.enter_context(mock.patch.object(preflight, "bind_readonly"))
        patches.enter_context(mock.patch.object(preflight, "PAIR", parent / "pair"))
        patches.enter_context(mock.patch.object(preflight, "META_LOCK", parent / "meta.lock"))
        patches.enter_context(mock.patch.object(preflight, "PREPARED_SHA256", host.sha(host.canonical(manifest))))
        # Only parent metadata ownership differs from the actual root host.
        patches.enter_context(mock.patch.object(Path, "lstat", lambda p, *a, **kw: RootInfo(original_lstat(p, *a, **kw))))
        patches.enter_context(mock.patch.object(os, "fstat", lambda fd: RootInfo(original_fstat(fd))))
        paths_fn = host.new_paths
        patches.enter_context(mock.patch.object(host, "new_paths", side_effect=lambda value: paths_fn(value)[:4]
            + [root / "new-meta.service", root / "new-meta.timer"]))
        yield root, parent, original, new, diagnostic, revision, state


class PreparationReceiverTests(unittest.TestCase):
    def test_template_is_disabled_and_exact_revision_contract_is_accepted(self):
        with self.assertRaisesRegex(host.PreparationRejected, "REVISION_CONTRACT_UNBOUND"):
            host.contract()
        with mock.patch.object(host, "REVISION_CONTRACT", BUILD["manifest"]):
            self.assertEqual(host.contract(), BUILD["manifest"])
            self.assertEqual(host.authenticate_package(BUILD["zip_bytes"], host.contract(), ORIGINAL_MEMBERS), BUILD["program"])

    def test_changed_zip_or_dependency_bytes_are_rejected_before_host_operations(self):
        with self.assertRaisesRegex(host.PreparationRejected, "REVISION_PACKAGE_REJECTED"):
            host.authenticate_package(BUILD["zip_bytes"] + b"x", BUILD["manifest"], ORIGINAL_MEMBERS)
        changed = dict(SOURCES, **{"inspect267_environment_host.py": SOURCES["inspect267_environment_host.py"] + b"x"})
        with self.assertRaisesRegex(host.PreparationRejected, "DEPENDENCY_SOURCE_REJECTED"):
            host.dependencies(changed)

    def test_full_operation_preserves_old_bytes_and_only_dispatches_two_new_stages(self):
        with synthetic_host() as (root, parent, old, new, _, revision, state):
            before = {str(p): p.read_bytes() for p in parent.rglob("*") if p.is_file()}
            result = host.prepare_once(ORIGINAL_MEMBERS, SOURCES, BUILD["zip_bytes"])
            after = {str(p): p.read_bytes() for p in parent.rglob("*") if p.is_file()}
            self.assertTrue(result["ok"], result)
            self.assertEqual(before, after)
            self.assertEqual(state["phase"], ["prepare", "preflight"])
            self.assertEqual(state["locks_verified"], ["prepare", "preflight"])
            self.assertEqual(result["reason_code"], "PREPARE_PREFLIGHT_PASS")
            self.assertTrue(result["old_records_untouched"] and result["safe_to_resume_old_task"])
            self.assertTrue(result["prepare_passed"] and result["preflight_passed"] and result["host_transition_claimed"])
            self.assertFalse(result["partial_preparation_retained"])
            stage = Path(revision["paths"]["stage"])
            self.assertEqual({p.name for p in stage.iterdir()}, {"program", "transition.json", "installed.json",
                "prepare-started.json", "prepare-complete.json", "preflight-started.json", "preflight-complete.json", "complete.json"})
            for name in ("main", "perform_stage", "activate", "finalize", "capture_prior", "acquire"):
                getattr(new, name).assert_not_called()
            for name in ("main", "perform_stage", "prepare", "preflight", "activate", "finalize", "capture_prior"):
                getattr(old, name).assert_not_called()
            self.assertNotIn("synthetic-private-value", json.dumps(result))
            self.assertTrue(all("synthetic-private-value" not in p.read_text() for p in stage.glob("*.json")))
            self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0, 0.0))

    def test_stale_or_unacknowledged_backup_stops_before_namespace_claim(self):
        for code in ("FRESH_BACKUP_REQUIRED", "OFFHOST_BACKUP_NOT_BOUND", "OFFHOST_BACKUP_TIME_CHANGED"):
            with self.subTest(code=code), synthetic_host() as (_, _, old, new, _, revision, _):
                old.latest_backup.side_effect = host.PreparationRejected(code)
                result = host.prepare_once(ORIGINAL_MEMBERS, SOURCES, BUILD["zip_bytes"])
                self.assertFalse(Path(revision["paths"]["stage"]).exists())
                self.assertFalse(result["host_transition_claimed"] or result["prepare_passed"])
                self.assertEqual(result["reason_code"], code)
                self.assertTrue(result["old_records_untouched"] and result["safe_to_resume_old_task"])
                new.prepare.assert_not_called()

    def test_capacity_gate_preserves_existing_limit_and_stops_before_claim(self):
        with synthetic_host() as (_, parent, old, new, _, revision, _):
            before = {str(p): p.read_bytes() for p in parent.rglob("*") if p.is_file()}
            prior = old.old_profile.return_value[1]
            prior.capacity.side_effect = host.PreparationRejected("BACKUP_RETENTION_CAP_REACHED")
            result = host.prepare_once(ORIGINAL_MEMBERS, SOURCES, BUILD["zip_bytes"])
            self.assertEqual(result["reason_code"], "BACKUP_RETENTION_CAP_REACHED")
            self.assertFalse(result["host_transition_claimed"])
            self.assertFalse(Path(revision["paths"]["stage"]).exists())
            self.assertEqual(before, {str(p): p.read_bytes() for p in parent.rglob("*") if p.is_file()})
            prior.capacity.assert_called_once_with(16, 1800000000, extra=100 + 16 * 1024**2)
            new.prepare.assert_not_called()

    def test_failed_preflight_retains_sanitized_immutable_failure_and_refuses_retry(self):
        with synthetic_host() as (_, parent, _, new, _, revision, _):
            before = {str(p): p.read_bytes() for p in parent.rglob("*") if p.is_file()}
            new.preflight.side_effect = RuntimeError("secret-private-environment-value")
            result = host.prepare_once(ORIGINAL_MEMBERS, SOURCES, BUILD["zip_bytes"])
            stage = Path(revision["paths"]["stage"])
            self.assertEqual(result["reason_code"], "RUBYOPT_PREPARATION_REVIEW_REQUIRED")
            self.assertEqual(result["stage"], "preflight")
            self.assertTrue(result["host_transition_claimed"] and result["partial_preparation_retained"])
            self.assertTrue(result["prepare_passed"] and result["old_records_untouched"] and result["safe_to_resume_old_task"])
            self.assertFalse(result["ok"] or result["preflight_passed"])
            self.assertEqual(json.loads((stage / "failure.json").read_bytes()), result)
            self.assertFalse((stage / "complete.json").exists())
            self.assertNotIn("secret-private-environment-value", json.dumps(result))
            created = {str(p): p.read_bytes() for p in stage.rglob("*") if p.is_file()}
            retry = host.prepare_once(ORIGINAL_MEMBERS, SOURCES, BUILD["zip_bytes"])
            self.assertEqual(retry["reason_code"], "NEW_NAMESPACE_ALREADY_PRESENT")
            self.assertFalse(retry["host_transition_claimed"])
            self.assertEqual(created, {str(p): p.read_bytes() for p in stage.rglob("*") if p.is_file()})
            self.assertEqual(before, {str(p): p.read_bytes() for p in parent.rglob("*") if p.is_file()})
            new.prepare.assert_called_once()
            new.preflight.assert_called_once()

    def test_existing_namespace_or_changed_environment_cannot_claim(self):
        for change in ("namespace", "one_rubyopt", "conflict", "other_duplicate", "third_rubyopt"):
            with self.subTest(change=change), synthetic_host() as (_, _, old, new, _, revision, state):
                stage = Path(revision["paths"]["stage"])
                if change == "namespace":
                    stage.mkdir(mode=0o700)
                    (stage / "preserved").write_bytes(b"existing-version-evidence")
                else:
                    env = old.inspect("amasi-cw-migration-rails")["Config"]["Env"]
                    if change == "one_rubyopt":
                        env = env[:-1]
                    elif change == "conflict":
                        env[-1] = "RUBYOPT=secret-different-value"
                    elif change == "other_duplicate":
                        env[-1] = "KEY_0=synthetic-private-value"
                    else:
                        env.append(env[-1])
                    state["env_override"] = env
                result = host.prepare_once(ORIGINAL_MEMBERS, SOURCES, BUILD["zip_bytes"])
                self.assertEqual(result["reason_code"], "NEW_NAMESPACE_ALREADY_PRESENT" if change == "namespace"
                                 else "RUBYOPT_EVIDENCE_CHANGED")
                self.assertFalse(result["host_transition_claimed"])
                new.prepare.assert_not_called()
                if change == "namespace":
                    self.assertEqual((stage / "preserved").read_bytes(), b"existing-version-evidence")
                else:
                    self.assertFalse(stage.exists())
                self.assertNotIn("secret-different-value", json.dumps(result))

    def test_busy_existing_lock_is_not_created_replaced_or_bypassed(self):
        with synthetic_host() as (_, parent, _, new, _, revision, _):
            path = parent / "capture.lock"
            identity = path.stat().st_ino
            with path.open("rb") as stream:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = host.prepare_once(ORIGINAL_MEMBERS, SOURCES, BUILD["zip_bytes"])
            self.assertEqual(result["reason_code"], "EXISTING_LOCK_BUSY")
            self.assertEqual(path.stat().st_ino, identity)
            self.assertFalse(result["host_transition_claimed"])
            self.assertFalse(Path(revision["paths"]["stage"]).exists())
            new.prepare.assert_not_called()

    def test_installed_program_rejects_extra_directory_fifo_symlink_and_modified_member(self):
        for change in ("directory", "fifo", "symlink", "modified"):
            with self.subTest(change=change), synthetic_host() as (_, _, _, new, _, revision, _):
                install = host.install_program
                def changed_install(value, members, diagnostic):
                    install(value, members, diagnostic)
                    program = Path(value["paths"]["program"])
                    if change == "directory":
                        (program / "unexpected").mkdir(mode=0o700)
                    elif change == "fifo":
                        os.mkfifo(program / "unexpected", 0o600)
                    elif change == "symlink":
                        (program / "unexpected").symlink_to(program / "activate267_host.py")
                    else:
                        with (program / "meta267_host.py").open("ab") as stream:
                            stream.write(b"\n# drift\n")
                with mock.patch.object(host, "install_program", side_effect=changed_install):
                    result = host.prepare_once(ORIGINAL_MEMBERS, SOURCES, BUILD["zip_bytes"])
                self.assertFalse(result["ok"])
                self.assertTrue(result["host_transition_claimed"] and result["partial_preparation_retained"])
                self.assertEqual(result["stage"], "install")
                new.host_guard.assert_not_called()
                new.prepare.assert_not_called()
                self.assertEqual(json.loads((Path(revision["paths"]["stage"]) / "failure.json").read_bytes()), result)

    def test_original_binding_drift_or_unsafe_task_after_preflight_invalidates_success(self):
        for field in ("drift", "safe"):
            with self.subTest(field=field), synthetic_host() as (_, _, _, new, _, revision, state):
                preflight_call = new.preflight.side_effect
                def changed_preflight():
                    result = preflight_call()
                    state[field] = field == "drift"
                    return result
                new.preflight.side_effect = changed_preflight
                result = host.prepare_once(ORIGINAL_MEMBERS, SOURCES, BUILD["zip_bytes"])
                stage = Path(revision["paths"]["stage"])
                self.assertFalse(result["ok"] or result["safe_to_resume_old_task"] or result["old_records_untouched"])
                self.assertEqual(result["reason_code"], "ORIGINAL_BINDING_CHANGED")
                self.assertTrue(result["prepare_passed"] and result["preflight_passed"])
                self.assertEqual(json.loads((stage / "failure.json").read_bytes()), result)
                self.assertFalse((stage / "complete.json").exists())

    def test_failure_receipt_collision_is_preserved_and_reported(self):
        with synthetic_host() as (_, _, _, new, _, revision, _):
            path = Path(revision["paths"]["stage"]) / "failure.json"
            def failing_preflight():
                path.write_bytes(b"preserved-existing-evidence")
                raise host.PreparationRejected("FRESH_BACKUP_REQUIRED")
            new.preflight.side_effect = failing_preflight
            result = host.prepare_once(ORIGINAL_MEMBERS, SOURCES, BUILD["zip_bytes"])
            self.assertEqual(result["reason_code"], "FAILURE_RECEIPT_WRITE_REVIEW_REQUIRED")
            self.assertEqual(path.read_bytes(), b"preserved-existing-evidence")
            self.assertFalse(result["ok"])
            self.assertTrue(result["host_transition_claimed"] and result["partial_preparation_retained"])

    def test_unexpected_escaping_exception_is_unknown_not_false_no_claim(self):
        for failure in (RuntimeError("private-state"), KeyboardInterrupt(), host.PreparationDeadline("private-state")):
            with self.subTest(failure=type(failure).__name__), mock.patch.object(host, "prepare_once", side_effect=failure):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    status = host.main(ORIGINAL_MEMBERS, SOURCES, BUILD["zip_bytes"])
                self.assertEqual(status, 2)
                self.assertEqual(output.getvalue(), "AMASI267_RUBYOPT_PREPARATION_OUTCOME_UNKNOWN\n")

    def test_preparation_deadline_clears_before_bounded_final_read_guard(self):
        with synthetic_host() as (_, _, _, new, _, _, _):
            prepare = new.prepare.side_effect
            def delayed_prepare():
                # Advancing the wall clock does not refresh or bypass the real
                # backup freshness guard. It also does not poison final checks.
                with mock.patch.object(host.time, "time", return_value=2000000000):
                    return prepare()
            new.prepare.side_effect = delayed_prepare
            with mock.patch.object(host.time, "time", return_value=1797000000):
                result = host.prepare_once(ORIGINAL_MEMBERS, SOURCES, BUILD["zip_bytes"])
            self.assertTrue(result["ok"], result)
            self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0, 0.0))

    def test_frozen_controller_meta_caches_stay_distinct_and_runtime_import_is_child_only(self):
        # Exercise the original meta_module functions from the two exact source
        # revisions without invoking either controller's host operations.
        with zipfile.ZipFile(io.BytesIO(ORIGINAL_ZIP)) as archive:
            original_program = {name: archive.read(name) for name in archive.namelist()}
        cached = sys.modules.get("meta267_plan")
        controllers = []
        try:
            for sources in (original_program, BUILD["program"]):
                tree = ast.parse(sources["activate267_host.py"])
                node = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "meta_module")
                controller = types.ModuleType("synthetic_cache_controller")
                controller.__dict__.update(sys=sys, _META=None)
                def program_module(name, sources=sources):
                    module = types.ModuleType("synthetic_" + name.replace(".", "_"))
                    module.__file__ = name
                    exec(compile(sources[name], name, "exec"), module.__dict__)
                    return module
                controller.program_module = program_module
                exec(compile(ast.Module(body=[node], type_ignores=[]), "frozen_meta_module", "exec"), controller.__dict__)
                controllers.append(controller)
            original_meta = controllers[0].meta_module()
            new_meta = controllers[1].meta_module()
            values = ["RUBYOPT=-r/amasi-infra/ruby_proxy_route.rb"] * 2
            with self.assertRaises(Exception):
                original_meta.environment_map(values)
            self.assertEqual(new_meta.environment_map(values),
                             {"RUBYOPT": "-r/amasi-infra/ruby_proxy_route.rb"})
            self.assertIs(controllers[0].meta_module(), original_meta)
            self.assertIsNot(original_meta, new_meta)
            self.assertEqual(original_program["meta267_plan.py"], BUILD["program"]["meta267_plan.py"])
            for sources in (original_program, BUILD["program"]):
                tree = ast.parse(sources["activate267_host.py"])
                function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "runtime_candidate")
                self.assertFalse(any(isinstance(node, (ast.Import, ast.ImportFrom)) for node in ast.walk(function)))
                commands = [node for node in ast.walk(function) if isinstance(node, ast.Call)
                            and isinstance(node.func, ast.Name) and node.func.id == "command"]
                self.assertEqual(len(commands), 1)
                self.assertEqual([ast.literal_eval(item) for item in commands[0].args[0].elts[:4]],
                                 ["/usr/bin/python3", "-I", "-B", "-c"])
        finally:
            if cached is None:
                sys.modules.pop("meta267_plan", None)
            else:
                sys.modules["meta267_plan"] = cached
