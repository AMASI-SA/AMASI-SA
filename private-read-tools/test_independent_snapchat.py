"""Synthetic Snapchat proof/cost cases; no merchant records or candidate imports."""
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import unittest
from zoneinfo import ZoneInfo

import independent_snapchat as s


OWNER = "synthetic-owner"
START, END = date(2026, 11, 23), date(2026, 11, 24)
NOW = datetime(2026, 11, 30, 8, tzinfo=timezone.utc)
RIYADH = ZoneInfo("Asia/Riyadh")


def matches(row, query):
    for key, expected in query.items():
        actual = row.get(key)
        if isinstance(expected, dict):
            for op, value in expected.items():
                if op == "$in" and actual not in value:
                    return False
                if op == "$gte" and (actual is None or actual < value):
                    return False
                if op == "$lte" and (actual is None or actual > value):
                    return False
                if op not in {"$in", "$gte", "$lte"}:
                    raise AssertionError("unsupported synthetic query")
        elif actual != expected:
            return False
    return True


class Reads:
    def __init__(self, data):
        self.data = deepcopy(data)
        self.calls = []
    def __call__(self, collection, query):
        self.calls.append((collection, deepcopy(query)))
        if collection not in self.data:
            raise RuntimeError("synthetic missing captured scope")
        return deepcopy([row for row in self.data[collection] if matches(row, query)])


def day_evidence(account, report_day, hourly=1, generated=None):
    left = datetime.combine(report_day, time.min, RIYADH).astimezone(timezone.utc)
    right = left + timedelta(days=1)
    generated = generated or right + timedelta(hours=1)
    run_id = "run-" + account["ad_account_id"] + "-" + report_day.isoformat()
    amount = hourly * 24
    hours = [{"sequence": index, "hour_start_utc": left + timedelta(hours=index),
        "hour_end_utc": left + timedelta(hours=index+1), "local_hour": f"{index:02}:00",
        "local_date": report_day.isoformat(), "utc_offset": "+0300",
        "status": "confirmed_data" if hourly else "confirmed_zero", "spend_native": hourly,
        "sync_run_id": run_id, "updated_at": generated} for index in range(24)]
    proof = dict(version=1, complete=True, account_id=account["ad_account_id"],
        business_date=report_day.isoformat(), timezone="Asia/Riyadh", currency=account["currency"],
        spend_native=str(amount), provider_row_count=24, explicit_spend_present=True,
        complete_response=True, zero_confirmed=amount == 0, observed_at=generated.isoformat(),
        source_mode="snapchat_v2_daily_projection", reason=None)
    proof["fingerprint"] = hashlib.sha256(json.dumps(proof, sort_keys=True, ensure_ascii=False,
        separators=(",", ":")).encode()).hexdigest()
    projection = dict(user_id=OWNER, provider="snapchat_ads", ad_account_id=account["ad_account_id"],
        report_date=report_day.isoformat(), projection_timezone="Asia/Riyadh",
        account_timezone=account["timezone"], currency=account["currency"], action_report_time="conversion",
        window_start_utc=left, window_end_utc=right, base_spend_native=amount, hours=hours,
        source_fact_count=24, source_sync_run_ids=[run_id], sync_run_id=run_id,
        source_latest_updated_at=generated, generated_at=generated, amount_complete=True,
        data_state="confirmed_data" if amount else "confirmed_zero", source_close_proof=proof,
        coverage={"status": "complete", "expected_requests": 1, "completed_requests": 1,
            "expected_local_hours": 24, "known_fact_hours": 24, "missing_closed_hours": 0,
            "provisional_hours": 0, "future_hours": 0, "amount_complete": True})
    reconciliation = dict(user_id=OWNER, provider="snapchat_ads", ad_account_id=account["ad_account_id"],
        report_date=report_day.isoformat(), action_report_time="conversion", currency=account["currency"],
        account_timezone=account["timezone"], dashboard_timezone="Asia/Riyadh", reconciled=True,
        provider_spend_native=amount, provider_riyadh_window_spend_native=amount,
        hourly_facts_spend_native=amount, snap_page_spend_native=amount, dashboard_spend_native=amount,
        difference_native=0, dashboard_difference_native=0, native_tolerance=0.01,
        same_utc_window=account["timezone"] == "Asia/Riyadh", projection_numeric_match=True,
        projection_source_match=True, provider_coverage={"status": "complete"},
        dashboard_provider_coverage={"status": "complete"},
        snap_page_coverage={"amount_complete": True}, dashboard_coverage={"amount_complete": True},
        current_open_hour=False, sync_run_id=run_id, checked_at=generated)
    run = dict(user_id=OWNER, provider="snapchat_ads", ad_account_id=account["ad_account_id"],
        sync_run_id=run_id, financial_sync_status="complete", status="complete", finished_at=generated)
    return projection, reconciliation, run


