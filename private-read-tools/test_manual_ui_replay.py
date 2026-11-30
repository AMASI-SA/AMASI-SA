"""Synthetic-only replay boundary tests. No external clients or merchant data."""
import asyncio
from copy import deepcopy
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from bson import BSON, Binary, Decimal128, Int64, ObjectId, Timestamp, json_util
from bson.json_util import CANONICAL_JSON_OPTIONS
import json

import manual_ui_replay as r

SHA = "7" * 40
OWNER = "synthetic-owner"
WORKER = "b" * 64


def record(value, key="ui-key-1", *, encoding="plain_json", unknown=()):
    if encoding == "canonical_extended_json":
        value = json.loads(json_util.dumps(value, json_options=CANONICAL_JSON_OPTIONS))
    return {"source_record_key": key, "encoding": encoding,
            "unknown_types": list(unknown), "value": deepcopy(value)}


def slice_(rows, scope=None):
    return {"scope": scope or {"user_id": OWNER}, "complete": True,
            "exhausted": True, "expected_count": len(rows), "ordering": "captured",
            "documents": rows}


def fixture(collections=None):
    return {"schema_version": 1, "metadata": {
        "owner_id": OWNER, "source_sha": SHA, "capture_kind": "manual_ui_documents",
        "atomic_snapshot": False, "timezone": "Asia/Riyadh",
        "started_at": "2026-11-30T00:00:00+00:00", "completed_at": "2026-11-30T00:01:00+00:00",
        "from_date": "2026-11-23", "to_date": "2026-11-29",
    }, "collections": collections or {}}


def snapshot_fixture(documents, *, scope=None):
    def typed(value):
        return json.loads(json_util.dumps(value, json_options=CANONICAL_JSON_OPTIONS))
    value = fixture({"facts": [{"scope": typed(scope or {"user_id": OWNER}), "complete": True,
        "exhausted": True, "expected_count": len(documents), "ordering": "source_query",
        "documents": [{"source_record_key": r.hashlib.sha256(BSON.encode({"_id": row["_id"]})).hexdigest(),
                       "encoding": "canonical_extended_json", "unknown_types": [], "value": typed(row)}
                      for row in documents]}]})
    manifest = [{"collection": name, "scope": slices[0]["scope"]} for name, slices in value["collections"].items()]
    value["capture_manifest"] = manifest
    value["metadata"].update(capture_kind=r.SNAPSHOT_KIND, atomic_snapshot=True, snapshot_evidence={
        "session_mode": "snapshot", "snapshot_requested": True, "serialized_reads": True,
        "session_count": 1, "read_methods": ["find"], "command_types": {"find": 1, "endSessions": 1},
        "read_count": 1, "read_outcomes": {"succeeded": 1, "failed": 0}, "all_cursors_exhausted": True,
        "manifest_sha256": r.hashlib.sha256(r.encoded_bytes(manifest, sort_keys=True)).hexdigest(),
        "worker_sha256": WORKER, "selected_at_cluster_time": typed(Timestamp(1795996800, 1)),
        "cluster_time_consistent": True})
    return value


@contextmanager
def synthetic_socket_metadata(path):
    """No socket creation: the host sandbox does not permit new AF_UNIX sockets."""
    original = Path.stat
    def metadata(item, *, follow_symlinks=True):
        if item == path:
            return SimpleNamespace(st_mode=stat.S_IFSOCK | 0o600, st_uid=r.os.getuid())
        return original(item, follow_symlinks=follow_symlinks)
    with patch.object(Path, "stat", metadata):
        yield


def candidate_fixture():
    checkout = Path(__file__).parent.parent / "mezan-release"
    names = set(r.guard.CAPTURE_COLLECTIONS) | {
        "mezan_supplier_receiving_sessions_v1", "mezan_snapchat_accounts_v2"}
    collections = {name: [slice_([], {field: OWNER for field in r.scope_field(name)})] for name in names}
    collections["unified_orders"] = [slice_([record({
        "_id": "synthetic-one", "user_id": OWNER, "order_number": "1", "order_date": "2026-11-24",
        "order_status": "completed", "payment_method": "mada", "shipping_company": "test",
        "currency": "SAR", "original_currency": "SAR", "total_amount": 100,
        "total_amount_sar": 100, "total_product_cost": 0, "products": [],
    })])]
    source = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True).strip()
    value = fixture(collections)
    value["metadata"]["source_sha"] = source
    return checkout, source, value


