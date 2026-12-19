"""Credential encoding and private-file boundary tests; no live credentials."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

import prepare_credentials as tool


OWNER = "fixture-private-owner-never-print"


def environment():
    result = {}
    for index, scope in enumerate(("STAGE", "COMMERCIAL", "OFFER_ECONOMICS"), start=1):
        prefix = tool.PREFIX + scope + "_"
        result.update({prefix + "OWNER_ID": OWNER, prefix + "KEY_ID": "fixture-" + str(index),
                       prefix + "KEY_HEX": bytes([index] * 32).hex()})
    result[tool.PREFIX + "COMMERCIAL_ENABLED"] = "1"
    result[tool.PREFIX + "OFFER_ECONOMICS_ENABLED"] = "1"
    return result


def product_settings(env):
    prefix = tool.PREFIX + "PRODUCT_COMMERCIAL_"
    env.update({prefix + "OWNER_ID": OWNER, prefix + "KEY_ID": "fixture-existing-product",
                prefix + "KEY_HEX": bytes([4] * 32).hex()})
    return env


class CredentialTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="wa-private-fixture-")
        self.addCleanup(self.temp.cleanup)
        self.parent = Path(self.temp.name).resolve()
        self.target = self.parent / "new-bundle"
        self.env = environment()

    def assert_sanitized(self, result):
        output = json.dumps(result)
        self.assertNotIn(OWNER, output)
        for scope in ("STAGE", "COMMERCIAL", "OFFER_ECONOMICS", "PRODUCT_COMMERCIAL"):
            for field in ("KEY_ID", "KEY_HEX"):
                value = self.env.get(tool.PREFIX + scope + "_" + field)
                if value:
                    self.assertNotIn(value, output)
        self.assertFalse(result["runtime_changed"])

    def test_default_plan_does_not_generate_write_or_connect(self):
        with patch.object(tool.secrets, "token_bytes", side_effect=AssertionError("unexpected key")), \
                patch.object(tool.os, "open", side_effect=AssertionError("unexpected open")), \
                patch("socket.socket", side_effect=AssertionError("unexpected socket")):
            result = tool.credential_plan(self.env)
        self.assertTrue(result["can_create_private_bundle"])
        self.assertFalse(result["bundle_created"])
        self.assert_sanitized(result)

    def test_default_cli_only_reports_plan(self):
        output = io.StringIO()
        with redirect_stdout(output), patch.object(tool.secrets, "token_bytes", side_effect=AssertionError):
            self.assertEqual(tool.main([], self.env), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["state"], "ready_to_prepare")
        self.assert_sanitized(result)

    def test_private_pair_is_exact_hex_and_raw_no_newline(self):
        raw = b"\x05" * 31 + b"\x00"
        with patch.object(tool.secrets, "token_bytes", return_value=raw):
            result = tool.create_private_bundle(self.env, str(self.target))
        self.assertTrue(result["bundle_created"])
        self.assertEqual(result["private_file_count"], 4)
        settings = json.loads((self.target / tool.FILES[0]).read_text())
        self.assertEqual(bytes.fromhex(settings[tool.PREFIX + "PRODUCT_COMMERCIAL_KEY_HEX"]), raw)
        self.assertEqual((self.target / tool.FILES[1]).read_bytes(), raw)
        self.assertEqual((self.target / tool.FILES[2]).read_text(),
                         settings[tool.PREFIX + "PRODUCT_COMMERCIAL_KEY_ID"])
        self.assertEqual(settings[tool.PREFIX + "PRODUCT_COMMERCIAL_ENABLED"], "1")
        self.assertEqual(settings[tool.PREFIX + "PRODUCT_COMMERCIAL_OWNER_ID"], OWNER)
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o700)
        for file in self.target.iterdir():
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
        self.assert_sanitized(result)

    def test_owner_json_is_literal_not_shell_or_dotenv(self):
        owner = "fixture-${DO_NOT_EXPAND}-'\\-مالك"
        for scope in ("STAGE", "COMMERCIAL", "OFFER_ECONOMICS"):
            self.env[tool.PREFIX + scope + "_OWNER_ID"] = owner
        result = tool.create_private_bundle(self.env, str(self.target))
        self.assertTrue(result["bundle_created"])
        mapping = json.loads((self.target / tool.FILES[0]).read_text())
        self.assertEqual(mapping[tool.PREFIX + "PRODUCT_COMMERCIAL_OWNER_ID"], owner)

    def test_existing_disabled_product_is_preserved(self):
        product_settings(self.env)
        with patch.object(tool.secrets, "token_bytes", side_effect=AssertionError):
            result = tool.create_private_bundle(self.env, str(self.target))
        self.assertIn("existing_product_credentials_not_replaced", result["issues"])
        self.assertFalse(self.target.exists())
        self.assert_sanitized(result)

    def test_partial_product_is_rejected(self):
        self.env[tool.PREFIX + "PRODUCT_COMMERCIAL_OWNER_ID"] = OWNER
        result = tool.create_private_bundle(self.env, str(self.target))
        self.assertIn("partial_scope_configuration", result["issues"])
        self.assertFalse(self.target.exists())

    def test_all_configured_scope_secrets_and_ids_must_be_distinct(self):
        for field, expected in (("KEY_HEX", "scope_keys_not_distinct"),
                                ("KEY_ID", "scope_key_ids_not_distinct")):
            with self.subTest(field=field):
                env = product_settings(environment())
                env[tool.PREFIX + "PRODUCT_COMMERCIAL_" + field] = env[tool.PREFIX + "COMMERCIAL_" + field]
                self.assertIn(expected, tool.credential_plan(env)["issues"])

    def test_outcome_key_has_no_required_key_id(self):
        self.env[tool.PREFIX + "OUTCOME_OWNER_ID"] = OWNER
        self.env[tool.PREFIX + "OUTCOME_KEY_HEX"] = bytes([8] * 32).hex()
        self.assertTrue(tool.credential_plan(self.env)["plan_valid"])
        self.env[tool.PREFIX + "OUTCOME_KEY_HEX"] = self.env[tool.PREFIX + "COMMERCIAL_KEY_HEX"]
        self.assertIn("scope_keys_not_distinct", tool.credential_plan(self.env)["issues"])

    def test_missing_owner_bad_hex_short_key_bad_id_flags_and_mismatch_rejected(self):
        cases = [("STAGE_OWNER_ID", "", "partial_scope_configuration"),
                 ("STAGE_KEY_HEX", "nothex", "invalid_scope_key_hex"),
                 ("STAGE_KEY_HEX", "aa", "invalid_scope_key_length"),
                 ("STAGE_KEY_ID", "bad/id", "invalid_scope_key_id"),
                 ("COMMERCIAL_ENABLED", "true", "invalid_enabled_flag"),
                 ("COMMERCIAL_OWNER_ID", "other-owner", "scope_owners_do_not_match")]
        for key, value, issue in cases:
            with self.subTest(key=key):
                env = environment()
                env[tool.PREFIX + key] = value
                result = tool.create_private_bundle(env, str(self.target))
                self.assertIn(issue, result["issues"])
                self.assertFalse(self.target.exists())

    def test_no_existing_owner_scope_rejected(self):
        self.assertIn("existing_owner_scope_required", tool.credential_plan({})["issues"])

    def test_existing_destination_never_overwritten(self):
        self.target.mkdir(mode=0o700)
        keep = self.target / "existing-private-file"
        keep.write_text("keep-this-fixture")
        result = tool.create_private_bundle(self.env, str(self.target))
        self.assertIn("private_bundle_destination_exists", result["issues"])
        self.assertEqual(keep.read_text(), "keep-this-fixture")

    def test_symlink_destination_and_parent_rejected(self):
        real = self.parent / "real"
        real.mkdir(mode=0o700)
        link = self.parent / "link"
        link.symlink_to(real, target_is_directory=True)
        for path, issue in ((link, "private_bundle_destination_exists"),
                            (link / "child", "private_bundle_symlink_path_rejected")):
            result = tool.create_private_bundle(self.env, str(path))
            self.assertIn(issue, result["issues"])
        self.assertEqual(list(real.iterdir()), [])

    def test_public_parent_relative_path_and_git_checkout_rejected(self):
        result = tool.create_private_bundle(self.env, "relative/path")
        self.assertIn("private_bundle_absolute_path_required", result["issues"])
        self.parent.chmod(0o750)
        result = tool.create_private_bundle(self.env, str(self.target))
        self.assertIn("private_bundle_parent_not_private", result["issues"])
        self.parent.chmod(0o700)
        (self.parent / ".git").write_text("gitdir: test-worktree")
        result = tool.create_private_bundle(self.env, str(self.target))
        self.assertIn("private_bundle_git_checkout_rejected", result["issues"])
        self.assertFalse(self.target.exists())

    def test_collision_rejected_without_remaining_files(self):
        with patch.object(tool.secrets, "token_bytes", return_value=bytes([1] * 32)):
            result = tool.create_private_bundle(self.env, str(self.target))
        self.assertIn("generated_credential_collision", result["issues"])
        self.assertFalse(self.target.exists())

    def test_failed_write_cleans_up_only_created_bundle(self):
        unrelated = self.parent / "operator-file"
        unrelated.write_text("untouched")
        with patch.object(tool.os, "fsync", side_effect=OSError("fixture-sensitive-error-never-print")):
            result = tool.create_private_bundle(self.env, str(self.target))
        self.assertIn("private_bundle_creation_failed", result["issues"])
        self.assertNotIn("fixture-sensitive-error-never-print", json.dumps(result))
        self.assertFalse(self.target.exists())
        self.assertEqual(unrelated.read_text(), "untouched")

    def test_cli_does_not_print_paths_credentials_or_parser_input(self):
        for argv in (["--create-private-bundle", str(self.target)], ["--unknown-fixture-secret"]):
            output = io.StringIO()
            with redirect_stdout(output):
                code = tool.main(argv, self.env)
            text = output.getvalue()
            self.assertNotIn(str(self.target), text)
            self.assertNotIn("unknown-fixture-secret", text)
            self.assert_sanitized(json.loads(text))
            self.assertIn(code, (0, 2))


if __name__ == "__main__":
    unittest.main()
