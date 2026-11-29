"""Synthetic UI pagination/provenance tests; no real merchant documents."""
from copy import deepcopy
import hashlib
import json
import unittest

from bson import ObjectId

import manual_ui_capture as c
import manual_ui_replay as r

OWNER = "synthetic-owner"
SHA = "b" * 40


def note(**extra):
    return {"source_sha": SHA, "json_native_except_unknown": True,
            "source_contract": "synthetic-reviewed-json-contract", "unknown_types": [], **extra}


def page(number, first, last, rows, total=4, pages=2, collection="unified_orders"):
    documents = []
    for key, day in rows:
        if day <= "2026-11-29":
            value = {"user_id": OWNER, "order_date": day, "order_number": key,
                     "large_integer": 9007199254740993, "customer_options": [{"value": "5000000000"}]}
            documents.append({"ui_doc_id": key, "raw_json": json.dumps(value)})
    return {"collection": collection, "page": number, "captured_at": f"2026-11-30T01:0{number}:00Z",
            "server_query": {"user_id": OWNER, "order_date": {"$gte": "2026-11-23"}},
            "client_week_end": "2026-11-29", "page_rows": [{"ui_doc_id": key, "order_date": day} for key, day in rows],
            "footer": f"{first}-{last} of {total} documents | Page {number} of {pages}", "documents": documents}


def capture():
    return {"metadata": {"owner_id": OWNER, "source_sha": SHA, "timezone": "Asia/Riyadh",
                         "from_date": "2026-11-23", "to_date": "2026-11-29"},
            "pages": [page(1, 1, 2, [("future", "2026-11-30"), ("a", "2026-11-29")]),
                      page(2, 3, 4, [("b", "2026-11-24"), ("c", "2026-11-23")])],
            "type_provenance": {"unified_orders": note()}, "type_proofs": []}