def fixture(two=False, zero=False):
    data = {name: [] for name in (s.ACCOUNTS, s.LEGACY, s.INTEGRATIONS, s.SETTINGS,
        s.PROJECTIONS, s.RECONCILIATIONS, s.RUNS, s.MANUAL_JOBS)}
    for key in (["one", "two"] if two else ["one"]):
        account = dict(user_id=OWNER, provider="snapchat_ads", ad_account_id=key,
            external_account_id=key, active=True, selected=True, connection_status="connected",
            currency="USD", timezone="Asia/Riyadh")
        data[s.ACCOUNTS].append(account)
        data[s.LEGACY].append(dict(user_id=OWNER, provider="snapchat_ads", ad_account_id=key,
            external_account_id=key, mezan_integration_account_id="internal-"+key,
            mezan_selected=True, connection_status="connected", currency="USD", timezone="Asia/Riyadh"))
        data[s.SETTINGS].append(dict(user_id=OWNER, provider="snapchat_ads", external_account_id=key,
            mezan_integration_account_id="internal-"+key, native_currency="USD", exchange_rate_to_sar=4,
            bank_commission_pct=2.3, apply_bank_commission=True))
        for day, hourly in ((START, 1), (END, 2)):
            p, r, run = day_evidence(account, day, 0 if zero else hourly)
            data[s.PROJECTIONS].append(p); data[s.RECONCILIATIONS].append(r); data[s.RUNS].append(run)
    return data


def rehash(proof):
    proof.pop("fingerprint", None)
    proof["fingerprint"] = hashlib.sha256(json.dumps(proof, sort_keys=True, ensure_ascii=False,
        separators=(",", ":")).encode()).hexdigest()


def open_fixture():
    data = fixture()
    now = datetime(2026, 11, 24, 6, 30, tzinfo=timezone.utc)
    observed = now - timedelta(minutes=15)
    projection = data[s.PROJECTIONS][1]
    for index, hour in enumerate(projection["hours"]):
        hour["updated_at"] = observed if index <= 9 else None
        if index == 9: hour["status"] = "provisional"
        elif index >= 10: hour.update(status="future", spend_native=None, sync_run_id=None)
    projection.update(generated_at=observed, source_latest_updated_at=observed, base_spend_native=20, source_fact_count=10)
    projection["coverage"].update(known_fact_hours=10, provisional_hours=1, future_hours=14)
    projection["source_close_proof"].update(complete=False, spend_native="20", provider_row_count=10,
        complete_response=False, zero_confirmed=False, observed_at=observed.isoformat(),
        reason="snapchat_explicit_spend_for_every_closed_hour_required")
    rehash(projection["source_close_proof"])
    data[s.RECONCILIATIONS][1].update(reconciled=False, current_open_hour=True, checked_at=observed)
    data[s.RUNS][1]["finished_at"] = observed
    return data, now


