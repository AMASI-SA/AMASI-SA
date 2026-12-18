"""No-money proof for a first independently corroborated, prospective capture."""
import copy
import sys
import types
import unittest
from unittest.mock import patch

from operational_payment_direct_provider import InitialCaptureHold
from operational_payment_prospective_capture_plan import plan_prospective_full_capture
from operational_provider_capture_batches import build_batch
from test_operational_payment_direct_provider import state
from test_operational_payment_native_capture_candidate import row, NOW
from test_operational_payment_direct_order_page import paid_source, source


def fixture():
    s = state()
    # The shared snapshot is several days old: the new order is not history.
    s["engine"]["as_of"] = "2026-11-20T08:00:00+03:00"
    policy = s["engine"]["provider_fee_inputs"]["policies"][0]
    policy.update(provider="tamara", id="tamara-current")
    fee_docs = [{"user_id": "merchant1", "policies": [copy.deepcopy(policy)]}]
    canonical = source()
    canonical["g47_salla_snapshot"]["revision"] = 2
    canonical["raw_by_source"] = {"salla_direct": paid_source()}
    native = row()["native_transaction_evidence"][0]
    batch = build_batch([{"transaction_id":native["transaction_id"], "fingerprint":"native-proof",
                          "native_transaction_evidence":native}],
                        owner="merchant1", order_number="301556476", provider_order_id="580626783")
    batch["last_seen_at"] = "2026-11-24T02:59:00+03:00"
    args = dict(owner="merchant1", order_id="580626783", order_number="301556476",
                source=canonical, transaction_batch=batch, fee_documents=fee_docs,
                cutoff="2026-11-24T02:45:00+03:00", as_of=NOW)
    return s, args


def partial_fixture():
    s, args = fixture()
    raw = args["source"]["raw_by_source"]["salla_direct"]
    raw["payment_methods"][0]["amount"] = "100.00"
    remaining = raw["payment_actions"]["remaining_action"]
    remaining.update(has_remaining_amount=True,
        paid_amount={"amount":"100.00","currency":"SAR"},
        remaining_amount={"amount":"73.99","currency":"SAR"})
    native = row()["native_transaction_evidence"][0]
    native["amount"] = "100.00"
    batch = build_batch([{"transaction_id":native["transaction_id"], "fingerprint":"partial-native",
                          "native_transaction_evidence":native}],
                        owner="merchant1", order_number="301556476", provider_order_id="580626783")
    batch["last_seen_at"] = args["transaction_batch"]["last_seen_at"]
    args["transaction_batch"] = batch
    return s, args


def add_zero_forecast(state):
    from datetime import date
    from operational_provider_fees import provider_projection
    engine = state["engine"]
    engine["as_of"] = "2026-11-24T02:50:00+03:00"
    key = "provider:580626783"
    projection = provider_projection({"provider":"tamara","currency":"SAR","gross":"173.99","refunds":[]},
        engine["provider_fee_inputs"]["policies"], date(2026,11,24))
    projection["confirmed_receivable"] = "0.00"
    engine["provider_reports"][key] = copy.deepcopy(projection)
    engine["obligations"][key] = {"id":key,"kind":"provider","party_id":"tamara","party_type":"provider",
        "currency":"SAR","direction":"receivable","confirmed":"0.00","expected":projection["expected_receivable"],
        "business_date":"2026-11-24","projection":copy.deepcopy(projection)}
    engine["order_versions"]["580626783"] = "2026-11-24T02:49:30+03:00"


