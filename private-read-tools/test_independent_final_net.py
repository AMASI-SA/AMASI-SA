"""Synthetic arithmetic and fail-closed evidence tests; no actual merchant data."""
import ast
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
import unittest

from independent_final_net import EvidenceGap, compute_cost_components


OWNER = "synthetic-owner"
START, END = "2026-11-23", "2026-11-29"
COLLECTIONS = {
    "mezan_order_item_cost_snapshots_v2", "mezan_component_order_lifecycle_v1",
    "mezan_order_cost_corrections_v1", "mezan_component_consumption_plans_v1",
    "mezan_preparation_pieces_v1", "mezan_supplier_receiving_events_v1",
    "mezan_bundle_definitions_v2", "order_status_policy", "mezan_products_v2",
    "mezan_product_cost_profiles_v2", "mezan_product_option_cost_bindings_v2",
    "mezan_product_resource_bindings_v2", "mezan_cost_resources_v2",
    "operating_salaries", "mezan_employee_salary_contracts_v2", "mezan_employees_v2",
    "operating_recurring_obligations_v2", "operating_recurring_invoices_v2",
}


def match(row, query):
    """A minimal synthetic fake, not a production evidence reader."""
    for key, value in query.items():
        if key == "$or":
            if not any(match(row, item) for item in value):
                return False
        elif isinstance(value, dict):
            if "$in" in value and row.get(key) not in value["$in"]:
                return False
            if "$exists" in value and (key in row) != value["$exists"]:
                return False
        elif row.get(key) != value:
            return False
    return True


class Reader:
    def __init__(self):
        self.data = {key: [] for key in COLLECTIONS}
        self.calls = []
        self.failed = set()
        self.foreign = set()

    def add(self, collection, **fields):
        self.data[collection].append({"user_id": OWNER, **fields})

    def __call__(self, collection, query):
        self.calls.append((collection, deepcopy(query)))
        assert query.get("user_id") == OWNER
        if collection in self.failed or collection not in self.data:
            # Include a sentinel to verify exception contents cannot escape.
            raise RuntimeError("private-contact-secret-sentinel")
        if collection in self.foreign:
            return [{"user_id": "other-owner", "id": "secret-customer"}]
        return deepcopy([row for row in self.data[collection] if match(row, query)])


def order(number="order-1", product="product-1", **fields):
    return {"user_id": OWNER, "order_number": number, "order_status": "completed",
            "currency": "SAR", "original_total_amount": "100.00", "total_amount": "100.00",
            "shipping_company": "carrier", "shipping_cost": "0",
            "products": [{"product_id": product, "quantity": 2}], **fields}


def product(reader, identity="product-1", base="10", **profile_fields):
    reader.add("mezan_products_v2", id="catalog-" + identity, salla_product_id=identity)
    reader.add("mezan_product_cost_profiles_v2", id="profile-" + identity,
               salla_product_id=identity, base_cost=base, **profile_fields)


def employee(reader, identity="employee-1", **contract_fields):
    reader.add("mezan_employees_v2", id=identity, hire_date="2026-11-01", status="active")
    reader.add("mezan_employee_salary_contracts_v2", id="contract-" + identity,
               employee_id=identity, effective_from="2026-11-01", monthly_amount="3000",
               **contract_fields)


def recurring(reader, identity="rent-1", **fields):
    row = {"id": identity, "status": "active", "expense_type": "rent", "cycle": "monthly",
           "period_amount": "300", "start_date": "2026-11-01", "auto_renew": True}
    row.update(fields)
    reader.add("operating_recurring_obligations_v2", **row)


