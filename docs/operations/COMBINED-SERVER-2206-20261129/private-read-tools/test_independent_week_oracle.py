"""Synthetic arithmetic and evidence-boundary tests. No merchant data."""
from copy import deepcopy
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import json
import unittest

import independent_week_oracle as oracle


SHA = "a" * 40
NOW = datetime(2026, 11, 29, 18, tzinfo=timezone.utc)


def read(collection, rows, **extra):
    return {"collection": collection, "operation": "find", "filter_fields": ["user_id"],
            "projection_fields": [], "returned_rows": len(rows), "rows": deepcopy(rows),
            "length_cap_hits": [False], "outcome": "succeeded", "provider_scope": None,
            "requested_lengths": [1000], **extra}


def settings():
    return {"user_id": "owner-fixture", "payment_methods": [
        {"name": "mada", "commission_percent": "2", "fixed_fee": "1", "vat_percent": "15"},
        {"name": "tabby", "commission_percent": "4", "fixed_fee": "2", "vat_percent": "15"}],
        "report_included_statuses": ["completed"]}


def order(**extra):
    return {"user_id": "owner-fixture", "order_number": "synthetic-order", "order_id": "synthetic-native",
            "order_date": "2026-11-25", "order_status": "completed", "currency": "SAR",
            "payment_method": "mada", "total_amount": "100", **extra}


def source_for_orders(orders, policies=None, states=None):
    return oracle.Sources({"source_reads": [read("unified_orders", orders),
        read("settings", [settings()]), read("mz2_provider_fee_policies_v2", policies or []),
        read("operational_balance_states_v1", states or [])]})


def payment(orders, policies=None, states=None):
    return oracle.payment_totals(source_for_orders(orders, policies, states), settings(), orders, NOW)


def split():
    return {"id": "synthetic-native", "reference_id": "synthetic-order", "currency": "SAR",
        "created_at": "2026-11-25T05:00:00+03:00", "updated_at": "2026-11-25T18:00:00+03:00",
        "payment_method": "mada", "amounts": {"total": {"amount": "100", "currency": "SAR"}},
        "payment": {"method": "mada", "paid_amount": "100", "remaining_amount": "0", "status": "paid"},
        "payment_methods": [
            {"payment_method": "customer_wallet", "amount": "40", "currency": "SAR", "transaction_reference": "wallet-fixture"},
            {"payment_method": "mada", "amount": "60", "currency": "SAR", "transaction_reference": "external-fixture"}]}


