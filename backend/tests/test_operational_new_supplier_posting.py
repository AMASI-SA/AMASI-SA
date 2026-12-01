"""Synthetic prospective supplier posting. No production database."""
from copy import deepcopy

import pytest

from operational_balance_engine import reconcile
from operational_balance_sources import invoice_component_amounts
from operational_new_supplier_posting import apply_new_invoice, _canonical_orders, enabled

OWNER = "owner"
START = "2026-11-01T00:30:01+03:00"
APPROVED = "2026-12-01T01:00:00+03:00"
OLD = "2026-09-01T01:00:00+03:00"


def example():
    state = {"_id": OWNER, "owner_id": OWNER, "revision": 9, "status": "active",
             "started_at": START, "openings": {"opening": {"amount": "100.00"}},
             "movements": [], "engine": {"as_of": "2026-11-30T20:00:00+00:00",
                 "facts": {}, "obligations": {}, "audit": [],
                 "provider_reports": {"other": {"confirmed": "42.00"}}}}
    invoice = {"id": "new-invoice", "user_id": OWNER, "supplier_id": "supplier",
               "invoice_number": "SI-NEW", "status": "payable_posted", "currency": "SAR",
               "approved_at": APPROVED, "approved_by": "employee", "supplier_approved_by": "employee",
               "supplier_approved_by_name": "Employee", "financial_integrity_verified": True,
               "liability_created": True, "experiment_mode": False, "subtotal_halalas": 7000,
               "total_halalas": 7000, "lines": [{"piece_ids": ["p"], "quantity": 1,
                   "product_price_authority": "mezan_v2", "product_unit_price_halalas": 7000,
                   "product_total_halalas": 7000, "total_halalas": 7000, "services": []}]}
    pieces = [{"user_id": OWNER, "id": "p", "piece_id": "p", "supplier_id": "supplier",
               "order_number": "10", "order_item_id": "salla:10:line", "unit_index": 1}]
    orders = {"10": "old-order"}
    return state, invoice, pieces, orders


def test_direct_post_preserves_history_and_matches_full_reducer():
    state, invoice, pieces, orders = example()
    before = deepcopy(state)
    after, status = apply_new_invoice(state, invoice, pieces, orders)
    assert state == before and status == "posted"
    rid = "receipt:new-invoice:p:product"
    key = "supplier:old-order:p:" + rid
    row = after["engine"]["obligations"][key]
    assert row["confirmed"] == "70.00" and row["business_date"] == "2026-12-01"
    assert row["source_invoice_number"] == "SI-NEW"
    assert after["openings"] == before["openings"] and after["movements"] == before["movements"]
    assert after["engine"]["provider_reports"] == before["engine"]["provider_reports"]
    assert after["engine"]["as_of"] == before["engine"]["as_of"]
    assert apply_new_invoice(after, invoice, pieces, orders) == (after, "already_posted")
    # Independent full-reducer parity, with no new customer-order effects.
    source = {"supplier_receipts": [{"id": rid.removeprefix("receipt:"), "order_id": "old-order",
               "item_id": "p", "supplier_id": "supplier", "currency": "SAR", "accepted_at": APPROVED,
               "invoice_id": "new-invoice", "invoice_number": "SI-NEW",
               "component_fully_invoiced": True, **invoice_component_amounts(invoice)[("p", "product")]}]}
    # The source adapter normalizes timestamps to UTC before reconcile.
    from operational_balance_sources import instant
    source["supplier_receipts"][0]["accepted_at"] = instant(APPROVED).isoformat()
    clean = {**state, "openings": {}, "engine": {}}
    full = reconcile(clean, source, APPROVED)
    assert full["engine"]["facts"][rid] == after["engine"]["facts"][rid]
    assert full["engine"]["obligations"][key] == row
    replay = reconcile({**after, "openings": {},
                        "engine": {**after["engine"], "provider_reports": {}}}, source, APPROVED)
    assert replay["engine"]["facts"][rid] == after["engine"]["facts"][rid]
    assert replay["engine"]["obligations"][key] == row


def test_new_service_only_and_retire_only_matching_estimate():
    state, invoice, pieces, orders = example()
    line = invoice["lines"][0]
    line.update(product_unit_price_halalas=0, product_total_halalas=0,
                product_charge_eligible=False,
                services=[{"service_id": "embroidery", "unit_price_halalas": 7000,
                           "quantity_per_piece": 1, "total_halalas": 7000}])
    key = "supplier:old-order:p:service:embroidery"
    estimate = {"id": key, "kind": "supplier", "party_type": "supplier",
                "party_id": "supplier", "currency": "SAR", "direction": "payable",
                "confirmed": "0.00", "expected": "50.00"}
    state["engine"]["obligations"][key] = estimate
    after, _ = apply_new_invoice(state, invoice, pieces, orders)
    assert after["engine"]["obligations"][key]["expected"] == "0.00"
    assert estimate["expected"] == "50.00"
    assert set(after["engine"]["facts"]) == {"receipt:new-invoice:p:service:embroidery"}


