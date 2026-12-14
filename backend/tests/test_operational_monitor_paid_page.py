"""A Salla order detail is a cumulative customer payment, never a dated capture."""
import asyncio
from copy import deepcopy
import sys

import pytest

from operational_monitor_paid_page import classify_paid_page
from operational_monitor_paid_page_probe import FLAG, read_one_paid_page
from .test_operational_monitor_native_paid_probe import install, Cursor, saved, OID, NUMBER, OWNER


CREATED = "2026-12-10T08:00:00+03:00"
UPDATED = "2026-12-11T09:00:00+03:00"
OBSERVED = "2026-12-13T11:00:00+03:00"


def detail():
    return {"id": int(OID), "reference_id": int(NUMBER), "payment_method": "mada",
            "created_at": CREATED, "updated_at": UPDATED, "status": {"slug": "under_review"},
            "total": {"amount": "132.68", "currency": "SAR"},
            "payment_actions": {"remaining_action": {"paid_amount": "132.68",
                "has_remaining_amount": False, "remaining_amount": 0}},
            "customer": {"name": "DO NOT RETURN CUSTOMER"}}


def local(raw):
    return {"user_id": OWNER, "order_number": NUMBER, "salla_order_id": OID,
            "raw_by_source": {"salla_direct": deepcopy(raw)}}


def inspect(raw=None, rows=None, state=None, **overrides):
    raw = detail() if raw is None else raw
    args = dict(owner_id=OWNER, order_id=OID, order_number=NUMBER, native_order=raw,
                local_orders=[local(raw)] if rows is None else rows,
                recorded_state=saved() if state is None else state, observed_at=OBSERVED,
                owner_source_verified=True, finance_snapshot_verified=True)
    args.update(overrides)
    before = deepcopy(args)
    result = classify_paid_page(**args)
    assert args == before
    assert result["financial_posting_performed"] is result["posting_eligibility_certified"] is False
    assert result["count"] is None and not result["source_full_inventory_verified"]
    assert result["recorded_principal_matched"] is None
    assert "DO NOT RETURN" not in repr(result)
    assert result["findings"][0]["source_id"] == "salla-paid-page:" + OID
    assert result["findings"][0]["status"] in {"needs_review", "source_unavailable"}
    return result["findings"][0]


@pytest.mark.parametrize("method", ["mada", "tamara_installment", "tabby_installment", "paypal", "emkan"])
def test_customer_payment_never_seen_by_mezan_is_a_paid_source_gap_not_a_missing_journal(method):
    raw = dict(detail(), payment_method=method)
    row = inspect(raw, rows=[])
    assert row["reason_code"] == "paid_page_order_absent_from_mezan"
    assert (row["amount"], row["currency"]) == ("132.68", "SAR")
    assert "expected_effect" not in row


def test_synchronized_paid_page_without_receipt_is_a_different_review_case():
    assert inspect()["reason_code"] == "paid_page_recording_unverified"


@pytest.mark.parametrize("patch", [
    {"payment_method": "bank_transfer"}, {"payment_method": "cod"},
    {"payment_method": "wallet"}, {"payment_method": "unclassified"},
    {"payment_actions": {}, "payment_status": "paid"}, {"status": {"slug": "cancelled"}},
    {"payment_status": "pending"}, {"payment_status": "unrecognized"},
    {"payment": {"status": "unpaid"}}, {"payment": {"cancellations": [{"id": 1}]}},
    {"currency": "AED"}, {"refunded_amount": "1"}, {"pending_refund_amount": 1},
    {"refunds": [{"amount": 10}]}, {"cancelled": 1}, {"is_pending_payment": True},
    {"payment_methods": [{"payment_method": "mada", "amount": "132.68"},
                         {"payment_method": "wallet", "amount": "1"}]},
    {"payment_methods": [{"payment_method": "tamara", "amount": "132.68"}]},
    {"payment_methods": [{"payment_method": "mada", "amount": "132.70"}]},
    {"payment_actions": {"remaining_action": {"paid_amount": 120,
        "remaining_amount": "12.68", "has_remaining_amount": True}}},
    {"total": {"amount": "132.68"}}, {"total_amount": "132.70"},
    {"paid_at": "2026-12-01T00:00:00Z"}, {"updated_at": None},
    {"updated_at": "2026-12-14T00:00:00Z"}, {"created_at": "2026-11-01T00:00:00Z"},
    {"order_number": "9123"}, {"reference_id": "560"},
    {"is_pending_payment": 0}, {"payment": []}, {"status": ["cancelled"]},
    {"payment_actions": {"remaining_action": {"paid_amount": "132.68", "has_remaining_amount": False,
                                              "pending_refund_amount": "132.68"}}},
    {"payment_methods": "bad"}, {"payment_actions": {"refund_action": "bad"}},
    {"payment": {"status": "paid", "pending_refund_amount": 1}},
])
def test_ambiguous_or_unsupported_source_does_not_certify_any_payment(patch):
    row = inspect(dict(detail(), **patch), rows=[])
    assert "amount" not in row


@pytest.mark.parametrize("change", ["duplicate", "id", "local_number", "version", "cancelled",
                                    "stale", "amount", "newer_status", "missing_raw"])