class CostEvidenceTests(unittest.TestCase):
    def calculate(self, reader=None, orders=None, settings=None, start=START, end=END):
        return compute_cost_components(OWNER, start, end, [] if orders is None else orders,
                                       {} if settings is None else settings, reader or Reader())

    def test_simple_full_cost_components_and_operating_replacement(self):
        reader = Reader()
        product(reader)
        employee(reader)
        recurring(reader)
        reader.add("operating_salaries", id="household-1", category="household",
                   monthly_amount="300", status="active", start_date="2026-01-01")
        result = self.calculate(reader, [order()], {"shipping_companies": [
            {"name": "carrier", "cost_per_order": "20", "vat_percent": "15"}]})
        self.assertTrue(result["complete"])
        self.assertEqual(result["product_cost"]["amount"], Decimal("20.00"))
        self.assertEqual(result["shipping_cost"]["amount"], Decimal("23.00"))
        self.assertEqual(result["salary_cost"]["amount"], Decimal("770.00"))
        self.assertEqual(result["recurring_cost"]["amount"], Decimal("70.00"))
        self.assertEqual(result["operating_cost"]["amount"], Decimal("840.00"))
        queried = {name for name, _ in reader.calls}
        self.assertFalse(queried & {"operating_rentals", "operating_prepaid_expenses", "operating_daily_expenses"})

    def test_missing_successful_empty_scope_is_unknown_not_zero(self):
        reader = Reader()
        reader.failed.add("mezan_employee_salary_contracts_v2")
        result = self.calculate(reader)
        self.assertIsNone(result["salary_cost"]["amount"])
        self.assertFalse(result["complete"])
        self.assertEqual(result["salary_cost"]["reason_counts"], {"source_read_unverified": 1})
        self.assertNotIn("private-contact", repr(result))
        self.assertEqual(self.calculate()["salary_cost"]["amount"], Decimal("0.00"))

    def test_owner_mismatch_rejected_even_for_empty_cohort(self):
        reader = Reader()
        reader.foreign.add("operating_recurring_obligations_v2")
        result = self.calculate(reader)
        self.assertIsNone(result["recurring_cost"]["amount"])
        self.assertEqual(result["recurring_cost"]["reason_counts"], {"source_owner_mismatch": 1})
        self.assertNotIn("secret-customer", repr(result))

    def test_explicit_product_zero_requires_all_absence_proofs(self):
        reader = Reader()
        product(reader, base="0")
        self.assertEqual(self.calculate(reader, [order()])["product_cost"]["amount"], Decimal("0.00"))
        reader.failed.add("mezan_preparation_pieces_v1")
        result = self.calculate(reader, [order()])["product_cost"]
        self.assertIsNone(result["amount"])
        self.assertFalse(result["complete"])

    def test_mixed_supported_and_option_cost_does_not_complete_subtotal(self):
        reader = Reader()
        product(reader)
        product(reader, "product-2", "40")
        reader.add("mezan_product_option_cost_bindings_v2", id="option-binding", salla_product_id="product-2")
        result = self.calculate(reader, [order(), order("order-2", "product-2")])["product_cost"]
        self.assertIsNone(result["amount"])
        self.assertEqual(result["known_subtotal"], Decimal("20.00"))
        self.assertEqual(result["reason_counts"], {"product_options_unsupported": 1})

    def test_historical_supplier_and_composite_authority_are_never_bypassed(self):
        cases = [
            ("mezan_order_item_cost_snapshots_v2", {"order_number": "order-1"}, "product_historical_unsupported"),
            ("mezan_order_cost_corrections_v1", {"order_number": "order-1", "state": "applied"}, "product_historical_unsupported"),
            ("mezan_component_consumption_plans_v1", {"order_id": "order-1", "bundle_snapshots": {}}, "product_historical_unsupported"),
            ("mezan_supplier_receiving_events_v1", {"order_number": "order-1", "event_type": "supplier_piece_service_recorded"}, "product_supplier_unsupported"),
            ("mezan_bundle_definitions_v2", {"product_id": "product-1", "product_type": "composite"}, "product_bundle_unsupported"),
        ]
        for collection, row, reason in cases:
            with self.subTest(collection=collection):
                reader = Reader()
                product(reader)
                reader.add(collection, **row)
                result = self.calculate(reader, [order()])["product_cost"]
                self.assertIsNone(result["amount"])
                self.assertEqual(result["reason_counts"], {reason: 1})

    def test_unconditional_resources_have_one_quantity_pass(self):
        reader = Reader()
        product(reader)
        reader.add("mezan_product_resource_bindings_v2", id="binding-1", salla_product_id="product-1",
                   resource_id="resource-1", quantity="2")
        reader.add("mezan_cost_resources_v2", id="resource-1", unit_cost="3", cost_currency="SAR")
        self.assertEqual(self.calculate(reader, [order()])["product_cost"]["amount"], Decimal("32.00"))
        reader.data["mezan_product_resource_bindings_v2"][0]["cost_treatment"] = "included_in_base"
        reader.failed.add("mezan_cost_resources_v2")
        self.assertEqual(self.calculate(reader, [order()])["product_cost"]["amount"], Decimal("20.00"))

    def test_variant_zero_precedes_base_and_duplicate_catalog_is_ambiguous(self):
        reader = Reader()
        product(reader, variant_costs={"variant-1": "0"})
        row = order(products=[{"product_id": "product-1", "variant_id": "variant-1", "quantity": 3}])
        self.assertEqual(self.calculate(reader, [row])["product_cost"]["amount"], Decimal("0.00"))
        reader.add("mezan_products_v2", id="different", salla_product_id="product-1")
        result = self.calculate(reader, [row])["product_cost"]
        self.assertIsNone(result["amount"])
        self.assertEqual(result["reason_counts"], {"source_identity_ambiguous": 1})

    def test_partial_refund_uses_original_sar_gross_once(self):
        reader = Reader()
        product(reader, base="20")
        row = order(total_amount="80", actual_partial_refund_amount="20")
        self.assertEqual(self.calculate(reader, [row])["product_cost"]["amount"], Decimal("32.00"))
        row["original_currency"] = "USD"
        self.assertIsNone(self.calculate(reader, [row])["product_cost"]["amount"])

    def test_cancelled_policy_zero_is_a_proved_adjustment(self):
        reader = Reader()
        product(reader)
        reader.add("order_status_policy", status="custom", category="cancelled")
        self.assertEqual(self.calculate(reader, [order(order_status="custom")])["product_cost"]["amount"], Decimal("0.00"))

    def test_zero_shipping_config_uses_positive_order_fallback_and_tax(self):
        result = self.calculate(orders=[order(shipping_cost="10")], settings={"shipping_companies": [
            {"name": "'carrier'", "cost_per_order": "0", "vat_rate": ".15"}]})
        self.assertEqual(result["shipping_cost"]["amount"], Decimal("11.50"))

    def test_missing_shipping_does_not_become_zero(self):
        row = order()
        del row["shipping_cost"]
        result = self.calculate(orders=[row])["shipping_cost"]
        self.assertIsNone(result["amount"])
        self.assertEqual(result["reason_counts"], {"shipping_amount_unproved": 1})

    def test_foreign_order_shipping_fallback_requires_sar_authority(self):
        row = order(original_currency="USD", shipping_cost="10")
        self.assertIsNone(self.calculate(orders=[row])["shipping_cost"]["amount"])
        result = self.calculate(orders=[row], settings={"shipping_companies": [
            {"name": "carrier", "cost_per_order": "20"}]})
        self.assertEqual(result["shipping_cost"]["amount"], Decimal("20.00"))

    def test_salary_effective_revisions_paid_return_day_and_unpaid_hire_day(self):
        reader = Reader()
        employee(reader, salary_revisions=[
            {"effective_from": "2026-11-01", "monthly_amount": "3000"},
            {"effective_from": "2026-11-26", "monthly_amount": "6000"}],
            suspension_periods=[{"started_on": "2026-11-24", "returned_on": "2026-11-26"}])
        # Nov23 =100; Nov24/25 unpaid; Nov26..29 =4*200.
        self.assertEqual(self.calculate(reader)["salary_cost"]["amount"], Decimal("900.00"))
        reader.data["mezan_employees_v2"][0]["hire_date"] = "2026-11-26"
        self.assertEqual(self.calculate(reader)["salary_cost"]["amount"], Decimal("600.00"))

    def test_salary_daily_four_decimal_boundary(self):
        reader = Reader()
        employee(reader)
        reader.data["mezan_employee_salary_contracts_v2"][0]["monthly_amount"] = "1.01"
        # Daily round(1.01/30,4)=.0337; 7 days=.2359 =>.24.
        self.assertEqual(self.calculate(reader)["salary_cost"]["amount"], Decimal(".24"))

    def test_salary_migrated_stop_and_duplicate_contract_fail_closed(self):
        reader = Reader()
        employee(reader, effective_to="2026-11-25", payroll_state="inactive")
        reader.data["mezan_employees_v2"][0]["status"] = "inactive"
        self.assertEqual(self.calculate(reader)["salary_cost"]["amount"], Decimal("300.00"))
        reader.data["mezan_employee_salary_contracts_v2"].append(deepcopy(reader.data["mezan_employee_salary_contracts_v2"][0]))
        result = self.calculate(reader)["salary_cost"]
        self.assertIsNone(result["amount"])
        self.assertEqual(result["reason_counts"], {"source_identity_ambiguous": 1})

    def test_invalid_salary_history_does_not_hide_known_household_cost(self):
        reader = Reader()
        employee(reader, salary_revisions=[{"effective_from": "2026-11-01", "monthly_amount": "NaN"}])
        reader.add("operating_salaries", id="house", category="household", monthly_amount="300", status="active")
        result = self.calculate(reader)["salary_cost"]
        self.assertIsNone(result["amount"])
        self.assertEqual(result["known_subtotal"], Decimal("70.00"))

    def test_recurring_calendar_anchor_and_nonrenewal(self):
        reader = Reader()
        recurring(reader, period_amount="300", start_date="2026-10-31")
        # The original anchor gives Oct31..Nov29 (30 days), Nov30..Dec30 (31).
        result = self.calculate(reader, start="2026-11-29", end="2026-11-30")["recurring_cost"]
        self.assertEqual(result["amount"], Decimal("19.68"))
        reader.data["operating_recurring_obligations_v2"][0]["auto_renew"] = False
        self.assertEqual(self.calculate(reader, start="2026-11-29", end="2026-11-30")["recurring_cost"]["amount"], Decimal("10.00"))

    def test_utility_actual_then_weighted_history_without_candidate_values(self):
        reader = Reader()
        recurring(reader, "water", expense_type="water", estimation_basis="last_3_invoices")
        reader.add("operating_recurring_invoices_v2", id="old", obligation_id="water",
                   period_start="2026-10-01", period_end="2026-10-31", amount="310")
        reader.add("operating_recurring_invoices_v2", id="recent", obligation_id="water",
                   period_start="2026-11-01", period_end="2026-11-24", amount="480")
        # Nov23,24:20/day. Nov25..29: (310+480)/(31+24)=790/55/day.
        self.assertEqual(self.calculate(reader)["recurring_cost"]["amount"], Decimal("111.82"))

    def test_utility_overlap_and_missing_invoice_scope_are_unknown(self):
        reader = Reader()
        recurring(reader, "water", expense_type="water")
        reader.failed.add("operating_recurring_invoices_v2")
        self.assertIsNone(self.calculate(reader)["recurring_cost"]["amount"])
        reader.failed.clear()
        for identity in ("first", "second"):
            reader.add("operating_recurring_invoices_v2", id=identity, obligation_id="water",
                       period_start="2026-11-01", period_end="2026-11-30", amount="300")
        result = self.calculate(reader)["recurring_cost"]
        self.assertIsNone(result["amount"])
        self.assertEqual(result["reason_counts"], {"recurring_invoice_ambiguous": 1})

    def test_utility_absence_with_explicit_zero_estimate_is_verified_zero(self):
        reader = Reader()
        recurring(reader, "water", expense_type="water", period_amount="0")
        self.assertEqual(self.calculate(reader)["recurring_cost"]["amount"], Decimal("0.00"))
        del reader.data["operating_recurring_obligations_v2"][0]["period_amount"]
        self.assertIsNone(self.calculate(reader)["recurring_cost"]["amount"])

    def test_nonfinite_inputs_duplicate_orders_and_bad_dates_never_complete(self):
        reader = Reader()
        product(reader, base="Infinity")
        self.assertIsNone(self.calculate(reader, [order()])["product_cost"]["amount"])
        self.assertIsNone(self.calculate(reader, [order(), order()])["shipping_cost"]["amount"])
        with self.assertRaises(EvidenceGap):
            self.calculate(start="2026-11-23T00:00:00Z")

    def test_malformed_empty_containers_and_numeric_renewal_are_not_absence(self):
        reader = Reader()
        employee(reader, suspension_periods={})
        recurring(reader, auto_renew=0)
        result = self.calculate(reader, orders=[order()], settings={"shipping_companies": {}})
        self.assertIsNone(result["salary_cost"]["amount"])
        self.assertIsNone(result["recurring_cost"]["amount"])
        self.assertIsNone(result["shipping_cost"]["amount"])

    def test_no_input_mutation_no_candidate_imports_or_io(self):
        reader = Reader()
        product(reader)
        inputs = [order()]
        settings = {"shipping_companies": []}
        before = deepcopy((reader.data, inputs, settings))
        result = self.calculate(reader, inputs, settings)
        self.assertEqual(before, (reader.data, inputs, settings))
        self.assertTrue(result["complete"])
        tree = ast.parse(Path(__file__).with_name("independent_final_net.py").read_text())
        allowed = {"__future__", "calendar", "collections", "copy", "datetime", "decimal"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.assertTrue(all(alias.name in allowed for alias in node.names))
            elif isinstance(node, ast.ImportFrom):
                self.assertIn(node.module, allowed)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotIn(node.func.id, {"open", "print", "eval", "exec", "__import__"})


if __name__ == "__main__":
    unittest.main()
