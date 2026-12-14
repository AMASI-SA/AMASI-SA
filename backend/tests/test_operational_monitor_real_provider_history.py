"""Real production-canonical provider-history overlap parity for monitor veto.

Unlike the small isolated unit tests, these tests use the ACTUAL existing
operational_provider_history.late_payment_blocks implementation and the SAME
owner/initial provider obligation shapes used by Mezan. The monitor has no
financial write, POST, Salla call, mutation or authority to approve an entry.
"""
from copy import deepcopy

from operational_monitor_provider_history_guard import review_for_prior_provider_effect
from operational_monitor_verified_paid_effects import classify_verified_native_capture
from operational_provider_history import late_payment_blocks

OWNER="owner"
OID="123"
NUMBER="451"
CREATED="2026-12-10T08:00:00+03:00"
CAPTURED="2026-12-10T10:00:00+03:00"
AT="2026-12-13T11:00:00+03:00"


def source():
    return {
        "id":OID, "reference_id":NUMBER, "order_number":NUMBER,
        "created_at":CREATED, "status":{"slug":"under_review"},
        "payment_method":"tamara",
        "amounts":{"total":{"amount":"300.00","currency":"SAR"}},
        "payment":{"method":"tamara","status":"paid",
                   "paid_amount":{"amount":"300.00","currency":"SAR"},
                   "reference":"CAPTURE-1","paid_at":CAPTURED},
        "payment_methods":[{
            "payment_method":"tamara","amount":"300.00",
            "currency":"SAR","transaction_reference":"CAPTURE-1",
        }],
    }


def transaction():
    return {
        "id":"txn-1","references":{
            "order_id":OID,"transaction":"CAPTURE-1",
        },
        "payment_method":{"slug":"tamara"},
        "status":{"slug":"paid"},
        "total":{"amount":"300.00","currency":"SAR"},
        "paid_at":CAPTURED,
    }


def state():
    return {
        "_id": OWNER, "owner_id": OWNER, "status": "active",
        "started_at":"2026-12-01T00:00:00+03:00",
        "revision":1,
        "engine":{
            "as_of":"2026-12-13T10:00:00+03:00",
            "facts":{}, "obligations":{}, "provider_reports":{},
            "issues":[],
        },
        "openings":{}, "movements":[],
        "customer_returns":[],"customer_exchanges":[],
        "customer_collections":[],
    }


def normalized():
    return {
        "provider":"tamara", "currency":"SAR", "gross":"300.00",
        "cancelled":"0", "refunds":[],
        "captures":[{
            "id":"CAPTURE-1","amount":"300.00","captured_at":CAPTURED,
        }],
    }


def monitor(data):
    return classify_verified_native_capture(
        owner_id=OWNER, order_id=OID, order_number=NUMBER,
        native_order=source(), native_transactions=[transaction()],
        recorded_state=data, observed_at=AT,
        owner_source_verified=True, native_transactions_complete=True,
        finance_snapshot_verified=True, committed_effects_complete=True,
        alternative_paths_complete=True,
        existing_writer_eligibility_verified=True,
    )


def test_real_canonical_history_vetoes_unallocated_pooled_provider_settlement():
    data=state()
    data["movements"]=[{
        "id":"pooled-1","party_type":"provider","party_id":"tamara",
        "currency":"SAR","kind":"settlement","direction":"incoming",
        "amount":"285.00","actual_fee_amount":"15.00",
        "occurred_at":"2026-12-12T10:00:00+03:00",
        "allocations":[],
    }]
    previous=deepcopy(data)
    assert late_payment_blocks(data,{
        "id":OID,"order_number":NUMBER,"created_at":CREATED,
        "currency":"SAR",
    },normalized(), obligation_key="provider:"+OID, through=AT) is True
    result=monitor(data)
    assert result["findings"][0]["status"]=="needs_review"
    assert result["findings"][0]["reason_code"]=="canonical_provider_payout_overlap_requires_review"
    assert result["count"] is None
    assert data==previous


def test_real_canonical_history_clears_fully_allocated_unrelated_provider_payout():
    data=state()
    data["engine"]["obligations"]["provider:other"]={
        "id":"provider:other","kind":"provider","party_type":"provider",
        "party_id":"tamara","currency":"SAR","direction":"receivable",
        "confirmed":"100.00","expected":"0.00","business_date":"2026-12-09",
    }
    data["movements"]=[{
        "id":"different-order-collection","party_type":"provider",
        "party_id":"tamara","currency":"SAR","kind":"settlement",
        "direction":"incoming","amount":"100.00",
        "actual_fee_amount":"0.00","occurred_at":"2026-12-12T10:00:00+03:00",
        "allocations":[{"obligation_id":"provider:other","amount":"100.00"}],
    }]
    previous=deepcopy(data)
    review,reason=review_for_prior_provider_effect(
        data,order_id=OID,order_number=NUMBER,provider="tamara",
        created_at=CREATED,observed_at=AT,normalized=normalized(),
    )
    assert review is False and reason is None
    result=monitor(data)
    assert result["findings"][0]["status"]=="not_posted"
    assert result["posting_eligibility_certified"] is True
    assert result["source_full_inventory_verified"] is False
    assert data==previous


