"""Synthetic offline source audits; no backend bootstrap or external systems."""
import copy
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/verify_whatsapp_catalog_source.py"
SPEC = importlib.util.spec_from_file_location("offline_catalog_source_readiness", SCRIPT)
audit_tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit_tool)
CATEGORY = "278136242"
PRIVATE = "SYNTHETIC_PRIVATE_NAME_COST_CUSTOMER_TOKEN_MUST_NOT_LEAK"


def product(identifier=1, *, created="2026-11-20T12:00:00Z", sold=0, **changes):
    row = {"id": identifier, "categories": [{"id": int(CATEGORY)}],
           "created_at": created, "sold_quantity": sold,
           "name": PRIVATE, "cost_price": PRIVATE, "description": PRIVATE,
           "customer": {"name": PRIVATE}, "source_error": PRIVATE}
    row.update(changes)
    return row


def source(rows, *, size=4):
    total = len(rows)
    total_pages = (total + size - 1) // size
    batches = [rows[start:start + size] for start in range(0, total, size)] or [[]]
    return {"category_id": CATEGORY, "pages": [
        {"status": 200, "success": True, "data": batch,
         "pagination": {"count": len(batch), "total": total, "perPage": size,
                        "currentPage": number, "totalPages": total_pages},
         "error": PRIVATE}
        for number, batch in enumerate(batches, 1)
    ]}