def test_multiple_rows_local_revision_or_identity_conflict(change):
    doc = local(detail())
    if change == "id":
        doc["salla_order_id"] = "912"
    if change == "local_number":
        doc["order_number"] = "900"
    if change == "version":
        doc["raw_by_source"]["salla_direct"]["updated_at"] = CREATED
    if change == "cancelled":
        doc["order_status_slug"] = "cancelled"
    if change == "stale":
        doc["g47_salla_snapshot"] = {"requires_authoritative_refresh": True}
    if change == "amount":
        doc["raw_by_source"]["salla_direct"]["total"]["amount"] = "132.69"
    if change == "newer_status":
        doc["last_salla_direct_status_source_updated_at"] = OBSERVED
    if change == "missing_raw":
        doc.pop("raw_by_source")
    assert inspect(rows=[doc, doc] if change == "duplicate" else [doc])["reason_code"] == "paid_page_local_source_conflict"


@pytest.mark.parametrize("field", ["owner_source_verified", "finance_snapshot_verified"])
def test_authority_never_inferred_from_a_stable_order(field):
    assert inspect(**{field: False})["status"] == "source_unavailable"
    with pytest.raises(ValueError):
        inspect(**{field: 1})


@pytest.mark.parametrize("change", ["future", "stale", "unsealed"])
def test_ledger_time_must_cover_the_current_page(change):
    state = saved()
    state["engine"]["as_of"] = {"future": "2027-01-01T00:00:00Z", "stale": CREATED, "unsealed": None}[change]
    assert inspect(state=state)["reason_code"] == "paid_page_snapshot_time_unverified"


@pytest.mark.parametrize("key", ["provider_payment_registry:123", "provider_payment:AAA",
                                  "provider_order_balance:123", "provider_statement_payment:123:tamara",
                                  "capture:original", "cod_collection:123", "refund:salla:1"])
def test_preexisting_record_while_source_absent_is_not_a_new_missing_payment(key):
    state = saved()
    state["engine"]["facts"][key] = {"order_id": OID}
    assert inspect(rows=[], state=state)["reason_code"] == "paid_page_existing_effect_review"


class LocalOrders:
    def __init__(self, rows):
        self.rows = rows
        self.calls = 0

    def find(self, query, projection, **kwargs):
        assert query["user_id"] == OWNER and kwargs["max_time_ms"] == 1500
        assert not any("customer" in field or field == "raw_by_source.salla_direct" for field in projection)
        self.calls += 1
        return Cursor(deepcopy(self.rows))


def probe(monkeypatch, *, owner=OWNER, drift=None, paused=False, raw=None):
    raw = detail() if raw is None else raw
    base, calls, auth = install(monkeypatch, raw=raw)
    orders = LocalOrders([])
    db = {**base, "unified_orders": orders}
    service = sys.modules["salla_integration.service"]
    service._PAUSED_COLLECTION_READS = {"/transactions", "/shipments"} | ({"/orders"} if paused else set())
    get = service.call_salla

    async def request(*args, **kwargs):
        result = await get(*args, **kwargs)
        if sum(v[0] == "Salla" for v in calls) == 2:
            if drift == "local":
                orders.rows.append(local(raw))
            if drift == "refund":
                result["data"]["refund_amount"] = "132.68"
            if drift == "source":
                result["data"]["pending_refund_amount"] = 1
            if drift == "store":
                db["salla_integrations"].records[0]["store_id"] = "888"
            if drift == "display":
                result["data"]["customer"] = {"name": "CHANGED"}
        return result

    async def authorize():
        value = await auth()
        return "other" if drift == "owner" and orders.calls else value

    service.call_salla = request
    result = asyncio.run(read_one_paid_page(db, owner_id=OWNER, bound_owner_id=owner,
        authorize_owner=authorize, order_id=OID, order_number=NUMBER))
    return result, calls, orders.calls


def test_cumulative_page_switch_is_separate_from_transaction_probe(monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    monkeypatch.setenv("MEZAN_MONITOR_NATIVE_PAID_EFFECT_READ_ENABLED", "1")
    result, calls, n = probe(monkeypatch)
    assert not result["enabled"] and not calls and not n


def test_orders_pause_must_prevent_store_and_finance_reads(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    result, calls, n = probe(monkeypatch, paused=True)
    assert result["status"] == "source_unavailable" and result["count"] is None
    assert not n and all(row[0] == "owner_authorized" for row in calls)


@pytest.mark.parametrize("drift", [None, "display"])
def test_actual_probe_uses_only_two_order_gets_no_transaction_or_write(monkeypatch, drift):
    monkeypatch.setenv(FLAG, "1")
    result, calls, n = probe(monkeypatch, drift=drift)
    assert result["findings"][0]["reason_code"] == "paid_page_order_absent_from_mezan"
    assert n == 2
    assert [row[0] for row in calls].count("Salla") == 2
    assert [row[0] for row in calls].count("financial_revision") == 2
    assert all(row[0] != "transaction_pages" for row in calls)
    assert not result["financial_posting_performed"]


@pytest.mark.parametrize("change", ["owner", "source", "store", "local", "binding", "refund"])
def test_concurrent_changes_invalidate_observation(monkeypatch, change):
    monkeypatch.setenv(FLAG, "1")
    with pytest.raises(ValueError):
        probe(monkeypatch, owner="other" if change == "binding" else OWNER, drift=change)