class ProspectiveCapturePlanTests(unittest.TestCase):
    def setUp(self):
        # Same isolated calculation-checkpoint seam used by native proof tests;
        # all payment normalization, fee calculation and reducer code is real.
        stub = types.ModuleType("operational_demand_refresh")
        stub.calculation_checkpoint = lambda: None
        self.modules = patch.dict(sys.modules, {"operational_demand_refresh":stub})
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def test_stale_aggregate_new_full_capture_is_previewed_once_without_money_write(self):
        s, args = fixture()
        before = copy.deepcopy(s)
        candidate, result = plan_prospective_full_capture(s, **args)
        self.assertEqual(result["status"], "candidate_ready")
        self.assertFalse(result["posting_permitted"])
        self.assertEqual(result["effect"]["status"], "posted")
        self.assertEqual(candidate["engine"]["obligations"]["provider:580626783"]["confirmed"], "173.99")
        self.assertEqual(candidate["engine"]["facts"]["capture:t-transaction-01"]["amount"], "173.99")
        self.assertEqual(candidate["engine"]["as_of"], before["engine"]["as_of"])
        self.assertEqual(candidate["movements"], before["movements"])
        self.assertEqual(candidate["openings"], before["openings"])
        self.assertEqual(s, before)
        replay, outcome = plan_prospective_full_capture(candidate, **args)
        self.assertEqual(outcome["effect"]["status"], "already_posted")
        self.assertEqual(replay, candidate)

    def test_first_partial_requires_opt_in_and_books_only_actual_principal(self):
        s, args = partial_fixture()
        before = copy.deepcopy(s)
        with self.assertRaises(InitialCaptureHold):
            plan_prospective_full_capture(s, **args)
        candidate, result = plan_prospective_full_capture(s, **args, allow_native_partial=True)
        self.assertEqual(result["effect"]["status"],"posted")
        claim = candidate["engine"]["obligations"]["provider:580626783"]
        self.assertEqual(claim["confirmed"],"100.00")
        from decimal import Decimal
        self.assertEqual(Decimal(claim["expected"]),
                         Decimal(claim["projection"]["expected_receivable"]) - Decimal("100.00"))
        self.assertEqual(candidate["engine"]["as_of"],s["engine"]["as_of"])
        self.assertEqual(s,before)
        args["source"]["raw_by_source"]["salla_direct"]["payment_actions"]["remaining_action"]["remaining_amount"]["amount"] = "1.00"
        with self.assertRaises(InitialCaptureHold):
            plan_prospective_full_capture(s, **args, allow_native_partial=True)

    def test_existing_unpaid_forecast_can_be_confirmed_without_second_obligation(self):
        s, args = fixture()
        add_zero_forecast(s)
        before = copy.deepcopy(s)
        with self.assertRaises(InitialCaptureHold):
            plan_prospective_full_capture(s, **args)
        candidate, result = plan_prospective_full_capture(s, **args, allow_zero_forecast=True)
        self.assertEqual(result["effect"]["status"],"posted")
        self.assertEqual(len(candidate["engine"]["obligations"]),1)
        self.assertEqual(candidate["engine"]["obligations"]["provider:580626783"]["confirmed"],"173.99")
        self.assertEqual(s,before)

    def test_bad_proofs_do_not_change_any_original_money(self):
        for case in ("old_order", "stale_receipt", "future_receipt", "tampered", "wrong_owner",
                     "wrong_order", "pending", "source_version", "fee_wrong_owner",
                     "cancelled", "prior_effect", "wrong_signed_amount"):
            with self.subTest(case=case):
                s, args = fixture()
                if case == "old_order":
                    args["cutoff"] = "2026-11-24T02:50:00+03:00"
                elif case == "stale_receipt":
                    args["transaction_batch"]["last_seen_at"] = "2026-11-24T02:55:00+03:00"
                elif case == "future_receipt":
                    args["transaction_batch"]["last_seen_at"] = "2026-11-24T03:01:00+03:00"
                elif case == "tampered":
                    args["transaction_batch"]["native_transaction_batch"]["digest"] = "invalid"
                elif case == "wrong_owner":
                    args["transaction_batch"]["user_id"] = "other"
                elif case == "wrong_order":
                    args["order_id"] = "other"
                elif case == "pending":
                    args["source"]["salla_provider_capture_pending"] = "acquiring"
                elif case == "source_version":
                    args["source"]["g47_salla_snapshot"]["source_updated_at"] = "2026-11-24T02:53:00+03:00"
                elif case == "fee_wrong_owner":
                    args["fee_documents"][0]["user_id"] = "other"
                elif case == "cancelled":
                    args["source"]["g47_salla_snapshot"]["cancelled"] = True
                elif case == "prior_effect":
                    s["engine"]["facts"]["capture:t-transaction-01"] = {
                        "order_id":"different-order", "provider":"tamara", "amount":"173.99"}
                elif case == "wrong_signed_amount":
                    args["expected_capture"] = {"provider":"tamara", "currency":"SAR",
                        "gross":"174.00","order_created_at":"2026-11-24T02:49:25+03:00",
                        "captures":[{"id":"t-transaction-01","amount":"174.00",
                                     "captured_at":"2026-11-24T02:51:00+03:00"}]}
                before = copy.deepcopy(s)
                with self.assertRaises(InitialCaptureHold):
                    plan_prospective_full_capture(s, **args)
                self.assertEqual(s, before)

    def test_fee_review_does_not_stop_independently_proved_full_or_partial_principal(self):
        for partial in (False, True):
            for gap in ("missing", "empty", "changed", "duplicate", "malformed", "cached_missing"):
                with self.subTest(partial=partial, gap=gap):
                    s, args = partial_fixture() if partial else fixture()
                    if gap == "missing":
                        args["fee_documents"] = []
                    elif gap == "empty":
                        args["fee_documents"][0]["policies"] = []
                    elif gap == "changed":
                        args["fee_documents"][0]["policies"][0]["percentage"] = "8.00"
                    elif gap == "duplicate":
                        args["fee_documents"] *= 2
                    elif gap == "malformed":
                        args["fee_documents"][0]["policies"] = None
                    else:
                        s["engine"]["provider_fee_inputs"]["policies"] = []
                    before = copy.deepcopy(s)
                    candidate, outcome = plan_prospective_full_capture(
                        s, **args, allow_native_partial=partial)
                    key = "provider:580626783"
                    self.assertEqual(outcome["effect"]["status"], "posted")
                    self.assertEqual(candidate["engine"]["obligations"][key]["confirmed"],
                                     "100.00" if partial else "173.99")
                    self.assertFalse(candidate["engine"]["obligations"][key]["fee_estimate_complete"])
                    self.assertNotIn(key, candidate["engine"]["provider_reports"])
                    self.assertEqual(candidate["engine"]["provider_fee_inputs"], before["engine"]["provider_fee_inputs"])
                    self.assertEqual(candidate["engine"]["as_of"], before["engine"]["as_of"])
                    self.assertEqual(s, before)
                    replay, repeated = plan_prospective_full_capture(
                        candidate, **args, allow_native_partial=partial)
                    self.assertEqual(repeated["effect"]["status"], "already_posted")
                    self.assertEqual(replay, candidate)

    def test_unpaid_zero_forecast_without_fee_projection_is_not_a_financial_overlap(self):
        s, args = fixture()
        add_zero_forecast(s)
        key = "provider:580626783"
        s["engine"]["provider_reports"].pop(key)
        s["engine"]["obligations"][key].pop("projection")
        s["engine"]["obligations"][key].update(expected="0.00", fee_estimate_complete=False)
        s["engine"]["provider_fee_inputs"]["policies"] = []
        args["fee_documents"] = []
        candidate, outcome = plan_prospective_full_capture(s, **args, allow_zero_forecast=True)
        self.assertEqual(outcome["effect"]["status"], "posted")
        self.assertEqual(len(candidate["engine"]["obligations"]), 1)
        self.assertEqual(candidate["engine"]["obligations"][key]["confirmed"], "173.99")
        self.assertFalse(candidate["engine"]["obligations"][key]["fee_estimate_complete"])


if __name__ == "__main__":
    unittest.main()
