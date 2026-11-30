"""Synthetic partial-output boundaries; no merchant data or network."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import unittest

import observed_ui_partial as p

HELPERS = Path(os.environ.get("PARTIAL_UI_HELPERS", str(Path(__file__).parent)))
OWNER = "synthetic-owner"
NOW = "2026-11-30T08:00:00+00:00"
CAPTURED = "2026-11-30T07:00:00+00:00"


def capture(name, rows, *, complete=True):
    return dict(collection=name, capture_kind="manual_ui", captured_at=CAPTURED,
        scope={"user_id": OWNER}, expected_count=len(rows), ui_page_complete=complete,
        original_id_type_unproven=True, documents=[dict(ui_doc_id=f"{name}-{i}",
        raw_json=json.dumps(row), omitted_secret_paths=[]) for i, row in enumerate(rows)])


def fixture(party="tiktok_ads", amount=100):
    key = "1234567890" if party == "google_ads" else "synthetic-account"
    currency = "USD" if party == "google_ads" else "SAR"
    source_mode = {"tiktok_ads":"tiktok_marketing_reporting_v2", "google_ads":"google_ads_reporting_v1"}[party]
    observed = "2026-11-24T01:00:00+00:00"
    proof = dict(version=1, complete=True, account_id=key, business_date="2026-11-23",
        timezone="Asia/Riyadh", currency=currency, spend_native=str(amount), provider_row_count=1,
        explicit_spend_present=True, complete_response=True, zero_confirmed=amount==0,
        observed_at=observed, source_mode=source_mode, reason=None)
    proof["fingerprint"] = hashlib.sha256(json.dumps(proof, sort_keys=True,
        ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    account = dict(user_id=OWNER, provider=party, ad_account_id=key, external_account_id=key,
        mezan_integration_account_id="binding", connection_status="connected", connection_provenance="api_connection",
        mezan_selected=True, currency=currency, timezone="Asia/Riyadh")
    setting = dict(user_id=OWNER, provider=party, external_account_id=key, mezan_integration_account_id="binding",
        native_currency=currency, exchange_rate_to_sar=4 if currency=="USD" else 1,
        apply_bank_commission=True, bank_commission_pct=2)
    fact = dict(user_id=OWNER, provider=party, ad_account_id=key, date="2026-11-23", source_mode=source_mode,
        account_timezone="Asia/Riyadh", currency_native=currency, spend_native=float(amount), observed_at=observed,
        source_close_proof=proof, spend_sar=round(amount*3.75,2), fx_rate_to_sar=3.75)
    name = "mezan_google_ads_performance_daily_v2" if party == "google_ads" else "mezan_tiktok_performance_daily_v2"
    return [capture("settings", [dict(user_id=OWNER, report_included_statuses=[])]),
        capture("mezan_integration_accounts_v2", [account]), capture("mezan_integrations_v2", []),
        capture("mezan_ad_account_cost_settings_v2", [setting]), capture(name,[fact]),
        capture("unified_orders", [dict(user_id=OWNER,order_number="order-one",order_date="2026-11-23",
            total_amount=100,currency="SAR")], complete=False)]


class PartialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.helpers = p.modules(HELPERS)

    def run_rows(self, captures):
        config = dict(owner_id=OWNER, source_sha="a"*40, from_date="2026-11-23", to_date="2026-11-29", as_of=NOW)
        return p.compute(config, p.collect(config, captures), self.helpers)

    def test_observed_positive_and_cohort_never_become_weekly_acceptance(self):
        result = self.run_rows(fixture())
        part = result["ads"]["tiktok_ads"]
        self.assertEqual(part["native_spend_on_observed_rows_sar"], Decimal("100.00"))
        self.assertEqual(part["bank_fee_on_observed_rows_sar"], Decimal("2.00"))
        self.assertEqual(part["certified_account_days"], 1)
        self.assertEqual(result["cohort"]["known_sales_on_observed_orders_sar"], Decimal("100.00"))
        self.assertFalse(result["whole_week_complete"])
        self.assertFalse(result["atomic_snapshot"])
        self.assertFalse(result["bson_type_fidelity_verified"])
        self.assertFalse(result["independent_acceptance"])
        self.assertIsNone(result["order_payment_fees"])
        self.assertIsNone(result["net_profit"])

    def test_zero_missing_and_duplicate_are_distinct(self):
        result = self.run_rows(fixture(amount=0))
        self.assertEqual(result["ads"]["tiktok_ads"]["native_spend_on_observed_rows_sar"], 0)
        self.assertEqual(result["ads"]["tiktok_ads"]["explicit_zero_days"], 1)
        captures = fixture(); captures[4]["documents"] = []
        self.assertIsNone(self.run_rows(captures)["ads"]["tiktok_ads"]["native_spend_on_observed_rows_sar"])
        captures = fixture(); extra = deepcopy(captures[4]["documents"][0]); extra["ui_doc_id"] += "-other"
        captures[4]["documents"].append(extra)
        part = self.run_rows(captures)["ads"]["tiktok_ads"]
        self.assertIsNone(part["native_spend_on_observed_rows_sar"])
        self.assertEqual(part["reasons"]["duplicate_observed_account_day"], 1)

    def test_unknown_policy_or_incomplete_metadata_is_not_known_zero(self):
        captures = fixture()
        row = json.loads(captures[3]["documents"][0]["raw_json"])
        row.update(apply_bank_commission=None, bank_commission_pct=None)
        captures[3]["documents"][0]["raw_json"] = json.dumps(row)
        part = self.run_rows(captures)["ads"]["tiktok_ads"]
        self.assertEqual(part["native_spend_on_observed_rows_sar"], 100)
        self.assertIsNone(part["bank_fee_on_observed_rows_sar"])
        captures[3]["ui_page_complete"] = False
        self.assertIsNone(self.run_rows(captures)["ads"]["tiktok_ads"]["native_spend_on_observed_rows_sar"])

    def test_google_uses_proved_saved_sar_and_invalid_owner_is_blocked(self):
        captures = fixture("google_ads",20)
        part = self.run_rows(captures)["ads"]["google_ads"]
        self.assertEqual(part["native_spend_on_observed_rows_sar"], Decimal("75.00"))
        self.assertEqual(part["bank_fee_on_observed_rows_sar"], Decimal("1.50"))
        row = json.loads(captures[4]["documents"][0]["raw_json"]); row["user_id"] = "wrong-owner"
        captures[4]["documents"][0]["raw_json"] = json.dumps(row)
        with self.assertRaisesRegex(p.PartialGap,"document_owner_or_shape_invalid"):
            self.run_rows(captures)


if __name__ == "__main__":
    unittest.main()