@pytest.mark.parametrize("patch", [{"experiment_mode": True}, {"status": "draft"},
    {"approved_at": OLD}, {"currency": "QAR"}, {"total_halalas": 7100},
    {"financial_integrity_verified": False}, {"user_id": "other"}])
def test_invalid_invoice_fails_without_mutating_state(patch):
    state, invoice, pieces, orders = example()
    before = deepcopy(state)
    invoice.update(patch)
    with pytest.raises((ValueError, KeyError)):
        apply_new_invoice(state, invoice, pieces, orders)
    assert state == before


def test_prior_receipt_and_partial_state_are_not_reposted():
    state, invoice, pieces, orders = example()
    state["engine"]["facts"]["receipt:old:p:product"] = {"item_id": "p"}
    with pytest.raises(ValueError, match="existing_component"):
        apply_new_invoice(state, invoice, pieces, orders)
    state["engine"]["facts"].clear()
    after, _ = apply_new_invoice(state, invoice, pieces, orders)
    after["engine"]["obligations"].clear()
    with pytest.raises(ValueError, match="existing_evidence"):
        apply_new_invoice(after, invoice, pieces, orders)


def test_canonical_order_can_predate_operational_start_but_must_be_unique():
    from operational_balance_sources import instant
    doc = {"user_id": OWNER, "order_number": "10", "raw_by_source": {"salla_direct": {
        "id": "old-order", "reference_id": "10", "created_at": OLD}}}
    assert _canonical_orders([doc], {"10"}, OWNER, instant(APPROVED)) == {"10": "old-order"}
    with pytest.raises(ValueError, match="ambiguous"):
        _canonical_orders([doc, deepcopy(doc)], {"10"}, OWNER, instant(APPROVED))
    with pytest.raises(ValueError, match="missing"):
        _canonical_orders([], {"10"}, OWNER, instant(APPROVED))


def test_feature_activation_is_explicit(monkeypatch):
    monkeypatch.delenv("OPERATIONAL_NEW_SUPPLIER_POST_ENABLED", raising=False)
    assert not enabled()
    monkeypatch.setenv("OPERATIONAL_NEW_SUPPLIER_POST_ENABLED", "1")
    assert enabled()


