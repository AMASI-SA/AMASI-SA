"""Synthetic records only; load real CSA via CSA_ACCEPTED_SOURCE_ROOT.

No host/container/provider operation or actual customer/configuration data is
used. The image fixture is explicitly synthetic and is never loaded as Docker.
"""
import copy
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from successor280_contract import (Rejected, canonical, digest, file_digest,
    FRONTIER_SCHEMA, H0_SCHEMA, PREDECESSOR_SCHEMA, IDENTITY_KEYS,
    verify_release_inputs, verify_h0)
from successor280_prepare import PreparedSuccessor, prepare, verify_for_forward, prepare_native_for_profile


SOURCE_ROOT = Path(os.environ["CSA_ACCEPTED_SOURCE_ROOT"]).resolve(strict=True)
if not (SOURCE_ROOT / "deploy/persistent/agentbot_update.py").is_file():
    raise RuntimeError("CSA_ACCEPTED_SOURCE_ROOT must contain the reviewed CSA checkout")
sys.path.insert(0, str(SOURCE_ROOT))
from deploy.persistent import release_bundle
from deploy.persistent.test_unified_release_profile import prior, bank, selection, NOW
from deploy.persistent import unified_release_profile as profile


def fixture_bundle(root):
    shutil.copyfile(SOURCE_ROOT / "deploy/persistent/agentbot_update.py", root / "agentbot_update.py")
    shutil.copyfile(SOURCE_ROOT / "deploy/persistent/mezan_catalog_control.py", root / "mezan_catalog_control.py")
    shutil.copyfile(SOURCE_ROOT / "deploy/persistent/AGENTBOT_UPDATE.md", root / "AGENTBOT_UPDATE.md")
    names = release_bundle.worker_sources(SOURCE_ROOT)
    for name in names:
        target = root / "worker" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SOURCE_ROOT / name, target)
    archive = root / "chatwoot-image.tar.gz"
    archive.write_bytes(b"synthetic image bytes; no Docker image or live acceptance claim")
    # This is the exact accepted manifest format, with independently retained
    # synthetic pins and actual updater/runtime source bytes.
    from deploy.persistent import agentbot_update as api
    overlays = set(api.CSAT_OVERLAY_FILES) | {"app/finders/conversation_finder.rb",
        "app/javascript/dashboard/components/ChatList.vue"}
    value = {"schema": "mezan-csa-accepted-release-v1", "repository": api.REPOSITORY,
        "source_sha": "b" * 40, "upstream_sha": api.UPSTREAM,
        "image_id": "sha256:" + "d" * 64, "os": "linux", "architecture": "amd64", "image_size": 1024,
        "updater_sha256": file_digest(root / "agentbot_update.py"),
        "catalog_control_sha256": file_digest(root / "mezan_catalog_control.py"),
        "checks": sorted(set(api.CHECKS) | {api.META_CHECK, api.NEXT_CHECK, api.CSAT_CHECK}),
        "run_url": "https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/actions/runs/123",
        "runtime_files": {name: file_digest(root / "worker" / name) for name in names},
        "image_files": {name: "c" * 64 for name in overlays},
        "archive": {"name": archive.name, "sha256": file_digest(archive), "size": archive.stat().st_size}}
    raw = canonical(value)
    (root / "release-receipt.json").write_bytes(raw)
    pins = {"source_sha": value["source_sha"], "receipt_sha256": digest(raw),
        "image_id": value["image_id"], "updater_sha256": value["updater_sha256"]}
    return value, pins


