"""CURRENT evidence validation against synthetic receipts, without host or HTTP.

The immutable original direct-v1 source is recovered from its review ZIP.
Synthetic CURRENT_CONTRACT bindings exist only in test memory. No production
observation, proof, pair module, owner package, or activation is generated.
"""
import ast
import copy
import hashlib
import json
from pathlib import Path
import types
import unittest
from unittest import mock
import zipfile

import pair267_rubyopt_live_host as pair

ROOT = Path(__file__).resolve().parent
with zipfile.ZipFile(ROOT / "AMASI-267-Continuation-Review.zip") as archive:
    ORIGINAL_RAW = archive.read("ops267/pair267_live_host.py")
    ORIGINAL_PUBLICATION = json.loads(archive.read("ops267/mezan-publication-proof.json"))
assert len(ORIGINAL_RAW) == 36537
assert hashlib.sha256(ORIGINAL_RAW).hexdigest() == "567d0bbb75c177a77fa4be5b3be259eb8267f39d67435a992beb6c861d903116"


def synthetic_publication():
    boots = ["2026-12-10T17:30:00Z"] * 3
    rounds = [{"index": index, "started_at": "2026-12-10T18:00:%02dZ" % (index * 3 - 2),
        "completed_at": "2026-12-10T18:00:%02dZ" % (index * 3), "boot_started_at": boots[index - 1],
        "frontend_checked_requests": 772, "frontend_request_list_sha256": pair.CURRENT_REQUESTS_SHA256,
        "frontend_verified": True} for index in (1, 2, 3)]
    observed = {"schema": "amasi267_mezan_current_observation_v1", "origin": pair.ORIGIN,
        "source_sha": pair.MEZAN_SOURCE, "source_base_sha": pair.CURRENT_SOURCE_BASE,
        "deployment_sha": pair.MEZAN_DEPLOYMENT, "release_id": pair.RELEASE_ID,
        "branch": "hotfix/prod-snap-meta-final", "intent_sha256": pair.CURRENT_INTENT_SHA256,
        "runtime_identity_sha256": pair.CURRENT_RUNTIME_SHA256, "guard_source_sha256": pair.CURRENT_GUARD_SHA256,
        "dependency_sha256": dict(pair.CURRENT_DEPENDENCIES), "untracked_inventory_sha256": pair.CURRENT_UNTRACKED_SHA256,
        "frontend_artifact_tree_sha256": pair.CURRENT_FRONTEND_SHA256,
        "frontend_request_list_sha256": pair.CURRENT_REQUESTS_SHA256, "started_at": "2026-12-10T18:00:00Z",
        "completed_at": "2026-12-10T18:00:20Z", "checks": 3, "rounds": rounds,
        "boot_started_at_observations": sorted(set(boots)), "frontend_checked_requests_per_round": [772, 772, 772],
        "guard_inactive_before": True, "guard_inactive_after": True, "source_unchanged": True,
        "local_runtime_verified": True, "read_only": True, "configuration_changed": False,
        "publication_performed": False, "activation_performed": False,
        "historical_verifier_stdout_available": False, "historical_verification_completed_at": None,
        "historical_verifier_exit_code": None, "publisher_handoff_url": pair.CURRENT_PUBLISHER_HANDOFF,
        "ok": True, "reason_code": "CURRENT_OBSERVATION_PASS"}
    value = {"schema": pair.CURRENT_PUBLICATION_SCHEMA, "origin": pair.ORIGIN, "observer_sha256": "1" * 64,
        "observation": observed, "observation_sha256": pair.sha(pair.canonical(observed)),
        "owner_capability_verified": True, "owner_capability_response": {"sales_handoff_enabled": True},
        "owner_capability_observed_at": "2026-12-10T18:00:21Z"}
    return value


def bind(value):
    value["observation_sha256"] = pair.sha(pair.canonical(value["observation"]))
    return {"schema": "amasi267_mezan_current_pair_contract_v1", "observer_sha256": value["observer_sha256"],
            "observation_sha256": value["observation_sha256"]}


