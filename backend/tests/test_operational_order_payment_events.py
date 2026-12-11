"""Additional payments append entries on their own platform; no fee gate."""
from copy import deepcopy
from datetime import datetime
from decimal import Decimal

from operational_order_payment_events import apply_paid_page, entries


def state():
    return {"owner_id": "owner", "status": "active", "started_at": "2026-10-01T00:00:00Z",
            "engine": {"facts": {}, "obligations": {}, "provider_reports": {}}, "movements": [], "openings": {}}


def observe(state, total, provider="salla", *, targets=None, paid_at=None, method=None):
    page = {"owner_id": "owner", "order_id": "1", "order_number": "10", "currency": "SAR",
        "provider": provider, "paid": total, "gross": total, "remaining": "0.00",
        "recognition_basis": "order_page_paid_v1", "business_date_basis": "native_payment_date" if paid_at else "order_creation_date"}
    if targets:
        page["provider_paid_totals"] = targets
    if paid_at:
        page["payment_at"] = paid_at
    order = {"id": "1", "order_number": "10", "currency": "SAR", "created_at": "2026-10-02T10:00:00Z",
             "payment": {"provider": provider, "gross": total, "order_page_balance": page, "payment_method": method}}
    def put(key, kind, party, party_type, currency, **fields):
        fields["confirmed"] = format(Decimal(fields["confirmed"]), ".2f")
        state["engine"]["obligations"][key] = {"id": key, "kind": kind, "party_id": party,
            "party_type": party_type, "currency": currency, **fields}
    assert apply_paid_page(state, order, datetime.fromisoformat("2026-10-05T10:00:00+00:00"), put)
    return state


def test_first_full_receipt_is_independent_of_commission_and_replays_once():
    value = observe(state(), "100.00")
    original = deepcopy(value)
    observe(value, "100.00")
    assert value == original
    assert len(entries(value, "1")) == 1
    assert entries(value, "1")[0]["business_date"] == "2026-10-02"
    assert value["engine"]["obligations"]["provider:1"]["confirmed"] == "100.00"
    assert value["movements"] == [] and value["openings"] == {}


def test_later_same_platform_payment_is_a_new_delta_entry_and_keeps_first_bytes():
    value = observe(state(), "100.00")
    first = deepcopy(entries(value, "1")[0])
    observe(value, "150.00", paid_at="2026-10-04T12:00:00Z")
    payments = entries(value, "1")
    assert payments[0] == first
    assert [row["amount"] for row in payments] == ["100.00", "50.00"]
    assert payments[1]["business_date"] == "2026-10-04"
    observe(value, "150.00")
    assert len(entries(value, "1")) == 2


def test_new_platform_gets_only_the_added_amount_without_moving_first_receipt():
    value = observe(state(), "100.00", "tamara")
    first = deepcopy(entries(value, "1")[0])
    observe(value, "150.00", "salla")
    assert entries(value, "1")[0] == first
    assert [(row["provider"], row["amount"]) for row in entries(value, "1")] == [("tamara", "100.00"), ("salla", "50.00")]
    assert value["engine"]["obligations"]["provider:1"]["party_id"] == "tamara"
    assert value["engine"]["obligations"]["provider:1"]["confirmed"] == "100.00"
    assert value["engine"]["obligations"]["provider:1:salla"]["confirmed"] == "50.00"


def test_complete_itemized_platform_totals_book_their_own_initial_shares():
    value = observe(state(), "150.00", "salla", targets={"tamara": "100.00", "salla": "50.00"})
    assert {(row["provider"], row["amount"]) for row in entries(value, "1")} == {("tamara", "100.00"), ("salla", "50.00")}


def test_current_primary_platform_cannot_reattribute_old_money():
    value = observe(state(), "100.00", "tamara")
    observe(value, "150.00", "salla", targets={"salla": "150.00"})
    assert [(row["provider"], row["amount"]) for row in entries(value, "1")] == [("tamara", "100.00"), ("salla", "50.00")]


def test_legacy_receipt_does_not_inherit_the_new_platform_method_or_payment_time():
    value = state()
    value["engine"]["obligations"]["provider:1"] = {"id": "provider:1", "kind": "provider", "party_type": "provider",
        "party_id": "tamara", "currency": "SAR", "confirmed": "100.00", "direction": "receivable", "business_date": "2026-10-03"}
    observe(value, "150.00", "salla", paid_at="2026-10-04T12:00:00Z", method="mada")
    first, added = entries(value, "1")
    assert (first["provider"], first["amount"], first["business_date"]) == ("tamara", "100.00", "2026-10-03")
    assert first.get("payment_method") is None and "payment_at" not in first
    assert (added["provider"], added["amount"], added["payment_method"], added["business_date"]) == ("salla", "50.00", "mada", "2026-10-04")