def records(previous=None):
    previous = prior() if previous is None else previous
    identity = {key: "e" * 64 for key in IDENTITY_KEYS}
    identity.update(source_sha="a" * 40, image_id="sha256:" + "f" * 64,
        runtime_sha256=digest(previous))
    predecessor = canonical(dict(identity, schema=PREDECESSOR_SCHEMA))
    literals = {role: ["RAILS_ENV=production", "TOKEN=literal$secret\nsecond-line",
        "RUBYOPT=-r/amasi-infra/ruby_proxy_route.rb", "RUBYOPT=-r/amasi-infra/ruby_proxy_route.rb"]
        for role in ("rails", "sidekiq")}
    environments = {role: dict(item.split("=", 1) for item in values) for role, values in literals.items()}
    h0 = dict(identity, schema=H0_SCHEMA, observed_at=NOW - 1,
        loaded_source_sha=identity["source_sha"], loaded_runtime_sha256=digest(previous),
        containers={"rails": {"id": "1" * 64, "image_id": identity["image_id"], "profile_sha256": "2" * 64},
                    "sidekiq": {"id": "3" * 64, "image_id": identity["image_id"], "profile_sha256": "4" * 64}},
        native_snapshot={"schema": "amasi_next_native_snapshot_v1", "account": 1, "inbox": 2,
            "bot": json.loads(previous)["bot"], "link": 7, "stock_csat": False,
            "config": {"mezan_history_enabled": True, "mezan_history_inbox_id": 2,
                       "unrelated": {"retained": "synthetic-private-value"}}},
        native_environment=environments, native_environment_literals=literals)
    owner = {"schema": "amasi267_rubyopt_activation_owner_v1", "source_sha": "6" * 40,
        "revision": "rubyopt-v1", "ok": False, "reason_code": "OFFHOST_BACKUP_EXPORT_REVIEW_REQUIRED",
        "profile_sha256": "7" * 64, "activation_requested": False, "activation_performed": False,
        "activation_outcome_unknown": False, "windows_task_outcome_unknown": False,
        "original_local_records_untouched": True, "prior_windows_task_resumed": False,
        "retry_permitted": False, "handset_verified": False, "final_proof": None}
    failure = {"schema": "synthetic_reviewed_export_readout", "fixture": "no real failure data"}
    completed = dt.datetime.fromtimestamp(NOW - 100, dt.timezone.utc).isoformat()
    metadata = {"source_sha": identity["source_sha"], "image_id": identity["image_id"],
        "snapshot_id": "synthetic-snapshot-1", "cipher_sha256": "8" * 64,
        "cipher_bytes": 12345, "completed_at": completed}
    ack = {key: metadata[key] for key in ("snapshot_id", "cipher_sha256", "cipher_bytes")}
    ack["snapshot_completed_at"] = completed
    raws = {"predecessor": predecessor, "h0": canonical(h0), "owner": canonical(owner),
        "failure": canonical(failure), "metadata": canonical(metadata), "ack": canonical(ack)}
    operation = {"schema": "amasi_ovh_current_operation_observation_v1", "observed_at": NOW - 6,
        "state": "terminal_correlated", "owner_result_sha256": digest(raws["owner"]),
        "attempt_id": "synthetic-closed-attempt", "running_attempts": [], "unresolved_owner_reports": []}
    raws["operation"] = canonical(operation)
    review = {"schema": FRONTIER_SCHEMA, "decision": "new_successor_after_export_failure_review",
        "reviewed_at": NOW - 5, "attempt_namespace": "unified280-synthetic-only",
        "owner_result_sha256": digest(raws["owner"]), "failure_readout_sha256": digest(raws["failure"]),
        "predecessor_sha256": digest(predecessor), "offhost_metadata_sha256": digest(raws["metadata"]),
        "offhost_ack_sha256": digest(raws["ack"]), "current_operation_sha256": digest(raws["operation"])}
    raws["review"] = canonical(review)
    return previous, raws


class SuccessorPreparationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.receipt, self.pins = fixture_bundle(self.root)
        self.release = verify_release_inputs(self.root, **self.pins)
        self.previous, self.raws = records()

    def arguments(self, **changes):
        r = self.raws
        args = {"prior_runtime": self.previous, "h0_raw": r["h0"], "expected_h0_sha256": digest(r["h0"]),
            "predecessor_raw": r["predecessor"], "expected_predecessor_sha256": digest(r["predecessor"]),
            "review_raw": r["review"], "expected_review_sha256": digest(r["review"]),
            "owner_result_raw": r["owner"], "failure_readout_raw": r["failure"],
            "current_operation_raw": r["operation"],
            "metadata_raw": r["metadata"], "ack_raw": r["ack"], "selection": selection(),
            "customer_media_policy": copy.deepcopy(profile.POLICY),
            "expected_bank_sha256": bank()["approved_sha256"], "cutover_epoch": NOW + 300,
            "clock": lambda: NOW}
        args.update(changes)
        return args

    def make(self, **changes):
        return prepare(self.release, **self.arguments(**changes))

    def repin_review(self, key):
        name = {"owner": "owner_result_sha256", "failure": "failure_readout_sha256",
                "metadata": "offhost_metadata_sha256", "ack": "offhost_ack_sha256",
                "operation": "current_operation_sha256"}[key]
        review = json.loads(self.raws["review"])
        review[name] = digest(self.raws[key])
        self.raws["review"] = canonical(review)

    def test_actual_accepted_structure_loads_without_changing_updater_or_host_guards(self):
        summary = self.release.public()
        self.assertEqual(summary["state"], "RELEASE_INPUTS_VERIFIED_ONLY")
        self.assertEqual(summary["worker_files"], len(release_bundle.worker_sources(SOURCE_ROOT)))
        self.assertEqual(len(summary["checks"]), 6)
        self.assertFalse(summary["profile_prepared"])
        self.assertNotIn("cutover_epoch", summary)
        self.assertEqual(self.release.api.OWNER_UID, 0)
        self.assertEqual(self.release.api.ROOT, Path("/srv/mezan-data"))
        self.assertEqual(Path(self.release.api.__file__), self.root / "agentbot_update.py")
        self.assertFalse(list(self.root.rglob("__pycache__")))

    def test_release_rejects_wrong_independent_receipt_and_updater_before_execution(self):
        with self.assertRaises(Rejected):
            verify_release_inputs(self.root, **dict(self.pins, receipt_sha256="0" * 64))
        path = self.root / "agentbot_update.py"
        path.write_text("raise AssertionError('must not execute unverified code')\n")
        with self.assertRaisesRegex(Rejected, "accepted_updater_mismatch"):
            verify_release_inputs(self.root, **self.pins)

    def test_timestamp_valid_unverified_pyc_is_rejected_and_never_executed(self):
        import importlib.util
        from importlib import _bootstrap_external
        source = self.root / "agentbot_update.py"
        marker = self.root / "POISON_EXECUTED"
        code = compile("from pathlib import Path\nPath(" + repr(str(marker)) +
            ").write_text('must never run')\n", str(source), "exec")
        info = source.stat()
        cache = Path(importlib.util.cache_from_source(str(source)))
        cache.parent.mkdir()
        cache.write_bytes(_bootstrap_external._code_to_timestamp_pyc(code, int(info.st_mtime), info.st_size))
        with self.assertRaisesRegex(Rejected, "unexpected_bundle_inventory"):
            verify_release_inputs(self.root, **self.pins)
        self.assertFalse(marker.exists())

    def test_profile_source_tamper_and_symlink_are_rejected_before_module_import(self):
        path = self.root / "worker/deploy/persistent/unified_release_profile.py"
        original = path.read_bytes()
        path.write_bytes(original + b"\n# unaccepted\n")
        with self.assertRaisesRegex(Rejected, "runtime_source_mismatch"):
            verify_release_inputs(self.root, **self.pins)
        path.unlink()
        path.symlink_to(SOURCE_ROOT / "deploy/persistent/unified_release_profile.py")
        with self.assertRaisesRegex(Rejected, "unsafe_offline_input_file"):
            verify_release_inputs(self.root, **self.pins)

    def test_old_four_check_receipt_and_extra_worker_are_not_full_acceptance(self):
        self.receipt["checks"].remove("next_native_csat")
        raw = canonical(self.receipt)
        (self.root / "release-receipt.json").write_bytes(raw)
        with self.assertRaisesRegex(Rejected, "complete_unified_acceptance_required"):
            verify_release_inputs(self.root, **dict(self.pins, receipt_sha256=digest(raw)))
        self.receipt["checks"].append("next_native_csat")
        raw = canonical(self.receipt)
        (self.root / "release-receipt.json").write_bytes(raw)
        (self.root / "worker/ai/extra_unaccepted.py").write_text("# extra\n")
        with self.assertRaisesRegex(Rejected, "unverified_runtime_file"):
            verify_release_inputs(self.root, **dict(self.pins, receipt_sha256=digest(raw)))

    def test_archive_mismatch_cannot_be_hidden_by_receipt_presence(self):
        (self.root / "chatwoot-image.tar.gz").write_bytes(b"different archive")
        with self.assertRaisesRegex(Rejected, "accepted_image_archive_mismatch"):
            verify_release_inputs(self.root, **self.pins)

    def test_real_profile_api_preserves_bank_budget_and_unrelated_context(self):
        result = self.make()
        before, after = json.loads(self.previous), json.loads(result.runtime)
        self.assertEqual(after["history_coaching"], before["history_coaching"])
        self.assertEqual(after["max_daily_calls"], before["max_daily_calls"])
        self.assertEqual(after["max_daily_microusd"], before["max_daily_microusd"])
        self.assertEqual(after["facts"], before["facts"])
        self.assertTrue(all(result.native_choices.values()))
        self.assertEqual(after["active_since"], NOW + 300)
        self.assertFalse(result.public()["ready_for_activation"])
        self.assertNotIn("synthetic-private", json.dumps(result.public()))
        self.assertNotIn("synthetic_", json.dumps(result.public()))
        self.assertFalse(list(self.root.rglob("__pycache__")))

    def test_no_review_closure_or_unknown_activation_cannot_prepare(self):
        with self.assertRaises(Rejected):
            self.make(review_raw=canonical({}), expected_review_sha256=digest(canonical({})))
        owner = json.loads(self.raws["owner"])
        for field in ("activation_requested", "activation_performed", "activation_outcome_unknown",
                      "windows_task_outcome_unknown", "retry_permitted"):
            mutated = dict(owner, **{field: True})
            self.raws["owner"] = canonical(mutated)
            self.repin_review("owner")
            with self.subTest(field=field), self.assertRaisesRegex(Rejected, "stopped_frontier_required"):
                self.make()

    def test_metadata_ack_mismatch_fails_even_when_the_changed_ack_is_rehashed(self):
        ack = json.loads(self.raws["ack"])
        ack["cipher_sha256"] = "0" * 64
        self.raws["ack"] = canonical(ack)
        self.repin_review("ack")
        with self.assertRaisesRegex(Rejected, "offhost_backup_ack_mismatch"):
            self.make()

    def test_historical_stopped_receipt_does_not_override_current_owner_running_report(self):
        original = json.loads(self.raws["operation"])
        for delta in ({"running_attempts": ["current-window"]},
                      {"unresolved_owner_reports": ["owner says not finished"]},
                      {"state": "unresolved"}, {"observed_at": NOW - 121},
                      {"owner_result_sha256": "0" * 64}):
            self.raws["operation"] = canonical(dict(original, **delta))
            self.repin_review("operation")
            with self.subTest(delta=delta), self.assertRaisesRegex(Rejected, "current_operation_unresolved"):
                self.make()

    def test_stale_backup_and_h0_or_future_observation_fail(self):
        for when in (NOW - 121, NOW + 1):
            h0 = dict(json.loads(self.raws["h0"]), observed_at=when)
            raw = canonical(h0)
            with self.subTest(when=when), self.assertRaisesRegex(Rejected, "fresh_predecessor"):
                self.make(h0_raw=raw, expected_h0_sha256=digest(raw))
        metadata, ack = json.loads(self.raws["metadata"]), json.loads(self.raws["ack"])
        stale = dt.datetime.fromtimestamp(NOW - 7201, dt.timezone.utc).isoformat()
        metadata["completed_at"] = ack["snapshot_completed_at"] = stale
        self.raws["metadata"], self.raws["ack"] = canonical(metadata), canonical(ack)
        self.repin_review("metadata")
        self.repin_review("ack")
        with self.assertRaisesRegex(Rejected, "fresh_offhost_backup_required"):
            self.make()

    def test_unknown_or_mixed_predecessor_does_not_admit_a_candidate(self):
        for kind in ("source", "loaded", "container", "runtime"):
            h0 = json.loads(self.raws["h0"])
            if kind == "source": h0["source_sha"] = "9" * 40
            if kind == "loaded": h0["loaded_source_sha"] = "9" * 40
            if kind == "container": h0["containers"]["rails"]["image_id"] = self.pins["image_id"]
            if kind == "runtime": h0["loaded_runtime_sha256"] = "9" * 64
            raw = canonical(h0)
            with self.subTest(kind=kind), self.assertRaises(Rejected):
                self.make(h0_raw=raw, expected_h0_sha256=digest(raw))

    def test_native_bot_must_equal_the_receipt_bound_prior_runtime_bot(self):
        import successor280_prepare as preparer
        h0 = json.loads(self.raws["h0"])
        h0["native_snapshot"]["bot"] = json.loads(self.previous)["bot"] + 1
        raw = canonical(h0)
        with patch.object(preparer, "_profile", side_effect=AssertionError("wrong bot reached profile")), \
             self.assertRaisesRegex(Rejected, "native_predecessor_scope_mismatch"):
            self.make(h0_raw=raw, expected_h0_sha256=digest(raw))
        valid = self.make()
        with self.assertRaisesRegex(Rejected, "native_predecessor_scope_mismatch"):
            verify_for_forward(valid, expected_private_sha256=valid.private_sha256,
                release=self.release, current_h0_raw=raw, expected_current_h0_sha256=digest(raw),
                clock=lambda: NOW)

    def test_literal_dollars_newlines_and_equal_rubyopt_are_preserved_but_other_duplicates_fail(self):
        result = self.make()
        record = result.record
        self.assertEqual(record["records"]["h0"]["sha256"], digest(self.raws["h0"]))
        h0 = json.loads(self.raws["h0"])
        h0["native_environment_literals"]["rails"].append("TOKEN=literal$secret\nsecond-line")
        raw = canonical(h0)
        with self.assertRaisesRegex(Rejected, "unreviewed_environment_duplicate"):
            self.make(h0_raw=raw, expected_h0_sha256=digest(raw))

    def test_absent_bank_needs_original_supplied_payload_and_independent_digest(self):
        self.previous, self.raws = records(prior(with_bank=False))
        with self.assertRaisesRegex(Rejected, "accepted_profile_rejected"):
            self.make()
        result = self.make(bank_payload=bank())
        self.assertEqual(json.loads(result.runtime)["history_coaching"], bank())
        with self.assertRaises(Rejected):
            self.make(bank_payload=bank(), expected_bank_sha256="0" * 64)

    def test_no_synthetic_or_expired_cutover_default_and_no_retiming_after_work(self):
        for when in (None, True, NOW, NOW - 1, NOW + 601):
            with self.subTest(when=when), self.assertRaisesRegex(Rejected, "prospective_cutover"):
                self.make(cutover_epoch=when)
        times = iter((NOW, NOW + 301))
        with self.assertRaisesRegex(Rejected, "preparation_expired_without_retry"):
            self.make(clock=lambda: next(times))

    def test_forward_gate_requires_fresh_same_full_h0_and_independent_private_digest(self):
        result = self.make()
        fresh = canonical(dict(json.loads(self.raws["h0"]), observed_at=NOW + 20))
        args = dict(expected_private_sha256=result.private_sha256, release=self.release,
            current_h0_raw=fresh, expected_current_h0_sha256=digest(fresh), clock=lambda: NOW + 20)
        summary = verify_for_forward(result, **args)
        self.assertFalse(summary["activation_performed"])
        with self.assertRaises(Rejected):
            verify_for_forward(result, **dict(args, expected_private_sha256="0" * 64))
        changed = json.loads(fresh)
        changed["native_snapshot"]["config"]["unrelated"]["retained"] = "changed"
        raw = canonical(changed)
        with self.assertRaisesRegex(Rejected, "predecessor_changed_since_preparation"):
            verify_for_forward(result, **dict(args, current_h0_raw=raw, expected_current_h0_sha256=digest(raw)))

    def test_self_consistent_rehashed_candidate_budget_is_rejected_by_actual_profile_api(self):
        result = self.make()
        record = result.record
        runtime = json.loads(result.runtime)
        runtime["max_daily_calls"] += 1
        altered = canonical(runtime)
        import base64
        record["runtime"] = base64.b64encode(altered).decode("ascii")
        record["candidate"]["runtime_sha256"] = digest(altered)
        record["profile_proof"]["runtime_sha256"] = digest(altered)
        record["profile_proof"]["max_daily_calls"] += 1
        forged = PreparedSuccessor(canonical(record))
        with self.assertRaisesRegex(Rejected, "accepted_profile_rejected"):
            verify_for_forward(forged, expected_private_sha256=forged.private_sha256,
                release=self.release, current_h0_raw=self.raws["h0"],
                expected_current_h0_sha256=digest(self.raws["h0"]), clock=lambda: NOW)

    def test_forward_expiry_never_becomes_automatic_future_admission(self):
        result = self.make()
        fresh = canonical(dict(json.loads(self.raws["h0"]), observed_at=NOW + 300))
        with self.assertRaisesRegex(Rejected, "prepared_cutover_expired"):
            verify_for_forward(result, expected_private_sha256=result.private_sha256,
                release=self.release, current_h0_raw=fresh, expected_current_h0_sha256=digest(fresh),
                clock=lambda: NOW + 300)

    def test_profile_and_native_bridge_bind_same_actual_source_and_full_h0_bytes(self):
        from successor280_native import PROBE_SCHEMA, RUNTIME_SCHEMA, environment_target
        result = self.make()
        h0 = json.loads(self.raws["h0"])
        # Include Arabic to cover the UTF-8 profile/ASCII native journal boundary.
        h0["native_snapshot"]["config"]["unrelated"]["retained"] = "اختبار خاص فقط"
        self.raws["h0"] = canonical(h0)
        result = self.make()
        calls = []
        def probe(candidate):
            calls.append(candidate)
            return {"schema": PROBE_SCHEMA, "runtime": {"schema": RUNTIME_SCHEMA,
                **{key: candidate[key] for key in ("source_sha", "receipt_sha256", "image_id")},
                "updater_sha256": self.pins["updater_sha256"],
                "reader_sha256": self.receipt["image_files"]["lib/mezan_meta_catalog_reader.rb"],
                "rails_container_id": "a" * 64, "account": 1, "inbox": 2},
                "channel": {"account": 1, "inbox": 2, "waba_id": "123", "phone_id": "456"},
                "catalog_id": "789", "binding": {"catalog_id": "789", "waba_id": "123",
                    "phone_id": "456", "checked_at": NOW}}
        native = prepare_native_for_profile(result, expected_private_sha256=result.private_sha256,
            release=self.release, current_h0_raw=self.raws["h0"],
            expected_current_h0_sha256=digest(self.raws["h0"]), probe_binding=probe,
            catalog_id="789", clock=lambda: NOW)
        self.assertEqual(calls, [result.candidate])
        payload = json.loads(native.private_bytes)
        self.assertEqual(payload["h0_raw_utf8"].encode(), self.raws["h0"])
        self.assertEqual(payload["candidate"], result.candidate)
        self.assertEqual(payload["plan"]["choices"], result.native_choices)
        after = environment_target(native, self.release.api, expected_private_sha256=native.private_sha256,
            current={"native_environment": h0["native_environment"],
                     "native_environment_literals": h0["native_environment_literals"]})
        self.assertEqual(after["native_environment"]["rails"]["MEZAN_NEXT_CSAT"], "1")
        self.assertEqual(after["native_environment"]["sidekiq"]["MEZAN_NATIVE_CART_CATALOG_ID"], "789")
        self.assertEqual(after["native_environment"]["rails"]["TOKEN"], "literal$secret\nsecond-line")


if __name__ == "__main__":
    unittest.main()
