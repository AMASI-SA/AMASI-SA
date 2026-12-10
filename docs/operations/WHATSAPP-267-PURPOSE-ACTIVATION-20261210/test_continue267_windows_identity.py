"""Observed Windows lstat/fstat ctime compatibility, with all read guards kept.

Only temporary local files and metadata snapshots are used. No owner main,
claim, SSH, scheduled task, host operation, or existing delivery is executed.
"""
import ast
import contextlib
import importlib.util
import os
from pathlib import Path
import stat
import tempfile
import types
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("windows267_identity_owner", ROOT / "Continue-AMASI-267-Rubyopt.py")
owner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(owner)


class StatView:
    def __init__(self, original, changes):
        self.original, self.changes = original, changes

    def __getattr__(self, name):
        if name in self.changes:
            return self.changes[name]
        return getattr(self.original, name)


class WindowsIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.path = self.root / "input.py"
        self.raw = b"# exact temporary input bytes\n"
        self.path.write_bytes(self.raw)

    def tearDown(self):
        self.temporary.cleanup()

    @contextlib.contextmanager
    def snapshots(self, *, path_before=None, path_after=None, fd_open=None, fd_after=None):
        """Supply two internally stable APIs while running real plain() guards."""
        real_plain, real_lstat, real_fstat = owner.plain, Path.lstat, os.fstat
        initial = real_lstat(self.path)
        path_base = {"st_ctime_ns": initial.st_ctime_ns + 1000, "st_file_attributes": 0}
        fd_base = {"st_ctime_ns": initial.st_ctime_ns + 2000, "st_file_attributes": 0}
        paths = [dict(path_base, **(path_before or {})), dict(path_base, **(path_after or {}))]
        descriptors = [dict(fd_base, **(fd_open or {})), dict(fd_base, **(fd_after or {}))]
        state = {"path_phase": None, "plain_calls": 0, "fd_calls": 0}

        def plain(path, directory=False):
            if Path(path) != self.path or directory:
                return real_plain(path, directory)
            phase = state["plain_calls"] % 2
            state["plain_calls"] += 1
            state["path_phase"] = phase
            try:
                # The original guard still checks regular/reparse/single-link
                # metadata and is_symlink(). Its extra lstat uses this phase.
                return real_plain(path, directory)
            finally:
                state["path_phase"] = None

        def lstat(path, *args, **kwargs):
            actual = real_lstat(path, *args, **kwargs)
            if Path(path) == self.path and state["path_phase"] is not None:
                return StatView(actual, paths[state["path_phase"]])
            return actual

        def fstat(fd):
            actual = real_fstat(fd)
            phase = state["fd_calls"] % 2
            state["fd_calls"] += 1
            return StatView(actual, descriptors[phase])

        with mock.patch.object(owner, "plain", side_effect=plain), \
             mock.patch.object(Path, "lstat", lstat), mock.patch.object(owner.os, "fstat", fstat):
            yield paths, descriptors, state

    def test_observed_ctime_only_cross_api_difference_accepts_exact_unchanged_bytes(self):
        with self.snapshots() as (paths, descriptors, state):
            self.assertNotEqual(paths[0]["st_ctime_ns"], descriptors[0]["st_ctime_ns"])
            self.assertEqual(owner.read_plain(self.path), self.raw)
            self.assertEqual(state["plain_calls"], 2)
            self.assertEqual(state["fd_calls"], 2)
        self.assertEqual(self.path.read_bytes(), self.raw)

    def test_equal_ctime_across_both_apis_remains_accepted(self):
        ctime = self.path.stat().st_ctime_ns
        with self.snapshots(path_before={"st_ctime_ns": ctime}, path_after={"st_ctime_ns": ctime},
                            fd_open={"st_ctime_ns": ctime}, fd_after={"st_ctime_ns": ctime}):
            self.assertEqual(owner.read_plain(self.path), self.raw)

    def test_ctime_change_within_either_api_still_rejects(self):
        ctime = self.path.stat().st_ctime_ns
        for changes in ({"path_after": {"st_ctime_ns": ctime + 1001}},
                        {"fd_after": {"st_ctime_ns": ctime + 2001}}):
            with self.subTest(changes=changes), self.snapshots(**changes), \
                 self.assertRaisesRegex(owner.Blocked, "OWNER_INPUT_CHANGED"):
                owner.read_plain(self.path)

    def test_each_other_identity_field_remains_required_across_apis(self):
        actual = self.path.stat()
        changes = {"st_dev": actual.st_dev + 1, "st_ino": actual.st_ino + 1,
            "st_mode": actual.st_mode ^ stat.S_IXUSR, "st_size": actual.st_size + 1,
            "st_nlink": actual.st_nlink + 1, "st_mtime_ns": actual.st_mtime_ns + 1,
            "st_file_attributes": 0x20}
        for field, changed in changes.items():
            # Both descriptor snapshots agree, as do both path snapshots. The
            # discrepancy is only between the APIs for this protected field.
            with self.subTest(field=field), self.snapshots(fd_open={field: changed}, fd_after={field: changed}), \
                 self.assertRaisesRegex(owner.Blocked, "OWNER_INPUT_CHANGED"):
                owner.read_plain(self.path)

    def test_real_path_replacement_while_descriptor_is_open_rejects(self):
        replacement = self.root / "replacement.py"
        replacement.write_bytes(self.raw)
        fstat = os.fstat
        calls = 0

        def replace_after_read(fd):
            nonlocal calls
            calls += 1
            if calls == 2:
                os.replace(replacement, self.path)
            return fstat(fd)

        with mock.patch.object(owner.os, "fstat", side_effect=replace_after_read), \
             self.assertRaisesRegex(owner.Blocked, "OWNER_INPUT_CHANGED"):
            owner.read_plain(self.path)
        self.assertEqual(calls, 2)
        self.assertEqual(self.path.read_bytes(), self.raw)

    def test_read_count_and_size_limit_remain_enforced(self):
        wrong_size = len(self.raw) + 1
        with self.snapshots(path_before={"st_size": wrong_size}, path_after={"st_size": wrong_size},
                            fd_open={"st_size": wrong_size}, fd_after={"st_size": wrong_size}), \
             self.assertRaisesRegex(owner.Blocked, "OWNER_INPUT_CHANGED"):
            owner.read_plain(self.path)
        for size in (0, owner.MAX_FILE + 1):
            with self.subTest(size=size), self.snapshots(path_before={"st_size": size}) as (_, _, state), \
                 self.assertRaisesRegex(owner.Blocked, "OWNER_INPUT_SIZE_REJECTED"):
                owner.read_plain(self.path)
            self.assertEqual(state["fd_calls"], 0)

    def test_reparse_single_link_and_symlink_guards_are_unchanged(self):
        for changed in ({"st_file_attributes": 0x400}, {"st_nlink": 2}):
            with self.subTest(changed=changed), self.snapshots(path_before=changed), \
                 self.assertRaisesRegex(owner.Blocked, "UNSAFE_OWNER_PATH"):
                owner.read_plain(self.path)
        destination = self.root / "real.py"
        destination.write_bytes(self.raw)
        self.path.unlink()
        self.path.symlink_to(destination)
        with self.assertRaisesRegex(owner.Blocked, "UNSAFE_OWNER_PATH"):
            owner.read_plain(self.path)

    def test_wrong_preparation_hash_stops_admission_after_compatible_read(self):
        self.path = self.root / owner.PREPARE_NAME
        # Correct length, deliberately wrong synthetic bytes: admission must
        # reject their hash before constructing or importing any source module.
        raw = b"x" * owner.PREPARE_BYTES
        self.path.write_bytes(raw)
        self.assertNotEqual(owner.sha(raw), owner.PREPARE_SHA256)
        with self.snapshots(), mock.patch.object(owner, "bound_sources", return_value=(b"", {})), \
             mock.patch.object(owner.types, "ModuleType") as module, \
             self.assertRaisesRegex(owner.Blocked, "EXACT_PREPARATION_OWNER_REQUIRED"):
            owner.load_inputs(self.root)
        module.assert_not_called()

    def test_wrong_immutable_hash_still_rejects_after_compatible_read(self):
        prior = types.SimpleNamespace(unchanged=mock.Mock())
        context = types.SimpleNamespace(preparer=prior, prepared_inputs=object(),
            immutable=((self.path, "0" * 64),), begin_pin=None)
        with self.snapshots(), self.assertRaisesRegex(owner.Blocked, "IMMUTABLE_OWNER_INPUT_CHANGED"):
            owner.unchanged(context)
        prior.unchanged.assert_called_once_with(context.prepared_inputs)

    def test_only_reader_body_changes_from_frozen_delivered_owner(self):
        frozen = (ROOT / "delivery-rubyopt-current/Continue-AMASI-267-Rubyopt.py").read_bytes()
        self.assertEqual(owner.sha(frozen), "f1bfa89676215686d41446ff8392374d838713c041f498dbca520bd10397f37e")
        current = (ROOT / "Continue-AMASI-267-Rubyopt.py").read_bytes()
        bindings = {"CONTINUATION_CONTRACT", "HOST_B64", "HOST_SHA256", "HOST_BYTES", "INPUT_SOURCES_B64", "REPORT_CONTRACT"}

        def bodies(raw):
            source = raw.decode()
            return {node.name: ast.get_source_segment(source, node) for node in ast.parse(source).body
                    if isinstance(node, (ast.FunctionDef, ast.ClassDef))}

        before, after = bodies(frozen), bodies(current)
        self.assertEqual(set(before), set(after))
        self.assertEqual({name for name in before if before[name] != after[name]}, {"read_plain"})

        def other_nodes(raw):
            result = []
            for node in ast.parse(raw).body:
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name == "read_plain":
                    continue
                if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                        and isinstance(node.targets[0], ast.Name) and node.targets[0].id in bindings:
                    continue
                result.append(ast.dump(node, include_attributes=False))
            return result

        self.assertEqual(other_nodes(frozen), other_nodes(current))


if __name__ == "__main__":
    unittest.main()
