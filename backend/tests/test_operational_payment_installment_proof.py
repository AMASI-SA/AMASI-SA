"""Additional native capture evidence and prospective read-only planning."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch
from contextlib import nullcontext
import sys
import types

from operational_payment_installment_proof import validate_installments, plan_additional_captures, InstallmentHold
from operational_provider_capture_batches import build_batch
from operational_provider_transaction_evidence import VERSION
from operational_payment_direct_provider import apply_first_provider_capture
from operational_payment_capture_adapter import payment_events_from_normalized
from operational_payment_evidence_inbox import event_record, queue_evidence_in_state
from test_operational_payment_direct_provider import state, normalized, STAMP

OWNER, ORDER, NUMBER = "merchant1", "order1", "10001"
FIRST = "2026-11-24T21:01:00+03:00"
SECOND = "2026-11-25T09:20:00+03:00"
END = "2026-11-25T10:00:00+03:00"
CUTOFF = "2026-11-24T00:00:00+03:00"


class InstallmentProofTests(TestCase):
    def setUp(self):
        # Only computation cancellation hooks are stubbed. The real canonical
        # page, batch digest, payment event and financial helpers remain in use.
        runtime = types.ModuleType("operational_demand_refresh")
        runtime.calculation_checkpoint = lambda: None
        runtime.refresh_stage = lambda name: nullcontext()
        self.runtime = patch.dict(sys.modules, {"operational_demand_refresh": runtime})
        self.runtime.start()
        self.addCleanup(self.runtime.stop)

    def fixture(self, second=SECOND):
        raw = {"id": ORDER, "reference_id": NUMBER, "created_at": "2026-11-24T20:55:00+03:00",
            "updated_at": END, "currency": "SAR", "total": {"amount": "300.00", "currency": "SAR"},
            "status": "in_progress", "payment": {"method": "tabby", "status": "partial",
                "paid_amount": "200.00", "remaining_amount": "100.00"},
            "payment_methods": [{"payment_method":"tabby", "transaction_reference":ref,
                "currency":"SAR", "amount":"100.00"} for ref in ("native1", "native2")]}
        source = {"user_id": OWNER, "order_number": NUMBER, "order_id": ORDER,
                  "raw_by_source": {"salla_direct": raw},
                  "g47_salla_snapshot": {"source_updated_at": END}}
        observations = []
        for i, at in enumerate((FIRST, second), 1):
            ev = {"schema": VERSION, "provider_order_id": ORDER, "provider":"tabby",
                "transaction_id": "tx" + str(i), "reference": "native" + str(i),
                "status":"paid", "paid_at":at, "currency":"SAR", "amount":"100.00"}
            observations.append({"transaction_id":ev["transaction_id"], "fingerprint":"proof" + str(i),
                                 "native_transaction_evidence":ev})
        return source, observations

    def batch(self, observations):
        return build_batch(observations, owner=OWNER, order_number=NUMBER, provider_order_id=ORDER)

    def validate(self, source, rows):
        return validate_installments(source, rows, owner=OWNER, order_id=ORDER, order_number=NUMBER, as_of=END)

    def saved_partial(self):
        s = state()
        p = normalized(amount="100.00", captured_at=FIRST)
        p["paid_observation"] = {"amount":"100.00","source":"canonical_salla_order","is_capture":False}
        apply_first_provider_capture(s, order_id=ORDER, order_number=NUMBER,
            normalized=p, as_of=STAMP, allow_native_partial=True)
        ev, = payment_events_from_normalized(ORDER, p)
        record = event_record(ev, owner=OWNER, source="salla_native_transactions", source_ref="signed-inbox-original")
        queue_evidence_in_state(s, record, STAMP)
        return s

    def test_two_equal_installments_are_distinct_and_dates_are_preserved(self):
        source, observations = self.fixture()
        rows = [self.batch(observations[:1]), self.batch(observations)]
        before = deepcopy((source, rows))
        proof = self.validate(source, rows)
        self.assertEqual(proof["paid"], "200.00")
        self.assertEqual([c["business_date"] for c in proof["captures"]], ["2026-11-24", "2026-11-25"])
        self.assertEqual((source, rows), before)

    def test_plan_reports_only_additional_capture_without_moving_previous_day(self):
        for second, distinct in [(SECOND, True), ("2026-11-24T21:15:00+03:00", False)]:
            with self.subTest(second=second):
                source, obs = self.fixture(second)
                proof = self.validate(source, [self.batch(obs)])
                saved = self.saved_partial()
                before = deepcopy(saved)
                result = plan_additional_captures(saved, proof, cutoff=CUTOFF, as_of=END)
                self.assertEqual(result["original_claim_date"], "2026-11-24")
                self.assertEqual(result["additional_amount"], "100.00")
                self.assertEqual(result["additional_captures"][0]["id"], "native2")
                self.assertEqual(result["requires_separate_dated_claim"], distinct)
                self.assertEqual(result["financial_effect"], "none")
                self.assertEqual(saved, before)

    def test_invalid_sources_never_create_a_candidate(self):
        for mode in ("tamper", "partial_batches_only", "wrong_owner", "pending", "wrong_currency",
                     "duplicate_reference", "mixed_provider", "missing_clock", "changed_amount",
                     "reused_transaction", "refund", "stale_source", "wrong_total", "unbound", "late_clock"):
            with self.subTest(mode=mode):
                source, obs = self.fixture()
                raw = source["raw_by_source"]["salla_direct"]
                if mode == "pending":
                    source["salla_provider_capture_pending"] = True
                elif mode == "wrong_currency":
                    obs[1]["native_transaction_evidence"]["currency"] = "USD"
                elif mode == "duplicate_reference":
                    raw["payment_methods"][1]["transaction_reference"] = "native1"
                elif mode == "mixed_provider":
                    raw["payment_methods"][1]["payment_method"] = "tamara"
                elif mode == "missing_clock":
                    obs[1]["native_transaction_evidence"]["paid_at"] = None
                elif mode == "changed_amount":
                    obs[1]["native_transaction_evidence"]["amount"] = "99.00"
                elif mode == "reused_transaction":
                    obs[1]["transaction_id"] = "tx1"
                    obs[1]["native_transaction_evidence"]["transaction_id"] = "tx1"
                elif mode == "refund":
                    raw["refunded_amount"] = "1.00"
                elif mode == "stale_source":
                    source["g47_salla_snapshot"]["requires_authoritative_refresh"] = True
                elif mode == "wrong_total":
                    raw["payment"]["paid_amount"] = "210.00"
                elif mode == "unbound":
                    obs[1]["native_transaction_evidence"]["unbound_order"] = True
                elif mode == "late_clock":
                    obs[1]["native_transaction_evidence"]["paid_at"] = "2026-11-25T11:00:00+03:00"
                rows = [self.batch(obs)]
                if mode == "tamper":
                    rows[0]["native_transaction_batch"]["digest"] = "invalid"
                elif mode == "wrong_owner":
                    rows[0]["user_id"] = "other"
                elif mode == "partial_batches_only":
                    rows = [self.batch(obs[:1]), self.batch(obs[1:])]
                with self.assertRaises(InstallmentHold):
                    self.validate(source, rows)

    def test_prior_financial_conflicts_do_not_mutate_state(self):
        source, obs = self.fixture()
        proof = self.validate(source, [self.batch(obs)])
        for mode in ("missing_prior_proof", "wrong_prior_date", "manual", "settlement", "opening",
                     "reused_reference", "refund", "split", "prior_refresh"):
            with self.subTest(mode=mode):
                saved = self.saved_partial()
                if mode == "missing_prior_proof":
                    saved.pop("payment_event_evidence_inbox")
                elif mode == "wrong_prior_date":
                    saved["engine"]["obligations"]["provider:order1"]["business_date"] = "2026-11-25"
                elif mode == "manual":
                    saved["customer_collections"] = [{"status":"confirmed","order_id":ORDER}]
                elif mode == "settlement":
                    saved["movements"] = [{"party_type":"provider","party_id":"tabby"}]
                elif mode == "opening":
                    saved["openings"]["tabby"] = {"party_type":"provider","party_id":"tabby","currency":"SAR"}
                elif mode == "reused_reference":
                    saved["engine"]["facts"]["capture:native2"] = {"order_id":"different","provider":"tabby","amount":"100.00"}
                elif mode == "refund":
                    saved["engine"]["facts"]["refund:tabby:ref1"] = {"order_id":ORDER,"amount":"1.00"}
                elif mode == "split":
                    saved["engine"]["facts"]["provider_split:order1"] = {"order_id":ORDER}
                elif mode == "prior_refresh":
                    saved["engine"]["as_of"] = END
                before = deepcopy(saved)
                with self.assertRaises(InstallmentHold):
                    plan_additional_captures(saved, proof, cutoff=CUTOFF, as_of=END)
                self.assertEqual(saved, before)
