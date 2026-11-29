"""Synthetic-only replay boundary tests. No external clients or merchant data."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from bson import Decimal128, ObjectId, json_util
from bson.json_util import CANONICAL_JSON_OPTIONS
import json

import manual_ui_replay as r

SHA = "7" * 40
OWNER = "synthetic-owner"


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
