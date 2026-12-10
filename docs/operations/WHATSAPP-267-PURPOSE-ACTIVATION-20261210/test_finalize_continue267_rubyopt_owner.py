"""Pure finalization tests; synthetic receipts stay in memory, never delivered."""
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import build_continue267_rubyopt_owner as builder
import finalize_continue267_rubyopt_owner as finalizer
import test_pair267_rubyopt_live_host as pair_fixture


ROOT = Path(__file__).resolve().parent
NOW = pair_fixture.pair.utc_timestamp("2026-12-10T18:00:22Z")


class FinalizerTests(unittest.TestCase):
    def setUp(self):
        publication = pair_fixture.synthetic_publication()
        self.observation = publication["observation"]
        self.capability = {"schema": "amasi267_mezan_owner_capability_observation_v1",
            "origin": finalizer.ORIGIN, "path": finalizer.CAPABILITY_PATH,
            "observed_at": publication["owner_capability_observed_at"],
            "response": {"sales_handoff_enabled": True}, "read_only": True,
            "observation_method": "authenticated_browser_navigation"}

    def finalize(self, observation=None, capability=None, **changes):
        raw = builder.encoded(self.observation if observation is None else observation)
        cap = builder.encoded(self.capability if capability is None else capability)
        arguments = {"observation_raw": raw, "capability_raw": cap,
            "observation_sha256": builder.sha(raw), "capability_sha256": builder.sha(cap), "directory": ROOT}
        arguments.update(changes)
        with mock.patch.object(time, "time", return_value=NOW):
            return finalizer.finalize_delivery(**arguments)

    def test_real_pair_and_builder_accept_only_contract_binding_and_preserve_actual_bytes(self):
        original_pair = (ROOT / finalizer.PAIR_NAME).read_bytes()
        with mock.patch.object(subprocess, "run", side_effect=AssertionError("NO_PROCESS")), \
             mock.patch.object(subprocess, "Popen", side_effect=AssertionError("NO_PROCESS")), \
             mock.patch.object(socket, "create_connection", side_effect=AssertionError("NO_NETWORK")):
            files, repeated = self.finalize(), self.finalize()
        self.assertEqual(files, repeated)
        self.assertEqual(builder.reverse_bindings(files[builder.PAIR_NAME], original_pair,
                                                 {"CURRENT_CONTRACT"}), original_pair)
        self.assertEqual((ROOT / finalizer.PAIR_NAME).read_bytes(), original_pair)
        self.assertEqual(files[finalizer.OBSERVATION_NAME], builder.encoded(self.observation))
        self.assertEqual(files[finalizer.CAPABILITY_NAME], builder.encoded(self.capability))
        publication = builder.parse(files[builder.PUBLICATION_NAME])
        self.assertEqual(publication["observation"], self.observation)
        self.assertEqual(publication["owner_capability_observed_at"], self.capability["observed_at"])
        self.assertEqual(publication["observer_sha256"], finalizer.OBSERVER_PIN["sha256"])
        self.assertNotIn("status", self.capability)
        self.assertNotIn("prepared_at", publication)
        self.assertNotIn("verified_at", publication)
        manifest = builder.parse(files[finalizer.FINALIZATION_NAME])
        self.assertEqual(manifest["files"], {name: builder.metadata(raw) for name, raw in files.items()
                                             if name != finalizer.FINALIZATION_NAME})
        self.assertEqual(manifest["pair_replaced_literals"], ["CURRENT_CONTRACT"])
        self.assertFalse(manifest["evidence_collected_by_this_process"]
                         or manifest["activation_performed"] or manifest["host_operations_performed"])

    def test_missing_or_unreviewed_input_bytes_never_generate_files(self):
        for changed in ({"observation_raw": b""}, {"capability_raw": b""},
                        {"observation_sha256": "UNBOUND"}, {"capability_sha256": "0" * 64}):
            with self.subTest(changed=list(changed)), self.assertRaisesRegex(
                    finalizer.FinalizationRejected, "ACTUAL_EVIDENCE_BYTES_REQUIRED"):
                self.finalize(**changed)

    def test_old_capability_future_time_and_unobserved_http_fields_are_rejected(self):
        for changed in ({"observed_at": "2026-12-10T17:51:36Z"},
                        {"observed_at": "2026-12-10T18:10:00Z"},
                        {"status": 200}, {"read_only": 1},
                        {"observation_method": "assumed_http_success"}):
            value = dict(self.capability, **changed)
            with self.subTest(changed=changed), self.assertRaises(finalizer.FinalizationRejected):
                self.finalize(capability=value)
        for response in ({"sales_handoff_enabled": False}, {"sales_handoff_enabled": 1},
                         {"sales_handoff_enabled": True, "private": "unexpected"}):
            with self.subTest(response=response), self.assertRaisesRegex(
                    finalizer.FinalizationRejected, "ACTUAL_CAPABILITY_NOT_ENABLED"):
                self.finalize(capability=dict(self.capability, response=response))

    def test_incomplete_observer_or_invented_history_cannot_pass_real_pair_validator(self):
        for changed in ({"checks": 2}, {"guard_inactive_after": False},
                        {"historical_verifier_exit_code": 0}, {"source_unchanged": False}):
            observation = dict(self.observation, **changed)
            with self.subTest(changed=changed), self.assertRaisesRegex(
                    ValueError, "REVIEWED_PUBLICATION_PROOF_REJECTED"):
                self.finalize(observation=observation)

    def test_noncanonical_evidence_cannot_be_normalized_into_an_accepted_receipt(self):
        raw = json.dumps(self.observation, indent=2).encode()
        with self.assertRaisesRegex(finalizer.FinalizationRejected, "ACTUAL_CANONICAL_EVIDENCE_REQUIRED"):
            self.finalize(observation_raw=raw, observation_sha256=builder.sha(raw))
        raw = builder.encoded(self.capability).rstrip(b"\n")
        with self.assertRaisesRegex(finalizer.FinalizationRejected, "ACTUAL_CANONICAL_EVIDENCE_REQUIRED"):
            self.finalize(capability_raw=raw, capability_sha256=builder.sha(raw))

    def test_builder_cannot_be_replaced_before_it_is_executed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw = (ROOT / finalizer.BUILDER_NAME).read_bytes()
            changed = raw.replace(b"import argparse", b"import not_here", 1)
            self.assertEqual(len(changed), len(raw))
            (root / finalizer.BUILDER_NAME).write_bytes(changed)
            with self.assertRaisesRegex(finalizer.FinalizationRejected, "REVIEWED_BUILDER_CHANGED"):
                finalizer.load_builder(root)


if __name__ == "__main__":
    unittest.main()