class BundleTests(unittest.TestCase):
    def test_real_backend_requires_private_unix_seed_before_any_server_command(self):
        value = snapshot_fixture([])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mongo.sock"
            with synthetic_socket_metadata(path):
                db = MagicMock(spec=r.MongoDatabase)
                db.name = "private_replay_" + "a" * 32
                db.client = SimpleNamespace(_topology_settings=SimpleNamespace(seeds={("127.0.0.1", 27017)}),
                    options=SimpleNamespace(direct_connection=True, replica_set_name=None, load_balanced=False,
                                            pool_options=SimpleNamespace(_credentials=None)),
                    admin=SimpleNamespace(command=MagicMock()))
                with self.assertRaisesRegex(r.EvidenceGap, "real_evaluator_endpoint_unproved"):
                    r.Bundle(value, SHA, expected_worker_sha256=WORKER,
                        evaluation_database=db, evaluation_socket_path=path)
                db.client.admin.command.assert_not_called()

    def test_real_backend_control_seam_seeds_only_after_validation_and_verifies_bson(self):
        # A synthetic PyMongo-shaped object checks orchestration only; it is
        # not evidence of a running Mongo server or financial acceptance.
        row = {"_id": "id", "user_id": OWNER, "nested": {"z": Int64(2), "a": Binary(b"x", 0)}}
        value = snapshot_fixture([row])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mongo.sock"
            with synthetic_socket_metadata(path):
                def database():
                    db = MagicMock(spec=r.MongoDatabase)
                    db.name = "private_replay_" + "a" * 32
                    physical = r.mongomock.MongoClient().isolated
                    db.__getitem__.side_effect = lambda name: physical[name]
                    db.list_collection_names.return_value = []
                    db.client = SimpleNamespace(_topology_settings=SimpleNamespace(seeds={(str(path), None)}),
                        options=SimpleNamespace(direct_connection=True, replica_set_name=None, load_balanced=False,
                                                pool_options=SimpleNamespace(_credentials=None)),
                        address=(str(path), None), nodes={(str(path), None)},
                        admin=SimpleNamespace(command=MagicMock(return_value={"ok": 1, "version": "7.0.48", "gitVersion": "f" * 40})))
                    return db, physical
                db, physical = database()
                invalid = deepcopy(value); invalid["collections"]["facts"][0]["documents"][0]["unknown_types"] = ["nested"]
                with self.assertRaises(r.EvidenceGap):
                    r.Bundle(invalid, SHA, expected_worker_sha256=WORKER,
                        evaluation_database=db, evaluation_socket_path=path)
                self.assertEqual(physical.list_collection_names(), [])
                db.client.admin.command.assert_not_called()
                bundle = r.Bundle(value, SHA, expected_worker_sha256=WORKER,
                    evaluation_database=db, evaluation_socket_path=path)
                self.assertEqual(bundle.engine, "mongodb")
                self.assertTrue(bundle.engine_provenance["seed_bson_verified"])
                self.assertEqual(BSON.encode(bundle.read("facts", {"user_id": OWNER})[0]), BSON.encode(row))
                self.assertEqual(bundle.engine_provenance["server_version"], "7.0.48")
                occupied, _ = database(); occupied.list_collection_names.return_value = ["do_not_touch"]
                with self.assertRaisesRegex(r.EvidenceGap, "real_evaluator_database_not_empty"):
                    r.Bundle(value, SHA, expected_worker_sha256=WORKER,
                        evaluation_database=occupied, evaluation_socket_path=path)
                occupied.__getitem__.assert_not_called()

    def test_typed_snapshot_preserves_bson_values_order_and_exact_integer_scope(self):
        row = {"_id": ObjectId(), "user_id": OWNER, "order_number": Int64(9007199254740993),
               "proof": {"z": Binary(b"synthetic", 0), "a": Int64(7)},
               "amount": Decimal128("0.00"), "observed": datetime(2026, 11, 29)}
        value = snapshot_fixture([row], scope={"user_id": OWNER, "order_number": {"$in": [row["order_number"]]}})
        bundle = r.Bundle(value, SHA, expected_worker_sha256=WORKER)
        found = bundle.read("facts", {"user_id": OWNER, "order_number": row["order_number"]})
        self.assertEqual(BSON.encode(found[0]), BSON.encode(row))
        self.assertEqual(list(found[0]["proof"]), ["z", "a"])
        self.assertTrue(bundle.metadata["atomic_snapshot"])
        with self.assertRaisesRegex(r.EvidenceGap, "query_scope_not_captured"):
            bundle.read("facts", {"user_id": OWNER, "order_number": str(row["order_number"])})

    def test_snapshot_requires_the_reviewed_worker_and_complete_server_audit(self):
        valid = snapshot_fixture([])
        mutations = [
            lambda v: v["metadata"].update(atomic_snapshot=False),
            lambda v: v["metadata"]["snapshot_evidence"].update(worker_sha256="c" * 64),
            lambda v: v["metadata"]["snapshot_evidence"].update(manifest_sha256="0" * 64),
            lambda v: v["metadata"]["snapshot_evidence"].update(serialized_reads=False),
            lambda v: v["metadata"]["snapshot_evidence"].update(session_count=2),
            lambda v: v["metadata"]["snapshot_evidence"].update(read_outcomes={"succeeded": 1, "failed": 1}),
            lambda v: v["metadata"]["snapshot_evidence"].update(all_cursors_exhausted=False),
            lambda v: v["metadata"]["snapshot_evidence"].update(command_types={"find": 1, "insert": 1}),
            lambda v: v["metadata"]["snapshot_evidence"].update(selected_at_cluster_time={"$timestamp": {"t": True, "i": 1}}),
            lambda v: v["collections"]["facts"][0].update(scope={"user_id": "another-owner"}),
            lambda v: v["collections"]["facts"][0].update(exhausted=False),
            lambda v: v["collections"]["facts"][0].update(ordering="captured"),
        ]
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index):
                value = deepcopy(valid); mutate(value)
                with self.assertRaises(r.EvidenceGap):
                    r.Bundle(value, SHA, expected_worker_sha256=WORKER)
        with self.assertRaises(r.EvidenceGap):
            r.Bundle(valid, SHA)

    def test_snapshot_rejects_unknown_or_unbound_physical_types(self):
        original = snapshot_fixture([{"_id": "id", "user_id": OWNER, "amount": 1}])
        for mutation in ("unknown", "id", "plain", "noncanonical", "no_id"):
            with self.subTest(mutation=mutation):
                value = deepcopy(original)
                row = value["collections"]["facts"][0]["documents"][0]
                if mutation == "unknown": row["unknown_types"] = ["amount"]
                if mutation == "id": row["source_record_key"] = "a" * 64
                if mutation == "plain": row["encoding"] = "plain_json"
                if mutation == "noncanonical": row["value"]["amount"] = 1
                if mutation == "no_id": del row["value"]["_id"]
                with self.assertRaises(r.EvidenceGap):
                    r.Bundle(value, SHA, expected_worker_sha256=WORKER)

    def test_snapshot_manifest_scope_preserves_embedded_document_key_order(self):
        value = snapshot_fixture([], scope={"user_id": OWNER, "proof": {"z": 1, "a": 2}})
        value["collections"]["facts"][0]["scope"] = deepcopy(value["collections"]["facts"][0]["scope"])
        proof = value["collections"]["facts"][0]["scope"]["proof"]
        value["collections"]["facts"][0]["scope"]["proof"] = {"a": proof["a"], "z": proof["z"]}
        with self.assertRaisesRegex(r.EvidenceGap, "snapshot_manifest_scope_mismatch"):
            r.Bundle(value, SHA, expected_worker_sha256=WORKER)

    def test_private_loader_binds_file_bytes_and_rejects_duplicate_json_keys(self):
        value = snapshot_fixture([])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            raw = json.dumps(value, indent=2).encode()
            path.write_bytes(raw); path.chmod(0o600)
            bundle = r.load_private_bundle(path, SHA, expected_worker_sha256=WORKER,
                                           expected_file_sha256=r.hashlib.sha256(raw).hexdigest())
            self.assertEqual(bundle.input_file_sha256, r.hashlib.sha256(raw).hexdigest())
            self.assertTrue(bundle.capture_receipt_bound)
            self.assertEqual(bundle.bundle_content_sha256, r.hashlib.sha256(r.encoded_bytes(value)).hexdigest())
            with self.assertRaisesRegex(r.EvidenceGap, "bundle_capture_receipt_digest_mismatch"):
                r.load_private_bundle(path, SHA, expected_worker_sha256=WORKER, expected_file_sha256="0" * 64)
            path.write_text('{"schema_version":1,"schema_version":1}')
            with self.assertRaisesRegex(r.EvidenceGap, "bundle_duplicate_json_key"):
                r.load_private_bundle(path, SHA, expected_worker_sha256=WORKER)

    def test_candidate_comparison_aggregates_keep_partial_bank_and_its_single_detail(self):
        value = {"totals": {"total_payment_fees": None, "operating_salaries_total": 3,
                            "operating_recurring_total": 4, "product_cost_complete": True},
            "ads_v2": {"bank_commissions": {"total_fee_sar": None, "coverage": {"complete": False},
                "recognized_commissions": {"total_fee_sar": 2}}},
            "payment_breakdown": [{"key": "ad_bank_commissions", "fee_amount": 2,
                                   "sub_methods": [{"fee_amount": 2}]}]}
        result = r.comparison_aggregates(value)
        self.assertEqual(result["known_bank_fee_sar"], Decimal(2))
        self.assertIsNone(result["full_bank_fee_sar"])
        self.assertFalse(result["bank_coverage_complete"])
        self.assertEqual(result["bank_fee_groups_sar"], Decimal(2))
        self.assertEqual(result["bank_fee_details_sar"], Decimal(2))
        self.assertEqual(result["bank_fee_group_count"], 1)
        self.assertEqual(result["reason_counts"], {})
        self.assertEqual((result["operating_salaries_total"], result["operating_recurring_total"]), (3, 4))

    def test_candidate_ad_subtotals_preserve_amount_null_absence_and_provider_scope(self):
        value = {"ads_v2": {"total": None, "known_subtotal_sar": 7,
            "breakdown": {"snapchat": 90},
            "providers": {"tiktok": {"spend": None, "known_subtotal_sar": 3}}}}
        result = r.comparison_aggregates(value)
        self.assertEqual(result["known_non_snap_spend_sar"], Decimal(7))
        self.assertEqual(result["known_tiktok_spend_sar"], Decimal(3))
        self.assertTrue(result["known_tiktok_spend_field_present"])
        for amount in (None, 0):
            value["ads_v2"]["providers"]["tiktok"]["known_subtotal_sar"] = amount
            result = r.comparison_aggregates(value)
            self.assertEqual(result["known_tiktok_spend_sar"], None if amount is None else Decimal(0))
            self.assertTrue(result["known_tiktok_spend_field_present"])
        del value["ads_v2"]["providers"]["tiktok"]["known_subtotal_sar"]
        result = r.comparison_aggregates(value)
        self.assertIsNone(result["known_tiktok_spend_sar"])
        self.assertFalse(result["known_tiktok_spend_field_present"])
        self.assertEqual(result["reason_counts"], {})

    def test_invalid_candidate_ad_subtotals_are_not_coerced_to_zero(self):
        for amount in (True, float("inf")):
            with self.subTest(amount=amount):
                result = r.comparison_aggregates({"ads_v2": {"known_subtotal_sar": amount,
                    "providers": {"tiktok": {"known_subtotal_sar": amount}}}})
                self.assertIsNone(result["known_non_snap_spend_sar"])
                self.assertIsNone(result["known_tiktok_spend_sar"])
                self.assertTrue(result["known_tiktok_spend_field_present"])
                self.assertEqual(result["reason_counts"], {"candidate_aggregate_number_invalid": 2})

    def test_independent_cost_seam_preserves_amounts_and_sticky_missing_scope(self):
        from independent_final_net import compute_cost_components
        orders = [{"user_id": OWNER, "order_number": "synthetic-order", "order_status": "completed",
                   "currency": "SAR", "original_total_amount": "100.00", "total_amount": "100.00",
                   "shipping_company": "carrier", "shipping_cost": "0",
                   "products": [{"product_id": "product-1", "quantity": 2}]}]
        settings = {"shipping_companies": [{"name": "carrier", "cost_per_order": "3",
                                            "vat_percent": "15"}]}
        collections = {name: [slice_([], {field: OWNER for field in r.scope_field(name)})]
                       for name in r.guard.CAPTURE_COLLECTIONS}
        collections["mezan_products_v2"] = [slice_([record({
            "user_id": OWNER, "id": "catalog-1", "salla_product_id": "product-1"})])]
        collections["mezan_product_cost_profiles_v2"] = [slice_([record({
            "user_id": OWNER, "id": "profile-1", "salla_product_id": "product-1", "base_cost": "12"})])]
        for missing in (False, True):
            with self.subTest(missing_salary_scope=missing):
                captured = deepcopy(collections)
                if missing:
                    del captured["mezan_employee_salary_contracts_v2"]
                bundle = r.Bundle(fixture(captured), SHA)
                result = compute_cost_components(OWNER, "2026-11-23", "2026-11-29",
                                                 orders, settings, bundle.independent_read)
                self.assertEqual(result["product_cost"]["amount"], Decimal("24.00"))
                self.assertEqual(result["shipping_cost"]["amount"], Decimal("3.45"))
                self.assertEqual(result["recurring_cost"]["amount"], Decimal("0.00"))
                self.assertEqual(result["complete"], not missing)
                if missing:
                    self.assertIsNone(result["salary_cost"]["amount"])
                    self.assertEqual(bundle.gaps, {"collection_not_captured": 1})
                    with self.assertRaisesRegex(r.EvidenceGap, "replay_has_unresolved_evidence"):
                        bundle.assert_complete()
                else:
                    self.assertEqual(result["salary_cost"]["amount"], Decimal("0.00"))
                    self.assertEqual(result["operating_cost"]["amount"], Decimal("0.00"))
                    bundle.assert_complete()

    def test_unknown_ui_id_is_usable_only_when_explicitly_excluded(self):
        value = fixture({"policies": [slice_([record({"user_id": OWNER, "rate": "2.30"})])]})
        bundle = r.Bundle(value, SHA)
        self.assertEqual(bundle.read("policies", {"user_id": OWNER}, {"_id": 0}),
                         [{"user_id": OWNER, "rate": "2.30"}])
        with self.assertRaisesRegex(r.EvidenceGap, "returned_field_type_unknown"):
            bundle.read("policies", {"user_id": OWNER})

    def test_unknown_ui_id_cannot_be_promoted_to_filter_identity(self):
        bundle = r.Bundle(fixture({"policies": [slice_([record({"user_id": OWNER})])]}), SHA)
        with self.assertRaisesRegex(r.EvidenceGap, "query_field_type_unknown"):
            bundle.read("policies", {"user_id": OWNER, "_id": "ui-key-1"}, {"_id": 0})

    def test_unknown_decimal_type_is_not_made_zero_or_string(self):
        bundle = r.Bundle(fixture({"fees": [slice_([record(
            {"user_id": OWNER, "amount": "0.00"}, unknown=["amount"])])]}), SHA)
        with self.assertRaisesRegex(r.EvidenceGap, "returned_field_type_unknown"):
            bundle.independent_read("fees", {"user_id": OWNER})

    def test_unknown_array_element_type_cannot_escape_through_projection_or_query(self):
        value = fixture({"facts": [slice_([record({"user_id": OWNER,
            "items": [{"amount": "0.00"}]}, unknown=["items.0.amount"])])]})
        for operation in ("projection", "query"):
            with self.subTest(operation=operation):
                bundle = r.Bundle(value, SHA)
                if operation == "projection":
                    with self.assertRaisesRegex(r.EvidenceGap, "returned_field_type_unknown"):
                        bundle.read("facts", {"user_id": OWNER}, {"_id": 0, "items.amount": 1})
                else:
                    with self.assertRaisesRegex(r.EvidenceGap, "query_field_type_unknown"):
                        bundle.read("facts", {"user_id": OWNER, "items.amount": "0.00"},
                                    {"_id": 0, "items": 0})

    def test_indexed_exclusions_cannot_claim_unknown_array_or_numeric_object_values_were_removed(self):
        for nested, unknown, excluded in (
            ({"items": [{"amount": "0.00"}]}, "items.0.amount", "items.0.amount"),
            ({"data": {"123": {"amount": "0.00"}}}, "data.123.amount", "data.amount"),
        ):
            with self.subTest(path=unknown):
                bundle = r.Bundle(fixture({"facts": [slice_([record(
                    {"user_id": OWNER, **nested}, unknown=[unknown])])]}), SHA)
                with self.assertRaisesRegex(r.EvidenceGap, "returned_field_type_unknown"):
                    bundle.read("facts", {"user_id": OWNER}, {"_id": 0, excluded: 0})
                # Removing the entire raw ancestor does safely omit it.
                self.assertEqual(bundle.read("facts", {"user_id": OWNER},
                                            {"_id": 0, unknown.split(".")[0]: 0}),
                                 [{"user_id": OWNER}])

    def test_complete_empty_is_distinct_from_uncaptured(self):
        bundle = r.Bundle(fixture({"fees": [slice_([])]}), SHA)
        self.assertEqual(bundle.read("fees", {"user_id": OWNER}), [])
        with self.assertRaisesRegex(r.EvidenceGap, "collection_not_captured"):
            bundle.read("unread_fees", {"user_id": OWNER})
        with self.assertRaisesRegex(r.EvidenceGap, "replay_has_unresolved_evidence"):
            bundle.assert_complete()

    def test_owner_scope_covers_refinements_but_week_slice_does_not_cover_all_owner(self):
        scope = {"user_id": OWNER, "date": {"$gte": "2026-11-23", "$lte": "2026-11-29"}}
        row = {"_id": "one", "user_id": OWNER, "date": "2026-11-24", "value": 10}
        bundle = r.Bundle(fixture({"facts": [slice_([record(row)], scope)]}), SHA)
        self.assertEqual(bundle.read("facts", {**scope, "value": {"$gt": 5}}), [row])
        with self.assertRaisesRegex(r.EvidenceGap, "query_scope_not_captured"):
            bundle.read("facts", {"user_id": OWNER})

    def test_field_names_alone_cannot_replace_exact_predicate_evidence(self):
        scope = {"user_id": OWNER, "provider": "tiktok_ads"}
        bundle = r.Bundle(fixture({"accounts": [slice_([], scope)]}), SHA)
        with self.assertRaisesRegex(r.EvidenceGap, "query_scope_not_captured"):
            bundle.read("accounts", {"user_id": OWNER, "provider": "google_ads"})

    def test_only_typed_equality_and_in_subset_scopes_are_admitted(self):
        scope = {"user_id": OWNER, "account": {"$in": ["one", "two", 1]}}
        rows = [record({"_id": "1", "user_id": OWNER, "account": "one"})]
        bundle = r.Bundle(fixture({"facts": [slice_(rows, scope)]}), SHA)
        self.assertEqual(len(bundle.read("facts", {"user_id": OWNER, "account": "one"})), 1)
        self.assertEqual(len(bundle.read("facts", {"user_id": OWNER, "account": {"$in": ["one", "two"]}})), 1)
        for value in (True, "1", {"$in": ["one", "three"]}, {"$ne": "three"}):
            with self.subTest(value=value), self.assertRaisesRegex(r.EvidenceGap, "query_scope_not_captured"):
                bundle.read("facts", {"user_id": OWNER, "account": value})
        self.assertFalse(r.scope_covers({"date": {"$gte": "2026-11-23"}},
                                       {"date": {"$gte": "2026-11-24"}}))
        self.assertTrue(r.scope_covers({"date": {"$gte": "2026-11-23"}},
                                      {"date": {"$gte": "2026-11-23", "$lte": "2026-11-29"}}))
        self.assertFalse(r.scope_covers({"date": {"$gte": 1}}, {"date": {"$gte": "1", "$lte": 5}}))
        self.assertFalse(r.scope_covers({"provider": {"$in": ["one", "two"]}},
                                       {"$or": [{"provider": "one"}, {"provider": "two"}]}))

    def test_embedded_document_order_is_not_erased_from_scope_identity(self):
        captured = {"z": 1, "a": 2}
        reordered = {"a": 2, "z": 1}
        self.assertTrue(r.scope_covers({"proof": captured}, {"proof": deepcopy(captured)}))
        self.assertFalse(r.scope_covers({"proof": captured}, {"proof": reordered}))
        self.assertFalse(r.scope_covers({"proof": {"$in": [captured]}},
                                       {"proof": {"$in": [reordered]}}))
        self.assertNotEqual(r.canonical(captured), r.canonical(reordered))

    def test_extended_json_preserves_identity_decimal_and_date(self):
        oid = ObjectId("00112233445566778899aabb")
        row = {"_id": oid, "user_id": OWNER, "amount": Decimal128("9007199254740993.01"),
               "at": datetime(2026, 11, 24, 1, 2, 3, tzinfo=timezone.utc)}
        bundle = r.Bundle(fixture({"facts": [slice_([record(row, encoding="canonical_extended_json")])]}), SHA)
        result = bundle.read("facts", {"user_id": OWNER, "_id": oid})[0]
        self.assertIsInstance(result["_id"], ObjectId)
        self.assertIsInstance(result["amount"], Decimal128)
        self.assertEqual(str(result["amount"]), "9007199254740993.01")
        self.assertIsInstance(result["at"], datetime)
        self.assertEqual(result["at"].replace(tzinfo=timezone.utc), row["at"])

    def test_financial_customer_keys_and_proofs_are_not_scrubbed(self):
        row = {"_id": "one", "user_id": OWNER, "customer_options": [{"value": "5000000000"}],
               "proof_hash": "a" * 64, "customer_returns": [{"amount": "12.00"}]}
        bundle = r.Bundle(fixture({"facts": [slice_([record(row)])]}), SHA)
        self.assertEqual(bundle.read("facts", {"user_id": OWNER})[0], row)

    def test_capture_mutation_does_not_change_loaded_documents(self):
        value = fixture({"facts": [slice_([record({"_id": "one", "user_id": OWNER, "amount": 10})])]})
        bundle = r.Bundle(value, SHA)
        value["collections"]["facts"][0]["documents"][0]["value"]["amount"] = 999
        result = bundle.read("facts", {"user_id": OWNER})
        result[0]["amount"] = 888
        self.assertEqual(bundle.read("facts", {"user_id": OWNER})[0]["amount"], 10)

    def test_incomplete_count_pagination_owner_and_snapshot_claims_fail_closed(self):
        base = fixture({"facts": [slice_([record({"_id": "one", "user_id": OWNER})])]})
        for defect in ("count", "exhausted", "complete", "snapshot", "owner", "duplicate", "identity"):
            with self.subTest(defect=defect):
                value = deepcopy(base); item = value["collections"]["facts"][0]
                if defect == "count": item["expected_count"] += 1
                elif defect == "exhausted": item["exhausted"] = False
                elif defect == "complete": item["complete"] = False
                elif defect == "snapshot": value["metadata"]["atomic_snapshot"] = True
                elif defect == "owner": item["documents"][0]["value"]["user_id"] = "foreign"
                elif defect == "duplicate": item["documents"].append(deepcopy(item["documents"][0])); item["expected_count"] += 1
                else: del item["documents"][0]["source_record_key"]
                with self.assertRaises(r.EvidenceGap): r.Bundle(value, SHA)


class ReplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_bounded_query_reports_matching_rows_omitted_without_relabeling_them_absent(self):
        rows = [record({"_id": str(i), "user_id": OWNER, "amount": i}, str(i)) for i in range(3)]
        for count in (1, 3):
            with self.subTest(count=count):
                bundle = r.Bundle(fixture({"facts": [slice_(rows)]}), SHA)
                async def calculator(db):
                    values = await db.facts.find({"user_id": OWNER}).limit(count).to_list(count)
                    return {"totals": {"total_orders": len(values)}}
                result = await r.replay(bundle, calculator=calculator)
                self.assertTrue(result["candidate_execution_complete"])
                self.assertEqual(result["query_limit_review_required"], count < 3)
                evaluation = result["query_evaluations"][0]
                self.assertEqual(evaluation["matched_count"], 3)
                self.assertEqual(evaluation["matching_rows_omitted"], 3 - count)
                self.assertTrue(evaluation["cursor_exhausted"])

    async def test_network_guard_allows_only_the_exact_configured_unix_socket(self):
        bundle = r.Bundle(fixture(), SHA)
        bundle._network_socket_path = "/synthetic/private/mongo.sock"
        for name in ("connect", "connect_ex"):
            with patch.object(socket.socket, name, return_value=0) as underlying:
                with r.no_network(bundle):
                    local = SimpleNamespace(family=socket.AF_UNIX)
                    self.assertEqual(getattr(socket.socket, name)(local, bundle._network_socket_path), 0)
                    with self.assertRaises(r.EvidenceGap):
                        getattr(socket.socket, name)(local, "/synthetic/unapproved.sock")
                    with self.assertRaises(r.EvidenceGap):
                        getattr(socket.socket, name)(SimpleNamespace(family=socket.AF_INET), ("127.0.0.1", 27017))
                underlying.assert_called_once()

    async def test_typed_capture_does_not_upgrade_synthetic_engine_or_financial_acceptance(self):
        value = snapshot_fixture([{"_id": "id", "user_id": OWNER, "amount": 1}])
        bundle = r.Bundle(value, SHA, expected_worker_sha256=WORKER)
        async def calculator(db):
            row = await db.facts.find_one({"user_id": OWNER})
            return {"totals": {"total_sales": row["amount"]}}
        result = await r.replay(bundle, calculator=calculator)
        self.assertTrue(result["candidate_execution_complete"])
        self.assertTrue(result["atomic_snapshot"])
        self.assertEqual(result["bundle_content_sha256"], bundle.bundle_content_sha256)
        self.assertEqual(result["engine"], "mongomock")
        self.assertFalse(result["independent_acceptance"])
        self.assertFalse(result["production_equivalence_verified"])

    async def test_read_only_query_projection_count_distinct_and_aggregation(self):
        rows = [record({"_id": str(index), "user_id": OWNER, "kind": kind, "amount": amount}, str(index))
                for index, kind, amount in ((1, "fee", 10), (2, "fee", 15), (3, "other", 99))]
        bundle = r.Bundle(fixture({"facts": [slice_(rows)]}), SHA)
        async def calculator(db):
            query = {"user_id": OWNER, "kind": "fee"}
            self.assertEqual(await db.facts.count_documents(query), 2)
            self.assertEqual(set(await db.facts.distinct("amount", query)), {10, 15})
            values = await db.facts.find(query, {"_id": 0, "amount": 1}).sort("amount", -1).to_list(None)
            self.assertEqual(values, [{"amount": 15}, {"amount": 10}])
            grouped = await db.facts.aggregate([
                {"$match": query}, {"$group": {"_id": None, "total": {"$sum": "$amount"}}}
            ]).to_list(None)
            self.assertEqual(grouped, [{"total": 25, "_id": None}])
            return {"totals": {"total_payment_fees": grouped[0]["total"]}}
        result = await r.replay(bundle, calculator=calculator)
        self.assertTrue(result["candidate_execution_complete"])
        self.assertEqual(result["candidate"]["totals"]["total_payment_fees"], 25)
        self.assertFalse(result["independent_acceptance"])

    async def test_caught_missing_collection_remains_fatal(self):
        bundle = r.Bundle(fixture(), SHA)
        async def calculator(db):
            try:
                await db.settings.find_one({"user_id": OWNER})
            except Exception:
                return {"totals": {"total_payment_fees": 0}}
        result = await r.replay(bundle, calculator=calculator)
        self.assertFalse(result["candidate_execution_complete"])
        self.assertEqual(result["gap_counts"], {"collection_not_captured": 1})
        self.assertFalse(result["independent_acceptance"])

    async def test_write_attempt_is_fatal_even_when_caught(self):
        bundle = r.Bundle(fixture({"fees": [slice_([])]}), SHA)
        async def calculator(db):
            try:
                await db.fees.insert_one({"user_id": OWNER, "amount": 100})
            except Exception:
                return {"totals": {"total_payment_fees": 0}}
        result = await r.replay(bundle, calculator=calculator)
        self.assertFalse(result["candidate_execution_complete"])
        self.assertEqual(result["writes_blocked"], 1)
        self.assertEqual(bundle.read("fees", {"user_id": OWNER}), [])

    async def test_network_attempt_is_fatal_even_when_caught(self):
        bundle = r.Bundle(fixture(), SHA)
        async def calculator(db):
            try:
                socket.getaddrinfo("never-contact.invalid", 443)
            except Exception:
                pass
            return {"totals": {}}
        result = await r.replay(bundle, calculator=calculator)
        self.assertFalse(result["candidate_execution_complete"])
        self.assertEqual(result["gap_counts"], {"network_attempt_blocked": 1})

    async def test_udp_and_existing_socket_sends_are_blocked_without_sending_packets(self):
        for method, args in (("send", (b"x",)), ("sendall", (b"x",)),
                             ("sendto", (b"x", ("127.0.0.1", 9))),
                             ("sendmsg", ([b"x"],)), ("sendfile", (None,))):
            if not hasattr(socket.socket, method):
                continue
            with self.subTest(method=method):
                bundle = r.Bundle(fixture(), SHA)
                async def calculator(db):
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                        try:
                            getattr(sock, method)(*args)
                        except Exception:
                            pass
                    return {"totals": {}}
                # Even if the deny wrapper regresses, the test cannot emit an
                # actual packet: the original primitive is a local mock.
                with patch.object(socket.socket, method) as underlying:
                    result = await r.replay(bundle, calculator=calculator)
                    underlying.assert_not_called()
                self.assertFalse(result["candidate_execution_complete"])
                self.assertEqual(result["gap_counts"], {"network_attempt_blocked": 1})

    async def test_unsupported_aggregation_cannot_be_a_known_zero(self):
        bundle = r.Bundle(fixture({"fees": [slice_([])]}), SHA)
        async def calculator(db):
            try:
                await db.fees.aggregate([{"$match": {"user_id": OWNER}}, {"$unsupported": {}}]).to_list(None)
            except Exception:
                return {"totals": {"total_payment_fees": 0}}
        result = await r.replay(bundle, calculator=calculator)
        self.assertFalse(result["candidate_execution_complete"])
        self.assertTrue(result["blocked_operations"])

    async def test_sorting_unknown_physical_id_is_rejected(self):
        bundle = r.Bundle(fixture({"fees": [slice_([record({"user_id": OWNER, "amount": 1})])]}), SHA)
        async def calculator(db):
            return await db.fees.find({"user_id": OWNER}, {"_id": 0}).sort("_id", 1).to_list(None)
        result = await r.replay(bundle, calculator=calculator)
        self.assertFalse(result["candidate_execution_complete"])
        self.assertEqual(result["gap_counts"], {"sort_field_type_unknown": 1})

    async def test_sorting_unknown_array_value_is_rejected_even_when_projected_out(self):
        bundle = r.Bundle(fixture({"facts": [slice_([record({"_id": "one", "user_id": OWNER,
            "items": [{"amount": "0.00"}]}, unknown=["items.0.amount"])])]}), SHA)
        async def calculator(db):
            return await db.facts.find({"user_id": OWNER}, {"items": 0}).sort("items.amount", 1).to_list(None)
        result = await r.replay(bundle, calculator=calculator)
        self.assertFalse(result["candidate_execution_complete"])
        self.assertEqual(result["gap_counts"], {"sort_field_type_unknown": 1})

    async def test_real_candidate_executes_against_explicit_synthetic_complete_sources(self):
        checkout, source, value = candidate_fixture()
        sys.path.insert(0, str(checkout / "backend"))
        bundle = r.Bundle(value, source)
        before = bundle.read("unified_orders", {"user_id": OWNER})
        result = await r.replay(bundle)
        self.assertTrue(result["candidate_execution_complete"],
                        {key: result[key] for key in ("error_type", "gap_counts", "read_error_types", "blocked_operations")}
                        | {"uncaptured": sorted({request["collection"] for request in bundle.requests
                                                  if request["collection"] not in value["collections"]})})
        self.assertEqual(result["candidate"]["totals"]["total_orders"], 1)
        self.assertEqual(result["candidate"]["totals"]["total_sales"], 100)
        self.assertEqual(bundle.read("unified_orders", {"user_id": OWNER}), before)
        self.assertFalse(result["atomic_snapshot"])
        self.assertFalse(result["independent_acceptance"])
        self.assertFalse(result["production_equivalence_verified"])

    async def test_auth_consumer_can_discard_unknown_id_without_reconstructing_it(self):
        checkout, source, value = candidate_fixture()
        sys.path.insert(0, str(checkout / "backend"))
        value["collections"]["settings"] = [slice_([record({
            "user_id": OWNER, "payment_methods": [], "shipping_companies": []})])]
        bundle = r.Bundle(value, source)
        result = await r.replay(bundle)
        self.assertTrue(result["candidate_execution_complete"], result["gap_counts"])
        self.assertTrue(result["field_elisions"])
        self.assertTrue(all(item["consumer"] == "auth.ensure_user_settings"
                            for item in result["field_elisions"]))
        self.assertTrue(any(item["collection"] == "settings" and item["projection"] is None
                            for item in result["read_audit"]))
        with self.assertRaisesRegex(r.EvidenceGap, "returned_field_type_unknown"):
            bundle.read("settings", {"user_id": OWNER})

    async def test_unrelated_settings_consumer_cannot_use_auth_id_elision(self):
        bundle = r.Bundle(fixture({"settings": [slice_([record({"user_id": OWNER})])]}), SHA)
        bundle._active_candidate_root = Path(__file__).parent.parent / "mezan-release"
        async def calculator(db):
            return await db.settings.find_one({"user_id": OWNER})
        result = await r.replay(bundle, calculator=calculator)
        self.assertFalse(result["candidate_execution_complete"])
        self.assertEqual(result["gap_counts"], {"returned_field_type_unknown": 1})
        self.assertEqual(result["field_elisions"], [])

    async def test_changed_auth_consumer_contract_does_not_elide_unknown_id(self):
        checkout, source, value = candidate_fixture()
        sys.path.insert(0, str(checkout / "backend"))
        value["collections"]["settings"] = [slice_([record({"user_id": OWNER})])]
        with patch.object(r, "AUTH_SETTINGS_CONSUMER_AST", "0" * 64):
            result = await r.replay(r.Bundle(value, source))
        self.assertFalse(result["candidate_execution_complete"])
        self.assertTrue(result["gap_counts"].get("returned_field_type_unknown"))
        self.assertEqual(result["field_elisions"], [])

    async def test_candidate_cannot_report_an_unrelated_input_source_sha(self):
        checkout = Path(__file__).parent.parent / "mezan-release"
        sys.path.insert(0, str(checkout / "backend"))
        result = await r.replay(r.Bundle(fixture(), SHA))
        self.assertFalse(result["candidate_execution_complete"])
        self.assertEqual(result["gap_counts"], {"candidate_source_identity_mismatch": 1})
        self.assertEqual(result["requests"], [])


