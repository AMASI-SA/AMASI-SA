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


def paid_state(totals=("132.68",), method="mada", *, oid=OID, number=NUMBER):
    state = saved()
    engine = state["engine"]
    created = "2026-12-10T05:00:00+00:00"
    def put(identity, kind, party, party_type, currency, **fields):
        fields["confirmed"] = format(Decimal(fields["confirmed"]), ".2f")
        engine["obligations"][identity] = dict(id=identity, kind=kind, party_id=party,
            party_type=party_type, currency=currency, expected="0.00", **fields)

    for i, total in enumerate(totals):
        raw = dict(detail(), payment_method=method, id=oid, reference_id=number)
        raw["total"]["amount"] = total
        raw["payment_actions"]["remaining_action"]["paid_amount"] = total
        stamp = datetime.fromisoformat(f"2026-12-11T{10+i}:00:00+00:00")
        payment = fully_paid_order_page_payment(raw, "SAR", raw["total"], CREATED,
            stamp, owner=OWNER, order_number=number, provider_order_id=oid,
            source=dict(local(raw), salla_order_id=oid, order_number=number))
        engine["order_versions"] = {oid: "2026-12-11T06:00:00+00:00"}
        order = dict(id=oid, order_number=number, created_at=created, payment=payment, currency="SAR")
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


def payout(serial="1", *, net="97.00", fee="3.00", applied="100.00", **fields):
    from operational_balance_store import digest
    request = "payment-to-bank-" + serial
    row = {"id": digest(["movement", OWNER, request]), "request_id": request, "actor_id": OWNER,
           "party_type": "provider", "party_id": "salla", "kind": "settlement", "direction": "incoming",
           "bank_kind": "bank", "bank_id": "bank1", "currency": "SAR", "reference": "BANK-" + serial,
           "amount": net, "actual_fee_amount": fee, "occurred_at": "2026-12-12T10:00:00Z",
           "allocations": [{"obligation_id": KEY, "amount": applied}]}
    return {**row, **fields}


@pytest.mark.parametrize("rows, allocated, bank, fee, coverage", [
    ([payout()], "100.00", "97.00", "3.00", "partial"),
    ([payout(net="129.68", applied="132.68")], "132.68", "129.68", "3.00", "full"),
    ([payout(), payout("2", net="31.68", fee="1.00", applied="32.68")],
     "132.68", "128.68", "4.00", "full"),
    ([payout(net="132.68", fee="0", applied="132.68", kind="collection")],
     "132.68", "132.68", "0.00", "full"),
])
def test_direct_provider_allocation_separates_actual_fee_and_bank_net(rows, allocated, bank, fee, coverage):
    state = paid_state(("100.00", "132.68"))
    state["movements"] = rows
    result = check(state)
    assert result["recorded_principal_matched"] is True and not result["findings"]
    assert result["saved_provider_allocation"] == {
        "currency": "SAR", "allocated": allocated, "bank_net": bank, "actual_fee": fee,
        "allocation_scope": coverage, "bank_statement_verified": False,
    }
    assert "BANK-" not in repr(result) and "bank1" not in repr(result)


@pytest.mark.parametrize("rows", [
    [payout(status="reversed")], [payout(voided=True)], [payout(reversed_at=UPDATED)],
    [payout(bank_currency="USD")], [payout(bank_arrival_confirmed=False)], [payout(settlement_scope="account")],
    [payout(net="98")], [payout(net="96")], [payout(fee="3.001")], [payout(kind="collection")],
    [payout(net="0", fee="100")], [payout(party_id="tamara")], [payout(currency="KWD")],
    [payout(bank_kind="cash")], [payout(direction="outgoing")], [payout(reference="")],
    [payout(owner_id="elsewhere")], [payout(id="wrong")], [payout(actor_id="changed")],
    [payout(occurred_at=OBSERVED)], [payout(occurred_at=CREATED)], [payout(order_number="999")],
    [payout(net="129.68", applied="132.68", occurred_at="2026-12-11T10:30:00Z")],
    [payout(allocations=[{"obligation_id": KEY, "amount": "95"},
                         {"obligation_id": "provider:other", "amount": "5"}])],
    [payout(), payout()], [payout(), payout("2")],
    [payout(), payout("2", net="31.68", fee="1.00", applied="32.68", reference="BANK-1")],
    [payout(), payout("2", allocations=[], reference="BANK-1")],
    [payout(order_id=OID, allocations=[])], [payout(kind="refund")],
    [payout(allocations=[{"obligation_id": "credit:" + KEY, "amount": "100"}])],
])
def test_ambiguous_allocations_never_verify_bank_net_or_purchase_again(rows):
    state = paid_state(("100.00", "132.68"))
    state["movements"] = rows
    result = check(state)
    assert result["recorded_principal_matched"] is None and "saved_provider_allocation" not in result
    assert result["findings"][0]["reason_code"] == "paid_page_existing_effect_review"


