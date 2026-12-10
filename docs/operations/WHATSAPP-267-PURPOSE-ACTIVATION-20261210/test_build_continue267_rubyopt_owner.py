"""Offline generator contracts; fixture proof bytes never become a delivery.

The source fixture is explicitly test-only and raises if any operational API
is called. Real immutable preparation dependencies and both reviewed templates
are authenticated in the successful in-memory build. No host, SSH, scheduled
task, publication, activation, or production evidence fabrication occurs.
"""
import copy
import datetime as dt
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import build_continue267_rubyopt_owner as builder
import resume267_rubyopt_host as host


ROOT = Path(__file__).resolve().parent


def fixture_pair():
    """This source is held in memory, has no usable operational functions."""
    constants = {
        "SOURCE": host.SOURCE,
        "MEZAN_SOURCE": host.MEZAN_SOURCE,
        "MEZAN_DEPLOYMENT": host.MEZAN_DEPLOYMENT,
        "RELEASE_ID": host.MEZAN_RELEASE_ID,
        "UNIT": "mezan-csa-agentbot.service",
        "MAX_PUBLICATION_AGE": host.MAX_PUBLICATION_AGE,
        "MAX_PAIR_AGE": 120,
        "PAIR_SECONDS": 60,
        "BODY": b"{}",
        "PATHS": {"product-commercial": "/api/internal/whatsapp/product-commercial/read",
                  "sales-handoff": "/api/internal/whatsapp/sales-handoffs/record"},
        "SCHEMA": "amasi267_test_only_pair_v1",
        "REASONS": ["JOURNAL_STARTED", "LIVE_PAIRS_VERIFIED", "MOUNTED_PAIRS_VERIFIED", "TEST_PROOF_REJECTED"],
    }
    paths = {"JOURNAL": str(host.NAMESPACE / "pair"), "TOOLS": str(host.TOOLS),
             "RELEASE": "/srv/amasi/chatwoot/runtime/accepted-" + host.SOURCE,
             "RUNTIME": "/etc/mezan-csa-agentbot/runtime.json"}
    lines = ["# TEST-ONLY MEMORY FIXTURE; NEVER DELIVER\nimport hashlib\nimport json\nfrom pathlib import Path\n"]
    lines.extend(name + " = " + repr(value) + "\n" for name, value in constants.items())
    lines.extend(name + " = Path(" + repr(value) + ")\n" for name, value in paths.items())
    lines.append('''
def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=True, allow_nan=False) + "\\n").encode("ascii")

def validate_publication(value, expected_sha):
    fields = {"schema", "fixture_only", "source_sha", "verified_at", "owner_capability_observed_at"}
    if (type(value) is not dict or set(value) != fields
            or value["schema"] != "amasi267_test_only_publication_v1"
            or value["fixture_only"] is not True or value["source_sha"] != MEZAN_SOURCE
            or hashlib.sha256(canonical(value)).hexdigest() != expected_sha):
        raise ValueError("TEST_PROOF_REJECTED")

def publication_freshness(value):
    validate_publication(value, hashlib.sha256(canonical(value)).hexdigest())
    return value["verified_at"], value["owner_capability_observed_at"]

def forbidden_operation(*args, **kwargs):
    raise AssertionError("NO_OPERATIONAL_CALL_IN_PURE_BUILDER")

begin = forbidden_operation
run_pairing = forbidden_operation
activation_gate = forbidden_operation
verify_mounted = forbidden_operation
Journal = forbidden_operation
rebound = forbidden_operation
''')
    return "".join(lines).encode("ascii")


def fixture_publication(now=None):
    now = time.time() if now is None else now
    stamp = lambda offset: dt.datetime.fromtimestamp(now + offset, dt.timezone.utc).isoformat()
    return {"schema": "amasi267_test_only_publication_v1", "fixture_only": True,
            "source_sha": host.MEZAN_SOURCE, "verified_at": stamp(-60),
            "owner_capability_observed_at": stamp(-30)}


class ContinuationBuilderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.owner_raw = (ROOT / builder.OWNER_NAME).read_bytes()
        cls.host_raw = (ROOT / builder.HOST_NAME).read_bytes()
        cls.base = builder.base_inputs(ROOT)

    def setUp(self):
        self.pair_raw = fixture_pair()
        self.publication = fixture_publication()
        self.proof_raw = builder.encoded(self.publication)

    def build(self, **changes):
        args = {"owner_template": self.owner_raw, "host_template": self.host_raw,
                "base_sources": self.base, "pair_source": self.pair_raw,
                "publication_raw": self.proof_raw, "pair_sha256": builder.sha(self.pair_raw),
                "publication_sha256": builder.sha(self.proof_raw)}
        args.update(changes)
        return builder.build_delivery(**args)

    def test_real_dependency_closure_deterministic_roundtrip_without_operations(self):
        with mock.patch.object(subprocess, "run", side_effect=AssertionError("PROCESS_FORBIDDEN")), \
             mock.patch.object(subprocess, "Popen", side_effect=AssertionError("PROCESS_FORBIDDEN")), \
             mock.patch.object(socket, "create_connection", side_effect=AssertionError("NETWORK_FORBIDDEN")), \
             mock.patch.object(Path, "read_bytes", side_effect=AssertionError("HOST_READ_FORBIDDEN")), \
             mock.patch.object(Path, "write_bytes", side_effect=AssertionError("HOST_WRITE_FORBIDDEN")):
            first, second = self.build(), self.build()
        self.assertEqual(first, second)
        self.assertEqual(set(first), {builder.OWNER_NAME, builder.HOST_NAME, builder.PAIR_NAME,
                                    builder.PUBLICATION_NAME, builder.BUILD_NAME})
        self.assertEqual(first[builder.PAIR_NAME], self.pair_raw)
        self.assertEqual(first[builder.PUBLICATION_NAME], self.proof_raw)
        owner = builder.module_from_authenticated(first[builder.OWNER_NAME], "fixture_bound_owner")
        bound_host, bound_sources = owner.bound_sources()
        self.assertEqual(bound_host, first[builder.HOST_NAME])
        self.assertEqual({name: bound_sources[name] for name in self.base}, self.base)
        self.assertEqual(owner.CONTINUATION_CONTRACT["profile_sha256"], host.PROFILE_SHA256)
        self.assertEqual(owner.CONTINUATION_CONTRACT["prepare_result_sha256"], host.PREPARE_RESULT_SHA256)
        self.assertEqual(owner.CONTINUATION_CONTRACT["publication"], self.publication)
        self.assertEqual(owner.CONTINUATION_CONTRACT["publication_verified_at"], self.publication["verified_at"])
        self.assertEqual(owner.CONTINUATION_CONTRACT["owner_capability_observed_at"],
                         self.publication["owner_capability_observed_at"])
        self.assertEqual(builder.reverse_bindings(first[builder.OWNER_NAME], self.owner_raw, builder.OWNER_UNBOUND), self.owner_raw)
        self.assertEqual(builder.reverse_bindings(first[builder.HOST_NAME], self.host_raw, builder.HOST_UNBOUND), self.host_raw)
        manifest = builder.parse(first[builder.BUILD_NAME])
        self.assertEqual(manifest["frozen_dependencies"], builder.BASE_SOURCES)
        self.assertEqual(manifest["actual_publication"], builder.metadata(self.proof_raw))
        self.assertEqual(manifest["files"], {name: builder.metadata(raw) for name, raw in first.items() if name != builder.BUILD_NAME})
        self.assertFalse(manifest["publication_performed"] or manifest["activation_performed"] or manifest["host_operations_performed"])
        self.assertNotIn("built_at", manifest)

    def test_missing_proof_or_explicit_review_pin_stops_before_module_import(self):
        invalid = ({"pair_source": b""}, {"pair_sha256": "UNBOUND"}, {"pair_sha256": "0" * 64},
                   {"publication_raw": b""}, {"publication_sha256": "UNBOUND"},
                   {"publication_sha256": "0" * 64})
        for changes in invalid:
            with self.subTest(changes=list(changes)), mock.patch.object(builder, "module_from_authenticated") as loaded:
                with self.assertRaises(builder.BuildRejected):
                    self.build(**changes)
                loaded.assert_not_called()

    def test_exact_frozen_templates_and_all_dependency_bytes_are_required(self):
        for key, raw in (("owner_template", self.owner_raw), ("host_template", self.host_raw)):
            with self.subTest(template=key), mock.patch.object(builder, "module_from_authenticated") as loaded:
                with self.assertRaisesRegex(builder.BuildRejected, "FROZEN_.*_TEMPLATE_CHANGED"):
                    self.build(**{key: raw + b"# unrelated source drift\n"})
                loaded.assert_not_called()
        for name in self.base:
            changed = dict(self.base)
            changed[name] += b"changed"
            with self.subTest(dependency=name), mock.patch.object(builder, "module_from_authenticated") as loaded:
                with self.assertRaisesRegex(builder.BuildRejected, "FROZEN_DEPENDENCY_CHANGED"):
                    self.build(base_sources=changed)
                loaded.assert_not_called()
        changed = dict(self.base)
        changed.pop(next(iter(changed)))
        with self.assertRaisesRegex(builder.BuildRejected, "FROZEN_DEPENDENCY_SET_CHANGED"):
            self.build(base_sources=changed)

    def test_publication_has_exact_canonical_bytes_no_duplicate_keys_or_nonfinite_numbers(self):
        invalid = (json.dumps(self.publication, indent=2).encode(), self.proof_raw.rstrip(b"\n"),
                   b'{"schema":"first","schema":"second"}\n', b'{"value":NaN}\n', b'[]\n')
        for raw in invalid:
            with self.subTest(raw=raw[:50]), mock.patch.object(builder, "module_from_authenticated") as loaded:
                with self.assertRaises(builder.BuildRejected):
                    self.build(publication_raw=raw, publication_sha256=builder.sha(raw))
                loaded.assert_not_called()

    def test_actual_supplied_pair_validator_rejection_is_not_ignored(self):
        bad = dict(self.publication, source_sha="0" * 40)
        raw = builder.encoded(bad)
        with self.assertRaisesRegex(builder.BuildRejected, "REVIEWED_PUBLICATION_PROOF_REJECTED"):
            self.build(publication_raw=raw, publication_sha256=builder.sha(raw))

    def test_expired_future_or_reversed_observation_times_cannot_generate_owner(self):
        for delta in (-host.MAX_PUBLICATION_AGE - 120, 300):
            proof = fixture_publication(time.time() + delta)
            raw = builder.encoded(proof)
            with self.subTest(delta=delta), self.assertRaisesRegex(builder.BuildRejected, "REVIEWED_INPUT_CONTRACT_REJECTED"):
                self.build(publication_raw=raw, publication_sha256=builder.sha(raw))
        proof = dict(self.publication, verified_at=self.publication["owner_capability_observed_at"],
                     owner_capability_observed_at=self.publication["verified_at"])
        raw = builder.encoded(proof)
        with self.assertRaises(Exception):
            self.build(publication_raw=raw, publication_sha256=builder.sha(raw))

    def test_authenticated_pair_must_match_new_paths_fixed_identity_and_api(self):
        changes = ((str(host.TOOLS).encode(), b"/usr/local/lib/old-unreviewed-tools"),
                   (str(host.NAMESPACE / "pair").encode(), b"/root/old-continuation"),
                   (host.MEZAN_SOURCE.encode(), b"0" * 40),
                   (b"activation_gate = forbidden_operation", b"activation_gate = None"))
        for before, after in changes:
            pair = self.pair_raw.replace(before, after)
            self.assertNotEqual(pair, self.pair_raw)
            with self.subTest(before=before[:50]), self.assertRaises(builder.BuildRejected):
                self.build(pair_source=pair, pair_sha256=builder.sha(pair))

    def test_report_contract_cannot_admit_arbitrary_payload_as_error_code(self):
        pair = self.pair_raw.replace(b"'TEST_PROOF_REJECTED'", b"'private value with spaces'")
        with self.assertRaisesRegex(builder.BuildRejected, "REASON_CONTRACT_REJECTED"):
            self.build(pair_source=pair, pair_sha256=builder.sha(pair))

    def test_binding_requires_unbound_unique_literals_and_preserves_other_source_bytes(self):
        template = b'# exact source\nCONTRACT = {}\nTEXT = "kept"\ndef untouched():\n    return TEXT\n'
        value = {"schema": "fixture-only", "values": [1, "two"]}
        generated = builder.bind_literals(template, {"CONTRACT": value}, {"CONTRACT": {}})
        self.assertEqual(builder.reverse_bindings(generated, template, {"CONTRACT"}), template)
        self.assertIn(b'def untouched():\n    return TEXT\n', generated)
        with self.assertRaisesRegex(builder.BuildRejected, "TEMPLATE_ALREADY_BOUND_OR_CHANGED"):
            builder.bind_literals(generated, {"CONTRACT": {}}, {"CONTRACT": {}})
        with self.assertRaisesRegex(builder.BuildRejected, "DUPLICATE_SOURCE_BINDING"):
            builder.bind_literals(template + b"CONTRACT = {}\n", {"CONTRACT": value}, {"CONTRACT": {}})
        with self.assertRaisesRegex(builder.BuildRejected, "SOURCE_BINDING_SET_REJECTED"):
            builder.bind_literals(template, {"TEXT": "changed"}, {"CONTRACT": {}})

    def test_output_is_exclusive_and_input_links_are_rejected(self):
        # Only harmless sentinel bytes are written, never an evidence fixture or
        # generated owner from the preceding in-memory tests.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "new-output"
            files = {"sentinel.txt": b"offline writer boundary\n"}
            builder.write_delivery(target, files)
            self.assertEqual((target / "sentinel.txt").read_bytes(), files["sentinel.txt"])
            with self.assertRaisesRegex(builder.BuildRejected, "NEW_DELIVERY_DIRECTORY_REQUIRED"):
                builder.write_delivery(target, {"sentinel.txt": b"replacement"})
            linked = root / "linked.txt"
            linked.symlink_to(target / "sentinel.txt")
            with self.assertRaisesRegex(builder.BuildRejected, "BUILD_INPUT_METADATA_REJECTED"):
                builder.read_plain(linked)
            self.assertEqual((target / "sentinel.txt").read_bytes(), files["sentinel.txt"])


if __name__ == "__main__":
    unittest.main()
