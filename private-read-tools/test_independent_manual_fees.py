"""Synthetic independent fee equations and source-priority boundaries."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import unittest
import zlib

from bson import BSON

import independent_manual_fees as fees
from test_independent_week_oracle import split


OWNER = "owner-fixture"
NOW = datetime(2026, 11, 29, 18, tzinfo=timezone.utc)


def identity(*parts):
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def order(**extra):
    return {"user_id": OWNER, "order_number": "synthetic-order", "order_id": "synthetic-native",
            "order_date": "2026-11-25", "currency": "SAR", "original_currency": "SAR",
            "payment_method": "mada", "total_amount": "100", "original_total_amount": "100",
            "total_amount_sar": "100.00", **extra}


def settings(**extra):
    return {"user_id": OWNER, "payment_fee_defaults_version": fees.VERSION,
            "payment_methods": [{"name": "mada", "commission_percent": "2", "fixed_fee": "1", "vat_percent": "15"}], **extra}


def tariff(**extra):
    return {"id": "policy-one", "provider": "salla", "currency": "SAR", "status": "active",
            "effective_from": "2026-01-01", "effective_to": None, "payment_method": "mada",
            "event_type": "capture", "percentage": "2", "fixed_amount": "1", "vat_treatment": "exclusive",
            "vat_rate": "15", **extra}


def policy_rows(policies=None, mode=None):
    rows = []
    if mode:
        rows.append({"_id": identity(OWNER, "fee_source_mode"), "user_id": OWNER, "fee_source_mode": mode})
    for provider in {p["provider"] for p in policies or []}:
        rows.append({"_id": identity(OWNER, provider, "SAR"), "user_id": OWNER, "provider": provider,
                     "currency": "SAR", "policies": [p for p in policies if p["provider"] == provider]})
    return rows


class Reader:
    def __init__(self, **collections):
        self.rows = {"mz2_provider_fee_policies_v2": [], "operational_balance_states_v1": [], **collections}
        self.queries = []

    def __call__(self, collection, query):
        self.queries.append((collection, deepcopy(query)))
        if collection not in self.rows:
            raise ValueError("source_scope_missing")
        return deepcopy([row for row in self.rows[collection] if all(row.get(k) == v for k, v in query.items())])


def result(orders=None, source=None, saved=None):
    return fees.compute_fees(OWNER, [order()] if orders is None else orders, saved or settings(), source or Reader(),
                             as_of=NOW, period_end="2026-11-29")


def actual_fixture(fee="8", vat="1.20"):
    row = order(payment_fee_status="actual", last_settlement_file_id="file-fixture", settlement_source="salla",
                last_settlement_applied_at=datetime(2026, 11, 28, 12, tzinfo=timezone.utc),
                actual_payment_method="mada", actual_gross_amount="100", actual_payment_fee=fee,
                actual_payment_vat=vat, actual_net_amount="90.80", actual_refund_amount="0",
                actual_partial_refund_amount="0", actual_canceled_amount="0")
    entry = {k: deepcopy(v) for k, v in row.items() if k.startswith("actual_")}
    entry.update(id="entry-fixture", file_id="file-fixture", user_id=OWNER, provider="salla", matched=True,
                 order_number=row["order_number"], event_type="sale",
                 created_at=datetime(2026, 11, 28, 12, 0, 2, tzinfo=timezone.utc))
    file = {"id": "file-fixture", "user_id": OWNER, "provider": "salla", "file_hash": "a" * 64, "rows": 1,
            "uploaded_at": datetime(2026, 11, 28, 12, 0, 1, tzinfo=timezone.utc)}
    return row, Reader(settlement_files=[file], settlement_entries=[entry])


class TestManualFees(unittest.TestCase):
    def test_custom_legacy_card_and_wallet_external_principal(self):
        self.assertEqual(result()["total"], Decimal("3.45"))
        item = order(raw_by_source={"salla_direct": split()})
        answer = result([item])
        self.assertEqual((answer["total"], answer["wallet"], answer["external"]),
                         (Decimal("2.53"), Decimal("40.00"), Decimal("60.00")))

    def test_actual_fee_and_vat_priority_including_zero_and_signed_rebate(self):
        for net, tax, expected in (("8", "1.20", "9.20"), ("0", "0", "0.00"), ("-1", "-.15", "-1.15")):
            row, read = actual_fixture(net, tax)
            del read.rows["mz2_provider_fee_policies_v2"]
            answer = result([row], read)
            self.assertTrue(answer["complete"])
            self.assertEqual(answer["total"], Decimal(expected))
            self.assertFalse(answer["principal_complete"])
            self.assertEqual(answer["principal_priced_orders"], 0)
            self.assertEqual(answer["principal_unpriced_orders"], 1)
            self.assertEqual((answer["wallet"], answer["external"]), (Decimal(0), Decimal(0)))

    def test_actual_link_is_latest_file_only_and_not_all_historic_rows(self):
        row, read = actual_fixture()
        old = deepcopy(read.rows["settlement_entries"][0]); old.update(id="older", file_id="old-file", actual_payment_fee="999")
        read.rows["settlement_entries"].append(old)
        self.assertEqual(result([row], read)["total"], Decimal("9.20"))

    def test_actual_missing_vat_file_owner_and_source_mismatch_fail(self):
        for mutation in ("vat", "file", "owner", "provider", "promoted"):
            row, read = actual_fixture()
            if mutation == "vat": del read.rows["settlement_entries"][0]["actual_payment_vat"]
            elif mutation == "file": read.rows["settlement_files"] = []
            elif mutation == "owner": read.rows["settlement_entries"][0]["user_id"] = "foreign"
            elif mutation == "provider": read.rows["settlement_files"][0]["provider"] = "tamara"
            else: row["actual_payment_fee"] = "7"
            with self.subTest(mutation=mutation):
                answer = result([row], read)
                self.assertFalse(answer["evidence_complete"])
                self.assertIsNone(answer["total"])

    def test_actual_datetime_type_and_capture_sequence_required(self):
        row, read = actual_fixture()
        row["last_settlement_applied_at"] = row["last_settlement_applied_at"].isoformat()
        self.assertIn("actual_fee_import_datetime_unproved", result([row], read)["reasons"])
        row, read = actual_fixture()
        read.rows["settlement_files"][0]["uploaded_at"] = NOW
        self.assertIn("actual_fee_import_sequence_unproved", result([row], read)["reasons"])

    def test_statement_purchase_and_bank_settlement_charge_do_not_price_order(self):
        row, read = actual_fixture()
        for event in ("salla_purchase", "settlement_fee"):
            excluded = deepcopy(read.rows["settlement_entries"][0]); excluded.update(id=event, event_type=event, actual_payment_fee="999")
            read.rows["settlement_entries"].append(excluded)
        self.assertEqual(result([row], read)["total"], Decimal("9.20"))

    def test_actual_cross_order_reference_conflict_cannot_be_hidden(self):
        row, read = actual_fixture()
        row["raw_by_source"] = {"salla_direct": split()}
        second = order(order_number="second", raw_by_source={"salla_direct": split()})
        answer = result([row, second], read)
        self.assertEqual(answer["reasons"]["fee_cross_order_reference_conflict"], 2)
        self.assertEqual(answer["known"], 0)

    def test_settings_defaults_upgrade_only_exact_old_tuple(self):
        old = settings(payment_fee_defaults_version="old", payment_methods=[
            {"name": "tabby", "commission_percent": 5, "fixed_fee": 0, "vat_percent": 15},
            {"name": "mada", "commission_percent": 3, "fixed_fee": 2, "vat_percent": 15}])
        effective = fees.effective_settings(old)
        by_name = {fees.method_key(row["name"]): row for row in effective["payment_methods"]}
        self.assertEqual(by_name["tabby"]["fixed_fee"], "1")
        self.assertEqual(by_name["mada"]["commission_percent"], 3)
        self.assertEqual(len(by_name), 14)
        self.assertEqual(old["payment_methods"][0]["fixed_fee"], 0)

    def test_same_version_still_appends_missing_methods_but_preserves_terms(self):
        current = settings(payment_methods=[{"name": "tabby", "commission_percent": 5, "fixed_fee": 0, "vat_percent": 15}])
        output = fees.effective_settings(current)
        self.assertEqual(output["payment_methods"][0]["fixed_fee"], 0)
        self.assertEqual(len(output["payment_methods"]), 14)

    def test_dated_policy_estimate_and_capture_date_crossing(self):
        policies = [tariff(effective_to="2026-11-25"), tariff(id="later", percentage="3", effective_from="2026-11-26")]
        read = Reader(mz2_provider_fee_policies_v2=policy_rows(policies))
        raw = {"currency": "SAR", "payment_method": "mada", "created_at": "2026-11-25T09:00:00+03:00",
               "updated_at": "2026-11-26T12:00:00+03:00", "payment": {"method": "mada"}}
        crossing = result([order(raw_by_source={"salla_direct": raw})], read)
        self.assertIn("fee_policy_change_requires_capture_evidence", crossing["reasons"])
        raw["payment"].update(status="paid", paid_amount="100", paid_at="2026-11-26T10:00:00+03:00", reference="payment-ref")
        captured = result([order(raw_by_source={"salla_direct": raw})], read)
        self.assertEqual(captured["total"], Decimal("4.60"))
        self.assertTrue(captured["evidence_complete"])

    def test_paid_status_or_reference_alone_never_invents_capture_day(self):
        raw = {"currency": "SAR", "payment_method": "mada", "created_at": "2026-11-25T09:00:00+03:00",
               "payment": {"method": "mada", "status": "paid", "paid_amount": "100", "reference": "ref"}}
        read = Reader(mz2_provider_fee_policies_v2=policy_rows([tariff()]))
        answer = result([order(raw_by_source={"salla_direct": raw})], read)
        self.assertIn("dated_native_capture_requires_independent_review", answer["reasons"])

    def test_explicit_capture_binds_date_amount_and_unique_identity(self):
        raw = {"currency": "SAR", "payment_method": "mada", "created_at": "2026-11-25T09:00:00+03:00",
               "payment": {"method": "mada", "captures": [{"id": "cap", "amount": "100", "currency": "SAR", "captured_at": "2026-11-25T10:00:00+03:00"}]}}
        read = Reader(mz2_provider_fee_policies_v2=policy_rows([tariff()]))
        self.assertEqual(result([order(raw_by_source={"salla_direct": raw})], read)["total"], Decimal("3.45"))
        for field, value in (("amount", "99"), ("captured_at", "2026-11-24T10:00:00+03:00"), ("currency", "USD")):
            changed = deepcopy(raw); changed["payment"]["captures"][0][field] = value
            self.assertFalse(result([order(raw_by_source={"salla_direct": changed})], read)["evidence_complete"])

    def test_policy_component_rounding_uses_each_independent_fee_leg(self):
        parts = [{"id": str(i), "percentage": rate, "fixed_amount": fixed,
                  "vat_treatment": "exclusive", "vat_rate": "15"}
                 for i, (rate, fixed) in enumerate((("4.99", "0"), ("2", "0"), ("0", "1")))]
        policy = tariff(provider="tabby", payment_method=None, fee_model_version=2, percentage="6.99", fixed_amount="1",
                        confirmed_by="owner-fixture", confirmed_at="2026-01-01T00:00:00Z", evidence="synthetic-terms", components=parts)
        read = Reader(mz2_provider_fee_policies_v2=policy_rows([policy]))
        self.assertEqual(result([order(payment_method="tabby")], read)["total"], Decimal("9.19"))
        policy["components"][0]["percentage"] = "5"
        self.assertFalse(result([order(payment_method="tabby")], Reader(mz2_provider_fee_policies_v2=policy_rows([policy])))["evidence_complete"])

    def test_policy_mode_is_bound_to_deterministic_bucket(self):
        stray = {"_id": "not-the-mode-key", "user_id": OWNER, "fee_source_mode": "mz2_policies"}
        self.assertEqual(result(source=Reader(mz2_provider_fee_policies_v2=[stray]))["total"], Decimal("3.45"))
        answer = result(source=Reader(mz2_provider_fee_policies_v2=policy_rows(mode="mz2_policies")))
        self.assertFalse(answer["complete"])

    def test_missing_operational_scope_never_means_no_statement_authority(self):
        read = Reader(); del read.rows["operational_balance_states_v1"]
        self.assertIn("fee_source_read_unverified", result(source=read)["reasons"])

    def test_accepted_statement_priority_is_unknown_until_its_proof_is_priced(self):
        state = {"_id": OWNER, "owner_id": OWNER, "status": "active", "revision": 1,
                 "started_at": "2026-11-01T00:00:00Z",
                 "engine": {"provider_fee_inputs": {"orders": {"native": {"order_number": "synthetic-order"}},
                             "statement_payment_events": {"event": {"order_id": "native"}}},
                            "as_of": "2026-11-29T12:00:00Z",
                            "statement_payment_fee_event_count": 1}, "provider_statement_reconciliation": {"events": {}}}
        answer = result(source=Reader(operational_balance_states_v1=[state]))
        self.assertIn("accepted_operational_statement_fee_requires_proof_review", answer["reasons"])
        actual, read = actual_fixture()
        read.rows["operational_balance_states_v1"] = [state]
        answer = result([actual], read)
        self.assertFalse(answer["evidence_complete"])
        self.assertEqual(answer["known"], Decimal(0))
        self.assertIn("accepted_operational_statement_fee_requires_proof_review", answer["reasons"])
        del read.rows["operational_balance_states_v1"]
        self.assertIn("fee_source_read_unverified", result([actual], read)["reasons"])
        self.assertIsNone(answer["total"])

    def test_packed_authority_integrity_is_required_before_empty_or_relevant_scan(self):
        inputs = {"orders": {"native": {"order_number": "synthetic-order"}}, "statement_payment_events": {"e": {"order_id": "native"}}}
        data = BSON.encode({"owner_id": OWNER, "fields": {"provider_fee_inputs": inputs}})
        state = {"_id": OWNER, "owner_id": OWNER, "status": "active", "revision": 1,
                 "started_at": "2026-11-01T00:00:00Z",
                 "engine": {"provider_fee_inputs": {"stored_in_financial_snapshot_v1": True}, "as_of": "2026-11-29T12:00:00Z"},
                 "packed_financial_snapshot_v1": {"version": 1, "fields": ["provider_fee_inputs"], "size": len(data),
                     "sha256": hashlib.sha256(data).hexdigest(), "data": zlib.compress(data)}}
        answer = result(source=Reader(operational_balance_states_v1=[state]))
        self.assertIn("accepted_operational_statement_fee_requires_proof_review", answer["reasons"])
        state["packed_financial_snapshot_v1"]["sha256"] = "0" * 64
        self.assertIn("operational_fee_packet_integrity_failed", result(source=Reader(operational_balance_states_v1=[state]))["reasons"])
        del state["packed_financial_snapshot_v1"]
        self.assertIn("operational_fee_packet_missing", result(source=Reader(operational_balance_states_v1=[state]))["reasons"])

    def test_waiting_business_state_does_not_certify_zero_fee(self):
        answer = result([order(payment_method="waiting")])
        self.assertTrue(answer["evidence_complete"])
        self.assertFalse(answer["complete"])
        self.assertIsNone(answer["total"])
        self.assertEqual(answer["unknown_reasons"], {"payment_awaiting_collection": 1})

    def test_duplicate_and_malformed_settings_never_silently_choose_one(self):
        saved = settings(); saved["payment_methods"] *= 2
        self.assertIn("payment_settings_alias_ambiguous", result(saved=saved)["reasons"])
        self.assertFalse(result([order(raw_by_source={"salla_direct": {"payment_methods": 3}})])["evidence_complete"])

    def test_unrecognized_saved_alias_cannot_synthesize_a_competing_default(self):
        saved = settings(payment_methods=[{"name": "البطاقة الإئتمانية",
            "commission_percent": "5", "fixed_fee": "1", "vat_percent": "15"}])
        answer = result([order(payment_method="credit card")], saved=saved)
        self.assertFalse(answer["evidence_complete"])
        self.assertIsNone(answer["total"])
        self.assertEqual(answer["known"], Decimal("0.00"))
        self.assertEqual(answer["reasons"], {"payment_settings_alias_requires_review": 1})
        # A corroborated imported fee still has priority over unrelated
        # unpriced tariff settings; it does not claim native principal coverage.
        actual, read = actual_fixture()
        actual_answer = result([actual], read, saved=saved)
        self.assertTrue(actual_answer["complete"])
        self.assertEqual(actual_answer["total"], Decimal("9.20"))

    def test_future_unrelated_operational_event_blocks_false_tariff_absence(self):
        state = {"_id": OWNER, "owner_id": OWNER, "status": "active", "revision": 1,
                 "started_at": "2026-11-01T00:00:00Z", "engine": {"as_of": "2026-11-30T00:00:00Z",
                 "provider_fee_inputs": {"orders": {"native": {"order_number": "different-order"}},
                 "statement_payment_events": {"event": {"order_id": "native"}}}}}
        answer = result(source=Reader(operational_balance_states_v1=[state]))
        self.assertIn("operational_fee_source_future", answer["reasons"])
        self.assertIsNone(answer["total"])

    def test_noncent_fixed_terms_are_not_independently_certified(self):
        saved = settings(); saved["payment_methods"][0]["fixed_fee"] = "1.001"
        self.assertIn("payment_settings_fixed_fee_precision_invalid", result(saved=saved)["reasons"])


if __name__ == "__main__":
    unittest.main()
