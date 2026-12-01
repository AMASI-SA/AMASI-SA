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


    def neutral_saved_partial(self):
        s = state()
        policy = s["engine"]["provider_fee_inputs"]["policies"][0]
        policy.update(percentage="5.00", fixed_amount="0.00", vat_rate="0")
        p = normalized(amount="100.00", captured_at=FIRST)
        p["paid_observation"] = {"amount":"100.00","source":"canonical_salla_order","is_capture":False}
        apply_first_provider_capture(s, order_id=ORDER, order_number=NUMBER,
            normalized=p, as_of=STAMP, allow_native_partial=True)
        ev, = payment_events_from_normalized(ORDER, p)
        record = event_record(ev, owner=OWNER, source="salla_native_transactions", source_ref="signed-original")
        queue_evidence_in_state(s, record, STAMP)
        return s

    def same_day_proof(self):
        source, obs = self.fixture("2026-11-24T21:15:00+03:00")
        return source, [self.batch(obs)]

    def test_fee_invariant_same_day_addition_posts_exactly_once(self):
        from operational_payment_installment_posting import prepare_patch, apply_patch
        source, rows = self.same_day_proof()
        proof = self.validate(source, rows)
        saved = self.neutral_saved_partial()
        before = deepcopy(saved)
        patch_value = prepare_patch(saved, proof, activation=CUTOFF, as_of=END)
        self.assertEqual(saved, before)
        self.assertEqual(patch_value["additional_amount"], "100.00")
        result = apply_patch(saved, proof, activation=CUTOFF, as_of=END)
        self.assertEqual(result["status"], "posted")
        key = "provider:order1"
        self.assertEqual(saved["engine"]["obligations"][key]["confirmed"], "200.00")
        self.assertEqual(saved["engine"]["obligations"][key]["expected"], "85.00")
        self.assertEqual(saved["engine"]["obligations"][key]["business_date"], "2026-11-24")
        self.assertEqual(saved["engine"]["provider_reports"][key]["estimated_fees"], "15.00")
        self.assertEqual(saved["engine"]["facts"]["capture:native1"], before["engine"]["facts"]["capture:native1"])
        self.assertEqual(saved["engine"]["facts"]["capture:native2"]["amount"], "100.00")
        self.assertEqual(saved["openings"], before["openings"])
        self.assertEqual(saved["movements"], before["movements"])
        self.assertEqual(saved["engine"]["as_of"], before["engine"]["as_of"])
        self.assertEqual(len(saved["payment_event_evidence_inbox"]), 2)
        frozen = deepcopy(saved)
        self.assertEqual(apply_patch(saved, proof, activation=CUTOFF, as_of=END)["status"], "already_posted")
        self.assertEqual(saved, frozen)

    def test_multi_day_or_ambiguous_fixed_fee_never_mutates_money(self):
        from operational_payment_installment_posting import apply_patch, REVIEW, DATE_REVIEW
        for mode in ("multi_day", "fixed_fee", "changed_policy", "rounding"):
            with self.subTest(mode=mode):
                source, obs = self.fixture() if mode == "multi_day" else self.fixture("2026-11-24T21:15:00+03:00")
                proof = self.validate(source, [self.batch(obs)])
                saved = self.saved_partial() if mode in {"fixed_fee", "rounding"} else self.neutral_saved_partial()
                if mode == "changed_policy":
                    saved["engine"]["provider_fee_inputs"]["policies"][0]["percentage"] = "6.00"
                if mode == "rounding":
                    # The old contract's fixed fee is non-neutral even though
                    # principal and dates are perfectly matched.
                    self.assertEqual(saved["engine"]["obligations"]["provider:order1"]["confirmed"], "100.00")
                before = deepcopy(saved)
                with self.assertRaisesRegex(InstallmentHold, DATE_REVIEW if mode == "multi_day" else REVIEW):
                    apply_patch(saved, proof, activation=CUTOFF, as_of=END)
                self.assertEqual(saved, before)

    def test_candidate_default_off_and_exact_enabled_source(self):
        from operational_payment_installment_posting import candidate_payment, FLAG, CUTOFF as ENV_CUTOFF, PROOF
        source, rows = self.same_day_proof()
        saved = self.neutral_saved_partial()
        def candidate():
            return candidate_payment(saved, source, source["raw_by_source"]["salla_direct"], rows,
                owner=OWNER, order_id=ORDER, order_number=NUMBER, as_of=END)
        with patch.dict("os.environ", {FLAG:"0"}):
            self.assertIsNone(candidate())
        with patch.dict("os.environ", {FLAG:"1", ENV_CUTOFF:CUTOFF}):
            payment, issues = candidate()
            self.assertEqual(issues, [])
            self.assertEqual(payment[PROOF]["paid"], "200.00")
            self.assertEqual(len(payment["captures"]), 2)
        self.assertEqual(saved["engine"]["obligations"]["provider:order1"]["confirmed"], "100.00")

    def test_actual_reducer_posts_same_patch_and_preserves_original_date(self):
        from operational_payment_installment_posting import normalized_payment, apply_patch, FLAG, CUTOFF as ENV_CUTOFF
        from test_operational_payment_real_reducer_parity import run_actual_reconcile, source_snapshot
        source, rows = self.same_day_proof()
        proof = self.validate(source, rows)
        saved = self.neutral_saved_partial()
        direct = deepcopy(saved)
        apply_patch(direct, proof, activation=CUTOFF, as_of=END)
        payment = normalized_payment(proof)
        inputs = source_snapshot(payment)
        inputs["fee_policies"] = deepcopy(saved["engine"]["provider_fee_inputs"]["policies"])
        inputs["orders"][0]["updated_at"] = proof["source_updated_at"]
        with patch.dict("os.environ", {FLAG:"1", ENV_CUTOFF:CUTOFF}):
            actual = run_actual_reconcile(saved, inputs, END)
            for field in ("facts", "obligations", "provider_reports"):
                self.assertEqual(actual["engine"][field], direct["engine"][field])
            self.assertEqual(actual["payment_event_evidence_inbox"], direct["payment_event_evidence_inbox"])
            self.assertEqual(actual["movements"], saved["movements"])
            self.assertEqual(actual["openings"], saved["openings"])
            replayed = run_actual_reconcile(actual, inputs, END)
            self.assertEqual(replayed["engine"]["obligations"], actual["engine"]["obligations"])
            self.assertEqual(replayed["engine"]["facts"], actual["engine"]["facts"])