class CatalogSourceReadinessTests(unittest.TestCase):
    def assert_blocked(self, report, diagnostic):
        self.assertFalse(report["ready"])
        self.assertFalse(report["ordering_ready"])
        self.assertIn(diagnostic, report["diagnostics"])
        self.assertEqual(report["ranked_product_ids"], [])
        self.assertEqual(report["batches"], [])
        self.assertLessEqual(set(report["diagnostics"]), audit_tool.DIAGNOSTICS)
        self.assertNotIn(PRIVATE, json.dumps(report))

    def test_global_order_crosses_source_pages_and_emits_five_five_two(self):
        rows = [product(identifier, created=f"2026-11-{identifier:02d}T12:00:00Z",
                        sold=1000 - identifier) for identifier in range(1, 13)]
        payload = source(rows, size=3)
        before = copy.deepcopy(payload)
        result = audit_tool.audit(payload)
        self.assertTrue(result["ready"])
        self.assertTrue(result["source_complete"])
        self.assertTrue(result["category_scope_valid"])
        self.assertTrue(result["ordering_ready"])
        self.assertEqual(result["diagnostics"], [])
        expected = [str(identifier) for identifier in range(12, 0, -1)]
        self.assertEqual(result["ranked_product_ids"], expected)
        self.assertEqual(result["batches"], [expected[:5], expected[5:10], expected[10:]])
        self.assertEqual(result["counts"]["products_checked"], 12)
        self.assertEqual(result["counts"]["pages_provided"], 4)
        self.assertEqual(payload, before)

    def test_sales_desc_then_numeric_id_asc_break_exact_time_ties(self):
        rows = [product(100, sold=10), product(10, sold=9), product(2, sold=10),
                product(1, created="2026-11-21T12:00:00Z", sold=0)]
        result = audit_tool.audit(source(rows, size=2))
        self.assertTrue(result["ready"])
        self.assertEqual(result["ranked_product_ids"], ["1", "2", "100", "10"])

    def test_creation_comparison_uses_utc_and_microseconds(self):
        result = audit_tool.audit(source([
            product(1, created="2026-11-20T15:00:00.000001+03:00"),
            product(2, created="2026-11-20T12:00:00.000002Z"),
        ]))
        self.assertTrue(result["ready"])
        self.assertEqual(result["ranked_product_ids"], ["2", "1"])

    def test_actual_date_dict_respects_riyadh_zone(self):
        result = audit_tool.audit(source([
            product(1, created={"date": "2026-11-20 15:00:00.000000",
                                "timezone": "Asia/Riyadh", "timezone_type": 3}),
            product(2, created="2026-11-20T12:00:01Z"),
        ]))
        self.assertTrue(result["ready"])
        self.assertEqual(result["ranked_product_ids"], ["2", "1"])

    def test_both_explicit_creation_fields_must_agree(self):
        row = product(1, date_created="2026-11-20T15:00:00+03:00")
        self.assertTrue(audit_tool.audit(source([row]))["ready"])
        row["date_created"] = "2026-11-21T12:00:00Z"
        self.assert_blocked(audit_tool.audit(source([row])), "conflicting_creation_dates")

    def test_date_created_is_allowed_without_created_at(self):
        row = product(1)
        row["date_created"] = row.pop("created_at")
        self.assertTrue(audit_tool.audit(source([row]))["ready"])

    def test_no_creation_fallback_to_local_updated_generic_date_rank_or_id(self):
        row = product(99)
        row.pop("created_at")
        row.update(updated_at="2026-11-25T00:00:00Z", source_created_at="2026-11-25T00:00:00Z",
                   last_synced_at="2026-11-25T00:00:00Z", salla_created_at="2026-11-25T00:00:00Z",
                   created="2026-11-25T00:00:00Z", date={"date": "2026-11-25T00:00:00Z"},
                   salla_catalog_rank=0, pinned=True)
        result = audit_tool.audit(source([row]))
        self.assert_blocked(result, "missing_creation_date")
        self.assertEqual(result["counts"]["missing_creation_dates"], 1)

    def test_missing_creation_and_sales_report_both_without_ranking(self):
        row = product(1)
        row.pop("created_at")
        row.pop("sold_quantity")
        result = audit_tool.audit(source([row, product(2)]))
        self.assert_blocked(result, "missing_creation_date")
        self.assertIn("missing_sold_quantity", result["diagnostics"])
        self.assertEqual(result["counts"]["missing_creation_dates"], 1)
        self.assertEqual(result["counts"]["missing_sold_quantities"], 1)

    def test_complete_source_with_missing_dates_keeps_source_and_scope_proof(self):
        rows = [product(identifier) for identifier in range(1, 41)]
        for row in rows:
            row.pop("created_at")
        result = audit_tool.audit(source(rows, size=20))
        self.assertTrue(result["source_complete"])
        self.assertTrue(result["category_scope_valid"])
        self.assert_blocked(result, "missing_creation_date")
        self.assertEqual(result["counts"]["missing_creation_dates"], 40)

    def test_missing_sales_does_not_erase_source_or_category_proof(self):
        row = product(1)
        row.pop("sold_quantity")
        result = audit_tool.audit(source([row]))
        self.assertTrue(result["source_complete"])
        self.assertTrue(result["category_scope_valid"])
        self.assert_blocked(result, "missing_sold_quantity")

    def test_malformed_or_naive_creation_values_are_rejected(self):
        values = ["2026-11-20", "2026-11-20T12:00:00", "2026-02-30T12:00:00Z",
                  "not-a-date", True, 1795000000, {"date": "2026-11-20 12:00:00"},
                  "2026-11-20T12:00:00-00:00", "2026-11-20T12:00:00+24:00",
                  {"date": "2026-11-20 12:00:00", "timezone": PRIVATE},
                  {"date": "2026-11-20T12:00:00Z", "timezone": "Asia/Riyadh"}]
        for value in values:
            with self.subTest(value_type=type(value).__name__):
                result = audit_tool.audit(source([product(1, created=value)]))
                self.assertFalse(result["ready"])
                self.assertEqual(result["counts"]["invalid_creation_dates"], 1)
                self.assertEqual(result["counts"]["missing_creation_dates"], 0)
                self.assertNotIn(PRIVATE, json.dumps(result))

    def test_ambiguous_and_nonexistent_dst_wall_clocks_are_rejected(self):
        for stamp in ("2026-11-01 01:30:00", "2026-03-08 02:30:00"):
            result = audit_tool.audit(source([product(1, created={
                "date": stamp, "timezone": "America/New_York"})]))
            self.assert_blocked(result, "creation_timezone_unverified")

    def test_nonnegative_sales_required_and_zero_is_known(self):
        self.assertTrue(audit_tool.audit(source([product(1, sold=0)]))["ready"])
        for value in (-1, True, 2.0, "2", {}, []):
            with self.subTest(value_type=type(value).__name__):
                result = audit_tool.audit(source([product(1, sold=value)]))
                self.assert_blocked(result, "invalid_sold_quantity")

    def test_category_membership_is_checked_on_every_page(self):
        payload = source([product(i) for i in range(1, 7)], size=2)
        payload["pages"][2]["data"][1]["categories"] = [{"id": 999}]
        result = audit_tool.audit(payload)
        self.assert_blocked(result, "category_membership_missing")
        self.assertTrue(result["source_complete"])
        self.assertFalse(result["category_scope_valid"])
        self.assertEqual(result["counts"]["category_membership_missing"], 1)

    def test_category_names_parent_or_wrapper_do_not_prove_membership(self):
        for categories in ([], None, [{"name": CATEGORY}], [{"id": 99, "parent_id": CATEGORY}],
                           [{"id": CATEGORY}, {"id": PRIVATE}]):
            row = product(1, categories=categories, category_id=CATEGORY)
            result = audit_tool.audit(source([row]))
            self.assertFalse(result["ready"])
            self.assertEqual(result["ranked_product_ids"], [])

    def test_duplicate_numeric_and_string_ids_are_the_same_identity(self):
        payload = source([product(1), product(2), product("1")], size=2)
        result = audit_tool.audit(payload)
        self.assert_blocked(result, "duplicate_product_id")
        self.assertEqual(result["counts"]["unique_product_ids"], 2)

    def test_product_ids_are_strict_public_numbers(self):
        for value in (True, 0, -1, "01", " 1", "١", "1e2", PRIVATE, 10**16):
            with self.subTest(value_type=type(value).__name__):
                result = audit_tool.audit(source([product(value)]))
                self.assert_blocked(result, "invalid_product_id")

    def test_page_count_and_declared_total_must_match_full_input(self):
        payload = source([product(i) for i in range(1, 7)], size=2)
        payload["pages"].pop()
        result = audit_tool.audit(payload)
        self.assert_blocked(result, "pagination_incomplete")
        self.assertFalse(result["source_complete"])
        self.assertTrue(result["category_scope_valid"])
        self.assertIn("product_total_mismatch", result["diagnostics"])

    def test_pagination_values_are_required_integers(self):
        for key in audit_tool.PAGINATION_KEYS:
            for missing in (True, False):
                payload = source([product(1)])
                if missing:
                    payload["pages"][0]["pagination"].pop(key)
                else:
                    payload["pages"][0]["pagination"][key] = True
                self.assert_blocked(audit_tool.audit(payload), "invalid_pagination")

    def test_changed_metadata_or_wrong_page_numbers_fail_closed(self):
        for key, value, code in (
            ("total", 7, "pagination_metadata_changed"),
            ("perPage", 3, "pagination_metadata_changed"),
            ("totalPages", 4, "pagination_metadata_changed"),
            ("currentPage", 3, "pagination_sequence_invalid"),
            ("count", 1, "pagination_count_mismatch"),
        ):
            payload = source([product(i) for i in range(1, 7)], size=2)
            payload["pages"][1]["pagination"][key] = value
            self.assert_blocked(audit_tool.audit(payload), code)

    def test_contradictory_total_pages_and_short_nonfinal_page_are_rejected(self):
        payload = source([product(i) for i in range(1, 5)], size=2)
        for page in payload["pages"]:
            page["pagination"]["totalPages"] = 1
        self.assert_blocked(audit_tool.audit(payload), "pagination_total_pages_mismatch")
        payload = source([product(i) for i in range(1, 5)], size=2)
        payload["pages"][0]["data"].pop()
        payload["pages"][0]["pagination"]["count"] = 1
        self.assert_blocked(audit_tool.audit(payload), "pagination_count_mismatch")

    def test_full_envelope_must_indicate_success(self):
        for change in ({"success": False}, {"status": 500}, {"success": 1}, {"data": {}}):
            payload = source([product(1)])
            payload["pages"][0].update(change)
            self.assertFalse(audit_tool.audit(payload)["ready"])

    def test_empty_or_malformed_input_does_not_assert_readiness(self):
        for payload, code in (({}, "invalid_input_shape"),
                              ({"category_id": PRIVATE, "pages": []}, "invalid_category_id"),
                              ({"category_id": int(CATEGORY), "pages": []}, "invalid_category_id"),
                              ({"category_id": CATEGORY, "pages": []}, "invalid_pages"),
                              (source([]), "empty_category")):
            self.assert_blocked(audit_tool.audit(payload), code)

    def test_empty_or_partially_uninspected_rows_do_not_prove_category_scope(self):
        result = audit_tool.audit(source([]))
        self.assertTrue(result["source_complete"])
        self.assertFalse(result["category_scope_valid"])
        payload = source([product(1), product(2)], size=1)
        payload["pages"][1]["success"] = False
        result = audit_tool.audit(payload)
        self.assertFalse(result["source_complete"])
        self.assertFalse(result["category_scope_valid"])

    def test_page_row_product_and_category_limits_are_explicit(self):
        payload = {"category_id": CATEGORY, "pages": [{}] * (audit_tool.MAX_PAGES + 1)}
        self.assert_blocked(audit_tool.audit(payload), "page_limit_exceeded")
        payload = source([product(i) for i in range(1, audit_tool.MAX_PAGE_SIZE + 2)], size=101)
        self.assert_blocked(audit_tool.audit(payload), "page_size_limit_exceeded")
        payload = source([product(1)])
        payload["pages"][0]["pagination"]["total"] = audit_tool.MAX_PRODUCTS + 1
        self.assert_blocked(audit_tool.audit(payload), "product_limit_exceeded")
        with patch.object(audit_tool, "MAX_PRODUCTS", 3):
            self.assert_blocked(audit_tool.audit(source([product(i) for i in range(1, 5)], size=2)),
                                "product_limit_exceeded")
        payload = source([product(1, categories=[{"id": CATEGORY}] * 129)])
        self.assert_blocked(audit_tool.audit(payload), "invalid_product_categories")

    def test_strict_json_rejects_duplicate_keys_constants_and_private_errors(self):
        for raw in (b'{"secret":"' + PRIVATE.encode() + b'",}',
                    b'{"category_id":"1","category_id":"2","pages":[]}',
                    b'{"category_id":"1","pages":[],"value":NaN}', b'\xff'):
            self.assert_blocked(audit_tool.audit_bytes(raw), "invalid_json")

    def test_input_read_is_bounded_and_file_errors_do_not_echo_paths(self):
        stream = io.BytesIO(b" " * 80)
        output = io.StringIO()
        with patch.object(audit_tool, "MAX_INPUT_BYTES", 16):
            code = audit_tool.main([], stdin=stream, stdout=output)
        self.assertEqual(code, 2)
        self.assertEqual(stream.tell(), 17)
        self.assert_blocked(json.loads(output.getvalue()), "input_size_limit_exceeded")
        output = io.StringIO()
        self.assertEqual(audit_tool.main(["/nonexistent/" + PRIVATE], stdin=io.BytesIO(), stdout=output), 2)
        self.assert_blocked(json.loads(output.getvalue()), "input_unreadable")
        output = io.StringIO()
        self.assertEqual(audit_tool.main(["--" + PRIVATE], stdin=io.BytesIO(), stdout=output), 2)
        self.assert_blocked(json.loads(output.getvalue()), "invalid_usage")

    def test_report_has_only_allowlisted_public_fields(self):
        result = audit_tool.audit(source([product(1)]))
        self.assertEqual(set(result), {"schema", "ready", "ordering_ready", "category_id",
                                       "source_complete", "category_scope_valid", "counts",
                                       "diagnostics", "ranked_product_ids", "batches"})
        self.assertNotIn(PRIVATE, json.dumps(result))
        self.assertNotIn("2026-", json.dumps(result))
        self.assertTrue(all(value is None or type(value) is int for value in result["counts"].values()))

    def test_stdin_and_local_file_cli_exit_codes_and_no_raw_output(self):
        raw = json.dumps(source([product(1)])).encode()
        result = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT)], input=raw,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={}, timeout=5)
        self.assertEqual(result.returncode, 0)
        self.assertTrue(json.loads(result.stdout)["ready"])
        self.assertEqual(result.stderr, b"")
        self.assertNotIn(PRIVATE.encode(), result.stdout)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "evidence.json"
            path.write_bytes(json.dumps(source([product(1, created=None)])).encode())
            result = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT), str(path)],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={}, timeout=5)
        self.assertEqual(result.returncode, 2)
        self.assert_blocked(json.loads(result.stdout), "missing_creation_date")
        self.assertEqual(result.stderr, b"")


if __name__ == "__main__":
    unittest.main()