def validate(value):
    with mock.patch.object(pair, "CURRENT_CONTRACT", bind(value)), mock.patch.object(pair.time, "time", return_value=pair.utc_timestamp("2026-12-10T18:00:22Z")):
        return pair.validate_publication(value, pair.sha(pair.canonical(value)))


def health(boot="2026-12-10T17:30:00Z", **overrides):
    release = {"source_git_sha": pair.MEZAN_SOURCE, "git_sha": pair.MEZAN_SOURCE, "release_id": pair.RELEASE_ID,
        "protocol_version": 5, "verified_identity_available": True, "backend_runtime_source_verified": True,
        "release_control_source_bound": True, "critical_file_hashes_match": True, "frontend_build_verified": True,
        "boot_started_at": boot, **overrides}
    return pair.WireResponse(200, {"content-type": "application/json"}, pair.canonical({"ok": True, "release": release}))


class CurrentPairTests(unittest.TestCase):
    def test_every_original_operational_body_and_nonidentity_assignment_is_unchanged(self):
        old = ORIGINAL_RAW.decode()
        new = (ROOT / "pair267_rubyopt_live_host.py").read_text()
        old_tree, new_tree = ast.parse(old), ast.parse(new)
        def bodies(source, tree):
            return {node.name: ast.get_source_segment(source, node) for node in tree.body
                    if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
        old_bodies, new_bodies = bodies(old, old_tree), bodies(new, new_tree)
        self.assertEqual(set(new_bodies) - set(old_bodies), {"current_contract", "publication_freshness"})
        changed = {name for name, body in old_bodies.items() if new_bodies.get(name) != body}
        self.assertEqual(changed, {"validate_publication", "verify_health", "response_json", "HttpsTransport"})
        def assignments(source, tree):
            return {node.targets[0].id: ast.get_source_segment(source, node) for node in tree.body
                if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)}
        old_assign, new_assign = assignments(old, old_tree), assignments(new, new_tree)
        changed = {name for name, body in old_assign.items() if new_assign.get(name) != body}
        self.assertEqual(changed, {"MEZAN_SOURCE", "MEZAN_DEPLOYMENT", "RELEASE_ID", "JOURNAL", "TOOLS"})
        self.assertEqual(pair.CURRENT_CONTRACT, {})
        self.assertEqual(pair.MAX_PUBLICATION_AGE, 21600)
        self.assertEqual(pair.PAIR_SECONDS, 60)
        self.assertEqual(pair.MAX_PAIR_AGE, 120)
        self.assertEqual(pair.MAX_RESPONSE, 32768)
        self.assertEqual(pair.MAX_HEALTH_RESPONSE, 262144)

    def test_unbound_actual_observer_receipt_prevents_all_journal_admission(self):
        value = synthetic_publication()
        with self.assertRaisesRegex(pair.PairRejected, "PUBLICATION_REJECTED"):
            pair.validate_publication(value, pair.sha(pair.canonical(value)))
        with mock.patch.object(pair.os, "geteuid", return_value=0), mock.patch.object(pair, "open_directory") as opened:
            result = pair.begin(None, value, pair.sha(pair.canonical(value)), "a" * 64, "b" * 32)
        opened.assert_not_called()
        self.assertFalse(result["ok"] or result["journal_created"] or result["mezan_network_called"])

    def test_valid_current_schema_uses_actual_completion_and_capability_times(self):
        value = synthetic_publication()
        self.assertEqual(validate(value), pair.utc_timestamp(value["observation"]["completed_at"]))
        with mock.patch.object(pair, "CURRENT_CONTRACT", bind(value)), mock.patch.object(pair.time, "time", return_value=pair.utc_timestamp("2026-12-10T18:00:22Z")):
            self.assertEqual(pair.publication_freshness(value), ("2026-12-10T18:00:20Z", "2026-12-10T18:00:21Z"))
        self.assertNotIn("prepared_at", value)
        self.assertNotIn("verified_at", value)
        self.assertIsNone(value["observation"]["historical_verification_completed_at"])
        self.assertIsNone(value["observation"]["historical_verifier_exit_code"])

    def test_old_direct_and_renewed_receipts_cannot_be_replayed(self):
        old_v2 = json.loads((ROOT / "mezan-publication-renewed-proof.json").read_bytes())
        current = synthetic_publication()
        with mock.patch.object(pair, "CURRENT_CONTRACT", bind(current)):
            for old in (ORIGINAL_PUBLICATION, old_v2):
                with self.subTest(schema=old["schema"]), self.assertRaisesRegex(pair.PairRejected, "PUBLICATION_REJECTED"):
                    pair.validate_publication(old, pair.sha(pair.canonical(old)))

    def test_publication_observer_and_exact_observation_hashes_all_bind(self):
        value = synthetic_publication()
        with mock.patch.object(pair, "CURRENT_CONTRACT", bind(value)), mock.patch.object(pair.time, "time", return_value=pair.utc_timestamp("2026-12-10T18:00:22Z")):
            for expected in ("0" * 64, pair.sha(pair.canonical(value).rstrip(b"\n"))):
                with self.subTest(expected=expected), self.assertRaisesRegex(pair.PairRejected, "PUBLICATION_REJECTED"):
                    pair.validate_publication(value, expected)
            for field in ("observer_sha256", "observation_sha256"):
                changed = dict(value, **{field: "0" * 64})
                with self.subTest(field=field), self.assertRaisesRegex(pair.PairRejected, "PUBLICATION_REJECTED"):
                    pair.validate_publication(changed, pair.sha(pair.canonical(changed)))
            changed = copy.deepcopy(value)
            changed["observation"]["started_at"] = "2026-12-10T17:59:59Z"
            with self.assertRaisesRegex(pair.PairRejected, "PUBLICATION_REJECTED"):
                pair.validate_publication(changed, pair.sha(pair.canonical(changed)))

    def test_source_artifact_dependency_and_guard_evidence_is_exact(self):
        for field in ("source_sha", "source_base_sha", "deployment_sha", "release_id", "branch", "intent_sha256",
                      "runtime_identity_sha256", "guard_source_sha256", "untracked_inventory_sha256",
                      "frontend_artifact_tree_sha256", "frontend_request_list_sha256", "publisher_handoff_url"):
            with self.subTest(field=field):
                value = synthetic_publication()
                value["observation"][field] = "not-the-reviewed-value"
                with self.assertRaisesRegex(pair.PairRejected, "PUBLICATION_REJECTED"):
                    validate(value)
        value = synthetic_publication()
        value["observation"]["dependency_sha256"]["backend/release_protocol_v5.py"] = "0" * 64
        with self.assertRaisesRegex(pair.PairRejected, "PUBLICATION_REJECTED"):
            validate(value)

    def test_no_historical_fabrication_or_mutating_observation_flag_can_pass(self):
        changes = {"historical_verifier_stdout_available": True, "historical_verification_completed_at": "2026-12-10T18:00:00Z",
            "historical_verifier_exit_code": 0, "read_only": False, "configuration_changed": True,
            "publication_performed": True, "activation_performed": True, "guard_inactive_before": False,
            "guard_inactive_after": False, "source_unchanged": False, "local_runtime_verified": False, "ok": False,
            "checks": True, "reason_code": "HISTORICAL_VERIFY_PASS"}
        for field, changed in changes.items():
            with self.subTest(field=field):
                value = synthetic_publication()
                value["observation"][field] = changed
                with self.assertRaisesRegex(pair.PairRejected, "PUBLICATION_REJECTED"):
                    validate(value)

    def test_rounds_must_cover_three_ordered_complete_sweeps_and_exact_boots(self):
        for change in ("count", "missing", "index", "digest", "verified", "order", "extra_boot", "missing_boot", "future_boot"):
            with self.subTest(change=change):
                value = synthetic_publication()
                observed = value["observation"]
                if change == "count":
                    observed["frontend_checked_requests_per_round"] = [772, 771, 772]
                elif change == "missing":
                    observed["rounds"].pop()
                elif change == "index":
                    observed["rounds"][1]["index"] = True
                elif change == "digest":
                    observed["rounds"][1]["frontend_request_list_sha256"] = "0" * 64
                elif change == "verified":
                    observed["rounds"][1]["frontend_verified"] = False
                elif change == "order":
                    observed["rounds"][1]["started_at"] = "2026-12-10T18:00:01Z"
                elif change == "extra_boot":
                    observed["boot_started_at_observations"].append("2026-12-10T17:40:00Z")
                elif change == "missing_boot":
                    observed["boot_started_at_observations"] = []
                else:
                    observed["rounds"][0]["boot_started_at"] = "2026-12-10T18:05:04Z"
                    observed["boot_started_at_observations"] = sorted({row["boot_started_at"] for row in observed["rounds"]})
                with self.assertRaisesRegex(pair.PairRejected, "PUBLICATION_REJECTED"):
                    validate(value)

    def test_capability_requires_exact_true_response_after_all_rounds(self):
        for change in ("old_label", "integer", "disabled", "too_early", "unverified", "extra_field"):
            with self.subTest(change=change):
                value = synthetic_publication()
                if change == "old_label":
                    value["owner_capability_response"] = {"available": True}
                elif change == "integer":
                    value["owner_capability_response"] = {"sales_handoff_enabled": 1}
                elif change == "disabled":
                    value["owner_capability_response"] = {"sales_handoff_enabled": False}
                elif change == "too_early":
                    value["owner_capability_observed_at"] = "2026-12-10T18:00:19Z"
                elif change == "unverified":
                    value["owner_capability_verified"] = 1
                else:
                    value["platform_deployment_id"] = "not-observed"
                with self.assertRaisesRegex(pair.PairRejected, "PUBLICATION_REJECTED"):
                    validate(value)

    def test_original_six_hour_bound_remains_exact_with_no_future_receipts(self):
        value = synthetic_publication()
        completed = pair.utc_timestamp(value["observation"]["completed_at"])
        with mock.patch.object(pair, "CURRENT_CONTRACT", bind(value)):
            with mock.patch.object(pair.time, "time", return_value=completed + 21600):
                pair.validate_publication(value, pair.sha(pair.canonical(value)))
            for now in (completed + 21600.001, completed + 0.999):
                with mock.patch.object(pair.time, "time", return_value=now), self.assertRaisesRegex(pair.PairRejected, "PUBLICATION_EXPIRED"):
                    pair.validate_publication(value, pair.sha(pair.canonical(value)))

    def test_health_uses_observed_current_boot_and_retains_identity_flags(self):
        value = synthetic_publication()
        with mock.patch.object(pair, "CURRENT_CONTRACT", bind(value)), mock.patch.object(pair.time, "time", return_value=pair.utc_timestamp("2026-12-10T18:00:22Z")):
            pair.verify_health(health(), value)
            pair.verify_health(health("2026-12-10T17:55:00Z"), value)
            pair.verify_health(health("2026-12-10T17:25:00Z"), value)
            rejected = (health("2026-12-10T17:24:59Z"), health("2026-12-10T18:05:23Z"),
                        health(source_git_sha="0" * 40), health(frontend_build_verified=False), health(release_id="other"))
            for response in rejected:
                with self.assertRaisesRegex(pair.PairRejected, "HEALTH_REJECTED"):
                    pair.verify_health(response, value)

    def test_actual_sized_health_identity_passes_transport_and_health_only_parser(self):
        value = synthetic_publication()
        payload = pair.parse(health().body)
        payload["release"]["frontend_build"] = {"public_files": ["static/asset-%d.js" % i for i in range(382)],
                                                  "synthetic_manifest_metadata": "x" * 104804}
        raw = pair.canonical(payload)
        self.assertGreater(len(raw), 104804)
        self.assertLess(len(raw), pair.MAX_HEALTH_RESPONSE)
        response = types.SimpleNamespace(status=200, getheaders=lambda: [("Content-Type", "application/json"),
            ("Content-Length", str(len(raw)))], read=mock.Mock(side_effect=lambda size: raw[:size]))
        connection = types.SimpleNamespace(request=mock.Mock(), getresponse=lambda: response, close=mock.Mock())
        tls = types.SimpleNamespace(check_hostname=True, verify_mode=pair.ssl.CERT_REQUIRED)
        with mock.patch.object(pair.ssl, "create_default_context", return_value=tls), \
             mock.patch.object(pair.http.client, "HTTPSConnection", return_value=connection) as connect, \
             mock.patch.object(pair, "CURRENT_CONTRACT", bind(value)), \
             mock.patch.object(pair.time, "time", return_value=pair.utc_timestamp("2026-12-10T18:00:22Z")):
            observed = pair.HttpsTransport().request("GET", "/api/health?release_check=" + "a" * 32, {}, None)
            pair.verify_health(observed, value)
        connect.assert_called_once_with(pair.HOST, 443, timeout=pair.HTTP_TIMEOUT, context=tls)
        response.read.assert_called_once_with(pair.MAX_HEALTH_RESPONSE + 1)
        connection.close.assert_called_once()
        with self.assertRaisesRegex(pair.PairRejected, "RESPONSE_REJECTED"):
            pair.response_json(observed, no_store=True)
        with self.assertRaisesRegex(pair.PairRejected, "RESPONSE_REJECTED"):
            pair.response_json(observed, no_store=True, health=True)

    def test_signed_business_transport_keeps_32k_and_health_keeps_256k_cap(self):
        cases = [("POST", path, pair.BODY, pair.MAX_RESPONSE) for path in pair.PATHS.values()]
        cases.append(("GET", "/api/health?release_check=" + "a" * 32, None, pair.MAX_HEALTH_RESPONSE))
        for method, path, body, limit in cases:
            for declared in (False, True):
                with self.subTest(method=method, path=path, declared=declared):
                    raw = b" " * (limit + 1)
                    headers = [("Content-Type", "application/json")]
                    if declared:
                        headers.append(("Content-Length", str(len(raw))))
                    response = types.SimpleNamespace(status=200, getheaders=lambda: headers,
                        read=mock.Mock(side_effect=lambda size: raw[:size]))
                    connection = types.SimpleNamespace(request=mock.Mock(), getresponse=lambda: response, close=mock.Mock())
                    tls = types.SimpleNamespace(check_hostname=True, verify_mode=pair.ssl.CERT_REQUIRED)
                    with mock.patch.object(pair.ssl, "create_default_context", return_value=tls), \
                         mock.patch.object(pair.http.client, "HTTPSConnection", return_value=connection), \
                         self.assertRaisesRegex(pair.PairRejected, "RESPONSE_REJECTED"):
                        pair.HttpsTransport().request(method, path, {}, body)
                    connection.close.assert_called_once()
                    if declared:
                        response.read.assert_not_called()
                    else:
                        response.read.assert_called_once_with(limit + 1)

    def test_health_allowance_does_not_open_another_get_path_or_redirect(self):
        with mock.patch.object(pair.http.client, "HTTPSConnection") as connect:
            with self.assertRaisesRegex(pair.PairRejected, "REQUEST_REJECTED"):
                pair.HttpsTransport().request("GET", pair.PATHS["product-commercial"], {}, None)
        connect.assert_not_called()
        response = health()
        response.headers["location"] = "https://other.example/"
        with self.assertRaisesRegex(pair.PairRejected, "RESPONSE_REJECTED"):
            pair.response_json(response, no_store=False, health=True)