def test_real_canonical_history_rejects_opening_payout_exceeding_approved_balance():
    data=state()
    data["openings"]={"opening-id":{
        "id":"opening-id","party_type":"provider","party_id":"tamara",
        "currency":"SAR","direction":"for_us","amount":"100.00",
    }}
    data["movements"]=[{
        "id":"opening-settlement","party_type":"provider","party_id":"tamara",
        "currency":"SAR","kind":"settlement","direction":"incoming",
        "amount":"125.00","actual_fee_amount":"0.00",
        "occurred_at":"2026-12-12T10:00:00+03:00",
        "allocations":[{"obligation_id":"opening-id","amount":"125.00"}],
    }]
    result=monitor(data)
    assert result["findings"][0]["status"]=="needs_review"
    assert result["findings"][0]["reason_code"]=="canonical_provider_payout_overlap_requires_review"
    assert result["count"] is None


def test_real_canonical_history_rejects_provider_opening_with_unallocated_payout():
    data=state()
    data["openings"]={"opening-id":{
        "id":"opening-id","party_type":"provider","party_id":"tamara",
        "currency":"SAR","direction":"for_us","amount":"400.00",
    }}
    data["movements"]=[{
        "id":"opening-unallocated","party_type":"provider","party_id":"tamara",
        "currency":"SAR","kind":"collection","direction":"incoming",
        "amount":"95.00","actual_fee_amount":"0.00",
        "occurred_at":"2026-12-12T10:00:00+03:00",
        "allocations":[],
    }]
    result=monitor(data)
    assert result["findings"][0]["status"]=="needs_review"
    assert result["count"] is None


def test_real_paused_salla_service_returns_unknown_before_any_store_access(monkeypatch):
    import asyncio
    from operational_monitor_native_paid_probe import FLAG, read_one_native_paid_effect
    from salla_integration import service

    assert "/transactions" in service._PAUSED_COLLECTION_READS
    monkeypatch.setenv(FLAG, "1")

    async def authorize():
        return OWNER

    # An object with no database methods makes any attempted store read fail.
    result = asyncio.run(read_one_native_paid_effect(
        object(), owner_id=OWNER, bound_owner_id=OWNER, authorize_owner=authorize,
        order_id=OID, order_number=NUMBER))
    assert result["status"] == "source_unavailable"
    assert result["count"] is None and result["source_reads_performed"] is False
    assert not result["financial_posting_performed"] and not result["findings"]


def test_real_provider_plan_matches_the_monitor_for_full_and_partial_principal():
    from operational_payment_prospective_capture_plan import plan_prospective_full_capture
    from test_operational_payment_prospective_capture_plan import fixture, partial_fixture

    for make_plan, expected in ((fixture, "173.99"), (partial_fixture, "100.00")):
        before, args = make_plan()
        original = deepcopy(before)
        partial = make_plan is partial_fixture
        candidate, preview = plan_prospective_full_capture(before, **args, allow_native_partial=partial)
        assert before == original and preview["posting_permitted"] is False
        assert preview["effect"]["amount"] == expected
        # Simulate a later sealed observation, retaining the real reducer's
        # capture, receivable and fee projection. No persistence or API calls.
        candidate.update(customer_collections=[], customer_returns=[], customer_exchanges=[])
        candidate["engine"]["as_of"] = args["as_of"]
        snapshot = deepcopy(candidate)
        txn = transaction()
        txn.update(id="salla-txn-1", paid_at="2026-11-24T02:51:00+03:00",
                   references={"order_id": args["order_id"], "transaction": "t-transaction-01"},
                   total={"amount": expected, "currency": "SAR"})
        result = classify_verified_native_capture(
            owner_id=args["owner"], order_id=args["order_id"], order_number=args["order_number"],
            native_order=args["source"]["raw_by_source"]["salla_direct"], native_transactions=[txn],
            recorded_state=candidate, observed_at=args["as_of"], owner_source_verified=True,
            native_transactions_complete=True, finance_snapshot_verified=True,
            partial_payment_admission_verified=partial,
        )
        assert result["findings"] == [] and result["count"] is None
        assert result["posting_eligibility_certified"] is False
        assert candidate == snapshot
