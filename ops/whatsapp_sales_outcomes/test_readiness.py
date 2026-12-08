"""Operator preparation never activates a service or exports existing keys."""
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

import prepare_credentials as credentials
import readiness


def env():
    return {"MEZAN_ASSISTED_SALLA_OWNER_ID": "synthetic-owner",
            "AMASI_WHATSAPP_STAGE_OWNER_ID": "synthetic-owner",
            "AMASI_WHATSAPP_STAGE_KEY_ID": "stage-synthetic",
            "AMASI_WHATSAPP_STAGE_KEY_HEX": "21" * 32,
            "MONGO_URL": "mongodb://127.0.0.1:27017", "DB_NAME": "synthetic_activation_test"}


class PrivateCredentialsTests(unittest.TestCase):
    def test_default_is_sanitized_plan_without_network_or_file_mutation(self):
        output = io.StringIO()
        with patch.object(credentials, "create_private_bundle", side_effect=AssertionError), contextlib.redirect_stdout(output):
            self.assertEqual(credentials.main([], env()), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["missing_scopes"], ["SALES_HANDOFF", "OUTCOME"])
        self.assertFalse(report["bundle_created"])
        for value in env().values():
            self.assertNotIn(value, output.getvalue())

    def test_private_bundle_exact_raw_pair_distinct_scopes_and_default_off(self):
        with tempfile.TemporaryDirectory() as parent:
            os.chmod(parent, 0o700)
            target = Path(parent) / "bundle"
            original = env()
            result = credentials.create_private_bundle(original, target)
            self.assertTrue(result["bundle_created"])
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o700)
            self.assertTrue(all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in target.iterdir()))
            settings = json.loads((target / "mezan-sales-outcomes.json").read_text())
            raw = (target / "mezan.sales-handoff.key").read_bytes()
            self.assertEqual(bytes.fromhex(settings["AMASI_WHATSAPP_SALES_HANDOFF_KEY_HEX"]), raw)
            self.assertEqual(settings["AMASI_WHATSAPP_SALES_HANDOFF_KEY_ID"].encode(),
                             (target / "mezan.sales-handoff.key-id").read_bytes())
            self.assertNotEqual(settings["AMASI_WHATSAPP_OUTCOME_KEY_HEX"], raw.hex())
            self.assertEqual(settings["AMASI_WHATSAPP_SALES_HANDOFF_ENABLED"], "0")
            self.assertEqual(settings["AMASI_WHATSAPP_OUTCOME_OBSERVATION_ENABLED"], "0")
            self.assertEqual(original, env())
            self.assertFalse(credentials.create_private_bundle(original, target)["bundle_created"])
            merged = {**original, **settings}
            self.assertEqual(credentials.configuration_plan(merged)["missing_scopes"], [])
            self.assertFalse(credentials.create_private_bundle(merged, Path(parent) / "second")["bundle_created"])

    def test_mismatched_partial_or_reused_scope_is_rejected_including_disabled_scopes(self):
        for changes in (
            {"AMASI_WHATSAPP_OUTCOME_OWNER_ID": "different-owner"},
            {"AMASI_WHATSAPP_OUTCOME_OWNER_ID": "synthetic-owner"},
            {"AMASI_WHATSAPP_OUTCOME_OWNER_ID": "synthetic-owner", "AMASI_WHATSAPP_OUTCOME_KEY_HEX": "21" * 32},
            {"AMASI_WHATSAPP_OUTCOME_OWNER_ID": "synthetic-owner", "AMASI_WHATSAPP_OUTCOME_KEY_HEX": "22" * 32,
             "AMASI_WHATSAPP_OUTCOME_KEY_ID": "stage-synthetic"},
            {"MEZAN_ASSISTED_SALLA_OWNER_ID": ""},
        ):
            self.assertFalse(credentials.configuration_plan({**env(), **changes})["plan_valid"])

    def test_existing_outcome_is_preserved_and_never_copied_into_bundle(self):
        existing = {**env(), "AMASI_WHATSAPP_OUTCOME_OWNER_ID": "synthetic-owner",
                    "AMASI_WHATSAPP_OUTCOME_KEY_HEX": "39" * 32}
        with tempfile.TemporaryDirectory() as parent:
            target = Path(parent) / "bundle"
            self.assertTrue(credentials.create_private_bundle(existing, target)["bundle_created"])
            settings = json.loads((target / "mezan-sales-outcomes.json").read_text())
            self.assertFalse(any("OUTCOME_" in field for field in settings))

    def test_git_symlink_public_parent_and_partial_write_are_closed(self):
        with tempfile.TemporaryDirectory() as parent:
            parent = Path(parent)
            (parent / ".git").mkdir()
            self.assertFalse(credentials.create_private_bundle(env(), parent / "bundle")["bundle_created"])
            (parent / ".git").rmdir()
            (parent / "link").symlink_to(parent, target_is_directory=True)
            self.assertFalse(credentials.create_private_bundle(env(), parent / "link" / "bundle")["bundle_created"])
            os.chmod(parent, 0o755)
            self.assertFalse(credentials.create_private_bundle(env(), parent / "bundle")["bundle_created"])
            os.chmod(parent, 0o700)
            original = credentials._write_private_file
            def failing(fd, name, content, created):
                original(fd, name, content, created)
                raise OSError("sensitive injected failure")
            with patch.object(credentials, "_write_private_file", side_effect=failing):
                result = credentials.create_private_bundle(env(), parent / "bundle")
            self.assertFalse(result["bundle_created"])
            self.assertFalse((parent / "bundle").exists())
            self.assertNotIn("sensitive", json.dumps(result))

    def test_default_readiness_never_connects_or_installs(self):
        with tempfile.TemporaryDirectory() as parent:
            target = Path(parent) / "bundle"
            credentials.create_private_bundle(env(), target)
            current = {**env(), **json.loads((target / "mezan-sales-outcomes.json").read_text())}
            output = io.StringIO()
            with patch.object(readiness, "database_mode", side_effect=AssertionError), contextlib.redirect_stdout(output):
                self.assertEqual(readiness.main([], current), 0)
            report = json.loads(output.getvalue())
            self.assertFalse(report["database_checked"])
            self.assertFalse(report["feature_enabled"])
            self.assertFalse(report["indexes_installed"])

    def test_overlay_conflict_is_rejected_before_any_creation(self):
        with tempfile.TemporaryDirectory() as parent:
            source = Path(parent) / "settings.env"
            source.write_text("MEZAN_ASSISTED_SALLA_OWNER_ID=different\n")
            source.chmod(0o600)
            output = io.StringIO()
            with patch.object(credentials, "create_private_bundle", side_effect=AssertionError), contextlib.redirect_stdout(output):
                self.assertEqual(credentials.main(["--env-file", str(source), "--create-private-bundle", str(Path(parent)/"bundle")], env()), 2)
            self.assertEqual(json.loads(output.getvalue())["issues"], ["env_overlay_conflict"])

    def test_real_observation_flag_and_stage_flags_require_their_actual_purpose(self):
        from credential_support import load_environment
        for flag in ("AMASI_WHATSAPP_OUTCOME_OBSERVATION_ENABLED", "AMASI_WHATSAPP_ORDER_STAGE_ATTESTED_ENABLED"):
            fields = {"MEZAN_ASSISTED_SALLA_OWNER_ID": "synthetic-owner", flag: "1"}
            loaded, _ = load_environment(fields)
            self.assertEqual(loaded[flag], "1")
            self.assertIn("enabled_scope_configuration_missing", credentials.configuration_plan(loaded)["issues"])


if __name__ == "__main__":
    unittest.main()