class CaptureTests(unittest.TestCase):
    def test_complete_pages_prove_only_retained_week_and_preserve_raw_numbers(self):
        value = c.convert_capture(capture(), SHA)
        summary = value["metadata"]["capture_summary"]["unified_orders"]
        self.assertEqual((summary["observed_server_rows"], summary["retained_rows"], summary["proved_after_week_rows"]), (4, 3, 1))
        self.assertFalse(value["metadata"]["atomic_snapshot"])
        bundle = r.Bundle(value, SHA)
        query = {"user_id": OWNER, "order_date": {"$gte": "2026-11-23", "$lte": "2026-11-29"}}
        rows = bundle.independent_read("unified_orders", query)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["large_integer"], 9007199254740993)
        self.assertEqual(rows[0]["customer_options"], [{"value": "5000000000"}])
        with self.assertRaisesRegex(r.EvidenceGap, "query_scope_not_captured"):
            bundle.independent_read("unified_orders", capture()["pages"][0]["server_query"])
        raw = capture()["pages"][0]["documents"][0]["raw_json"]
        self.assertEqual(value["collections"]["unified_orders"][0]["documents"][0]["clipboard_sha256"],
                         hashlib.sha256(raw.encode()).hexdigest())

    def test_page_holes_duplicates_changing_totals_and_query_fail(self):
        for defect in ("missing", "duplicate", "total", "range", "query", "footer_page"):
            with self.subTest(defect=defect):
                value = capture()
                if defect == "missing": value["pages"].pop()
                elif defect == "duplicate": value["pages"][1]["page_rows"][0]["ui_doc_id"] = "a"
                elif defect == "total": value["pages"][1]["footer"] = "3-4 of 5 documents Page 2 of 2"
                elif defect == "range": value["pages"][1]["footer"] = "4-4 of 4 documents Page 2 of 2"
                elif defect == "query": value["pages"][1]["server_query"]["user_id"] = "foreign"
                else: value["pages"][1]["footer"] = "3-4 of 4 documents Page 1 of 2"
                with self.assertRaises(c.CaptureGap): c.convert_capture(value, SHA)

    def test_missing_extra_or_inconsistent_week_document_fails(self):
        for defect in ("missing", "duplicate_copy", "extra", "date", "owner", "future_date_missing"):
            with self.subTest(defect=defect):
                value = capture(); first = value["pages"][0]
                if defect == "missing": first["documents"] = []
                elif defect == "duplicate_copy": first["documents"].append(deepcopy(first["documents"][0]))
                elif defect == "extra": first["documents"].append({"ui_doc_id": "outside", "raw_json": "{}"})
                elif defect == "future_date_missing": del first["page_rows"][0]["order_date"]
                else:
                    doc = json.loads(first["documents"][0]["raw_json"])
                    doc["order_date" if defect == "date" else "user_id"] = "2026-11-28" if defect == "date" else "foreign"
                    first["documents"][0]["raw_json"] = json.dumps(doc)
                with self.assertRaises(c.CaptureGap): c.convert_capture(value, SHA)

    def test_json_duplicate_keys_nonfinite_and_unattested_types_fail(self):
        for defect in ("duplicate", "nan", "overflow", "types", "source", "timezone"):
            with self.subTest(defect=defect):
                value = capture()
                if defect == "duplicate": value["pages"][0]["documents"][0]["raw_json"] = '{"user_id":"one","user_id":"two"}'
                elif defect == "nan": value["pages"][0]["documents"][0]["raw_json"] = '{"amount":NaN}'
                elif defect == "overflow": value["pages"][0]["documents"][0]["raw_json"] = '{"amount":1e999}'
                elif defect == "types": value["type_provenance"] = {}
                else: value["metadata"][defect if defect == "timezone" else "source_sha"] = "bad"
                with self.assertRaises(c.CaptureGap): c.convert_capture(value, SHA)

    def test_raw_identity_and_recorded_order_number_must_agree_with_table(self):
        for defect in ("string_id", "objectid", "order_number"):
            with self.subTest(defect=defect):
                value = capture(); page1 = value["pages"][0]
                row = json.loads(page1["documents"][0]["raw_json"])
                if defect == "order_number":
                    page1["page_rows"][1]["order_number"] = "different"
                else:
                    row["_id"] = "different" if defect == "string_id" else {"$oid": "00112233445566778899aabb"}
                    page1["documents"][0]["raw_json"] = json.dumps(row)
                with self.assertRaises(c.CaptureGap): c.convert_capture(value, SHA)

    def test_actual_single_page_shape_uses_observed_count_without_inventing_footer(self):
        value = capture(); value["pages"] = []
        scope = {"user_id": OWNER, "date": {"$gte": "2026-11-23"}}
        value["captures"] = [{"collection": "daily_costs", "capture_kind": "manual_ui",
            "captured_at": "2026-11-30T02:00:00Z", "scope": scope, "expected_count": 2,
            "ui_page_complete": True, "original_id_type_unproven": True,
            "documents": [{"ui_doc_id": day, "raw_json": json.dumps({"user_id": OWNER, "date": day,
                "amount": 10}), "omitted_secret_paths": []} for day in ("2026-11-29", "2026-11-30")]}]
        value["type_provenance"] = {"daily_costs": note()}
        output = c.convert_capture(value, SHA)
        self.assertEqual(output["metadata"]["capture_summary"]["daily_costs"]["pagination_evidence"],
                         "observed_single_page_count")
        bundle = r.Bundle(output, SHA)
        self.assertEqual(len(bundle.independent_read("daily_costs", {"user_id": OWNER,
            "date": {"$gte": "2026-11-23", "$lte": "2026-11-29"}})), 1)
        value["captures"][0]["expected_count"] = 3
        with self.assertRaisesRegex(c.CaptureGap, "single_page_capture_completion_unproved"):
            c.convert_capture(value, SHA)

    def test_removed_secret_path_never_becomes_proved_absence_for_a_full_read(self):
        value = capture(); value["pages"] = []
        value["captures"] = [{"collection": "accounts", "capture_kind": "manual_ui",
            "captured_at": "2026-11-30T02:00:00Z", "scope": {"user_id": OWNER}, "expected_count": 1,
            "ui_page_complete": True, "original_id_type_unproven": True,
            "documents": [{"ui_doc_id": "one", "raw_json": json.dumps({"user_id": OWNER}),
                           "omitted_secret_paths": ["credentials"]}]}]
        value["type_provenance"] = {"accounts": note()}
        bundle = r.Bundle(c.convert_capture(value, SHA), SHA)
        with self.assertRaisesRegex(r.EvidenceGap, "returned_field_type_unknown"):
            bundle.independent_read("accounts", {"user_id": OWNER})
        self.assertEqual(bundle.read("accounts", {"user_id": OWNER}, {"_id": 0, "credentials": 0}),
                         [{"user_id": OWNER}])

    def test_policy_id_requires_exact_source_hash_match(self):
        value = capture()
        doc = {"user_id": OWNER, "provider": "salla", "currency": "SAR", "policies": []}
        key = hashlib.sha256(json.dumps((OWNER, "salla", "SAR")).encode()).hexdigest()
        value["pages"] = [{"collection": "mz2_provider_fee_policies_v2", "page": 1,
            "captured_at": "2026-11-30T01:00:00Z", "server_query": {"user_id": OWNER},
            "page_rows": [{"ui_doc_id": key}], "footer": "1-1 of 1 documents Page1of1",
            "documents": [{"ui_doc_id": key, "raw_json": json.dumps(doc)}]}]
        value["type_provenance"] = {"mz2_provider_fee_policies_v2": note(restore_policy_id=True)}
        output = c.convert_capture(value, SHA)
        bundle = r.Bundle(output, SHA)
        self.assertEqual(bundle.read("mz2_provider_fee_policies_v2", {"user_id": OWNER, "_id": key})[0]["_id"], key)
        value["pages"][0]["page_rows"][0]["ui_doc_id"] = "f" * 64
        value["pages"][0]["documents"][0]["ui_doc_id"] = "f" * 64
        with self.assertRaisesRegex(c.CaptureGap, "policy_bucket_identity_mismatch"):
            c.convert_capture(value, SHA)

    def test_observed_type_query_can_restore_id_but_hex_alone_cannot(self):
        value = capture()
        key = "00112233445566778899aabb"
        value["pages"] = [{"collection": "settings", "page": 1, "captured_at": "2026-11-30T01:00:00Z",
            "server_query": {"user_id": OWNER}, "page_rows": [{"ui_doc_id": key}],
            "footer": "1-1 of 1 documents Page1of1",
            "documents": [{"ui_doc_id": key, "raw_json": json.dumps({"user_id": OWNER})}]}]
        value["type_provenance"] = {"settings": note()}
        bundle = r.Bundle(c.convert_capture(value, SHA), SHA)
        with self.assertRaisesRegex(r.EvidenceGap, "returned_field_type_unknown"):
            bundle.read("settings", {"user_id": OWNER})
        value["type_proofs"] = [{"collection": "settings", "field": "_id", "bson_type": "objectId",
            "query": {"user_id": OWNER, "_id": {"$type": "objectId"}}, "ui_doc_ids": [key],
            "observed_count": 1, "exhausted": True, "captured_at": "2026-11-30T01:01:00Z"}]
        bundle = r.Bundle(c.convert_capture(value, SHA), SHA)
        self.assertIsInstance(bundle.read("settings", {"user_id": OWNER})[0]["_id"], ObjectId)
        value["type_proofs"][0]["observed_count"] = 2
        with self.assertRaisesRegex(c.CaptureGap, "type_proof_scope_incomplete"):
            c.convert_capture(value, SHA)

    def test_successfully_observed_empty_page_is_a_real_empty_scope(self):
        value = capture()
        value["pages"] = [{"collection": "order_payment_transactions_v2", "page": 1,
            "captured_at": "2026-11-30T01:00:00Z", "server_query": {"user_id": OWNER},
            "page_rows": [], "footer": "0-0 of 0 documents Page1of1", "documents": []}]
        value["type_provenance"] = {"order_payment_transactions_v2": note()}
        bundle = r.Bundle(c.convert_capture(value, SHA), SHA)
        self.assertEqual(bundle.read("order_payment_transactions_v2", {"user_id": OWNER}), [])


if __name__ == "__main__":
    unittest.main()