class SnapchatTests(unittest.TestCase):
    def compute(self, data, **kwargs):
        return s.compute_snapchat(OWNER, START, END, Reads(data), as_of=NOW, **kwargs)

    def test_complete_two_days_uses_source_amount_and_one_account_rounding(self):
        result = self.compute(fixture())
        self.assertTrue(result["complete"])
        self.assertTrue(result["evidence_complete"])
        self.assertEqual(result["known"], Decimal("288.00"))
        self.assertEqual(result["bank_known"], Decimal("6.62"))
        self.assertEqual(result["covered_account_days"], 2)
        self.assertEqual(result["total"], Decimal("288.00"))

    def test_missing_capture_cannot_be_empty_or_zero(self):
        data = fixture(); del data[s.RUNS]
        result = self.compute(data)
        self.assertFalse(result["evidence_complete"])
        self.assertFalse(result["complete"])
        self.assertIsNone(result["total"])
        self.assertTrue(result["unsupported_reasons"])

    def test_other_account_incomplete_preserves_verified_positive_subtotal(self):
        data = fixture(two=True)
        data[s.RECONCILIATIONS].pop()
        result = self.compute(data)
        self.assertTrue(result["evidence_complete"])
        self.assertFalse(result["complete"])
        self.assertIsNone(result["total"])
        self.assertEqual(result["known"], Decimal("288.00"))
        self.assertEqual(result["bank_known"], Decimal("6.62"))
        self.assertEqual((result["expected_account_days"], result["covered_account_days"]), (4, 3))
        self.assertEqual((result["known_account_count"], result["incomplete_account_count"]), (1, 1))

    def test_verified_zero_subtotal_is_not_the_missing_portfolio_total(self):
        data = fixture(two=True, zero=True); data[s.RECONCILIATIONS].pop()
        result = self.compute(data)
        self.assertTrue(result["evidence_complete"])
        self.assertEqual(result["known"], 0)
        self.assertIsNone(result["total"])
        self.assertEqual(result["known_account_count"], 1)
        self.assertEqual(result["explicit_zero_days"], 3)

    def test_proved_missing_days_and_failed_runs_are_business_unknown(self):
        for defect in ("empty_days", "missing_run", "partial_run"):
            with self.subTest(defect=defect):
                data = fixture()
                if defect == "empty_days": data[s.PROJECTIONS] = []
                elif defect == "missing_run": data[s.RUNS].pop()
                else: data[s.RUNS][-1]["financial_sync_status"] = "partial"
                result = self.compute(data)
                self.assertTrue(result["evidence_complete"])
                self.assertFalse(result["complete"])
                self.assertIsNone(result["total"])
                self.assertTrue(result["spend_reasons"])

    def test_proof_rehashed_with_wrong_identity_amount_or_date_is_rejected(self):
        changes = {"account_id": "other", "business_date": "2026-11-22", "timezone": "UTC",
            "currency": "SAR", "spend_native": "0", "observed_at": "2026-11-23T00:00:00+00:00",
            "provider_row_count": 23, "source_mode": "arbitrary", "zero_confirmed": True, "version": True}
        for key, value in changes.items():
            with self.subTest(key=key):
                data = fixture(); proof = data[s.PROJECTIONS][0]["source_close_proof"]
                proof[key] = value; proof.pop("fingerprint")
                proof["fingerprint"] = hashlib.sha256(json.dumps(proof, sort_keys=True, ensure_ascii=False,
                    separators=(",", ":")).encode()).hexdigest()
                result = self.compute(data)
                self.assertFalse(result["evidence_complete"])
                self.assertIsNone(result["total"])

    def test_duplicate_day_run_account_and_cost_binding_are_not_last_row_wins(self):
        for collection in (s.PROJECTIONS, s.RECONCILIATIONS, s.RUNS, s.ACCOUNTS, s.LEGACY, s.SETTINGS):
            with self.subTest(collection=collection):
                data = fixture(); data[collection].append(deepcopy(data[collection][0]))
                result = self.compute(data)
                self.assertFalse(result["evidence_complete"])
                self.assertIsNone(result["total"])

    def test_fee_change_applies_from_effective_day_and_rounds_each_rate_bucket(self):
        data = fixture(); setting = data[s.SETTINGS][0]
        setting.update(bank_commission_pct=2, bank_commission_baseline={"bank_commission_pct": 1, "apply_bank_commission": True},
            bank_commission_revisions=[{"effective_date": "2026-11-24", "bank_commission_pct": 2, "apply_bank_commission": True}])
        result = self.compute(data)
        self.assertTrue(result["complete"])
        self.assertTrue(result["bank_complete"])
        self.assertEqual(result["known"], Decimal("288.00"))
        self.assertEqual(result["bank_known"], Decimal("4.80"))

    def test_known_dated_bucket_survives_unknown_day_in_same_account(self):
        for known_first in (False, True):
            for zero_unknown_day in (False, True):
                with self.subTest(known_first=known_first, zero_unknown_day=zero_unknown_day):
                    data = fixture()
                    known = {"bank_commission_pct": 2, "apply_bank_commission": True}
                    unknown = {"bank_commission_pct": None, "apply_bank_commission": True}
                    baseline, revised = (known, unknown) if known_first else (unknown, known)
                    data[s.SETTINGS][0].update(**revised, bank_commission_baseline=deepcopy(baseline),
                        bank_commission_revisions=[{"effective_date": END.isoformat(), **revised}])
                    if zero_unknown_day:
                        index, point = (1, END) if known_first else (0, START)
                        projection, reconciliation, run = day_evidence(data[s.ACCOUNTS][0], point, 0)
                        for collection, record in ((s.PROJECTIONS, projection), (s.RECONCILIATIONS, reconciliation), (s.RUNS, run)):
                            data[collection][index] = record
                    result = self.compute(data)
                    self.assertTrue(result["complete"])
                    self.assertTrue(result["amount_available"])
                    self.assertTrue(result["evidence_complete"])
                    self.assertEqual(result["bank_complete"], zero_unknown_day)
                    # Known USD24 or USD48, configured rate4, known policy2%.
                    self.assertEqual(result["bank_known"], Decimal("1.92" if known_first else "3.84"))
                    self.assertEqual("snapchat_bank_policy_unknown" in result["bank_reasons"], not zero_unknown_day)
                    # Losing actual spend proof still prevents an account fee
                    # claim; this change only retains independently known terms.
                    data[s.RECONCILIATIONS].pop()
                    unproved = self.compute(data)
                    self.assertFalse(unproved["amount_available"])
                    self.assertFalse(unproved["bank_complete"])
                    self.assertEqual(unproved["bank_known"], 0)

    def test_unknown_bank_policy_preserves_spend_and_proved_zero_needs_no_rate(self):
        for zero in (False, True):
            with self.subTest(zero=zero):
                data = fixture(zero=zero)
                data[s.SETTINGS][0].update(bank_commission_pct=None, apply_bank_commission=None)
                result = self.compute(data)
                self.assertTrue(result["complete"])
                self.assertTrue(result["evidence_complete"])
                self.assertEqual(result["bank_complete"], zero)
                self.assertEqual(result["bank_known"], 0)
                self.assertEqual(result["known"], 0 if zero else 288)

    def test_malformed_history_does_not_reprice_with_current_fee(self):
        data = fixture()
        data[s.SETTINGS][0].update(bank_commission_baseline={"bank_commission_pct": 0, "apply_bank_commission": False},
            bank_commission_revisions=[{"effective_date": "2026-11-24", "bank_commission_pct": 1, "apply_bank_commission": True}])
        result = self.compute(data)
        self.assertTrue(result["complete"])
        self.assertFalse(result["bank_complete"])
        self.assertEqual(result["bank_known"], 0)

    def test_absent_setting_uses_proved_default_and_explicit_disabled_proves_zero(self):
        data = fixture(); data[s.SETTINGS] = []
        result = self.compute(data)
        self.assertEqual(result["known"], Decimal("270.32"))
        self.assertEqual(result["bank_known"], Decimal("6.22"))
        data = fixture(); data[s.SETTINGS][0].update(apply_bank_commission=False, bank_commission_pct=None)
        result = self.compute(data)
        self.assertTrue(result["bank_complete"])
        self.assertEqual(result["bank_known"], 0)

    def test_explicit_empty_activation_does_not_reenable_selected_v2_account(self):
        data = fixture(); data[s.LEGACY][0]["mezan_selected"] = False
        data[s.INTEGRATIONS] = [{"user_id": OWNER, "provider": "snapchat_ads", "connection_status": "connected"}]
        result = self.compute(data)
        self.assertTrue(result["evidence_complete"])
        self.assertFalse(result["complete"])
        self.assertIsNone(result["total"])
        self.assertEqual(result["expected_account_days"], 0)

    def test_legacy_unconfigured_uses_v2_selection_and_disconnection_requires_empty_parent(self):
        data = fixture(); data[s.LEGACY] = []
        self.assertTrue(self.compute(data)["complete"])
        data = {s.ACCOUNTS: [], s.LEGACY: [], s.INTEGRATIONS: []}
        result = self.compute(data)
        self.assertTrue(result["complete"])
        self.assertEqual(result["total"], 0)
        del data[s.INTEGRATIONS]
        result = self.compute(data)
        self.assertFalse(result["evidence_complete"])
        self.assertIsNone(result["total"])

    def test_riyadh_projection_can_prove_foreign_account_window_without_hour_allocation(self):
        data = fixture()
        for collection in (s.ACCOUNTS, s.LEGACY): data[collection][0]["timezone"] = "America/Los_Angeles"
        for row in data[s.PROJECTIONS]: row["account_timezone"] = "America/Los_Angeles"
        for row in data[s.RECONCILIATIONS]: row.update(account_timezone="America/Los_Angeles", same_utc_window=False)
        result = self.compute(data)
        self.assertTrue(result["complete"])
        self.assertEqual(result["known"], Decimal("288.00"))
        self.assertEqual(result["account_timezone_mismatch_count"], 1)

    def test_wrong_or_untyped_source_and_reconciliation_are_not_known(self):
        for defect in ("hour_amount", "hour_window", "source_run", "timestamp", "reconciliation_amount", "fx", "currency"):
            with self.subTest(defect=defect):
                data = fixture()
                if defect == "hour_amount": data[s.PROJECTIONS][0]["hours"][0]["spend_native"] = None
                elif defect == "hour_window": data[s.PROJECTIONS][0]["hours"][0]["hour_end_utc"] += timedelta(hours=1)
                elif defect == "source_run": data[s.PROJECTIONS][0]["source_sync_run_ids"] = ["unrelated"]
                elif defect == "timestamp": data[s.PROJECTIONS][0]["generated_at"] = "2026-11-23T22:00:00Z"
                elif defect == "reconciliation_amount": data[s.RECONCILIATIONS][0]["dashboard_spend_native"] = 25
                elif defect == "fx": data[s.SETTINGS][0]["exchange_rate_to_sar"] = None
                else: data[s.SETTINGS][0]["native_currency"] = "SAR"
                result = self.compute(data)
                self.assertFalse(result["evidence_complete"])
                self.assertIsNone(result["total"])

    def test_manual_observation_is_not_silently_ignored(self):
        data = fixture()
        data[s.MANUAL_JOBS] = [{"user_id": OWNER, "scope": "snapchat_spend_only", "date_from": START.isoformat(),
            "date_to": END.isoformat(), "active": False, "status": "complete",
            "accounts": [{"ad_account_id": "one", "currency": "USD", "timezone": "Asia/Riyadh"}],
            "account_results": [{"account_id": "one", "status": "complete", "observed_at": NOW-timedelta(hours=1)}]}]
        result = self.compute(data)
        self.assertFalse(result["evidence_complete"])
        self.assertIn("snapchat_manual_overlay_requires_independent_review", result["unsupported_reasons"])
        self.assertIsNone(result["total"])
        data[s.MANUAL_JOBS][0]["account_results"][0]["observed_at"] = NOW-timedelta(hours=25)
        self.assertTrue(self.compute(data)["complete"])

    def test_no_input_mutation_or_candidate_derived_fee_consumption(self):
        data = fixture(); before = deepcopy(data)
        for row in data[s.RECONCILIATIONS]: row.update(base_spend_sar=99999, commission_sar=99999, final_cost_sar=99999)
        result = self.compute(data)
        self.assertEqual(result["known"], Decimal("288.00"))
        self.assertEqual(result["bank_known"], Decimal("6.62"))
        for row in before[s.RECONCILIATIONS]: row.update(base_spend_sar=99999, commission_sar=99999, final_cost_sar=99999)
        self.assertEqual(data, before)

    def test_open_day_known_observation_stays_provisional(self):
        data, now = open_fixture()
        result = s.compute_snapchat(OWNER, START, END, Reads(data), as_of=now)
        self.assertTrue(result["evidence_complete"])
        self.assertFalse(result["complete"])
        self.assertTrue(result["amount_available"])
        self.assertTrue(result["provisional"])
        self.assertEqual(result["total"], Decimal("176.00"))
        self.assertEqual(result["bank_known"], Decimal("4.05"))
        self.assertEqual(result["covered_account_days"], 1)

    def test_relabelled_missing_closed_hour_cannot_be_proved_future(self):
        data, now = open_fixture(); projection = data[s.PROJECTIONS][1]
        projection["hours"][8].update(status="future", spend_native=None, sync_run_id=None, updated_at=None)
        projection.update(base_spend_native=18, source_fact_count=9)
        projection["coverage"].update(known_fact_hours=9, future_hours=15)
        projection["source_close_proof"].update(spend_native="18", provider_row_count=9)
        rehash(projection["source_close_proof"])
        result = s.compute_snapchat(OWNER, START, END, Reads(data), as_of=now)
        self.assertFalse(result["evidence_complete"])
        self.assertIsNone(result["total"])

    def test_confirmed_no_data_is_not_explicit_confirmed_zero(self):
        data = fixture(zero=True)
        for projection in data[s.PROJECTIONS]:
            for hour in projection["hours"]:
                hour.update(status="confirmed_no_data", spend_native=None, sync_run_id=None, updated_at=None)
            projection.update(source_fact_count=0, source_sync_run_ids=[], source_latest_updated_at=None,
                data_state="confirmed_no_data")
            projection["coverage"].update(known_fact_hours=0, data_state="confirmed_no_data")
            projection["source_close_proof"].update(complete=False, explicit_spend_present=False,
                complete_response=False, zero_confirmed=False, provider_row_count=0, observed_at=None,
                reason="snapchat_explicit_spend_for_every_closed_hour_required")
            rehash(projection["source_close_proof"])
        for row in data[s.RECONCILIATIONS]: row["reconciled"] = False
        result = self.compute(data)
        self.assertTrue(result["evidence_complete"])
        self.assertFalse(result["complete"])
        self.assertIsNone(result["total"])
        self.assertEqual(result["explicit_zero_days"], 0)

    def test_newer_canonical_proofs_supersede_every_recent_manual_observation(self):
        data = fixture(); observed = NOW - timedelta(minutes=30)
        for projection in data[s.PROJECTIONS]:
            projection.update(generated_at=observed, source_latest_updated_at=observed)
            for hour in projection["hours"]: hour["updated_at"] = observed
            projection["source_close_proof"]["observed_at"] = observed.isoformat()
            rehash(projection["source_close_proof"])
        for row in data[s.RECONCILIATIONS]: row["checked_at"] = observed
        for row in data[s.RUNS]: row["finished_at"] = observed
        data[s.MANUAL_JOBS] = [{"user_id": OWNER, "scope": "snapchat_spend_only", "date_from": START.isoformat(),
            "date_to": END.isoformat(), "active": False, "status": "complete",
            "accounts": [{"ad_account_id": "one", "currency": "USD", "timezone": "Asia/Riyadh"}],
            "account_results": [{"account_id": "one", "status": "complete", "observed_at": NOW-timedelta(hours=1)}]}]
        result = self.compute(data)
        self.assertTrue(result["complete"])
        self.assertTrue(result["evidence_complete"])
        self.assertEqual(result["total"], Decimal("288.00"))

    def test_unproved_owner_and_decimal_binary_tie_are_explicit_unsupported(self):
        def bad_read(collection, query):
            return [{"user_id": "foreign", "provider": "snapchat_ads", "active": True}]
        result = s.compute_snapchat(OWNER, START, END, bad_read, as_of=NOW)
        self.assertFalse(result["evidence_complete"])
        with self.assertRaisesRegex(s.Unproved, "rounding_boundary"):
            s.rounded(Decimal("2.675"))

    def test_json_type_changes_cannot_reuse_an_unchanged_proof_fingerprint(self):
        for key, value in (("provider_row_count", 24.0), ("complete", 1), ("zero_confirmed", 0), ("complete_response", 1)):
            with self.subTest(key=key):
                data = fixture(); data[s.PROJECTIONS][0]["source_close_proof"][key] = value
                result = self.compute(data)
                self.assertFalse(result["evidence_complete"])
                self.assertIsNone(result["total"])

    def test_every_plural_source_run_reference_must_be_proved(self):
        data = fixture(); projection = data[s.PROJECTIONS][0]
        for hour in projection["hours"][12:]: hour["sync_run_id"] = "second-source-run"
        projection["source_sync_run_ids"].append("second-source-run")
        result = self.compute(data)
        self.assertTrue(result["evidence_complete"])
        self.assertFalse(result["complete"])
        self.assertIsNone(result["total"])
        second = deepcopy(data[s.RUNS][0]); second["sync_run_id"] = "second-source-run"
        data[s.RUNS].append(second)
        self.assertTrue(self.compute(data)["complete"])

    def test_sar_spend_is_never_multiplied_by_the_usd_rate(self):
        data = fixture()
        for collection in (s.ACCOUNTS, s.LEGACY): data[collection][0]["currency"] = "SAR"
        data[s.SETTINGS][0].update(native_currency="SAR", exchange_rate_to_sar=4)
        for row in data[s.PROJECTIONS]:
            row["currency"] = "SAR"; row["source_close_proof"]["currency"] = "SAR"
            rehash(row["source_close_proof"])
        for row in data[s.RECONCILIATIONS]: row["currency"] = "SAR"
        result = self.compute(data)
        self.assertTrue(result["complete"])
        self.assertEqual(result["total"], Decimal("72.00"))
        self.assertEqual(result["bank_known"], Decimal("1.66"))

    def test_malformed_coverage_and_signed_nonfinite_difference_return_unsupported(self):
        for key, value in (("provider_coverage", ["invalid"]), ("difference_native", "sNaN"),
                           ("difference_native", "NaN"), ("dashboard_difference_native", "Infinity")):
            with self.subTest(key=key, value=value):
                data = fixture(); data[s.RECONCILIATIONS][0][key] = value
                result = self.compute(data)
                self.assertFalse(result["evidence_complete"])
                self.assertFalse(result["complete"])
                self.assertIsNone(result["total"])


if __name__ == "__main__":
    unittest.main()