class CliTests(unittest.TestCase):
    def test_real_candidate_cli_writes_private_output_without_financial_stdout(self):
        checkout, source, value = candidate_fixture()
        with tempfile.TemporaryDirectory(prefix="synthetic-ui-replay-") as directory:
            root = Path(directory)
            input_path = root / "bundle.json"
            input_path.write_text(json.dumps(value))
            input_path.chmod(0o600)
            output = root / "result"
            output.mkdir(mode=0o700)
            completed = subprocess.run([
                sys.executable, "-B", str(Path(r.__file__)), str(input_path),
                "--checkout", str(checkout), "--expected-source", source,
                "--output-dir", str(output),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            public = json.loads(completed.stdout)
            self.assertEqual(completed.stderr, "")
            self.assertTrue(public["candidate_execution_complete"])
            self.assertFalse(public["independent_acceptance"])
            self.assertFalse(public["production_equivalence_verified"])
            self.assertFalse(public["atomic_snapshot"])
            self.assertNotIn(OWNER, completed.stdout)
            self.assertNotIn("total_sales", completed.stdout)
            self.assertNotIn("candidate", public)
            result_path = output / "reconciliation.json"
            self.assertEqual(stat.S_IMODE(result_path.stat().st_mode), 0o600)
            private = json.loads(result_path.read_text())
            self.assertEqual(private["candidate"]["totals"]["total_sales"], 100)
            self.assertEqual(private["source_sha"], source)
            # A repeat cannot silently replace the earlier private evidence.
            again = subprocess.run(completed.args, capture_output=True, text=True, timeout=60)
            self.assertEqual(again.returncode, 2)
            self.assertEqual(json.loads(again.stdout)["error_type"], "FileExistsError")


if __name__ == "__main__":
    unittest.main()
