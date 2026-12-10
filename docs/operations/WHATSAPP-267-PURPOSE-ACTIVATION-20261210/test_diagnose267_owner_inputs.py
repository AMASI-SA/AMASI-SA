import ast
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock


SOURCE = Path(__file__).with_name("Diagnose-AMASI-267-Owner-Inputs.py")
SPEC = importlib.util.spec_from_file_location("owner_input_diagnostic", SOURCE)
diag = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(diag)


def changed(info, **changes):
    fields = {name: getattr(info, name, 0) for name in diag.FIELDS}
    fields.update(changes)
    return SimpleNamespace(**fields)


class OwnerInputDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.file = self.root / "input.py"
        self.data = b"PRIVATE_CONTENT_MUST_NOT_APPEAR_9d12"
        self.file.write_bytes(self.data)
        self.pin = hashlib.sha256(self.data).hexdigest()

    def test_ctime_only_cross_api_difference_is_reported_without_admission(self):
        original = os.fstat
        def other_ctime(fd):
            info = original(fd)
            return changed(info, st_ctime_ns=info.st_ctime_ns + 123456789)
        with mock.patch.object(diag.os, "fstat", side_effect=other_ctime):
            row = diag.probe(self.file, self.pin, len(self.data))
        self.assertEqual(row["status"], "OBSERVED")
        self.assertEqual(row["mismatch_fields"], ["st_ctime_ns"])
        self.assertTrue(row["lstat_stable"])
        self.assertTrue(row["fstat_stable"])
        self.assertTrue(row["previous_seven_fields_equal"])
        self.assertFalse(row["current_eight_fields_equal"])
        self.assertTrue(row["hash_matches"])

    def test_real_metadata_mutation_within_read_is_not_classified_as_ctime_only(self):
        original = os.read
        touched = []
        def mutate(fd, count):
            block = original(fd, count)
            if not touched:
                info = self.file.stat()
                os.utime(self.file, ns=(info.st_atime_ns, info.st_mtime_ns + 2000000000))
                touched.append(True)
            return block
        with mock.patch.object(diag.os, "read", side_effect=mutate):
            row = diag.probe(self.file, self.pin, len(self.data))
        self.assertIn("st_mtime_ns", row["mismatch_fields"])
        self.assertFalse(row["lstat_stable"])
        self.assertFalse(row["fstat_stable"])
        self.assertFalse(row["previous_seven_fields_equal"])
        self.assertFalse(row["current_eight_fields_equal"])

    def test_hash_size_and_unsafe_file_rejections(self):
        row = diag.probe(self.file, "0" * 64, 133464)
        self.assertFalse(row["hash_matches"])
        self.assertFalse(row["expected_size_matches"])
        self.assertEqual(diag.probe(self.root / "absent", None, None)["status"], "ABSENT")
        link = self.root / "link.py"
        link.symlink_to(self.file)
        self.assertEqual(diag.probe(link, None, None)["status"], "UNSAFE_PATH")
        hard = self.root / "hard.py"
        os.link(self.file, hard)
        self.assertEqual(diag.probe(hard, None, None)["status"], "UNSAFE_PATH")
        hard.unlink()
        self.file.write_bytes(b"x" * (diag.LIMIT + 1))
        with mock.patch.object(diag.os, "open") as opened:
            self.assertEqual(diag.probe(self.file, None, None)["status"], "SIZE_REJECTED")
            opened.assert_not_called()
        info = changed(self.file.stat(), st_file_attributes=0x400)
        with self.assertRaises(diag.Rejected):
            diag.check(info)

    def test_changed_identity_before_read_stops_without_reading_bytes(self):
        original = os.fstat
        def other_inode(fd):
            info = original(fd)
            return changed(info, st_ino=info.st_ino + 1)
        with mock.patch.object(diag.os, "fstat", side_effect=other_inode), mock.patch.object(diag.os, "read") as reader:
            row = diag.probe(self.file, self.pin, len(self.data))
            reader.assert_not_called()
        self.assertEqual(row["status"], "IDENTITY_CHANGED_BEFORE_READ")
        self.assertEqual(row["mismatch_fields"], ["st_ino"])
        self.assertIsNone(row["hash_matches"])

    def test_environment_and_arbitrary_path_arguments_are_rejected(self):
        invalid = ({}, {"USERPROFILE": "C:/Users/other", "LOCALAPPDATA": "C:/Users/other/AppData/Local"},
                   {"USERPROFILE": "C:/Users/amasi", "LOCALAPPDATA": "C:/arbitrary"})
        for env in invalid:
            with self.subTest(env=env), mock.patch.dict(os.environ, env, clear=True), self.assertRaises(diag.Rejected):
                diag.roots()
        out = io.StringIO()
        with mock.patch.object(diag.sys, "argv", [str(SOURCE), str(self.file)]), mock.patch.object(diag.os, "open") as opened, contextlib.redirect_stdout(out):
            self.assertEqual(diag.main(), 2)
            opened.assert_not_called()
        report = json.loads(out.getvalue())
        self.assertFalse(report["ok"])
        self.assertNotIn(str(self.file), out.getvalue())

    def test_full_fixed_collection_is_redacted_and_uses_only_read_opens(self):
        base = {"downloads": self.root / "Downloads", "state": self.root / "state"}
        for scope, name, _, _ in diag.FILES:
            path = base[scope] / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.data)
        (base["state"] / diag.TARGETS[1]).mkdir()
        original = os.open
        flags_seen = []
        def record_open(path, flags):
            flags_seen.append(flags)
            return original(path, flags)
        out = io.StringIO()
        with mock.patch.object(diag, "roots", return_value=base), mock.patch.object(diag.os, "name", "nt"), mock.patch.object(diag.sys, "argv", [str(SOURCE), "--inspect-owner-inputs"]), mock.patch.object(diag.os, "open", side_effect=record_open), contextlib.redirect_stdout(out):
            self.assertEqual(diag.main(), 0)
        text = out.getvalue()
        report = json.loads(text)
        self.assertEqual(len(report["files"]), 12)
        self.assertEqual([row["status"] for row in report["targets"]], ["ABSENT", "PRESENT_DIRECTORY"])
        self.assertTrue(report["read_only"])
        self.assertTrue(report["local_only"])
        self.assertFalse(report["activation_requested"])
        self.assertFalse(report["activation_performed"])
        self.assertFalse(report["retry_permitted"])
        self.assertEqual(len(flags_seen), 12)
        self.assertTrue(all(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND) == 0 for flags in flags_seen))
        for private in (self.data.decode(), str(self.root), self.pin, str(self.file.stat().st_mtime_ns), str(self.file.stat().st_ctime_ns)):
            self.assertNotIn(private, text)
        self.assertTrue(all(row["hash_matches"] in (None, False) for row in report["files"]))
        tree = ast.parse(SOURCE.read_bytes())
        imports = {name.name for node in tree.body if isinstance(node, ast.Import) for name in node.names}
        self.assertEqual(imports, {"hashlib", "json", "os", "stat", "sys"})
        calls = {node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertFalse(calls & {"eval", "exec", "compile", "__import__"})


if __name__ == "__main__":
    unittest.main()
