"""Offline build regressions using temporary, explicitly synthetic publication fixtures.

No fixture is a real publication attestation. Every output is removed with its
temporary directory; no host, provider, credential or delivery path is used.
"""
import ast
import contextlib
import datetime as dt
import importlib.util
import io
import json
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from unittest import mock
import zipfile


HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("continuation267_builder_under_test",
                                            HERE / "build_continuation267_package.py")
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)
NOW = 1796880100


def iso(value):
    return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat()


def synthetic_publication():
    """Test-only proof shape; never retained as a production publication file."""
    return {"schema": "amasi267_mezan_purpose_publication_v1", "origin": "https://mezansalla.com",
        "mezan_source_sha": "63fc1ab62ca7dbb553ef0c822673f09e178fcfb1",
        "mezan_deployment_sha": "3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10",
        "release_id": "rg5-d48095bcf406ac7f11d6238ab163295e9307a637ffd5a5aacc5c99a74f20768f",
        "prepared_at": iso(NOW - 1200), "verified_at": iso(NOW - 20),
        "boot_started_at_observations": [iso(NOW - 600)], "official_verified": True,
        "official_checks": 3, "guard_inactive": True, "platform_version": "abcdef0",
        "platform_deployment_id": "89ccc0e2-fe3c-5319-b6f3-63daa2354e25",
        "owner_capability_verified": True, "owner_capability_observed_at": iso(NOW - 10)}


@contextlib.contextmanager
def fixture(*, value=None, raw=None):
    with tempfile.TemporaryDirectory(prefix="synthetic-only-267-build-test-") as td:
        root = Path(td)
        publication = root / "synthetic-publication-test-only.json"
        raw = b.canonical(synthetic_publication() if value is None else value) if raw is None else raw
        publication.write_bytes(raw)
        pin = b.digest(b.canonical(json.loads(raw))) if raw[:1] == b"{" else "f" * 64
        output = root / "temporary-test-output"
        with mock.patch.object(time, "time", return_value=NOW), \
             mock.patch.object(socket, "create_connection", side_effect=AssertionError("no network allowed")), \
             mock.patch.object(subprocess, "run", side_effect=AssertionError("no processes allowed")):
            yield root, publication, pin, output


class SourceAuthentication(unittest.TestCase):
    def test_actual_frozen_template_dependencies_and_public_request_authenticate(self):
        template, sources = b.authenticated_inputs(HERE)
        self.assertEqual(b.metadata(template), b.TEMPLATE_PIN)
        self.assertEqual(set(sources), set(b.SOURCE_PINS))
        for name, raw in sources.items():
            self.assertEqual(b.metadata(raw), b.SOURCE_PINS[name])
        self.assertEqual(b.digest(b.canonical(json.loads(sources[b.REQUEST_NAME]))[:-1]),
                         b.REQUEST_CANONICAL_SHA256)

    def test_any_frozen_source_change_stops_before_output_creation(self):
        with fixture() as (root, publication, pin, output):
            sources = root / "source-copy"; sources.mkdir()
            for name in (b.OWNER_NAME, *b.SOURCE_PINS):
                shutil.copyfile(HERE / name, sources / name)
            for name in (b.OWNER_NAME, *b.SOURCE_PINS):
                path = sources / name; original = path.read_bytes()
                path.write_bytes(original + b"\n# unreviewed change\n")
                with self.subTest(name=name), self.assertRaises(b.BuildRejected):
                    b.build(publication, pin, output, source_directory=sources)
                self.assertFalse(output.exists())
                path.write_bytes(original)

    def test_missing_publication_cannot_generate_any_delivery(self):
        with fixture() as (root, publication, pin, output):
            publication.unlink()
            with self.assertRaisesRegex(b.BuildRejected, "REQUIRED_BUILD_INPUT_MISSING"):
                b.build(publication, pin, output)
            self.assertFalse(output.exists())

    def test_publication_symlink_and_hardlink_are_rejected(self):
        with fixture() as (root, publication, pin, output):
            alias = root / "alias.json"; alias.symlink_to(publication)
            with self.assertRaisesRegex(b.BuildRejected, "BUILD_INPUT_METADATA_REJECTED"):
                b.build(alias, pin, output)
            alias.unlink(); alias.hardlink_to(publication)
            with self.assertRaisesRegex(b.BuildRejected, "BUILD_INPUT_METADATA_REJECTED"):
                b.build(publication, pin, output)
            self.assertFalse(output.exists())