def test_pooled_provider_payout_without_order_link_is_not_an_order_allocation():
    state = paid_state()
    state["movements"] = [payout(allocations=[])]
    result = check(state)
    assert result["recorded_principal_matched"] is True
    assert "saved_provider_allocation" not in result


def combined():
    state = paid_state(("100.00", "132.68"))
    for oid, number, gross in (("456", "452", "67.32"), ("789", "453", "75.00")):
        peer = paid_state((gross,), oid=oid, number=number)
        for collection in ("facts", "obligations", "order_versions"):
            state["engine"][collection].update(peer["engine"][collection])
    return state


def pooled(*shares, serial="X", net="194.00", fee="6.00", **extra):
    return payout(serial, net=net, fee=fee, allocations=[
        {"obligation_id": "provider:" + oid, "amount": amount} for oid, amount in shares
    ], **extra)


@pytest.mark.parametrize("reverse", [False, True])
def test_two_order_allocation_reports_only_this_principal_not_the_whole_bank_or_fee(reverse):
    state = combined()
    shares = [(OID, "132.68"), ("456", "67.32")]
    state["movements"] = [pooled(*(shares[::-1] if reverse else shares))]
    result = check(state)
    assert result["recorded_principal_matched"] is True and result["findings"] == []
    assert result["saved_provider_allocation"] == {
        "allocated": "132.68", "allocation_scope": "full", "currency": "SAR",
        "actual_fee": None, "bank_net": None, "pooled_movements": 1,
        "bank_statement_verified": False,
    }
    assert all(value not in repr(result) for value in ("BANK-X", "67.32", "194.00", "6.00"))


@pytest.mark.parametrize(("extra", "allocated", "scope"), [
    ([], "100.00", "partial"),
    ([payout("2", net="31.68", fee="1.00", applied="32.68")], "132.68", "full"),
    ([pooled((OID, "32.68"), ("789", "75.00"), serial="Y", net="104.68", fee="3.00")],
     "132.68", "full"),
])
def test_mixed_direct_and_pooled_preserve_exact_order_allocation(extra, allocated, scope):
    state = combined()
    state["movements"] = [*extra, pooled((OID, "100.00"), ("456", "67.32"), net="161.32")]
    result = check(state)
    assert result["recorded_principal_matched"] is True
    summary = result["saved_provider_allocation"]
    assert (summary["allocated"], summary["allocation_scope"]) == (allocated, scope)
    assert summary["bank_net"] is summary["actual_fee"] is None


def test_second_linked_payout_to_other_orders_does_not_raise_first_order_total():
    state = combined()
    state["movements"] = [
        pooled((OID, "132.68"), ("456", "27.32"), net="154.00"),
        pooled(("456", "40.00"), ("789", "75.00"), serial="Y", net="109.00"),
    ]
    row = check(state)["saved_provider_allocation"]
    assert row["allocated"] == "132.68" and row["pooled_movements"] == 1


@pytest.mark.parametrize("damage", [
    "orphan", "foreign_owner", "provider", "currency", "repeated_order_number", "incomplete",
    "wrong_scope", "truncated_receipt", "overdrawn", "duplicate_line", "empty_line",
    "wrong_net", "wrong_fee", "late_receipt", "credited", "refunded", "manual", "unbound",
    "aggregate_reversal", "another_payout", "invalid_downstream", "duplicate_reference_case",
])
def test_any_ambiguous_share_keeps_whole_payout_under_review(damage):
    state = combined()
    engine = state["engine"]
    claim = engine["obligations"]["provider:456"]
    registry = engine["facts"]["provider_payment_registry:456"]
    entry = engine["facts"][registry["entries"][0]]
    row = pooled((OID, "132.68"), ("456", "67.32"))
    state["movements"] = [row]
    if damage == "orphan": del engine["obligations"]["provider:456"]
    if damage == "foreign_owner": entry["owner_id"] = "elsewhere"
    if damage == "provider": claim["party_id"] = "tamara"
    if damage == "currency": claim["currency"] = "KWD"
    if damage == "repeated_order_number": claim["order_number"] = NUMBER
    if damage == "incomplete": claim["incomplete"] = True
    if damage == "wrong_scope": row["order_number"] = NUMBER
    if damage == "truncated_receipt": del engine["facts"][entry["id"]]
    if damage == "overdrawn":
        row["allocations"][0]["amount"] = "132.67"
        row["allocations"][1]["amount"] = "67.33"
    if damage == "duplicate_line":
        row["allocations"][1]["amount"] = "67.31"
        row["allocations"].append({"obligation_id": "provider:456", "amount": "0.01"})
    if damage == "empty_line": row["allocations"].append({"obligation_id": "provider:789", "amount": "0.00"})
    if damage == "wrong_net": row["amount"] = "193.99"
    if damage == "wrong_fee": row["actual_fee_amount"] = "6.01"
    if damage == "late_receipt": entry["recorded_at"] = OBSERVED
    if damage == "credited": engine["obligations"]["credit:provider:456"] = {}
    if damage == "refunded": engine["facts"]["refund:salla:1"] = {"order_id": "456"}
    if damage == "manual": state["customer_collections"] = [{"order_number": "452"}]
    if damage == "unbound": row["allocations"][1]["obligation_id"] = "provider:456:tabby"
    if damage == "aggregate_reversal": state["movements"].append({"id": "other", "reverse_of": row["id"]})
    if damage == "another_payout":
        state["movements"].append(pooled(("456", "0.01"), serial="Y", net="0.01", fee="0"))
    if damage == "invalid_downstream":
        state["movements"] = [pooled((OID, "132.68"), ("456", "27.32"), net="154"),
            pooled(("456", "40.00"), ("789", "75.00"), serial="Y", net="108.99")]
    if damage == "duplicate_reference_case":
        state["movements"].append(payout("2", reference="bank-x", allocations=[]))
    result = check(state)
    assert result["recorded_principal_matched"] is None
    assert result["findings"][0]["status"] == "needs_review" and "saved_provider_allocation" not in result


