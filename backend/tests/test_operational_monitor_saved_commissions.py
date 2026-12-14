"""Synthetic-only approved statement commission source monitor tests."""
import asyncio
import sys
import types

import pytest

from operational_monitor_saved_commissions import (
    CATEGORY, SOURCE_PATH, MAX_EVENTS,
    prepared_saved_commission_review, collect_saved_commission_review,
)
from operational_monitor_partial_candidate_bridge import candidate_proof

OWNER = "owner-fixture"
KEY = "a" * 64


def event(**changes):
    value = {
        "event_key": KEY,
        "provider": "tabby", "kind": "capture",
        "native_currency": "SAR",
        "accepted_at": "2026-12-14T08:30:00+00:00",
        "fee_net": "10.00", "fee_vat": "1.50", "fee_total": "11.50",
        "order_id": "PRIVATE_ORDER_NUMBER",
        "source": {
            "file_hash": "b" * 64, "row_fingerprint": "c" * 64,
            "statement_ref": "PRIVATE_BANK_OR_PROVIDER_REFERENCE",
            "customer_name": "PRIVATE_CUSTOMER_NAME",
        },
        "covered_event": {
            "kind": "fact", "id": "PRIVATE_ORIGINAL_FINANCIAL_ID",
            "fingerprint": "d" * 64,
            "amount": "PRIVATE_AMOUNT",
            "financial_effect": "fee_only",
        },
    }
    value.update(changes)
    return value


def state(events=None, **changes):
    s = {
        "_id": OWNER, "owner_id": OWNER,
        "status": "active", "started_at": "2026-12-14T01:00:00+00:00",
        "provider_statement_reconciliation": {
            "events": {KEY: event()} if events is None else events
        },
    }
    s.update(changes)
    return s


def project(snapshot=None, owner_id=OWNER):
    return prepared_saved_commission_review(
        state() if snapshot is None else snapshot,
        owner_id=owner_id,
    )


def test_approved_valid_source_event_does_not_certify_gl_or_invent_gap():
    out = project()
    assert out["category"] == CATEGORY
    assert out["coverage"] == "partial" and out["count"] is None
    assert out["observed_count"] == 0 and out["findings"] == []
    assert out["source_reads_performed"] is True
    assert out["financial_posting_performed"] is False


def test_approved_fee_net_plus_vat_conflict_requires_review_not_posting():
    out = project(snapshot=state({KEY: event(fee_total="99.00")}))
    assert out["observed_count"] == 1
    row = out["findings"][0]
    assert row["status"] == "needs_review"
    assert row["reason_code"] == "approved_commission_fee_arithmetic_conflict"
    assert row["source_id"].startswith("provider-fee:")
    assert "amount" not in row
    assert "expected_effect" not in row


@pytest.mark.parametrize("changes", [
    {"fee_net": "NaN"},
    {"fee_vat": None},
    {"fee_total": True},
    {"fee_total": "11.501"},
    {"fee_net": "Infinity"},
    {"provider": "unmapped"},
    {"native_currency": "MIXED"},
    {"accepted_at": ""},
    {"kind": "unsupported"},
    {"source": {"file_hash": "bad", "row_fingerprint": "c" * 64}},
    {"covered_event": {"id": "x", "financial_effect": "unexpected"}},
    {"event_key": "b" * 64},
])
def test_unverifiable_approved_fee_evidence_is_source_unavailable(changes):
    row = project(snapshot=state({KEY: event(**changes)}))["findings"][0]
    assert row["status"] == "source_unavailable"
    assert row["reason_code"] == "approved_commission_source_unverified"


def test_signed_refund_commission_credit_is_not_mistaken_for_missing_money():
    s = state({KEY: event(kind="refund", fee_net="-4.00",
                          fee_vat="-0.60", fee_total="-4.60")})
    out = project(snapshot=s)
    assert out["findings"] == []
    assert out["count"] is None


def test_no_events_never_certifies_that_all_commissions_were_posted():
    out = project(snapshot=state(events={}))
    assert out["observed_count"] == 0
    assert out["count"] is None and out["coverage"] == "partial"


def test_no_raw_provider_data_or_original_order_is_published():
    out = project(snapshot=state({KEY: event(fee_total="99.00")}))
    s = repr(out)
    for secret in ("PRIVATE_ORDER_NUMBER", "PRIVATE_ORIGINAL_FINANCIAL_ID",
                   "PRIVATE_BANK_OR_PROVIDER_REFERENCE", "PRIVATE_CUSTOMER_NAME",
                   "PRIVATE_AMOUNT", "99.00", KEY, "PRIVATE"):
        assert secret not in s


@pytest.mark.parametrize("bad", [
    {"_id": "other"},
    {"owner_id": "other"},
    {"status": "disabled"},
    {"started_at": ""},
    {"provider_statement_reconciliation": {}},
    {"provider_statement_reconciliation": {"events": []}},
])
def test_owner_snapshot_or_source_state_missing_rejected(bad):
    with pytest.raises(ValueError):
        project(snapshot=state(**bad))


def test_foreign_owner_and_invalid_key_rejected():
    with pytest.raises(ValueError):
        project(owner_id="foreign")
    with pytest.raises(ValueError):
        project(snapshot=state(events={"not-hex": event()}))


def test_unbounded_saved_commission_events_fail_closed():
    rows = {(f"{i:064x}"): event(event_key=f"{i:064x}")
            for i in range(MAX_EVENTS + 1)}
    with pytest.raises(ValueError, match="limit"):
        project(snapshot=state(events=rows))


def test_partial_monitor_bridge_cannot_treat_approved_fee_as_posted_gl():
    report = project(snapshot=state({KEY: event(fee_total="99.00")}))
    proof, rows = candidate_proof(
        OWNER, report, observed_at="2026-12-14T09:00:00+00:00",
    )
    assert proof["category"] == CATEGORY
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert rows[0]["owner_id"] == OWNER
    assert "fee_net" not in rows[0]


def test_collector_reads_only_owner_bound_provider_fee_events(monkeypatch):
    calls = []
    async def fake_read_view(db, query, projection):
        calls.append((db, query, projection))
        return state({KEY: event(fee_total="99.00")})
    module = types.ModuleType("operational_state_pages")
    module.read_view = fake_read_view
    monkeypatch.setitem(sys.modules, "operational_state_pages", module)
    db = object()
    out = asyncio.run(collect_saved_commission_review(db, OWNER))
    assert out["observed_count"] == 1
    assert calls == [(
        db, {"_id": OWNER, "owner_id": OWNER},
        {"_id": 1, "owner_id": 1, "status": 1,
         "started_at": 1, SOURCE_PATH: 1},
    )]
    assert out["financial_posting_performed"] is False


def test_invalid_owner_rejected_before_database_read(monkeypatch):
    calls = []
    async def fake_read_view(*args):
        calls.append(True)
    module = types.ModuleType("operational_state_pages")
    module.read_view = fake_read_view
    monkeypatch.setitem(sys.modules, "operational_state_pages", module)
    with pytest.raises(ValueError):
        asyncio.run(collect_saved_commission_review({}, " "))
    assert calls == []