def test_transactional_writer_keeps_head_and_invoice_marker_in_same_session(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    import operational_new_supplier_posting as posting
    from operational_balance_store import STATES

    state, invoice, pieces, _ = example()
    from datetime import datetime, timezone, timedelta
    invoice["approved_at"] = datetime.now(timezone.utc).isoformat()
    state["started_at"] = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    calls = []
    tx = SimpleNamespace(in_transaction=True)
    doc = {"user_id": OWNER, "order_number": "10", "raw_by_source": {"salla_direct": {
        "id": "old-order", "reference_id": "10", "created_at": "2020-01-01T00:00:00+00:00"}}}

    class Cursor:
        async def to_list(self, length):
            return [doc]

    class Collection:
        def __init__(self, name):
            self.name = name

        async def find_one(self, query, *args, **kwargs):
            assert kwargs.get("session") is tx
            if self.name == STATES:
                assert query == {"_id": OWNER, "owner_id": OWNER}
                return deepcopy(state)
            assert self.name in {"settings", "mz2_atomic_owners"}
            return None

        def find(self, query, *args, **kwargs):
            assert self.name == "unified_orders"
            assert query["user_id"] == OWNER and kwargs.get("session") is tx
            return Cursor()

        async def replace_one(self, query, value, *, session):
            assert self.name == STATES and session is tx
            assert query == {"_id": OWNER, "owner_id": OWNER, "revision": 9}
            assert value["revision"] == 10
            assert value["engine"]["obligations"]["supplier:old-order:p:receipt:new-invoice:p:product"]["confirmed"] == "70.00"
            calls.append("state_cas")
            return SimpleNamespace(matched_count=1)

        async def update_one(self, query, value, *, session):
            assert self.name == posting.INVOICES and session is tx
            assert query["user_id"] == OWNER and query["id"] == "new-invoice"
            assert value["$set"][posting.MARKER]["revision"] == 10
            calls.append("invoice_marker")
            return SimpleNamespace(matched_count=1)

    class DB:
        def __getitem__(self, name):
            return Collection(name)

    monkeypatch.setenv(posting.FLAG, "1")
    marker = asyncio.run(posting.post_new_invoice(DB(), owner=OWNER, invoice=invoice,
                                                  pieces=pieces, session=tx))
    assert marker["status"] == "posted" and calls == ["state_cas", "invoice_marker"]
    assert state["revision"] == 9


def test_disabled_or_untransactional_writer_never_reads_database(monkeypatch):
    import asyncio
    from fastapi import HTTPException
    from operational_new_supplier_posting import post_new_invoice, FLAG
    state, invoice, pieces, _ = example()
    monkeypatch.delenv(FLAG, raising=False)
    assert asyncio.run(post_new_invoice(None, owner=OWNER, invoice=invoice,
                                       pieces=pieces, session=None)) is None
    monkeypatch.setenv(FLAG, "1")
    with pytest.raises(HTTPException) as error:
        asyncio.run(post_new_invoice(None, owner=OWNER, invoice=invoice,
                                      pieces=pieces, session=None))
    assert error.value.detail["code"] == "supplier_direct_transaction_required"


@pytest.mark.parametrize("abort", [False, True])
def test_real_mongo_receiving_transaction_commit_or_rollback(abort, monkeypatch):
    """The saved invoice and payable must become visible together, or neither."""
    import asyncio
    import os
    from uuid import uuid4
    from datetime import datetime, timedelta, timezone
    from urllib.parse import urlsplit
    from motor.motor_asyncio import AsyncIOMotorClient
    from operational_balance_store import STATES, initial, read
    from operational_balance_service import report
    from operational_new_supplier_posting import FLAG, INVOICES, MARKER, post_new_invoice

    uri = os.environ.get("OPERATIONAL_TEST_MONGO_URI", "")
    address = urlsplit(uri)
    assert address.scheme == "mongodb" and address.hostname == "127.0.0.1"
    assert address.port == 27305 and address.username is None and address.password is None
    monkeypatch.setenv(FLAG, "1")

    class DeliberateRollback(Exception):
        pass

    async def scenario():
        client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)
        db = client["operational_new_supplier_test_" + uuid4().hex]
        try:
            await client.admin.command("ping")
            _, invoice, pieces, _ = example()
            stamp = datetime.now(timezone.utc)
            invoice["approved_at"] = stamp
            state = initial(OWNER)
            state.update(status="active", started_at=(stamp-timedelta(days=2)).isoformat(),
                         revision=9)
            state["openings"] = {"opening-supplier": {"id": "opening-supplier",
                "party_type": "supplier", "party_id": "supplier", "currency": "SAR",
                "direction": "against_us", "name": "Supplier", "amount": "100.00"}}
            state["engine"] = {"as_of": (stamp-timedelta(hours=1)).isoformat(),
                "facts": {}, "obligations": {}, "audit": []}
            await db[STATES].insert_one(deepcopy(state))
            old = {**deepcopy(invoice), "id": "historical", "invoice_number": "SI-OLD",
                   "approved_at": stamp-timedelta(days=1)}
            await db[INVOICES].insert_one(deepcopy(old))
            await db.unified_orders.insert_one({"user_id": OWNER, "order_number": "10",
                "raw_by_source": {"salla_direct": {"id": "old-order", "reference_id": "10",
                "created_at": "2020-01-01T00:00:00+00:00"}}})
            original = await read(db, OWNER)

            async def close(session):
                await db[INVOICES].insert_one(deepcopy(invoice), session=session)
                marker = await post_new_invoice(db, owner=OWNER, invoice=invoice,
                                                pieces=pieces, session=session)
                assert marker["status"] == "posted"
                assert (await db[STATES].find_one({"_id": OWNER}))["revision"] == 9
                assert await db[INVOICES].find_one({"id": invoice["id"]}) is None
                if abort:
                    raise DeliberateRollback()
                return marker

            async with await client.start_session() as session:
                if abort:
                    with pytest.raises(DeliberateRollback):
                        await session.with_transaction(close)
                else:
                    assert (await session.with_transaction(close))["revision"] == 10
            final = await read(db, OWNER)
            saved = await db[INVOICES].find_one({"id": invoice["id"]})
            if abort:
                assert final == original and saved is None
            else:
                assert saved[MARKER]["status"] == "posted"
                assert final["revision"] == 10
                assert final["openings"] == original["openings"]
                assert final["movements"] == original["movements"]
                assert final["engine"]["as_of"] == original["engine"]["as_of"]
                assert set(final["engine"]["facts"]) == {"receipt:new-invoice:p:product"}
                supplier = next(p for p in report(final)["parties"] if p["party_type"] == "supplier")
                assert supplier["outstanding_payable"] == "170.00"
            assert await db[INVOICES].find_one({"id": "historical", MARKER: {"$exists": False}})
        finally:
            await client.drop_database(db.name)
            client.close()

    asyncio.run(scenario())