def ad_fixture(amount="100", day="2026-11-25", provider="google_ads", currency="SAR", fx="1"):
    account = {"mezan_integration_account_id": "internal-fixture", "external_account_id": "1234567890",
        "provider": provider, "currency": currency, "mezan_selected": True, "timezone": "Asia/Riyadh",
        "connection_status": "connected", "connection_provenance": "api_connection"}
    row = {"ad_account_id": "1234567890", "date": day, "currency_native": currency,
        "spend_native": float(amount), "spend_sar": str(round(float(amount)*float(fx), 2)),
        "fx_rate_to_sar": fx, "account_timezone": "Asia/Riyadh",
        "source_mode": "google_ads_reporting_v1" if provider == "google_ads" else "synthetic_native_v1",
        "observed_at": "2026-11-29T12:00:00+00:00"}
    proof = {"version": 1, "complete": True, "account_id": "1234567890", "business_date": day,
        "timezone": "Asia/Riyadh", "currency": currency, "spend_native": format(Decimal(amount).normalize(), "f"),
        "provider_row_count": 1, "explicit_spend_present": True, "complete_response": True,
        "zero_confirmed": Decimal(amount) == 0, "observed_at": row["observed_at"],
        "source_mode": row["source_mode"], "reason": None}
    proof["fingerprint"] = hashlib.sha256(json.dumps(proof, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    row["source_close_proof"] = proof
    return account, row


def ads_source(accounts, facts=None, settings_rows=None, integrations=None):
    """Prove all four selector reads, including valid empty responses."""
    facts = facts or {}
    rows = [read("mezan_integration_accounts_v2", accounts),
            read("mezan_ad_account_cost_settings_v2", settings_rows or []),
            read("mezan_integrations_v2", integrations or [], provider_scope="google_ads", filter_fields=["user_id", "provider"]),
            read("daily_costs", [])]
    for party, collection in oracle.AD_COLLECTIONS.items():
        fields = ["user_id", "provider", "connection_status", "connection_provenance"]
        selected = [a for a in accounts if a.get("provider") == party]
        if party in {"meta_ads", "snapchat_ads"}:
            fields.append("mezan_selected")
            selected = [a for a in selected if a.get("mezan_selected") is True]
        projection = [{k: a[k] for k in ("ad_account_id", "external_account_id", "mezan_selected", "currency", "timezone") if k in a}
                      for a in selected]
        rows.append(read("mezan_integration_accounts_v2", projection, provider_scope=party, filter_fields=fields))
        rows.append(read(collection, facts.get(party, []), provider_scope=party))
    return oracle.Sources({"source_reads": rows})


class TestAmountsAndSources(unittest.TestCase):
    def test_money_rejects_missing_boolean_nonfinite(self):
        for value in (None, True, False, "nan", "Infinity", "1e999", {}):
            with self.subTest(value=type(value).__name__), self.assertRaises(oracle.Unproved):
                oracle.number(value)

    def test_actual_zero_is_number(self):
        self.assertEqual(oracle.number(0), Decimal(0))

    def test_source_projection_repeats_not_extra_transactions(self):
        source = oracle.Sources({"source_reads": [read("unified_orders", [order()]),
            read("unified_orders", [{"order_number": "synthetic-order", "raw_by_source": {"salla_direct": split()}}]),
            read("unified_orders", [order()])]})
        rows = source.rows("unified_orders")
        self.assertEqual(len(rows), 1)
        self.assertEqual(oracle.native(rows[0])["payment_methods"][0]["amount"], "40")

    def test_conflicting_projection_rejected(self):
        source = oracle.Sources({"source_reads": [read("unified_orders", [order()]), read("unified_orders", [order(total_amount="101")])]})
        with self.assertRaisesRegex(oracle.Unproved, "projection_conflict"):
            source.rows("unified_orders")

    def test_duplicate_same_batch_is_not_deduplicated_as_a_repeat_read(self):
        source = oracle.Sources({"source_reads": [read("unified_orders", [order(), order()])]})
        with self.assertRaisesRegex(oracle.Unproved, "duplicate_identity"):
            source.rows("unified_orders")

    def test_real_scope_cap_is_not_known_complete(self):
        source = oracle.Sources({"source_reads": [read("unified_orders", [order()], length_cap_hits=[True])]})
        with self.assertRaisesRegex(oracle.Unproved, "cap_reached"):
            source.rows("unified_orders")

    def test_identity_field_does_not_excuse_unproved_cap(self):
        source = oracle.Sources({"source_reads": [read("unified_orders", [order()], length_cap_hits=[True], filter_fields=["user_id", "order_number"])]})
        with self.assertRaisesRegex(oracle.Unproved, "cap_reached"):
            source.rows("unified_orders")

    def test_failed_pending_and_missing_outcomes_do_not_prove_empty(self):
        for outcome in ("failed", "pending", None):
            source = oracle.Sources({"source_reads": [read("unified_orders", [], outcome=outcome)]})
            with self.subTest(outcome=outcome), self.assertRaises(oracle.Unproved):
                source.rows("unified_orders")

    def test_valid_empty_succeeded_read_is_empty(self):
        self.assertEqual(oracle.Sources({"source_reads": [read("unified_orders", [])]}).rows("unified_orders"), [])

    def test_count_distinct_aggregate_cannot_prove_row_absence(self):
        for operation in ("count_documents", "distinct", "aggregate"):
            source = oracle.Sources({"source_reads": [read("unified_orders", [], operation=operation, count=10)]})
            with self.subTest(operation=operation), self.assertRaisesRegex(oracle.Unproved, "read_missing"):
                source.rows("unified_orders")

    def test_partial_iteration_and_zero_length_do_not_prove_absence(self):
        for requests in ([], [0]):
            source = oracle.Sources({"source_reads": [read("unified_orders", [], requested_lengths=requests)]})
            with self.subTest(requests=requests), self.assertRaisesRegex(oracle.Unproved, "completion_unproved"):
                source.rows("unified_orders")

    def test_exhausted_empty_iteration_proves_empty(self):
        source = oracle.Sources({"source_reads": [read("unified_orders", [], requested_lengths=[], cursor_exhausted=True)]})
        self.assertEqual(source.rows("unified_orders"), [])

    def test_failed_read_is_not_erased_by_successful_repeat(self):
        source = oracle.Sources({"source_reads": [read("unified_orders", [], outcome="failed"), read("unified_orders", [])]})
        with self.assertRaisesRegex(oracle.Unproved, "read_failed"):
            source.rows("unified_orders")

    def test_saved_status_filter_and_date_apply(self):
        rows = [order(), order(order_number="excluded", order_status="cancelled"),
                order(order_number="prior", order_date="2026-11-22")]
        _, chosen = oracle.settings_and_orders(source_for_orders(rows), {
            "from_date": "2026-11-23", "to_date": "2026-11-29", "filters": {}})
        self.assertEqual(len(chosen), 1)


class TestOrderFees(unittest.TestCase):
    def test_actual_fee_net_plus_actual_vat_wins_over_settings_and_wallet(self):
        result = payment([order(payment_fee_status="actual", actual_payment_fee="8", actual_payment_vat="1.20",
            raw_by_source={"salla_direct": split()})])
        self.assertEqual(result["known"], Decimal("9.20"))
        self.assertEqual(result["bases"], {"imported_actual_statement": 1})

    def test_actual_zero_and_rebate_are_preserved(self):
        result = payment([order(payment_fee_status="actual", actual_payment_fee=0, actual_payment_vat=0),
            order(order_number="rebate", payment_fee_status="actual", actual_payment_fee="-1", actual_payment_vat="-.15")])
        self.assertTrue(result["complete"])
        self.assertEqual(result["known"], Decimal("-1.15"))

    def test_missing_actual_vat_never_assumed_zero(self):
        result = payment([order(payment_fee_status="actual", actual_payment_fee=0)])
        self.assertFalse(result["complete"])
        self.assertEqual(result["priced_orders"], 0)

    def test_mixed_wallet_charges_only_external_sixty(self):
        result = payment([order(raw_by_source={"salla_direct": split()})])
        self.assertTrue(result["complete"])
        self.assertEqual(result["wallet"], Decimal("40.00"))
        self.assertEqual(result["external"], Decimal("60.00"))
        self.assertEqual(result["known"], Decimal("2.53"))

    def test_two_external_legs_charge_fixed_fee_once_each(self):
        raw = split()
        raw["payment_methods"][1]["amount"] = "30"
        raw["payment_methods"].append({"payment_method": "mada", "amount": "30", "transaction_reference": "another-fixture"})
        result = payment([order(raw_by_source={"salla_direct": raw})])
        self.assertEqual(result["known"], Decimal("3.68"))

    def test_unbalanced_wallet_is_unknown(self):
        raw = split()
        raw["payment_methods"][0]["amount"] = "39"
        result = payment([order(raw_by_source={"salla_direct": raw})])
        self.assertFalse(result["complete"])
        self.assertIn("mixed_tender_principal_conflict", result["reasons"])

    def test_missing_or_explicitly_unpaid_native_balance_is_unknown(self):
        for payment_fields in ({"method": "mada"}, {"method": "mada", "paid_amount": 0, "remaining_amount": 100, "status": "unpaid"}):
            raw = split()
            raw["payment"] = payment_fields
            result = payment([order(raw_by_source={"salla_direct": raw})])
            self.assertFalse(result["complete"])
            self.assertIn("mixed_tender_fully_paid_native_balance_unproved", result["reasons"])

    def test_missing_primary_native_method_is_unknown(self):
        raw = split()
        raw.pop("payment_method")
        raw["payment"].pop("method")
        result = payment([order(raw_by_source={"salla_direct": raw})])
        self.assertIn("mixed_tender_primary_method_unproved", result["reasons"])

    def test_native_pending_state_cannot_be_priced_as_fully_paid(self):
        raw = split()
        raw["status"] = {"slug": "awaiting_payment"}
        result = payment([order(raw_by_source={"salla_direct": raw})])
        self.assertIn("mixed_tender_payment_state_unproved", result["reasons"])

    def test_conflicting_second_order_identity_is_unknown(self):
        result = payment([order(salla_order_id="different-native", raw_by_source={"salla_direct": split()})])
        self.assertIn("mixed_tender_order_binding_conflict", result["reasons"])

    def test_stale_or_refresh_required_native_page_is_unknown(self):
        for watermark in ({"source_updated_at": "2026-11-24T18:00:00+03:00"}, {"requires_authoritative_refresh": True}):
            result = payment([order(g47_salla_snapshot=watermark, raw_by_source={"salla_direct": split()})])
            self.assertIn("mixed_tender_current_page_unproved", result["reasons"])

    def test_wallet_reference_cross_order_collision_is_unknown(self):
        raw = split()
        raw.update(id="second-native", reference_id="second-order")
        raw["payment_methods"][1]["transaction_reference"] = "second-external"
        result = payment([order(raw_by_source={"salla_direct": split()}),
            order(order_id="second-native", order_number="second-order", raw_by_source={"salla_direct": raw})])
        self.assertFalse(result["complete"])
        self.assertEqual(result["reasons"]["mixed_tender_cross_order_reference_conflict"], 2)

    def test_accepted_state_not_silently_priced_with_legacy(self):
        state = {"engine": {"provider_fee_inputs": {"orders": {"native": {"order_number": "synthetic-order"}}}},
            "provider_statement_reconciliation": {"events": {"event": {"order_id": "native"}}}}
        result = payment([order(payment_method="tabby")], states=[state])
        self.assertFalse(result["complete"])
        self.assertIn("accepted_operational_statement_requires_independent_coverage_review", result["reasons"])

    def test_new_statement_principal_event_without_legacy_acceptance_blocks_estimate(self):
        state = {"engine": {"provider_fee_inputs": {
            "orders": {"native": {"order_number": "synthetic-order"}},
            "statement_payment_events": {"principal-fee-event": {"order_id": "native", "provider": "salla"}}}},
            "provider_statement_reconciliation": {"events": {}}}
        result = payment([order()], states=[state])
        self.assertFalse(result["complete"])
        self.assertEqual(result["known"], 0)
        self.assertEqual(result["priced_orders"], 0)
        self.assertIn("accepted_operational_statement_requires_independent_coverage_review", result["reasons"])

    def test_card_net_and_tax_round_independently_from_unrounded_fee(self):
        self.assertEqual(oracle.legacy_fee(Decimal(".25"), (Decimal("2"), Decimal(0), Decimal("15")), card=True), Decimal(".01"))

    def test_policy_vat_rounds_total(self):
        p = {"percentage": "2", "fixed_amount": "1", "vat_treatment": "exclusive", "vat_rate": "15"}
        self.assertEqual(oracle.policy_fee(Decimal("60"), p), Decimal("2.53"))

    def test_policy_crossing_requires_capture_evidence(self):
        raw = split()
        raw["updated_at"] = "2026-11-26T18:00:00+03:00"
        base = {"provider": "salla", "currency": "SAR", "status": "active", "payment_method": "mada",
            "percentage": "2", "fixed_amount": "1", "vat_treatment": "exclusive", "vat_rate": "15"}
        policies = [{"policies": [{**base, "effective_from": "2026-01-01", "effective_to": "2026-11-25"},
                                 {**base, "percentage": "3", "effective_from": "2026-11-26"}]}]
        result = payment([order(raw_by_source={"salla_direct": raw})], policies=policies)
        self.assertIn("payment_policy_changed_capture_date_unproved", result["reasons"])


class TestAdEvidenceAndBank(unittest.TestCase):
    def test_bank_history_before_and_on_effective_day(self):
        setting = {"bank_commission_pct": "3", "apply_bank_commission": True,
            "bank_commission_baseline": {"bank_commission_pct": "1", "apply_bank_commission": True},
            "bank_commission_revisions": [{"effective_date": "2026-11-26", "bank_commission_pct": "3", "apply_bank_commission": True}]}
        self.assertEqual(oracle.bank_policy(setting, "google_ads", date(2026,11,25))[0], Decimal(1))
        self.assertEqual(oracle.bank_policy(setting, "google_ads", date(2026,11,26))[0], Decimal(3))

    def test_bank_missing_terms_unknown_not_default(self):
        with self.assertRaises(oracle.Unproved):
            oracle.bank_policy({}, "google_ads", date(2026,11,25))
        self.assertEqual(oracle.bank_policy(None, "google_ads", date(2026,11,25))[:2], (Decimal(0), False))

    def test_google_uses_saved_sar_not_native_or_current_fx(self):
        account, row = ad_fixture("20", currency="USD", fx="3.75")
        self.assertEqual(oracle.source_spend(row, account, {"exchange_rate_to_sar": 4}, "google_ads", NOW), Decimal(75))

    def test_google_missing_or_invalid_saved_fx_is_unknown(self):
        for value in (None, 0, "NaN", "Infinity", -1):
            account, row = ad_fixture("20", currency="USD", fx="3.75")
            row["fx_rate_to_sar"] = value
            with self.subTest(value=value), self.assertRaises(oracle.Unproved):
                oracle.source_spend(row, account, None, "google_ads", NOW)

    def test_google_sar_rate_must_be_one_and_saved_money_consistent(self):
        account, row = ad_fixture()
        row["fx_rate_to_sar"] = 3.75
        with self.assertRaisesRegex(oracle.Unproved, "saved_fx"):
            oracle.source_spend(row, account, None, "google_ads", NOW)
        row["fx_rate_to_sar"] = 1
        row["spend_sar"] = 75
        with self.assertRaisesRegex(oracle.Unproved, "sar_consistency"):
            oracle.source_spend(row, account, None, "google_ads", NOW)

    def test_google_unsupported_native_quantization_does_not_use_tiktok_rule(self):
        account, row = ad_fixture("20.1234567")
        with self.assertRaisesRegex(oracle.Unproved, "quantization"):
            oracle.source_spend(row, account, None, "google_ads", NOW)

    def test_tiktok_exact_float_projection_and_changed_native(self):
        account, row = ad_fixture("0.123456789012345678", provider="tiktok_ads")
        self.assertEqual(oracle.source_spend(row, account, None, "tiktok_ads", NOW), Decimal(str(row["spend_native"])))
        row["spend_native"] = .2
        with self.assertRaisesRegex(oracle.Unproved, "projection_conflict"):
            oracle.source_spend(row, account, None, "tiktok_ads", NOW)

    def test_missing_and_confirmed_zero_distinct(self):
        account, row = ad_fixture("0", provider="tiktok_ads")
        self.assertEqual(oracle.source_spend(row, account, None, "tiktok_ads", NOW), 0)
        row.pop("source_close_proof")
        with self.assertRaisesRegex(oracle.Unproved, "proof_missing"):
            oracle.source_spend(row, account, None, "tiktok_ads", NOW)

    def test_positive_float_underflow_rejected(self):
        account, row = ad_fixture("1e-999", provider="tiktok_ads")
        with self.assertRaisesRegex(oracle.Unproved, "projection_conflict"):
            oracle.source_spend(row, account, None, "tiktok_ads", NOW)

    def test_timezone_mismatch_never_allocates_daily_to_riyadh(self):
        account, row = ad_fixture()
        row["account_timezone"] = "UTC"
        with self.assertRaisesRegex(oracle.Unproved, "exact_boundaries_unproved"):
            oracle.source_spend(row, account, None, "google_ads", NOW)

    def test_bool_version_cannot_equal_integer_version(self):
        account, row = ad_fixture()
        row["source_close_proof"]["version"] = True
        with self.assertRaisesRegex(oracle.Unproved, "flags_invalid"):
            oracle.source_spend(row, account, None, "google_ads", NOW)

    def test_missing_account_day_preserves_known_subtotal(self):
        account, row = ad_fixture(provider="tiktok_ads")
        source = ads_source([account], {"tiktok_ads": [row]})
        result = oracle.advertising_totals(source, date(2026,11,25), date(2026,11,26), NOW)
        self.assertEqual(result["known"], Decimal(100))
        self.assertFalse(result["complete"])
        self.assertEqual(result["covered_account_days"], 1)
        self.assertEqual(result["expected_account_days"], 2)

    def test_google_dated_fee_uses_saved_sar_each_day_rounds_account_once(self):
        account, row = ad_fixture("20", currency="USD", fx="3.75")
        _, second = ad_fixture("20", day="2026-11-26", currency="USD", fx="3.75")
        setting = {"mezan_integration_account_id": "internal-fixture", "provider": "google_ads",
            "bank_commission_pct": "3", "apply_bank_commission": True,
            "bank_commission_baseline": {"bank_commission_pct": "1", "apply_bank_commission": True},
            "bank_commission_revisions": [{"effective_date": "2026-11-26", "bank_commission_pct": "3", "apply_bank_commission": True}]}
        source = ads_source([account], {"google_ads": [row, second]}, [setting])
        result = oracle.advertising_totals(source, date(2026,11,25), date(2026,11,26), NOW)
        self.assertTrue(result["complete"])
        self.assertEqual(result["known"], Decimal(150))
        self.assertEqual(result["bank_known"], Decimal(3))

    def test_providerless_account_without_recorded_scope_is_not_known_zero(self):
        source = ads_source([])
        source.reads.append(read("mezan_integration_accounts_v2", [{"ad_account_id": "1234567890", "mezan_selected": True}]))
        result = oracle.advertising_totals(source, date(2026,11,25), date(2026,11,25), NOW)
        self.assertFalse(result["complete"])
        self.assertFalse(result["bank_complete"])
        self.assertIn("ad_account_provider_scope_unproved", result["spend_reasons"])

    def test_google_partial_projection_and_connected_integration_not_known_zero(self):
        partial = {"ad_account_id": "1234567890", "mezan_selected": True, "currency": "SAR", "timezone": "Asia/Riyadh"}
        source = ads_source([], integrations=[{"connection_status": "connected", "account_selection_configured": True, "selected_account_ids": ["1234567890"]}])
        source.reads = [r for r in source.reads if not (r["collection"] == "mezan_integration_accounts_v2" and r.get("provider_scope") == "google_ads")]
        source.reads.append(read("mezan_integration_accounts_v2", [partial], provider_scope="google_ads",
            filter_fields=["user_id", "provider", "connection_status", "connection_provenance"]))
        result = oracle.advertising_totals(source, date(2026,11,25), date(2026,11,25), NOW)
        self.assertFalse(result["complete"])
        self.assertFalse(result["bank_complete"])
        self.assertIn("google_integration_selection_requires_independent_review", result["spend_reasons"])

    def test_missing_conditional_selection_reads_not_known_absence(self):
        source = oracle.Sources({"source_reads": [read("mezan_integration_accounts_v2", []), read("mezan_ad_account_cost_settings_v2", [])]})
        result = oracle.advertising_totals(source, date(2026,11,25), date(2026,11,25), NOW)
        self.assertFalse(result["complete"])
        self.assertIn("ad_provider_selection_scope_unproved", result["spend_reasons"])

    def test_connected_tiktok_false_flag_is_still_expected_and_missing_is_unknown(self):
        account, _ = ad_fixture(provider="tiktok_ads")
        account["mezan_selected"] = False
        result = oracle.advertising_totals(ads_source([account]), date(2026,11,25), date(2026,11,25), NOW)
        self.assertEqual(result["expected_account_days"], 1)
        self.assertFalse(result["complete"])
        self.assertIn("ad_selected_account_day_missing", result["spend_reasons"])

    def test_connected_tiktok_false_flag_observation_is_counted(self):
        account, row = ad_fixture(provider="tiktok_ads")
        account["mezan_selected"] = False
        result = oracle.advertising_totals(ads_source([account], {"tiktok_ads": [row]}), date(2026,11,25), date(2026,11,25), NOW)
        self.assertTrue(result["complete"])
        self.assertEqual(result["known"], Decimal(100))

    def test_failed_google_native_read_cannot_be_empty_zero(self):
        source = ads_source([])
        for record in source.reads:
            if record["collection"] == oracle.AD_COLLECTIONS["google_ads"]:
                record["outcome"] = "failed"
        result = oracle.advertising_totals(source, date(2026,11,25), date(2026,11,25), NOW)
        self.assertFalse(result["complete"])
        self.assertFalse(result["bank_complete"])

    def test_missing_google_settings_scope_does_not_invent_default_zero_fee(self):
        account, row = ad_fixture()
        result = oracle.advertising_totals(ads_source([account], {"google_ads": [row]}), date(2026,11,25), date(2026,11,25), NOW)
        self.assertTrue(result["complete"])
        self.assertFalse(result["bank_complete"])
        self.assertIn("ad_bank_default_source_scope_unproved", result["bank_reasons"])

    def test_missing_cost_setting_identity_is_unknown(self):
        account, row = ad_fixture()
        result = oracle.advertising_totals(ads_source([account], {"google_ads": [row]}, [{"bank_commission_pct": 0, "apply_bank_commission": False}]), date(2026,11,25), date(2026,11,25), NOW)
        self.assertFalse(result["complete"])
        self.assertFalse(result["bank_complete"])
        self.assertIn("ad_cost_setting_identity_missing", result["bank_reasons"])


class TestProfitAndReport(unittest.TestCase):
    def calculation(self, **extra):
        return oracle.profit_arithmetic(sales=100, order_fees=5, ad_spend=20, known_ad_bank_fees=2,
            product_cost=10, shipping_cost=3, operating_cost=4,
            sales_complete=True, order_fees_complete=extra.get("order_fees_complete", True),
            ad_amount_known=extra.get("ad_amount_known", True), product_cost_complete=True, cohort_complete=True)

    def test_known_fees_subtracted_once(self):
        result = self.calculation()
        self.assertEqual(result, {"known_combined_fees": Decimal(7), "net_profit": Decimal(56)})

    def test_unknown_spend_keeps_known_fees_but_null_profit(self):
        result = self.calculation(ad_amount_known=False)
        self.assertEqual(result["known_combined_fees"], Decimal(7))
        self.assertIsNone(result["net_profit"])

    def test_unknown_order_fees_null_profit(self):
        self.assertIsNone(self.calculation(order_fees_complete=False)["net_profit"])

    def test_unknown_ad_bank_commission_is_not_a_profit_mask(self):
        # The input is the proved subtotal, so unknown extra commission neither
        # becomes zero evidence nor masks known-spend profit.
        self.assertEqual(self.calculation()["net_profit"], Decimal(56))

    def test_source_sha_mismatch_blocks(self):
        with self.assertRaisesRegex(oracle.Unproved, "identity_mismatch"):
            oracle.reconcile({"metadata": {"source_sha": "b"*40}}, SHA)

    def test_full_report_remains_nonaccepting_for_unpriced_cost_authority(self):
        reads = source_for_orders([order(payment_fee_status="actual", actual_payment_fee=2, actual_payment_vat=".30")]).reads
        reads += ads_source([]).reads
        capture = {"metadata": {"source_sha": SHA, "from_date": "2026-11-23", "to_date": "2026-11-29",
            "timezone": "Asia/Riyadh", "snapshot_read_concern": True, "completed_at": NOW.isoformat(), "filters": {}},
            "source_reads": reads, "audit": {"blocked_operations": {}}, "candidate": {"totals": {
                "total_sales": 100, "total_payment_fees": 2.3, "ad_bank_commission_fees": 0, "total_ads_cost": 0,
                "net_profit": 999999}, "payment_fee_authority": {"known_payment_fees_sar": 2.3}}}
        result = oracle.reconcile(capture, SHA)
        self.assertFalse(result["independent_acceptance"])
        self.assertFalse(result["period_closed_at_snapshot"])
        self.assertEqual(result["comparisons"]["order_payment_known_fees"]["status"], "match")
        self.assertEqual(result["comparisons"]["net_profit"]["status"], "unsupported_or_unknown")
        self.assertNotIn("synthetic-order", json.dumps(result))
        self.assertNotIn("owner-fixture", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
