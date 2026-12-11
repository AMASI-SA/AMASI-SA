import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest

import register_erp_env_names as module


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.env = self.root / ".env"
        self.backup = self.root / "backups"
        self.values = dict(zip(module.NAMES,
            ["0", "0", "fixture-owner", "fixture-key", "", "fixture-tenant",
             "شركة اختبار", "fixture-store"]))
        self.raw = b'# existing\nKEEP_SECRET="fixture-private-do-not-print"\nMONGO_URL=unchanged\n'
        self.env.write_bytes(self.raw)
        self.env.chmod(0o640)

    def tearDown(self):
        self.temporary.cleanup()

    def run_registration(self, **kwargs):
        return module.register(self.env, self.values, self.backup, **kwargs)

    def test_dry_run_writes_nothing(self):
        result = self.run_registration()
        self.assertEqual(result["status"], "checked")
        self.assertEqual(self.env.read_bytes(), self.raw)
        self.assertFalse(self.backup.exists())

    def test_exact_prefix_owner_mode_private_backup_and_names(self):
        before = self.env.stat()
        result = self.run_registration(apply=True)
        after = self.env.stat()
        actual = self.env.read_bytes()
        self.assertTrue(actual.startswith(self.raw))
        self.assertEqual((after.st_uid, after.st_gid, after.st_mode),
                         (before.st_uid, before.st_gid, before.st_mode))
        self.assertNotEqual(after.st_ino, before.st_ino)
        saved = list(self.backup.iterdir())
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].read_bytes(), self.raw)
        self.assertEqual(saved[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.backup.stat().st_mode & 0o777, 0o700)
        for name in module.NAMES:
            self.assertEqual(actual.count((name + "=").encode()), 1)
        self.assertIn(b"MEZAN_ERP_SOURCE_HMAC_KEY=\n", actual)
        self.assertIn(b"MEZAN_ERP_SOURCE_ENABLED=0\n", actual)
        self.assertIn(b"MEZAN_ERP_PERIOD_SOURCE_ENABLED=0\n", actual)
        self.assertEqual(result["after_sha256"], module.digest(actual))
        public = json.dumps(result)
        for secret in ["fixture-private-do-not-print", "unchanged", "fixture-owner",
                       "fixture-key", "fixture-tenant", "fixture-store"]:
            self.assertNotIn(secret, public)

    def test_crlf_and_no_final_newline_preserve_prefix(self):
        for raw in [b"UNCHANGED=one\r\nOTHER=two\r\n", b"UNCHANGED=one"]:
            with self.subTest(raw=raw):
                self.env.write_bytes(raw)
                result = self.run_registration(apply=True)
                self.assertTrue(self.env.read_bytes().startswith(raw))
                self.assertEqual(result["status"], "registered")

    def test_existing_partial_duplicate_export_and_comment_all_refuse(self):
        for tail in [b"MEZAN_ERP_SOURCE_OWNER_ID=x\n",
                     b"export MEZAN_ERP_SOURCE_ENABLED=0\n",
                     b"# MEZAN_ERP_SOURCE_HMAC_KEY is absent\n",
                     b"'MEZAN_ERP_SOURCE_KEY_ID'=x\n"]:
            with self.subTest(tail=tail):
                original = self.raw + tail
                self.env.write_bytes(original)
                with self.assertRaisesRegex(module.Refused, "target_name_present"):
                    self.run_registration(apply=True)
                self.assertEqual(self.env.read_bytes(), original)
        self.assertFalse(self.backup.exists())

    def test_symlink_parent_symlink_and_hardlink_refuse(self):
        linked = self.root / "linked"
        linked.symlink_to(self.env)
        with self.assertRaises(module.Refused):
            module.register(linked, self.values, self.backup, apply=True)
        parent_link = self.root / "parent-link"
        parent_link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(module.Refused):
            module.register(parent_link / ".env", self.values, self.backup, apply=True)
        os.link(self.env, self.root / "hardlink")
        with self.assertRaises(module.Refused):
            self.run_registration(apply=True)
        self.assertEqual(self.env.read_bytes(), self.raw)

    def test_changed_original_is_not_overwritten(self):
        changed = b"CONCURRENT=preserve-this\n"
        with self.assertRaisesRegex(module.Refused, "env_changed"):
            self.run_registration(apply=True,
                                  before_replace=lambda: self.env.write_bytes(changed))
        self.assertEqual(self.env.read_bytes(), changed)
        self.assertEqual(next(self.backup.iterdir()).read_bytes(), self.raw)
        self.assertFalse(list(self.root.glob(".erp-env-registration-*")))

    def test_unclosed_multiline_control_and_bom_refuse(self):
        for raw in [b'A="unfinished\n', b'A="multi\nline"\n',
                    b"A=x\x00y\n", b"A=x\ry\n", b"\xef\xbb\xbfA=x\n"]:
            with self.subTest(raw=raw):
                self.env.write_bytes(raw)
                with self.assertRaises(module.Refused):
                    self.run_registration(apply=True)
                self.assertEqual(self.env.read_bytes(), raw)
        self.assertFalse(self.backup.exists())

    def test_mapping_digest_flags_secret_controls_and_duplicate_json(self):
        raw = module.canonical(self.values)
        expected = module.digest(raw)
        self.assertEqual(module.settings(raw, expected), self.values)
        for name, value in [(module.NAMES[0], "1"), (module.NAMES[1], ""),
                            (module.NAMES[4], "1" * 64),
                            (module.NAMES[6], "value\nnext"),
                            (module.NAMES[2], "different-owner")]:
            changed = dict(self.values, **{name: value})
            with self.assertRaises(module.Refused):
                module.settings(module.canonical(changed), expected)
        duplicate = b'{"MEZAN_ERP_SOURCE_ENABLED":"0","MEZAN_ERP_SOURCE_ENABLED":"0"}'
        with self.assertRaisesRegex(module.Refused, "duplicate_setting"):
            module.settings(duplicate)

    def test_cli_invalid_input_is_sanitized_before_any_host_access(self):
        incoming = io.TextIOWrapper(io.BytesIO(b'{"secret":"NEVER_PRINT_VALUE"}'))
        output = io.StringIO()
        original = module.sys.stdin
        try:
            module.sys.stdin = incoming
            with contextlib.redirect_stdout(output):
                code = module.main(["--apply-name-registration"])
        finally:
            module.sys.stdin = original
        self.assertEqual(code, 1)
        self.assertNotIn("NEVER_PRINT_VALUE", output.getvalue())
        self.assertEqual(json.loads(output.getvalue())["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
