"""Use the real immutable receipt producer and the existing date/claim verifier."""
from copy import deepcopy
from datetime import datetime
from decimal import Decimal

import pytest

from operational_monitor_paid_page import classify_paid_page
from operational_order_payment_events import apply_paid_page
from operational_provider_transaction_evidence import fully_paid_order_page_payment
from .test_operational_monitor_paid_page import (
    OID, OWNER, NUMBER, CREATED, OBSERVED, UPDATED, detail, local, saved,
)

KEY = "provider:" + OID
REGISTRY = "provider_payment_registry:" + OID
SUMMARY = "provider_order_balance:" + OID


def paid_state(totals=("132.68",), method="mada"):
    state = saved()
    engine = state["engine"]
    created = "2026-12-10T05:00:00+00:00"
    def put(identity, kind, party, party_type, currency, **fields):
        fields["confirmed"] = format(Decimal(fields["confirmed"]), ".2f")
        engine["obligations"][identity] = dict(id=identity, kind=kind, party_id=party,
            party_type=party_type, currency=currency, expected="0.00", **fields)

    for i, total in enumerate(totals):
        raw = dict(detail(), payment_method=method)
        raw["total"]["amount"] = total
        raw["payment_actions"]["remaining_action"]["paid_amount"] = total
        stamp = datetime.fromisoformat(f"2026-12-11T{10+i}:00:00+00:00")
        payment = fully_paid_order_page_payment(raw, "SAR", raw["total"], CREATED,
            stamp, owner=OWNER, order_number=NUMBER, provider_order_id=OID, source=local(raw))
        engine["order_versions"] = {OID: "2026-12-11T06:00:00+00:00"}
        order = dict(id=OID, order_number=NUMBER, created_at=created, payment=payment, currency="SAR")
        assert apply_paid_page(state, order, stamp, put)
    return state


def check(state, raw=None):
    raw = raw or detail()
    before = deepcopy(state)
    result = classify_paid_page(owner_id=OWNER, order_id=OID, order_number=NUMBER, native_order=raw,
        local_orders=[local(raw)], recorded_state=state, observed_at=OBSERVED,
        owner_source_verified=True, finance_snapshot_verified=True)
    assert state == before
    assert result["count"] is None and not result["posting_eligibility_certified"]
    assert not result["financial_posting_performed"]
    return result


@pytest.mark.parametrize("method", ["mada", "tamara_installment", "tabby_installment", "emkan", "paypal"])
@pytest.mark.parametrize("totals", [("132.68",), ("100.00", "132.68"), ("100.00", "120.00", "132.68")])
def test_real_saved_provider_claim_follows_receipts_not_the_retained_first_summary(method, totals):
    state = paid_state(totals, method)
    assert state["engine"]["facts"][SUMMARY]["paid"] == totals[0]
    result = check(state, dict(detail(), payment_method=method))
    assert result["recorded_principal_matched"] is True and not result["findings"]


@pytest.mark.parametrize("corruption", [
    "owner", "extra", "amount", "first_page", "wrong_provider", "stale", "late", "before_order",
    "missing_registry", "extra_mapping", "wrong_party", "increment_order", "foreign_registry",
    "wrong_day", "wrong_basis", "wrong_number", "claim", "superseded", "double_count",
    "legacy", "summary_currency", "summary_reference", "claim_ids", "reported_again",
    "cross_order_claim", "wrong_payment_time", "other_capture", "manual", "partial_allocation", "related_receipt", "return", "invalid_array",
])
def test_saved_receipts_must_be_fully_bound_and_not_double_counted(corruption):
    state = paid_state(("100.00", "132.68"))
    engine = state["engine"]
    facts, claim = engine["facts"], engine["obligations"][KEY]
    reg, summary = facts[REGISTRY], facts[SUMMARY]
    first, second = (facts[key] for key in reg["entries"])
    raw = detail()
    if corruption == "owner": first["owner_id"] = "other"
    if corruption == "extra": facts["provider_payment:orphan"] = dict(first, id="provider_payment:orphan")
    if corruption == "amount": first["amount"], second["amount"] = "101.00", "31.68"
    if corruption == "first_page": summary["paid"] = "101.00"
    if corruption == "wrong_provider": second["provider"] = "tamara"
    if corruption == "stale": engine["order_versions"][OID] = CREATED
    if corruption == "late": second["recorded_at"] = OBSERVED
    if corruption == "before_order": first["recorded_at"] = "2026-11-01T00:00:00Z"
    if corruption == "missing_registry": del facts[REGISTRY]
    if corruption == "extra_mapping": reg["obligation_ids"]["tamara"] = KEY + ":tamara"
    if corruption == "wrong_party": claim["party_id"] = "paypal"
    if corruption == "increment_order":
        reg["entries"].reverse()
        claim["payment_entry_ids"] = list(reg["entries"])
    if corruption == "foreign_registry":
        facts["provider_payment_registry:888"] = dict(reg, order_id="888", order_number="988",
            obligation_ids={"salla": "provider:888"})
    if corruption == "wrong_day": second["business_date"] = "2026-11-11"
    if corruption == "wrong_basis": first["business_date_basis"] = "native_payment_date"
    if corruption == "wrong_number": claim["order_number"] = "888"
    if corruption == "claim": claim["confirmed"] = "132.67"
    if corruption == "superseded": claim["superseded"] = True
    if corruption == "double_count": reg["entries"].append(first["id"])
    if corruption == "legacy": second["legacy_obligation_id"] = KEY
    if corruption == "summary_currency": summary["currency"] = "AED"
    if corruption == "summary_reference":
        summary["transaction_reference"] = "other-reference"
        raw["payment"] = {"reference": "original-reference"}
    if corruption == "claim_ids": claim["payment_entry_ids"] = []
    if corruption == "reported_again": engine["provider_reports"][KEY] = {}
    if corruption == "cross_order_claim":
        engine["obligations"]["provider:900"] = dict(claim, id="provider:900", order_id="900")
    if corruption == "wrong_payment_time":
        raw["payment"] = {"paid_at": UPDATED}
        for row in (summary, first, claim):
            row.update(payment_at="2026-12-10T07:00:00Z", business_date_basis="native_payment_date")
    if corruption == "other_capture":
        raw["payment"] = {"reference": "old"}
        facts["capture:old"] = {"order_id": "888", "amount": "132.68", "provider": "salla"}
    if corruption == "manual": state["customer_collections"] = [{"order_number": NUMBER}]
    if corruption == "partial_allocation": state["movements"] = [{"allocations": [{"obligation_id": KEY}]}]
    if corruption == "related_receipt": facts["capture:secondary"] = {"order_id": OID}
    if corruption == "return": state["customer_returns"] = [{"order_id": OID}]
    if corruption == "invalid_array": state["customer_exchanges"] = None
    result = check(state, raw)
    assert result["recorded_principal_matched"] is None
    assert result["findings"][0]["reason_code"] == "paid_page_existing_effect_review"