class PublicationValidation(unittest.TestCase):
    def test_wrong_origin_source_counts_owner_capability_and_unknown_fields_rejected(self):
        changes = ({"origin": "https://example.invalid"}, {"mezan_source_sha": "0" * 40},
            {"mezan_deployment_sha": "0" * 40}, {"official_checks": 2}, {"official_checks": True},
            {"official_verified": False}, {"guard_inactive": False}, {"owner_capability_verified": False},
            {"private_key": "synthetic-secret-must-never-be-delivered"}, {"platform_version": "c35a3d6"},
            {"platform_deployment_id": "dc8fd496-4d22-5198-8e79-d11fd490bd4c"})
        for change in changes:
            value = synthetic_publication(); value.update(change)
            with self.subTest(change=change), fixture(value=value) as (root, publication, pin, output):
                with self.assertRaisesRegex(b.BuildRejected, "ACTUAL_CURRENT_PUBLICATION_PROOF_REJECTED"):
                    b.build(publication, pin, output)
                self.assertFalse(output.exists())

    def test_expired_and_future_publication_fail_before_output(self):
        changes = ({"verified_at": iso(NOW - 21601)}, {"owner_capability_observed_at": iso(NOW + 1)},
            {"verified_at": "2026-12-10T00:00:00"}, {"boot_started_at_observations": []})
        for change in changes:
            value = synthetic_publication(); value.update(change)
            with self.subTest(change=change), fixture(value=value) as (root, publication, pin, output):
                with self.assertRaises(b.BuildRejected):
                    b.build(publication, pin, output)
                self.assertFalse(output.exists())

    def test_canonical_pin_requires_trailing_lf_and_must_match_root_input(self):
        with fixture() as (root, publication, pin, output):
            for wrong_pin in ("0" * 64, b.digest(b.canonical(synthetic_publication())[:-1]), "UNBUILT"):
                with self.subTest(pin=wrong_pin), self.assertRaises(b.BuildRejected):
                    b.build(publication, wrong_pin, output)
                self.assertFalse(output.exists())

    def test_duplicate_nonfinite_or_invalid_json_proof_rejected(self):
        pair = b.load_module((HERE / b.PAIR_NAME).read_bytes(), "pair267_build_parse_test")
        for raw in (b'{"ok":false,"ok":true}', b'{"value":NaN}', b"not-json"):
            with self.subTest(raw=raw), self.assertRaisesRegex(b.BuildRejected, "ACTUAL_CURRENT_PUBLICATION_PROOF_REJECTED"):
                b.validated_publication(pair, raw, "e" * 64)

    def test_publication_change_during_validation_cannot_be_committed(self):
        with fixture() as (root, publication, pin, output):
            actual = b.verify_owner_diff
            def changed(*args):
                actual(*args)
                publication.write_bytes(publication.read_bytes() + b" ")
            with mock.patch.object(b, "verify_owner_diff", side_effect=changed), \
                 self.assertRaisesRegex(b.BuildRejected, "PUBLICATION_CHANGED_DURING_BUILD"):
                b.build(publication, pin, output)
            self.assertFalse(output.exists())


