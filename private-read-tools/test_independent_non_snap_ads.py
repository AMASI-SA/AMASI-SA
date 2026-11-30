"""Synthetic independent ad source/currency/selection checks, no candidate imports."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import unittest

import independent_non_snap_ads as a

OWNER = "synthetic-owner"
START, END = date(2026, 11, 23), date(2026, 11, 24)
NOW = datetime(2026, 11, 30, 8, tzinfo=timezone.utc)
IDS = {"meta_ads": "meta-one", "tiktok_ads": "tiktok-one", "google_ads": "1234567890"}


def matches(row, query):
    for key, expected in query.items():
        actual = row.get(key)
        if isinstance(expected, dict):
            for op, value in expected.items():
                if op == "$in" and actual not in value: return False
                if op == "$gte" and (actual is None or actual < value): return False
                if op == "$lte" and (actual is None or actual > value): return False
                if op not in {"$in", "$gte", "$lte"}: raise AssertionError("unsupported synthetic query")
        elif actual != expected:
            return False
    return True


class Reads:
    def __init__(self, data):
        self.data = deepcopy(data)
        self.calls = []
    def __call__(self, collection, query):
        self.calls.append((collection, deepcopy(query)))
        if collection not in self.data: raise RuntimeError("synthetic missing scope")
        return deepcopy([r for r in self.data[collection] if matches(r, query)])


def rehash(proof):
    proof.pop("fingerprint", None)
    proof["fingerprint"] = hashlib.sha256(json.dumps(proof, sort_keys=True, ensure_ascii=False,
        separators=(",", ":")).encode()).hexdigest()


def fact(party, key, day, native=10, *, currency="USD", fx=3.75, observed=None):
    observed = observed or (datetime.combine(day + timedelta(days=1), datetime.min.time(), timezone.utc) + timedelta(hours=1)).isoformat()
    proof = dict(version=1, complete=True, account_id=key, business_date=day.isoformat(), timezone="Asia/Riyadh",
        currency=currency, spend_native=format(Decimal(str(native)).normalize(), "f"), provider_row_count=1,
        explicit_spend_present=True, complete_response=True, zero_confirmed=native == 0,
        observed_at=observed, source_mode=a.MODES[party], reason=None)
    rehash(proof)
    return dict(user_id=OWNER, provider=party, ad_account_id=key, date=day.isoformat(), source_mode=a.MODES[party],
        account_timezone="Asia/Riyadh", currency_native=currency, spend_native=float(native),
        spend_sar=round(float(native) * fx, 2), fx_rate_to_sar=fx,
        source_close_proof=proof, observed_at=observed)


def fixture(parties=None):
    parties = parties or list(IDS)
    data = {a.ACCOUNTS: [], a.INTEGRATIONS: [], a.SETTINGS: [], a.DAILY: [], **{c: [] for c in a.FACTS.values()}}
    for party in parties:
        key = IDS[party]
        data[a.ACCOUNTS].append(dict(user_id=OWNER, provider=party, ad_account_id=key, external_account_id=key,
            mezan_integration_account_id="internal-"+key, connection_status="connected",
            connection_provenance="api_connection", mezan_selected=True, currency="USD", timezone="Asia/Riyadh"))
        data[a.SETTINGS].append(dict(user_id=OWNER, provider=party, external_account_id=key,
            mezan_integration_account_id="internal-"+key, native_currency="USD", exchange_rate_to_sar=4,
            bank_commission_pct=2, apply_bank_commission=True))
        for day, amount in ((START, 10), (END, 20)):
            data[a.FACTS[party]].append(fact(party, key, day, amount))
    return data


class NonSnapTests(unittest.TestCase):
    def compute(self, data, now=NOW):
        return a.compute_non_snap_ads(OWNER, START, END, Reads(data), as_of=now)

    def test_three_platforms_keep_google_saved_sar_and_correct_account_fees(self):
        result = self.compute(fixture())
        self.assertTrue(result["evidence_complete"])
        self.assertTrue(result["complete"])
        self.assertEqual(result["providers"]["meta_ads"]["total"], Decimal("120.00"))
        self.assertEqual(result["providers"]["tiktok_ads"]["total"], Decimal("120.00"))
        self.assertEqual(result["providers"]["google_ads"]["total"], Decimal("112.50"))
        self.assertEqual(result["total"], Decimal("352.50"))
        self.assertEqual(result["bank_known"], Decimal("7.05"))

    def test_missing_native_capture_never_becomes_known_zero(self):
        data = fixture(); del data[a.FACTS["tiktok_ads"]]
        result = self.compute(data)
        self.assertFalse(result["evidence_complete"])
        self.assertIsNone(result["total"])
        self.assertFalse(result["providers"]["tiktok_ads"]["amount_available"])

    def test_tiktok_uses_all_connected_api_accounts_meta_only_selected(self):
        data = fixture(["meta_ads", "tiktok_ads"])
        for row in data[a.ACCOUNTS]: row["mezan_selected"] = False
        result = self.compute(data)
        self.assertEqual(result["providers"]["meta_ads"]["total"], 0)
        self.assertEqual(result["providers"]["tiktok_ads"]["total"], Decimal("120.00"))
        self.assertEqual(result["expected_account_days"], 2)

    def test_missing_day_keeps_source_subtotal_but_never_claims_total(self):
        data = fixture(["tiktok_ads"]); data[a.FACTS["tiktok_ads"]].pop()
        part = self.compute(data)["providers"]["tiktok_ads"]
        self.assertTrue(part["evidence_complete"])
        self.assertEqual(part["source_known_spend"], Decimal("40.00"))
        self.assertIsNone(part["total"])
        self.assertFalse(part["amount_available"])
        self.assertEqual(part["covered_account_days"], 1)

    def test_duplicate_native_day_is_not_counted_twice(self):
        data = fixture(["tiktok_ads"]); data[a.FACTS["tiktok_ads"]].append(deepcopy(data[a.FACTS["tiktok_ads"]][0]))
        part = self.compute(data)["providers"]["tiktok_ads"]
        self.assertIsNone(part["total"])
        self.assertEqual(part["known"], Decimal("80.00"))
        self.assertIn("ad_account_day_duplicate", part["spend_reasons"])

    def test_confirmed_zero_survives_unknown_bank_rate_but_missing_proof_does_not(self):
        for party in a.FACTS:
            with self.subTest(party=party):
                data = fixture([party])
                data[a.SETTINGS][0].update(bank_commission_pct=None, apply_bank_commission=None)
                data[a.FACTS[party]] = [fact(party, IDS[party], d, 0) for d in (START, END)]
                part = self.compute(data)["providers"][party]
                self.assertEqual(part["total"], 0)
                self.assertTrue(part["bank_complete"])
                self.assertEqual(part["explicit_zero_days"], 2)
                for row in data[a.FACTS[party]]: row.pop("source_close_proof")
                part = self.compute(data)["providers"][party]
                self.assertIsNone(part["total"])
                self.assertEqual(part["explicit_zero_days"], 0)

    def test_known_google_fee_is_retained_when_other_platform_policy_unknown(self):
        data = fixture()
        for setting in data[a.SETTINGS]:
            if setting["provider"] != "google_ads": setting.update(bank_commission_pct=None, apply_bank_commission=None)
        result = self.compute(data)
        self.assertTrue(result["amount_available"])
        self.assertTrue(result["evidence_complete"])
        self.assertFalse(result["bank_complete"])
        self.assertEqual(result["bank_known"], Decimal("2.25"))
        self.assertEqual(result["total"], Decimal("352.50"))

    def test_effective_rate_buckets_are_rounded_before_combining_fees(self):
        data = fixture(["meta_ads"])
        data[a.ACCOUNTS][0]["currency"] = "SAR"
        data[a.SETTINGS][0].update(native_currency="SAR", exchange_rate_to_sar=1, bank_commission_pct=0.2,
            bank_commission_baseline={"bank_commission_pct": 0.1, "apply_bank_commission": True},
            bank_commission_revisions=[{"effective_date": END.isoformat(), "bank_commission_pct": 0.2, "apply_bank_commission": True}])
        data[a.FACTS["meta_ads"]] = [fact("meta_ads", IDS["meta_ads"], START, 3, currency="SAR", fx=1),
                                    fact("meta_ads", IDS["meta_ads"], END, 1.5, currency="SAR", fx=1)]
        result = self.compute(data)
        self.assertTrue(result["complete"])
        self.assertEqual(result["total"], Decimal("4.50"))
        self.assertEqual(result["bank_known"], Decimal("0.00"))

    def test_known_dated_bucket_survives_unknown_day_in_same_account(self):
        for party in IDS:
            for known_first in (False, True):
                for zero_unknown_day in (False, True):
                    with self.subTest(party=party, known_first=known_first, zero_unknown_day=zero_unknown_day):
                        data = fixture([party])
                        known = {"bank_commission_pct": 2, "apply_bank_commission": True}
                        unknown = {"bank_commission_pct": None, "apply_bank_commission": True}
                        baseline, revised = (known, unknown) if known_first else (unknown, known)
                        data[a.SETTINGS][0].update(**revised, bank_commission_baseline=deepcopy(baseline),
                            bank_commission_revisions=[{"effective_date": END.isoformat(), **revised}])
                        if zero_unknown_day:
                            unknown_day = END if known_first else START
                            data[a.FACTS[party]][1 if known_first else 0] = fact(party, IDS[party], unknown_day, 0)
                        result = self.compute(data)
                        part = result["providers"][party]
                        # Known USD10 or USD20: Google keeps saved3.75; the other
                        # providers use the configured4. Unknown positive days
                        # do not erase the independently dated known bucket.
                        expected = ({True: "0.75", False: "1.50"} if party == "google_ads"
                                    else {True: "0.80", False: "1.60"})[known_first]
                        self.assertEqual(part["bank_known"], Decimal(expected))
                        self.assertEqual(result["bank_known"], Decimal(expected))
                        self.assertEqual(part["bank_complete"], zero_unknown_day)
                        self.assertEqual(result["bank_complete"], zero_unknown_day)
                        self.assertTrue(part["amount_available"])
                        self.assertTrue(part["complete"])
                        self.assertTrue(part["evidence_complete"])
                        self.assertEqual("ad_bank_policy_unknown" in part["bank_reasons"], not zero_unknown_day)

    def test_disabled_fee_and_proved_absent_setting_are_known_zero_bank_cost(self):
        data = fixture(["tiktok_ads"]); data[a.SETTINGS][0].update(apply_bank_commission=False, bank_commission_pct=None)
        self.assertEqual(self.compute(data)["bank_known"], 0)
        data[a.SETTINGS] = []
        result = self.compute(data)
        self.assertTrue(result["complete"])
        self.assertEqual(result["total"], Decimal("112.63"))
        self.assertEqual(result["bank_known"], 0)

    def test_rehashed_proof_must_still_match_row_scope_currency_and_value(self):
        mutations = {"account_id": "other", "business_date": "2026-11-22", "currency": "SAR", "timezone": "UTC",
            "source_mode": "unrelated", "spend_native": "11", "observed_at": "2026-11-23T01:00:00+00:00",
            "provider_row_count": 2, "zero_confirmed": True}
        for key, value in mutations.items():
            with self.subTest(key=key):
                data = fixture(["tiktok_ads"]); proof = data[a.FACTS["tiktok_ads"]][0]["source_close_proof"]
                proof[key] = value; rehash(proof)
                part = self.compute(data)["providers"]["tiktok_ads"]
                self.assertFalse(part["evidence_complete"])
                self.assertIsNone(part["total"])

    def test_unchanged_hash_cannot_hide_json_boolean_or_count_type_changes(self):
        for key, value in (("complete", 1), ("provider_row_count", 1.0), ("zero_confirmed", 0)):
            with self.subTest(key=key):
                data = fixture(["meta_ads"]); data[a.FACTS["meta_ads"]][0]["source_close_proof"][key] = value
                self.assertFalse(self.compute(data)["evidence_complete"])

    def test_exact_provider_decimal_to_saved_float_conversion_is_accepted(self):
        data = fixture(["tiktok_ads"]); row = fact("tiktok_ads", IDS["tiktok_ads"], START, 0.1)
        row["source_close_proof"]["spend_native"] = "0.10000000000000001"; rehash(row["source_close_proof"])
        data[a.FACTS["tiktok_ads"]] = [row]
        result = a.compute_non_snap_ads(OWNER, START, START, Reads(data), as_of=NOW)
        self.assertTrue(result["complete"])
        self.assertEqual(result["total"], Decimal("0.40"))

    def test_foreign_daily_timezone_is_flagged_without_allocating_hours(self):
        data = fixture(["meta_ads"]); data[a.ACCOUNTS][0]["timezone"] = "America/Los_Angeles"
        for row in data[a.FACTS["meta_ads"]]:
            row["account_timezone"] = "America/Los_Angeles"
            row["source_close_proof"]["timezone"] = "America/Los_Angeles"; rehash(row["source_close_proof"])
        part = self.compute(data)["providers"]["meta_ads"]
        self.assertFalse(part["evidence_complete"])
        self.assertIsNone(part["total"])
        self.assertEqual(part["account_timezone_mismatch_count"], 1)

    def test_intraday_observation_remains_available_but_not_day_final(self):
        data = fixture(["tiktok_ads"])
        for row in data[a.FACTS["tiktok_ads"]]:
            row["observed_at"] = row["date"] + "T10:00:00+03:00"
            row["source_close_proof"]["observed_at"] = row["observed_at"]; rehash(row["source_close_proof"])
        part = self.compute(data)["providers"]["tiktok_ads"]
        self.assertTrue(part["amount_available"])
        self.assertTrue(part["coverage_complete"])
        self.assertFalse(part["complete"])
        self.assertTrue(part["provisional"])
        self.assertEqual(part["total"], Decimal("120.00"))

    def test_canonical_incomplete_proof_is_a_supported_unknown(self):
        data = fixture(["tiktok_ads"])
        for row in data[a.FACTS["tiktok_ads"]]:
            row["source_close_proof"].update(complete=False, complete_response=False, zero_confirmed=False,
                reason=a.PROOF_REASONS["tiktok_ads"]); rehash(row["source_close_proof"])
        part = self.compute(data)["providers"]["tiktok_ads"]
        self.assertTrue(part["evidence_complete"])
        self.assertIsNone(part["total"])
        self.assertIn("ad_native_proof_incomplete", part["spend_reasons"])

    def test_reconnect_duplicate_binding_fails_closed_and_keeps_other_platform(self):
        data = fixture(["meta_ads", "tiktok_ads"])
        duplicate = deepcopy(data[a.ACCOUNTS][1]); duplicate["connection_status"] = "disconnected"
        data[a.ACCOUNTS].append(duplicate)
        result = self.compute(data)
        self.assertFalse(result["evidence_complete"])
        self.assertIsNone(result["total"])
        self.assertEqual(result["providers"]["meta_ads"]["total"], Decimal("120.00"))
        self.assertEqual(result["bank_known"], Decimal("2.40"))

    def test_google_parent_selection_wins_over_reconnected_account_flags(self):
        data = fixture(["google_ads"]); data[a.ACCOUNTS][0]["mezan_selected"] = False
        data[a.INTEGRATIONS] = [{"user_id": OWNER, "provider": "google_ads", "connection_status": "connected",
            "account_selection_configured": True, "selected_account_ids": [IDS["google_ads"]]}]
        extra = deepcopy(data[a.ACCOUNTS][0]); extra.update(ad_account_id="9999999999", external_account_id="9999999999",
            mezan_integration_account_id="internal-extra", mezan_selected=True)
        data[a.ACCOUNTS].append(extra)
        data[a.FACTS["google_ads"]].append({"user_id": OWNER, "provider": "google_ads", "date": START.isoformat(),
            "ad_account_id": "9999999999", "spend_sar": 99999})
        part = self.compute(data)["providers"]["google_ads"]
        self.assertTrue(part["complete"])
        self.assertEqual(part["total"], Decimal("112.50"))
        self.assertEqual(part["expected_account_days"], 2)

    def test_google_explicit_empty_or_missing_selection_blocks_manual_fallback(self):
        for ids in ([], ["9999999999"]):
            with self.subTest(ids=ids):
                data = fixture(["google_ads"])
                data[a.INTEGRATIONS] = [{"user_id": OWNER, "provider": "google_ads", "connection_status": "connected",
                    "account_selection_configured": True, "selected_account_ids": ids}]
                data[a.DAILY] = [{"user_id": OWNER, "date": d.isoformat(), "google_ads": 999} for d in (START, END)]
                part = self.compute(data)["providers"]["google_ads"]
                self.assertTrue(part["evidence_complete"])
                self.assertIsNone(part["total"])
                self.assertEqual(part["manual_days"], 0)

    def test_google_partial_native_day_never_uses_manual_substitute(self):
        data = fixture(["google_ads"])
        second = deepcopy(data[a.ACCOUNTS][0]); second.update(ad_account_id="9999999999", external_account_id="9999999999",
            mezan_integration_account_id="internal-extra")
        data[a.ACCOUNTS].append(second)
        data[a.DAILY] = [{"user_id": OWNER, "date": d.isoformat(), "google_ads": 999} for d in (START, END)]
        part = self.compute(data)["providers"]["google_ads"]
        self.assertTrue(part["evidence_complete"])
        self.assertIsNone(part["total"])
        self.assertEqual(part["source_known_spend"], Decimal("112.50"))
        self.assertEqual(part["manual_days"], 0)

    def test_google_manual_positive_is_provisional_and_default_zero_is_not_proof(self):
        data = fixture(["google_ads"]); data[a.FACTS["google_ads"]] = []
        data[a.DAILY] = [{"user_id": OWNER, "date": d.isoformat(), "google_ads": v} for d, v in ((START, 10), (END, 20))]
        part = self.compute(data)["providers"]["google_ads"]
        self.assertTrue(part["amount_available"])
        self.assertTrue(part["provisional"])
        self.assertFalse(part["complete"])
        self.assertEqual(part["total"], 30)
        self.assertFalse(part["bank_complete"])
        data[a.DAILY][1]["google_ads"] = 0
        part = self.compute(data)["providers"]["google_ads"]
        self.assertIsNone(part["total"])
        self.assertEqual(part["known"], 10)

    def test_google_legacy_native_positive_is_available_without_inventing_zero_proof(self):
        data = fixture(["google_ads"])
        for row in data[a.FACTS["google_ads"]]: row.pop("source_close_proof")
        part = self.compute(data)["providers"]["google_ads"]
        self.assertTrue(part["amount_available"])
        self.assertFalse(part["coverage_complete"])
        self.assertTrue(part["provisional"])
        self.assertEqual(part["total"], Decimal("112.50"))

    def test_google_saved_sar_is_not_repriced_with_current_setting(self):
        data = fixture(["google_ads"]); data[a.SETTINGS][0]["exchange_rate_to_sar"] = 9
        part = self.compute(data)["providers"]["google_ads"]
        self.assertEqual(part["total"], Decimal("112.50"))
        self.assertEqual(part["bank_known"], Decimal("2.25"))
        data[a.FACTS["google_ads"]][0]["spend_sar"] = 40
        self.assertFalse(self.compute(data)["evidence_complete"])

    def test_google_all_unconfigured_legacy_accounts_remain_selected(self):
        data = fixture(["google_ads"]); del data[a.ACCOUNTS][0]["mezan_selected"]
        part = self.compute(data)["providers"]["google_ads"]
        self.assertTrue(part["complete"])
        self.assertEqual(part["total"], Decimal("112.50"))

    def test_same_account_unknown_policy_does_not_erase_other_account_known_commission(self):
        data = fixture(["tiktok_ads"])
        account = deepcopy(data[a.ACCOUNTS][0]); account.update(ad_account_id="tiktok-two", external_account_id="tiktok-two",
            mezan_integration_account_id="internal-two")
        data[a.ACCOUNTS].append(account)
        setting = deepcopy(data[a.SETTINGS][0]); setting.update(external_account_id="tiktok-two", mezan_integration_account_id="internal-two",
            bank_commission_pct=None, apply_bank_commission=None)
        data[a.SETTINGS].append(setting)
        data[a.FACTS["tiktok_ads"]].extend(fact("tiktok_ads", "tiktok-two", d, v) for d, v in ((START, 10), (END, 20)))
        part = self.compute(data)["providers"]["tiktok_ads"]
        self.assertTrue(part["amount_available"])
        self.assertFalse(part["bank_complete"])
        self.assertEqual(part["total"], Decimal("240.00"))
        self.assertEqual(part["bank_known"], Decimal("2.40"))

    def test_irrelevant_disconnected_google_metadata_does_not_trigger_cost_read_truncation(self):
        data = fixture(["meta_ads"])
        for index in range(501):
            data[a.ACCOUNTS].append(dict(user_id=OWNER, provider="google_ads", ad_account_id=str(1000000000+index),
                external_account_id=str(1000000000+index), connection_status="disconnected", connection_provenance="api_connection"))
        self.assertTrue(self.compute(data)["complete"])

    def test_configuration_truncation_and_unknown_policy_can_coexist_without_false_complete(self):
        data = fixture(["meta_ads"]); data[a.SETTINGS][0].update(bank_commission_pct=None, apply_bank_commission=None)
        for index in range(501):
            data[a.SETTINGS].append(dict(user_id=OWNER, provider="tiktok_ads", external_account_id="unused-"+str(index)))
        result = self.compute(data)
        self.assertFalse(result["evidence_complete"])
        self.assertIsNone(result["total"])

    def test_inputs_unchanged_and_result_has_no_owner_or_account_identifiers(self):
        data = fixture(); before = deepcopy(data)
        result = self.compute(data)
        self.assertEqual(data, before)
        self.assertNotIn(OWNER, repr(result))
        for key in IDS.values(): self.assertNotIn(key, repr(result))


if __name__ == "__main__":
    unittest.main()
