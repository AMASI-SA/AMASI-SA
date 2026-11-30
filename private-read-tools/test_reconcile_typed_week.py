"""Synthetic orchestration contracts. No production data, DB, or credentials.

Pure arithmetic tests use the independently reviewed source calculators.
Replay stubs are deliberately labelled synthetic and cannot grant acceptance.
"""
from collections import Counter
from contextlib import nullcontext, redirect_stdout
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import independent_manual_cohort as cohort
import independent_manual_fees as fees
import independent_final_net as costs
import independent_non_snap_ads as non_snap
import independent_snapchat as snap
import reconcile_typed_week as week


OWNER = "synthetic-private-owner"
SECRET = "private-contact-sentinel@example.invalid"
SOURCE = "a" * 40
FILE_SHA, CONTENT_SHA, WORKER_SHA = "b" * 64, "c" * 64, "d" * 64
REPLAY_SHA = "ff1381675e0c767b7f1b1931edf4a7c69b0b85725cc7d945ff5e0f81f9a19394"
NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
COST_COLLECTIONS = {
    "mezan_order_item_cost_snapshots_v2", "mezan_component_order_lifecycle_v1",
    "mezan_order_cost_corrections_v1", "mezan_component_consumption_plans_v1",
    "mezan_preparation_pieces_v1", "mezan_supplier_receiving_events_v1",
    "mezan_bundle_definitions_v2", "order_status_policy", "mezan_products_v2",
    "mezan_product_cost_profiles_v2", "mezan_product_option_cost_bindings_v2",
    "mezan_product_resource_bindings_v2", "mezan_cost_resources_v2",
    "operating_salaries", "mezan_employee_salary_contracts_v2", "mezan_employees_v2",
    "operating_recurring_obligations_v2", "operating_recurring_invoices_v2",
}


def matches(row, query):
    """Only synthetic fixtures: the shipped entry point uses the real adapter."""
    for key, expected in query.items():
        if key == "$or":
            if not any(matches(row, child) for child in expected):
                return False
            continue
        value = row.get(key)
        if isinstance(expected, dict):
            for operator, operand in expected.items():
                if operator == "$in":
                    if value not in operand: return False
                elif operator == "$exists":
                    if (key in row) != operand: return False
                elif operator == "$gte":
                    if value is None or value < operand: return False
                elif operator == "$lte":
                    if value is None or value > operand: return False
                else:
                    raise AssertionError("unimplemented synthetic predicate")
        elif value != expected:
            return False
    return True


class SyntheticBundle:
    def __init__(self, rows):
        self.rows = deepcopy(rows)
        self.owner = OWNER
        self.metadata = {"source_sha": SOURCE, "from_date": week.PERIOD[0], "to_date": week.PERIOD[1],
            "capture_kind": week.SNAPSHOT_KIND, "atomic_snapshot": True,
            "snapshot_evidence": {"worker_sha256": WORKER_SHA}, "filters": {}}
        self.capture_kind = week.SNAPSHOT_KIND
        self.input_file_sha256, self.bundle_content_sha256 = FILE_SHA, CONTENT_SHA
        self.capture_receipt_bound = True
        self.gaps, self.reads = Counter(), []

    def independent_read(self, collection, query):
        self.reads.append((collection, deepcopy(query)))
        if collection not in self.rows:
            self.gaps["collection_not_captured"] += 1
            raise RuntimeError(SECRET)
        return deepcopy([row for row in self.rows[collection] if matches(row, query)])