class DeterministicDelivery(unittest.TestCase):
    def test_deterministic_seven_member_zip_and_exact_three_file_delivery(self):
        with fixture() as (root, publication, pin, output):
            first = b.build(publication, pin, output)
            second_path = root / "second-temporary-test-output"
            with mock.patch.object(time, "time", return_value=NOW + 30):
                second = b.build(publication, pin, second_path)
            self.assertEqual(first, second)
            self.assertEqual({p.name for p in output.iterdir()}, b.DELIVERY_FILES)
            for name in b.DELIVERY_FILES:
                self.assertEqual((output / name).read_bytes(), (second_path / name).read_bytes())
            with zipfile.ZipFile(output / b.PACKAGE_NAME) as archive:
                self.assertEqual(archive.namelist(), sorted(b.PACKAGE_MEMBERS))
                self.assertEqual(len(archive.infolist()), 7)
                for row in archive.infolist():
                    self.assertEqual(row.date_time, (1980, 1, 1, 0, 0, 0))
                    self.assertEqual(row.compress_type, zipfile.ZIP_STORED)
                    expected = publication.read_bytes() if row.filename == b.PUBLICATION_NAME else (HERE / row.filename).read_bytes()
                    self.assertEqual(archive.read(row), expected)
            self.assertFalse(first["network_called"])
            self.assertFalse(first["activation_performed"])

    def test_bounded_manifest_matches_actual_artifacts_and_excludes_private_inputs(self):
        with fixture() as (root, publication, pin, output):
            receipt = b.build(publication, pin, output)
            raw = (output / b.MANIFEST_NAME).read_bytes()
            self.assertLessEqual(len(raw), b.MAX_MANIFEST)
            manifest = json.loads(raw)
            self.assertEqual(manifest["owner_template"], {"name": b.OWNER_NAME, **b.TEMPLATE_PIN})
            self.assertEqual(manifest["publication"]["canonical_sha256"], pin)
            self.assertEqual(manifest["publication"]["input_sha256"], b.digest(publication.read_bytes()))
            self.assertEqual(set(manifest["package"]["members"]), b.PACKAGE_MEMBERS)
            for section in ("owner", "package"):
                row = manifest[section]
                self.assertEqual({k: row[k] for k in ("bytes", "sha256")}, b.metadata((output / row["name"]).read_bytes()))
            self.assertTrue(manifest["only_four_constants_changed"])
            self.assertTrue(manifest["generated_owner_package_verified"])
            for name in ("credential_material_included", "release_cache_included", "activation_performed",
                         "original_activation_record_included", "encrypted_transfer_included", "network_called"):
                self.assertFalse(manifest[name])
            for name, row in receipt["files"].items():
                self.assertEqual(row, b.metadata((output / name).read_bytes()))

    def test_generated_owner_accepts_only_its_exact_package_and_four_constant_changes(self):
        with fixture() as (root, publication, pin, output):
            b.build(publication, pin, output)
            generated_raw = (output / b.OWNER_NAME).read_bytes()
            generated = b.load_module(generated_raw, "generated267_owner_test")
            members, request, pub, package = generated.load_package(output / b.PACKAGE_NAME)
            self.assertEqual(set(members), b.PACKAGE_MEMBERS)
            self.assertEqual(pub, synthetic_publication())
            self.assertEqual(generated.PUBLICATION_SHA256, pin)
            substitutions = {name: getattr(generated, name) for name in b.CONSTANTS}
            template = (HERE / b.OWNER_NAME).read_bytes()
            b.verify_owner_diff(template, generated_raw, substitutions)
            old_nodes, new_nodes = b.assignment_map(ast.parse(template)), b.assignment_map(ast.parse(generated_raw))
            self.assertEqual(set(old_nodes), set(new_nodes))
            self.assertEqual({name for name in old_nodes if ast.dump(old_nodes[name].value) != ast.dump(new_nodes[name].value)},
                             set(b.CONSTANTS))
            (output / b.PACKAGE_NAME).write_bytes(package + b"unreviewed")
            with self.assertRaisesRegex(generated.Blocked, "CONTINUATION_PACKAGE_HASH_MISMATCH"):
                generated.load_package(output / b.PACKAGE_NAME)

    def test_any_code_or_comment_change_outside_constants_is_rejected(self):
        template = (HERE / b.OWNER_NAME).read_bytes()
        substitutions = {"PACKAGE_SHA256": "a" * 64, "PACKAGE_BYTES": 10,
            "PACKAGE_MEMBERS": {name: "b" * 64 for name in sorted(b.PACKAGE_MEMBERS)},
            "PUBLICATION_SHA256": "c" * 64}
        generated = b.replace_constants(template, substitutions)
        b.verify_owner_diff(template, generated, substitutions)
        for changed in (generated + b"\n# unreviewed comment\n", generated + b"\nprint('unexpected')\n",
                        generated.replace(b"def main(argv=None):", b"def main(argv=('unsafe',)):")):
            with self.subTest(size=len(changed)), self.assertRaisesRegex(b.BuildRejected, "OWNER_CHANGE_OUTSIDE_FOUR_CONSTANTS"):
                b.verify_owner_diff(template, changed, substitutions)

    def test_package_closure_rejects_original_owner_keys_cache_and_transfer(self):
        sources = {name: (HERE / name).read_bytes() for name in b.SOURCE_PINS}
        sources[b.PUBLICATION_NAME] = b.canonical(synthetic_publication())
        for name in ("Activate-AMASI-267.py", "runtime.json", "mezan.stage.key", "bundle.zip", "AMASI-267-Purpose-Transfer.json"):
            with self.subTest(name=name), self.assertRaisesRegex(b.BuildRejected, "PACKAGE_CLOSURE_REJECTED"):
                b.deterministic_package(dict(sources, **{name: b"synthetic-only"}))
        sources.pop(b.PAIR_NAME)
        with self.assertRaisesRegex(b.BuildRejected, "PACKAGE_CLOSURE_REJECTED"):
            b.deterministic_package(sources)

    def test_existing_delivery_or_dangling_symlink_is_never_replaced(self):
        with fixture() as (root, publication, pin, output):
            output.mkdir(); retained = output / "retained"; retained.write_bytes(b"must preserve")
            with self.assertRaisesRegex(b.BuildRejected, "NEW_ABSOLUTE_DELIVERY_DIRECTORY_REQUIRED"):
                b.build(publication, pin, output)
            self.assertEqual(retained.read_bytes(), b"must preserve")
            retained.unlink(); output.rmdir(); output.symlink_to(root / "absent")
            with self.assertRaisesRegex(b.BuildRejected, "NEW_ABSOLUTE_DELIVERY_DIRECTORY_REQUIRED"):
                b.build(publication, pin, output)
            self.assertTrue(output.is_symlink())

    def test_main_missing_proof_reports_bounded_failure_without_traceback_or_output(self):
        with fixture() as (root, publication, pin, output):
            publication.unlink(); stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                status = b.main(["--publication", str(publication), "--publication-sha256", pin,
                                 "--output", str(output)])
            self.assertEqual(status, 2)
            report = json.loads(stream.getvalue())
            self.assertFalse(report["ok"])
            self.assertEqual(report["reason_code"], "REQUIRED_BUILD_INPUT_MISSING")
            self.assertNotIn("Traceback", stream.getvalue())
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