@pytest.mark.parametrize("damage", ["reversal", "reference"])
def test_direct_bank_reference_and_reversal_links_cannot_hide_outside_allocations(damage):
    state = paid_state()
    row = payout()
    other = ({"id": "other", "reverse_of": row["id"]} if damage == "reversal" else
             payout("2", reference=" bank-1 ", allocations=[]))
    state["movements"] = [row, other]
    assert check(state)["recorded_principal_matched"] is None


def _payout_book(headers, *rows):
    from io import BytesIO
    from openpyxl import Workbook
    book = Workbook()
    book.active.append(headers)
    for row in rows:
        book.active.append(row)
    output = BytesIO()
    book.save(output)
    book.close()
    return output.getvalue()


@pytest.mark.parametrize("case", [
    "repeat_reference", "two_layouts", "omitted_currency", "ambiguous_currency", "foreign",
    "numeric_reference", "comma_decimal", "blank_currency", "date_suffix", "out_of_range",
    "ambiguous_date", "date_formula", "amount_formula", "provider_formula", "duplicate_reference_column",
])
def test_inexact_bank_original_cannot_certify_arrival(case):
    from fastapi import HTTPException
    from operational_monitor_paid_page_bank import _parse
    keys = ["date", "amount", "direction", "reference", "provider", "currency"]
    row = ["2026-12-12", "194.00", "in", "ABC123", "salla", "SAR"]
    if case == "omitted_currency":
        keys.pop()
        row.pop()
    elif case in ("two_layouts", "ambiguous_currency", "duplicate_reference_column"):
        key, value = {"two_layouts": ("debit", "20.00"), "ambiguous_currency": ("العملة", "USD"),
                      "duplicate_reference_column": ("ref", "OTHER")}[case]
        keys.append(key)
        row.append(value)
    elif case != "repeat_reference":
        key, value = {
            "foreign": ("currency", "EUR"), "numeric_reference": ("reference", 123),
            "comma_decimal": ("amount", "1,94"), "blank_currency": ("currency", ""),
            "date_suffix": ("date", "2026-12-12 invalid"), "ambiguous_date": ("date", "02/03/2026"),
            "date_formula": ("date", "=A9"), "amount_formula": ("amount", "=194"),
            "provider_formula": ("provider", '="salla"'), "out_of_range": ("date", "2026-02-29"),
        }[case]
        row[keys.index(key)] = value
    rows = [row]
    if case == "repeat_reference":
        rows.append([*row[:3], " abc123  ", *row[4:]])
    with pytest.raises((ValueError, HTTPException)):
        _parse(_payout_book(keys, *rows))


@pytest.mark.parametrize("day", ["2026-12-15", "15/12/2026", datetime(2026, 12, 15)])
def test_explicit_original_incoming_credit_with_saudi_bank_headings(day):
    from operational_monitor_paid_page_bank import _parse
    parsed = _parse(_payout_book(
        ["تاريخ الحركة", "دائن", "مدين", "مرجع العملية", "المنصة", "العملة"],
        [day, "1,194.00", 0, " abc123 ", "سلة", "SAR"]))
    fact, = parsed["rows"]
    assert (fact["date"], fact["amount"], fact["reference"], fact["explicit_provider"]) == (
        "2026-12-15", "1194.00", "ABC123", "salla")