def native_fact(party, key, day, native):
    observed = (datetime.combine(day + timedelta(days=1), datetime.min.time(), timezone.utc)
                + timedelta(hours=1)).isoformat()
    proof = {"version": 1, "complete": True, "account_id": key, "business_date": day.isoformat(),
        "timezone": "Asia/Riyadh", "currency": "SAR", "spend_native": str(native),
        "provider_row_count": 1, "explicit_spend_present": True, "complete_response": True,
        "zero_confirmed": native == 0, "observed_at": observed,
        "source_mode": non_snap.MODES[party], "reason": None}
    proof["fingerprint"] = hashlib.sha256(json.dumps(proof, sort_keys=True,
        ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    return {"user_id": OWNER, "provider": party, "ad_account_id": key,
        "date": day.isoformat(), "source_mode": non_snap.MODES[party], "account_timezone": "Asia/Riyadh",
        "currency_native": "SAR", "spend_native": native, "spend_sar": native,
        "fx_rate_to_sar": 1, "source_close_proof": proof, "observed_at": observed}


def fixture(*, ads=True):
    names = COST_COLLECTIONS | set(non_snap.FACTS.values()) | {
        "settings", "unified_orders", "mz2_provider_fee_policies_v2", "operational_balance_states_v1",
        "settlement_files", "settlement_entries", non_snap.ACCOUNTS, non_snap.INTEGRATIONS,
        non_snap.SETTINGS, non_snap.DAILY, snap.ACCOUNTS, snap.PROJECTIONS, snap.RECONCILIATIONS,
        snap.RUNS, snap.MANUAL_JOBS,
    }
    rows = {name: [] for name in names}
    rows["settings"] = [{"user_id": OWNER, "payment_fee_defaults_version": fees.VERSION,
        "payment_methods": [{"name": "mada", "commission_percent": "1", "fixed_fee": "0", "vat_percent": "0"}],
        "shipping_companies": [{"name": "carrier", "cost_per_order": "10", "vat_percent": "0"}],
        "private_free_text": SECRET}]
    rows["unified_orders"] = [{"user_id": OWNER, "order_number": "order-private-one", "order_id": "native-private-one",
        "order_date": "2026-11-25", "order_status": "completed", "payment_method": "mada",
        "currency": "SAR", "original_currency": "SAR", "total_amount": "1000", "original_total_amount": "1000",
        "shipping_company": "carrier", "shipping_cost": "0", "customer_email": SECRET,
        "products": [{"product_id": "product-one", "quantity": 2}]}]
    rows["mezan_products_v2"] = [{"user_id": OWNER, "id": "catalog-one", "salla_product_id": "product-one"}]
    rows["mezan_product_cost_profiles_v2"] = [{"user_id": OWNER, "id": "profile-one",
        "salla_product_id": "product-one", "base_cost": "50"}]
    if ads:
        for party, key, amount, rate in (("google_ads", "1234567890", 100, 2), ("meta_ads", "meta-one", 50, None)):
            rows[non_snap.ACCOUNTS].append({"user_id": OWNER, "provider": party,
                "ad_account_id": key, "external_account_id": key, "mezan_integration_account_id": "internal-" + key,
                "connection_status": "connected", "connection_provenance": "api_connection", "mezan_selected": True,
                "currency": "SAR", "timezone": "Asia/Riyadh"})
            rows[non_snap.SETTINGS].append({"user_id": OWNER, "provider": party,
                "external_account_id": key, "mezan_integration_account_id": "internal-" + key,
                "native_currency": "SAR", "exchange_rate_to_sar": 1,
                "bank_commission_pct": rate, "apply_bank_commission": True})
            for offset in range(7):
                day = date(2026, 11, 23) + timedelta(days=offset)
                rows[non_snap.FACTS[party]].append(native_fact(party, key, day, amount if offset == 0 else 0))
    return SyntheticBundle(rows)


def tools(runtime=None):
    return SimpleNamespace(cohort=cohort, fees=fees, costs=costs, non_snap=non_snap, snap=snap,
        runtime=runtime, hashes={"synthetic_protocol_test": "never_actual_runtime_evidence"})


def candidate_stub(*, unknown_spend=False, unknown_order_fee=False):
    """Manually calculated source example; never used by the independent math.

    1000 sales - 10 order fee - 100 products - 10 shipping - 150 spend
    - 2 proved Google commission = 728. Unknown Meta commission does not
    hide that 2 or suspend profit. Explicitly no salary/recurring sources.
    """
    total = {"total_orders": 1, "financial_eligible_orders": 1, "excluded_unpaid_orders": 0,
        "review_orders": int(unknown_order_fee), "financial_cohort_complete": not unknown_order_fee,
        "sales_currency_conversion_complete": True, "total_sales": 1000,
        "total_payment_fees": None if unknown_order_fee else 12,
        "total_ads_cost": None if unknown_spend else 150,
        "total_product_cost": 100, "total_shipping_cost": 10, "operating_expenses_total": 0,
        "net_profit": None if unknown_spend or unknown_order_fee else 728,
        "payment_fees_complete": not unknown_order_fee, "product_cost_complete": True,
        "ads_spend_amount_available": not unknown_spend,
        "ads_spend_data_complete": not unknown_spend, "ads_spend_provisional": False}
    return {"totals": total, "payment_fee_authority": {"known_payment_fees_sar": 0 if unknown_order_fee else 10},
        "advertising": {"providers": {"google": {"spend": 100}, "meta": {"spend": None if unknown_spend else 50},
            "tiktok": {"spend": 0}, "snapchat": {"spend": 0}}}}


def execution_stub(**options):
    return {"source_sha": SOURCE, "input_file_sha256": FILE_SHA, "bundle_content_sha256": CONTENT_SHA,
        "capture_receipt_bound": True, "capture_kind": week.SNAPSHOT_KIND, "atomic_snapshot": True,
        "calculator_kind": "synthetic_callback", "candidate_execution_complete": True,
        "engine": "mongomock", "engine_provenance": {"engine": "mongomock"},
        "gap_counts": {}, "read_error_types": {}, "blocked_operations": {}, "writes_blocked": 0,
        "query_limit_review_required": False, "candidate": candidate_stub(**options),
        "comparison_aggregates": {"known_bank_fee_sar": 2, "full_bank_fee_sar": None,
            "known_non_snap_spend_sar": 150, "known_tiktok_spend_sar": None,
            "known_tiktok_spend_field_present": False,
            "recognized_bank_fee_sar": 2, "bank_coverage_complete": False, "bank_fee_group_count": 1,
            "bank_fee_detail_count": 1, "bank_fee_groups_sar": 2, "bank_fee_details_sar": 2,
            "operating_salaries_total": 0, "operating_recurring_total": 0,
            "product_cost_complete": True, "computed_product_cost": 100, "reason_counts": {}}}


class ArithmeticTests(unittest.TestCase):
    def calculate(self, bundle=None):
        return week.derive_independent(bundle or fixture(), NOW, tools())

    def test_independent_known_commission_deducted_once_despite_other_unknown_policy(self):
        result = self.calculate()
        amounts = result["amounts"]
        self.assertEqual(amounts["order_payment_fees"]["amount"], Decimal("10.00"))
        self.assertEqual(amounts["advertising_spend"]["amount"], Decimal("150.00"))
        self.assertEqual(amounts["known_ad_bank_fees"]["amount"], Decimal("2.00"))
        self.assertEqual(amounts["full_ad_bank_fees"]["state"], "business_unknown")
        self.assertEqual(amounts["total_payment_fees"]["amount"], Decimal("12.00"))
        self.assertEqual(amounts["net_profit"]["amount"], Decimal("728.00"))
        self.assertFalse(result["candidate_used_as_oracle"])
        comparison = week.compare_independent(result, execution_stub())
        self.assertTrue(all(row["status"].startswith("matched_") for row in comparison.values()), comparison)

    def test_missing_ad_day_is_business_unknown_and_known_fees_survive(self):
        bundle = fixture()
        bundle.rows[non_snap.FACTS["meta_ads"]].pop()
        result = self.calculate(bundle)
        self.assertTrue(result["advertising"]["evidence_complete"])
        self.assertEqual(result["amounts"]["advertising_spend"]["state"], "business_unknown")
        self.assertEqual(result["amounts"]["net_profit"]["state"], "business_unknown")
        self.assertEqual(result["amounts"]["known_ad_bank_fees"]["amount"], Decimal("2.00"))
        self.assertEqual(result["amounts"]["total_payment_fees"]["amount"], Decimal("12.00"))
        comparison = week.compare_independent(result, execution_stub(unknown_spend=True))
        self.assertEqual(comparison["net_profit"]["status"], "matched_business_unknown")
        self.assertEqual(comparison["total_payment_fees"]["status"], "matched_numeric")
        self.assertNotIn("unsupported", {r["status"] for r in comparison.values()})

    def test_partial_tiktok_subtotal_is_checked_even_when_full_spend_is_null(self):
        bundle = fixture()
        account = deepcopy(bundle.rows[non_snap.ACCOUNTS][1])
        account.update(provider="tiktok_ads", ad_account_id="tiktok-one", external_account_id="tiktok-one",
            mezan_integration_account_id="internal-tiktok-one")
        bundle.rows[non_snap.ACCOUNTS].append(account)
        setting = deepcopy(bundle.rows[non_snap.SETTINGS][0])
        setting.update(provider="tiktok_ads", external_account_id="tiktok-one",
            mezan_integration_account_id="internal-tiktok-one")
        bundle.rows[non_snap.SETTINGS].append(setting)
        # Only one proved observation: its amount is a subtotal, never a
        # complete seven-day claim, including when that observation is zero.
        for amount in (100, 0):
            bundle.rows[non_snap.FACTS["tiktok_ads"]] = [native_fact("tiktok_ads", "tiktok-one", date(2026, 11, 23), amount)]
            result = self.calculate(bundle)
            self.assertEqual(result["amounts"]["spend_tiktok_ads"]["state"], "business_unknown")
            observed = execution_stub(unknown_spend=True)
            observed["candidate"]["advertising"]["providers"]["meta"]["spend"] = 50
            observed["candidate"]["advertising"]["providers"]["tiktok"]["spend"] = None
            bank = 2 + amount * 0.02
            observed["candidate"]["totals"]["total_payment_fees"] = 10 + bank
            observed["comparison_aggregates"].update(known_non_snap_spend_sar=150 + amount,
                known_tiktok_spend_sar=amount, known_tiktok_spend_field_present=True,
                known_bank_fee_sar=bank, recognized_bank_fee_sar=bank,
                bank_fee_groups_sar=bank, bank_fee_details_sar=bank)
            correct = week.compare_independent(result, observed)
            self.assertTrue(all(row["status"].startswith("matched_") for row in correct.values()), correct)
            self.assertEqual(correct["known_tiktok_spend"]["status"], "matched_numeric")
            self.assertEqual(correct["known_non_snap_spend"]["status"], "matched_numeric")
            observed["comparison_aggregates"]["known_tiktok_spend_sar"] = amount + 1
            observed["comparison_aggregates"]["known_non_snap_spend_sar"] = 151 + amount
            wrong = week.compare_independent(result, observed)
            self.assertEqual(wrong["spend_tiktok_ads"]["status"], "matched_business_unknown")
            self.assertEqual(wrong["known_tiktok_spend"]["status"], "mismatch")
            self.assertEqual(wrong["known_non_snap_spend"]["status"], "mismatch")
        # A selected account with no verified day has a null provider
        # subtotal. A fabricated numeric zero must still be rejected.
        bundle.rows[non_snap.FACTS["tiktok_ads"]] = []
        result = self.calculate(bundle)
        self.assertEqual(result["amounts"]["known_tiktok_spend"]["state"], "business_unknown")
        observed["comparison_aggregates"].update(known_tiktok_spend_sar=None, known_non_snap_spend_sar=150)
        self.assertEqual(week.compare_independent(result, observed)["known_tiktok_spend"]["status"], "matched_business_unknown")
        observed["comparison_aggregates"]["known_tiktok_spend_sar"] = 0
        self.assertEqual(week.compare_independent(result, observed)["known_tiktok_spend"]["status"], "mismatch")
        observed["comparison_aggregates"]["known_tiktok_spend_field_present"] = False
        self.assertEqual(week.compare_independent(result, observed)["known_tiktok_spend_field_present"]["status"], "mismatch")

    def test_waiting_order_fee_withholds_profit_and_full_fee_not_known_bank_subtotal(self):
        bundle = fixture(); bundle.rows["unified_orders"][0]["payment_method"] = "waiting"
        result = self.calculate(bundle)
        self.assertEqual(result["amounts"]["order_payment_fees"]["state"], "business_unknown")
        self.assertEqual(result["amounts"]["total_payment_fees"]["state"], "business_unknown")
        self.assertEqual(result["amounts"]["net_profit"]["state"], "business_unknown")
        self.assertEqual(result["amounts"]["known_ad_bank_fees"]["amount"], Decimal("2.00"))
        compared = week.compare_independent(result, execution_stub(unknown_order_fee=True))
        self.assertEqual(compared["known_order_payment_fees"]["status"], "matched_numeric")
        self.assertEqual(compared["total_payment_fees"]["status"], "matched_business_unknown")
        self.assertEqual(compared["payment_fees_complete"]["status"], "matched_flag")

    def test_missing_capture_is_unsupported_and_sticky_not_zero(self):
        bundle = fixture(); del bundle.rows["mezan_employee_salary_contracts_v2"]
        result = self.calculate(bundle)
        self.assertEqual(result["amounts"]["salary_cost"]["state"], "unsupported")
        self.assertEqual(result["amounts"]["net_profit"]["state"], "unsupported")
        self.assertEqual(bundle.gaps, {"collection_not_captured": 1})
        compared = week.compare_independent(result, execution_stub())
        self.assertEqual(compared["salary_cost"]["status"], "unsupported")
        self.assertNotIn(SECRET, repr(result))

    def test_source_unsupported_is_not_reclassified_by_candidate_null_or_zero(self):
        bundle = fixture(); bundle.rows["mezan_product_option_cost_bindings_v2"] = [
            {"user_id": OWNER, "id": "option-private", "salla_product_id": "product-one"}]
        result = self.calculate(bundle)
        self.assertEqual(result["amounts"]["product_cost"]["state"], "unsupported")
        for candidate_value in (None, 0, 100):
            observed = execution_stub(); observed["candidate"]["totals"]["total_product_cost"] = candidate_value
            self.assertEqual(week.compare_independent(result, observed)["product_cost"]["status"], "unsupported")

    def test_price_inputs_and_contacts_are_not_in_aggregate_report(self):
        result = self.calculate()
        text = json.dumps(week.json_ready(result), ensure_ascii=False)
        for private in (OWNER, SECRET, "order-private-one", "native-private-one", "internal-meta-one"):
            self.assertNotIn(private, text)
        self.assertNotIn("effective_settings", text)
        self.assertNotIn("eligible_orders\": [", text)

    def test_bank_details_and_double_deduction_are_checked_independently(self):
        result = self.calculate()
        observed = execution_stub(); observed["candidate"]["totals"]["net_profit"] = 726
        observed["comparison_aggregates"]["bank_fee_groups_sar"] = 4
        observed["comparison_aggregates"]["bank_fee_details_sar"] = 0
        observed["comparison_aggregates"]["bank_fee_group_count"] = 2
        compared = week.compare_independent(result, observed)
        for key in ("net_profit", "bank_fee_groups_sar", "bank_fee_details_sar", "bank_fee_group_uniqueness"):
            self.assertEqual(compared[key]["status"], "mismatch")
        self.assertEqual(compared["net_profit"]["difference"], Decimal("-2.00"))

    def test_null_missing_nonfinite_and_boolean_have_distinct_comparison_failures(self):
        expected = week.amount_state(0, 0, evidence=True, available=True)
        for actual in (None, True, "NaN", "Infinity"):
            self.assertEqual(week.compare_amount(expected, actual)["status"], "mismatch")
        unknown = week.amount_state(None, 0, evidence=True, available=False)
        self.assertEqual(week.compare_amount(unknown, None)["status"], "matched_business_unknown")
        self.assertEqual(week.compare_amount(unknown, None, present=False)["status"], "mismatch")
        self.assertEqual(week.compare_amount(unknown, 0)["status"], "mismatch")

    def test_owner_week_and_user_filter_are_bound_before_arithmetic(self):
        bundle = fixture(); bundle.metadata["filters"] = {"shipping_companies": "provider-z"}
        result = self.calculate(bundle)
        self.assertEqual(result["cohort"]["selected_order_count"], 0)
        self.assertEqual(result["amounts"]["sales"]["amount"], 0)
        self.assertIn(("unified_orders", {"user_id": OWNER, "order_date": {
            "$gte": week.PERIOD[0], "$lte": week.PERIOD[1]}}), bundle.reads)


class CoordinatorTests(unittest.IsolatedAsyncioTestCase):
    async def run_report(self, bundle=None, execution=None, *, hook=None):
        bundle = bundle or fixture()
        execution = deepcopy(execution or execution_stub())
        async def replay(subject):
            self.assertTrue(subject.reads, "independent inputs must be read before candidate execution")
            if hook:
                hook(subject)
            execution["execution_started_at"] = datetime.now(timezone.utc).isoformat()
            execution["execution_completed_at"] = datetime.now(timezone.utc).isoformat()
            return execution
        runtime = SimpleNamespace(no_network=lambda _: nullcontext(), replay=replay)
        return await week.reconcile(bundle, tools(runtime), expected_source=SOURCE,
            expected_file_sha256=FILE_SHA, expected_worker_sha256=WORKER_SHA, expected_mongo_version="7.0.48")

    async def test_synthetic_engine_and_callback_never_certify_actual_acceptance(self):
        report = await self.run_report()
        self.assertTrue(report["cutoff_decisions_stable"])
        self.assertFalse(report["independent_acceptance"])
        self.assertFalse(report["production_equivalence_verified"])
        self.assertIn("candidate_execution_not_verified", report["blocker_counts"])
        self.assertIn("actual_mongo_evaluator_not_verified", report["blocker_counts"])
        self.assertNotIn("financial_comparison_mismatch", report["blocker_counts"])

    async def test_manual_or_unbound_snapshot_rejected_before_replay(self):
        for field in ("kind", "atomic", "worker", "receipt", "source", "period"):
            bundle = fixture()
            if field == "kind": bundle.capture_kind = "manual_ui_documents"
            elif field == "atomic": bundle.metadata["atomic_snapshot"] = False
            elif field == "worker": bundle.metadata["snapshot_evidence"]["worker_sha256"] = "e" * 64
            elif field == "receipt": bundle.capture_receipt_bound = False
            elif field == "source": bundle.metadata["source_sha"] = "f" * 40
            else: bundle.metadata["to_date"] = "2026-11-28"
            with self.subTest(field=field), self.assertRaises(week.ReconciliationFailure):
                await self.run_report(bundle)
            self.assertEqual(bundle.reads, [])

    async def test_candidate_limits_caught_reads_writes_and_aggregate_error_are_blockers(self):
        mutations = (
            ("query_limit_review_required", True, "candidate_query_limit_requires_review"),
            ("read_error_types", {"ValueError": 1}, "candidate_read_or_write_boundary_failed"),
            ("blocked_operations", {"update_one": 1}, "candidate_read_or_write_boundary_failed"),
            ("writes_blocked", 1, "candidate_read_or_write_boundary_failed"),
            ("gap_counts", None, "candidate_read_or_write_boundary_failed"),
        )
        for key, value, code in mutations:
            observed = execution_stub(); observed[key] = value
            with self.subTest(field=key):
                report = await self.run_report(execution=observed)
                self.assertIn(code, report["blocker_counts"])
        observed = execution_stub(); observed["comparison_aggregates"]["reason_counts"] = {"candidate_bank_merge_paths_overlap": 1}
        self.assertIn("candidate_aggregate_evidence_invalid", (await self.run_report(execution=observed))["blocker_counts"])

    async def test_result_snapshot_and_real_engine_provenance_cannot_be_overridden_by_labels(self):
        observed = execution_stub()
        observed.update(calculator_kind="candidate", engine="mongodb", input_file_sha256="e" * 64)
        observed["engine_provenance"] = {"engine": "mongodb", "transport": "tcp", "fresh_database": True,
            "seed_bson_verified": False, "server_version": "7.0.48", "bundle_content_sha256": CONTENT_SHA}
        report = await self.run_report(execution=observed)
        self.assertFalse(report["independent_acceptance"])
        self.assertIn("candidate_snapshot_binding_mismatch", report["blocker_counts"])
        self.assertIn("actual_mongo_evaluator_not_verified", report["blocker_counts"])

    async def test_no_clock_patch_and_decision_change_is_explicitly_blocked(self):
        calls = []
        original = week.derive_independent
        def changing(bundle, as_of, calculators):
            calls.append(as_of)
            value = original(bundle, as_of, calculators)
            if len(calls) == 3:
                value["advertising"]["provisional"] = True
            return value
        with patch.object(week, "derive_independent", side_effect=changing):
            report = await self.run_report()
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(moment.tzinfo is not None for moment in calls))
        self.assertLessEqual(calls[0], calls[1]); self.assertLessEqual(calls[1], calls[2])
        self.assertFalse(report["cutoff_decisions_stable"])
        self.assertIn("independent_cutoff_decision_changed", report["blocker_counts"])

    async def test_swallowed_independent_missing_scope_remains_a_global_blocker(self):
        bundle = fixture(); del bundle.rows["mezan_employee_salary_contracts_v2"]
        report = await self.run_report(bundle)
        self.assertIn("source_scope_or_type_gap", report["blocker_counts"])
        self.assertIn("independent_calculation_unsupported", report["blocker_counts"])
        self.assertNotIn(SECRET, json.dumps(week.json_ready(report)))


class FileBoundaryTests(unittest.TestCase):
    def test_approved_calculator_hashes_match_and_unreviewed_replay_rejected(self):
        loaded = week.load_tools(REPLAY_SHA)
        self.assertEqual(loaded.hashes["manual_ui_replay.py"], REPLAY_SHA)
        with self.assertRaisesRegex(week.ReconciliationFailure, "calculator_file_identity_changed"):
            week.load_tools("0" * 64)

    def test_report_private_exclusive_and_no_checkout_output(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); destination = base / "output"; destination.mkdir(mode=0o700)
            checkout = base / "checkout"; checkout.mkdir(mode=0o700)
            report = {"independent_acceptance": False, "amount": Decimal("12.00")}
            digest = week.write_report(destination, report, checkout)
            result = destination / "weekly_reconciliation.json"
            self.assertEqual(result.stat().st_mode & 0o777, 0o600)
            self.assertEqual(hashlib.sha256(result.read_bytes()).hexdigest(), digest)
            with self.assertRaises(FileExistsError):
                week.write_report(destination, report, checkout)
            with self.assertRaisesRegex(week.ReconciliationFailure, "output_directory_not_private"):
                week.write_report(checkout, report, checkout)
            link = base / "output-link"; link.symlink_to(destination)
            with self.assertRaises(week.ReconciliationFailure):
                week.write_report(link, report, checkout)

    def test_snapshot_receipt_read_refuses_loose_file_or_symlink(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic.json"
            path.write_text("{}"); path.chmod(0o600)
            self.assertEqual(week.private_digest(path), hashlib.sha256(b"{}").hexdigest())
            path.chmod(0o644)
            with self.assertRaisesRegex(week.ReconciliationFailure, "input_file_not_private"):
                week.private_digest(path)
            path.chmod(0o600); link = Path(folder) / "link"; link.symlink_to(path)
            with self.assertRaises(OSError): week.private_digest(link)

    def test_cli_receipt_mismatch_occurs_before_client_and_does_not_echo_input(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder); path = base / "synthetic.json"; path.write_text("{}"); path.chmod(0o600)
            fake_tools = SimpleNamespace(runtime=SimpleNamespace(guard=SimpleNamespace(clean_source=lambda *args: None)))
            args = [str(path), "--checkout", folder, "--expected-source", SOURCE,
                "--expected-file-sha256", FILE_SHA, "--expected-worker-sha256", WORKER_SHA,
                "--expected-replay-sha256", REPLAY_SHA, "--mongo-socket", str(base / "never-connect.sock"),
                "--mongo-database", "private_replay_" + "1" * 32, "--expected-mongo-version", "7.0.48",
                "--output-dir", folder]
            output = io.StringIO()
            with patch.object(week, "load_tools", return_value=fake_tools), patch("pymongo.MongoClient") as client, redirect_stdout(output):
                code = week.main(args)
            self.assertEqual(code, 2); client.assert_not_called()
            result = json.loads(output.getvalue())
            self.assertEqual(result["failure_code"], "snapshot_receipt_hash_mismatch")
            self.assertNotIn(folder, output.getvalue())


if __name__ == "__main__":
    unittest.main()
