import ast
import base64
import hashlib
import importlib.util
import io
from pathlib import Path
import types
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).absolute().parent


def module(path, name):
    raw = path.read_bytes()
    value = types.ModuleType(name)
    value.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), value.__dict__)
    return value


class DeliveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.generator = module(ROOT / "build_prepare267_rubyopt_owner.py", "delivery_generator_test")
        cls.builder = module(ROOT / "build_rubyopt267_revision.py", "revision_builder_test")
        cls.original = (ROOT / "AMASI-267-Activation-Package.zip").read_bytes()
        cls.semantic = (ROOT / "rubyopt-compat/meta267_host.py").read_bytes()
        cls.host_template = (ROOT / "prepare267_rubyopt_host.py").read_bytes()
        cls.owner_template = (ROOT / "prepare267_rubyopt_owner_template.py").read_bytes()
        cls.revision = cls.builder.build(cls.original, cls.semantic)
        cls.host = cls.generator.render_receiver(cls.host_template, cls.revision["manifest"])
        cls.owner = cls.generator.render_owner(cls.owner_template, cls.host, cls.revision["manifest"])
        cls.host_module = types.ModuleType("delivery_host_test")
        cls.host_module.__file__ = "<pinned_receiver>"
        exec(compile(cls.host, "<pinned_receiver>", "exec"), cls.host_module.__dict__)
        cls.owner_module = types.ModuleType("delivery_owner_test")
        cls.owner_module.__file__ = "<pinned_owner>"
        exec(compile(cls.owner, "<pinned_owner>", "exec"), cls.owner_module.__dict__)

    def test_real_package_receiver_and_owner_contracts_match_end_to_end(self):
        manifest = self.host_module.contract()
        self.assertEqual(manifest, self.revision["manifest"])
        self.assertEqual(self.owner_module.bound_host(), self.host)
        self.assertEqual(self.owner_module.MANIFEST, manifest)
        self.assertEqual(self.owner_module.PACKAGE_SHA256,
                         hashlib.sha256(self.revision["zip_bytes"]).hexdigest())
        original_members = self.builder.unpack_original(self.original)
        pins = {name: hashlib.sha256(raw).hexdigest() for name, raw in original_members.items()}
        actual = self.host_module.authenticate_package(self.revision["zip_bytes"], manifest, pins)
        self.assertEqual(actual, self.revision["program"])
        self.assertEqual(len(actual), 20)
        self.assertEqual(actual["activate267_host.py"], self.revision["program"]["activate267_host.py"])

    def test_generated_sources_reverse_exactly_to_the_reviewed_templates(self):
        def reverse(generated, template, names):
            generated_text, _, generated_nodes = self.generator.bindings(generated)
            template_text, _, template_nodes = self.generator.bindings(template)
            lines = generated_text.splitlines(keepends=True)
            template_lines = template_text.splitlines(keepends=True)
            for name in sorted(names, key=lambda key: generated_nodes[key].lineno, reverse=True):
                target, original = generated_nodes[name], template_nodes[name]
                lines[target.lineno - 1:target.end_lineno] = template_lines[original.lineno - 1:original.end_lineno]
            return "".join(lines).encode("utf-8")
        self.assertEqual(reverse(self.host, self.host_template, {"REVISION_CONTRACT"}), self.host_template)
        constants = {"PACKAGE_SHA256", "PACKAGE_BYTES", "HOST_B64", "HOST_SHA256", "HOST_BYTES",
                     "MANIFEST", "REPORT_CONTRACT"}
        self.assertEqual(reverse(self.owner, self.owner_template, constants), self.owner_template)

    def test_owner_rejects_tampered_embedded_receiver_bytes(self):
        changed = bytearray(self.host)
        changed[-1] ^= 1
        with patch.object(self.owner_module, "HOST_B64", base64.b64encode(changed).decode("ascii")):
            with self.assertRaisesRegex(self.owner_module.Blocked, "REVISION_HOST_CHANGED"):
                self.owner_module.bound_host()

    def test_receiver_rejects_package_changes_before_any_host_access(self):
        original_members = self.builder.unpack_original(self.original)
        pins = {name: hashlib.sha256(raw).hexdigest() for name, raw in original_members.items()}
        altered = self.revision["zip_bytes"] + b"unreviewed bytes"
        with patch.object(self.host_module, "dependencies", side_effect=AssertionError("must not inspect host")) as dependency:
            report = self.host_module.prepare_once(pins, {}, altered)
        dependency.assert_not_called()
        self.assertFalse(report["host_transition_claimed"])
        self.assertFalse(report["ok"])
        self.assertEqual(report["reason_code"], "REVISION_PACKAGE_REJECTED")
        self.owner_module.validate_report(report)

    def test_host_failure_and_success_reports_satisfy_actual_owner_contract(self):
        failed = self.host_module.base_result()
        self.owner_module.validate_report(failed)
        good = {**failed, "ok": True, "stage": "verify", "reason_code": "PREPARE_PREFLIGHT_PASS",
            "prepare_passed": True, "preflight_passed": True, "old_records_untouched": True,
            "safe_to_resume_old_task": True, "profile_sha256": "b" * 64,
            "host_transition_claimed": True, "partial_preparation_retained": False}
        self.owner_module.validate_report(good)
        for code in self.host_module.ERROR_CODES - {"PREPARE_PREFLIGHT_PASS"}:
            self.owner_module.validate_report({**failed, "reason_code": code})

    def test_delivery_build_is_byte_identical_and_rejects_template_drift(self):
        patches = {"HOST_TEMPLATE_SHA256": hashlib.sha256(self.host_template).hexdigest(),
                   "OWNER_TEMPLATE_SHA256": hashlib.sha256(self.owner_template).hexdigest()}
        with patch.multiple(self.generator, **patches):
            first = self.generator.build_delivery(self.builder, self.original, self.semantic,
                                                  self.host_template, self.owner_template)
            second = self.generator.build_delivery(self.builder, self.original, self.semantic,
                                                   self.host_template, self.owner_template)
            self.assertEqual(first, second)
            self.assertEqual(first[self.generator.OWNER_NAME], self.owner)
            self.assertEqual(first[self.generator.HOST_NAME], self.host)
            with self.assertRaisesRegex(ValueError, "RECEIVER_TEMPLATE_CHANGED"):
                self.generator.build_delivery(self.builder, self.original, self.semantic,
                                              self.host_template + b"\n", self.owner_template)
            with self.assertRaisesRegex(ValueError, "OWNER_TEMPLATE_CHANGED"):
                self.generator.build_delivery(self.builder, self.original, self.semantic,
                                              self.host_template, self.owner_template + b"\n")


if __name__ == "__main__":
    unittest.main()
