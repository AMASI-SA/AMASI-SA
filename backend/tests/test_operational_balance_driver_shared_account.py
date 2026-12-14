"""Both mobile account APIs must use the operational account, including manual cash."""
from copy import deepcopy

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient

from operational_balance_store import initial, STATES
from operational_balance_service import report
from store_delivery_settlement_routes import _totals
from operational_driver_account_read import read_accounts

START = "2026-10-05T00:00:00+00:00"
NOW = "2026-10-07T12:00:00+00:00"


def account_state():
    state = initial("owner")
    state.update(status="active", revision=1, started_at=START)
    state["engine"] = {"as_of": NOW, "obligations": {
        "fee": {"id": "fee", "kind": "shipping", "party_type": "store_driver", "party_id": "driver",
                "currency": "SAR", "direction": "payable", "confirmed": "120.00", "expected": "0.00",
                "order_id": "synthetic-order", "name": "Synthetic driver", "business_date": "2026-10-06"},
        "cash": {"id": "cash", "kind": "cod", "party_type": "store_driver", "party_id": "driver",
                 "currency": "SAR", "direction": "receivable", "confirmed": "70.00", "expected": "0.00",
                 "order_id": "synthetic-order", "name": "Synthetic driver", "business_date": "2026-10-06"},
    }}
    state["openings"] = {"driver-opening": {"id": "driver-opening", "party_type": "store_driver",
        "party_id": "driver", "currency": "SAR", "direction": "for_us", "amount": "5.00",
        "name": "Synthetic driver", "created_at": START}}
    state["movements"] = [{"id": "manual-payment", "party_type": "store_driver", "party_id": "driver",
        "currency": "SAR", "kind": "payment", "direction": "outgoing", "amount": "15.00",
        "settlement_scope": "account", "allocations": [], "actual_fee_amount": "0.00",
        "bank_kind": "bank", "bank_id": "bank", "occurred_at": NOW}]
    return state


async def seed(db, state=None):
    await db[STATES].insert_one(deepcopy(state or account_state()))
    await db.store_delivery_driver_earnings.insert_one({"id": "native-fee", "user_id": "owner",
        "driver_id": "driver", "order_id": "synthetic-order", "amount": "120.00", "earned_at": NOW})
    await db.store_delivery_collections.insert_one({"id": "native-cash", "user_id": "owner",
        "driver_id": "driver", "order_id": "synthetic-order", "cod_custody_amount": "70.00"})
    await db.store_delivery_driver_settlements.insert_one({"id": "pending", "user_id": "owner",
        "driver_id": "driver", "settlement_type": "earning_payment", "status": "pending_driver_confirmation",
        "amount": "5.00", "delivery_fee_settled_amount": "5.00", "cod_settled_amount": "0.00"})


@pytest.mark.asyncio
async def test_staff_summary_matches_canonical_opening_payment_and_pending_settlement():
    db = AsyncMongoMockClient().driver_shared_account
    state = account_state()
    await seed(db, state)
    before = await db[STATES].find_one({"_id": "owner"})
    actual = await _totals(db, "owner", "driver")
    expected = next(row for row in report(state)["parties"] if row["party_type"] == "store_driver")
    assert actual["net_due_to_driver"] == 30
    assert actual["net_due_from_driver"] == 0
    assert actual["net_due_to_driver"] == float(expected["outstanding_payable"]) - float(expected["outstanding_receivable"])
    assert actual["delivery_earnings_total"] == 120
    assert actual["delivery_earnings_paid"] == 15
    assert actual["delivery_earnings_due"] == 105
    assert actual["cod_cash_collected"] == actual["cod_cash_custody"] == 70
    assert actual["pending_driver_confirmation_count"] == 1
    assert actual["pending_earning_payment"] == 5
    assert actual["operational_revision"] == 1
    assert actual["operational_as_of"] == NOW
    assert await db[STATES].find_one({"_id": "owner"}) == before


@pytest.mark.asyncio
async def test_frozen_canonical_book_keeps_the_same_balance_instead_of_native_fallback():
    db = AsyncMongoMockClient().driver_frozen_account
    state = account_state()
    state["status"] = "frozen"
    await seed(db, state)
    actual = await _totals(db, "owner", "driver")
    assert actual["net_due_to_driver"] == 30
    assert actual["delivery_earnings_paid"] == 15
    assert actual["balance_source"] == "operational_balances_canonical"


@pytest.mark.asyncio
async def test_staff_and_driver_http_summaries_use_identical_canonical_money():
    from store_delivery_driver_app_routes import make_store_delivery_driver_app_router
    from store_delivery_settlement_routes import make_store_delivery_settlement_router
    db = AsyncMongoMockClient().driver_shared_http
    await seed(db)
    await db.store_drivers.insert_one({"id": "driver", "user_id": "owner", "account_user_id": "driver-user",
                                      "status": "active", "name": "Synthetic driver"})
    async def owner():
        return {"id": "owner", "role": "owner"}
    async def driver():
        return {"id": "driver-user", "role": "store_driver", "created_by": "owner", "_session_client": "amasi_mobile"}
    app = FastAPI()
    app.include_router(make_store_delivery_settlement_router(db, owner))
    app.include_router(make_store_delivery_driver_app_router(db, driver))
    async with AsyncClient(transport=ASGITransport(app), base_url="http://synthetic") as client:
        staff = await client.get("/store-delivery/settlements/driver/driver/summary")
        mobile = await client.get("/store-delivery/app/accounts/summary")
    assert staff.status_code == mobile.status_code == 200, (staff.text, mobile.text)
    for key in ("net_due_to_driver", "net_due_from_driver", "delivery_earnings_paid", "cod_cash_custody",
                "pending_driver_confirmation_count", "pending_earning_payment", "operational_revision", "operational_as_of"):
        assert staff.json()[key] == mobile.json()[key]
    assert mobile.json()["earnings_total"] == staff.json()["delivery_earnings_total"] == 120
    assert mobile.json()["earnings_paid"] == 15
    assert mobile.json()["net_due_to_driver"] == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("storage", ["inline", "packed", "paged"])
async def test_same_balance_across_storage_formats_without_loading_history(storage):
    import operational_balance_archive as archive
    import operational_state_pages as pages
    from test_operational_balance_paged_format import ReadDatabase, encode
    from test_operational_balance_overflow_roundtrip import noise
    state = account_state()
    state["requests"] = {"irrelevant": "".join(noise(12))}
    state["engine"]["facts"] = {str(i): v for i, v in enumerate(noise(30, 300))}
    if storage == "packed":
        stored, documents = archive.compact_financial_snapshot(state, 100_000), []
    elif storage == "paged":
        stored, documents = encode(state)
        assert pages.PAGED in stored
    else:
        stored, documents = state, []
    db = ReadDatabase()
    db.forbidden_paths = {"requests", "audit", "engine.audit", "engine.facts"}
    await db.seed(stored, documents)
    result = await read_accounts(db, "owner")
    assert result["drivers"]["driver"]["net_due_to_driver"] == 30
    assert not db.forbidden_paths.intersection(db.page_paths)
    for collection, query, projection, _ in db.reads:
        assert query.get("owner_id") == "owner"
        if collection == STATES:
            assert query.get("_id") == "owner" and projection is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["manifest", "marker", "page"])
async def test_corrupt_canonical_account_cannot_fall_back_to_a_native_balance(damage):
    import operational_state_pages as pages
    import operational_balance_archive as archive
    from test_operational_balance_paged_format import ReadDatabase, encode
    from test_operational_balance_overflow_roundtrip import noise
    db = ReadDatabase()
    state = account_state()
    state["engine"]["facts"] = {str(i): v for i, v in enumerate(noise(30, 300))}
    state["engine"]["obligations"]["fee"]["name"] = "".join(noise(30, 300))
    stored, documents = encode(state)
    if damage == "manifest":
        del stored[pages.PAGED]
    elif damage == "marker":
        stored["engine"]["obligations"] = {}
    else:
        page = next(r for r in documents if r["path"] == "engine.obligations" and r["kind"] == "state_leaf_v1")
        page["data"] = b"corrupt"
    await db.seed(stored, documents)
    with pytest.raises(HTTPException) as error:
        await read_accounts(db, "owner")
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_other_tenant_with_the_same_driver_id_does_not_change_the_account():
    db = AsyncMongoMockClient().driver_shared_tenants
    await seed(db)
    foreign = account_state()
    foreign.update(_id="foreign", owner_id="foreign")
    foreign["movements"][0]["amount"] = "999.00"
    await db[STATES].insert_one(foreign)
    assert (await read_accounts(db, "owner"))["drivers"]["driver"]["net_due_to_driver"] == 30


@pytest.mark.asyncio
async def test_no_saved_calculation_is_unavailable_instead_of_zero():
    db = AsyncMongoMockClient().driver_shared_not_ready
    state = account_state()
    state["engine"] = {}
    await db[STATES].insert_one(state)
    with pytest.raises(HTTPException) as error:
        await read_accounts(db, "owner")
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_posted_native_payment_waits_for_canonical_capture_then_is_counted_once():
    from test_operational_balance_driver_native_settlements import settled
    from operational_driver_settlement_bridge import LINKS
    db = AsyncMongoMockClient().driver_shared_native_settlement
    state = account_state()
    await seed(db, state)
    await db.store_delivery_driver_settlements.insert_one(settled())
    with pytest.raises(HTTPException) as error:
        await _totals(db, "owner", "driver")
    assert error.value.status_code == 409
    # A captured approved payment is an additional leg, not a second debit
    # inferred from matching the existing independent manual payment.
    from operational_driver_settlement_bridge import apply
    apply(state, [settled()], START, NOW, lambda *a, **k: pytest.fail("valid native payment held"))
    state["revision"] = 2
    await db[STATES].replace_one({"_id": "owner"}, deepcopy(state))
    actual = await _totals(db, "owner", "driver")
    assert actual["delivery_earnings_paid"] == 18
    assert actual["net_due_to_driver"] == 27
    assert actual["pending_earning_payment"] == 5
    assert len(state[LINKS]) == 1
    before = await db[STATES].find_one({"_id": "owner"})
    assert (await _totals(db, "owner", "driver")) == actual
    assert await db[STATES].find_one({"_id": "owner"}) == before


def test_real_pending_noncash_and_approval_match_the_canonical_account():
    from tests.test_operational_balance_driver_responsibility import prepare
    from tests.test_operational_driver_review_mongo import run
    from operational_balance_store import read
    import operational_driver_payment_review as review_service
    async def scenario(db):
        assignment_id, payload, _, before = await prepare(db, "bank_transfer")
        before_account = (await read_accounts(db, "owner"))["drivers"]["driver"]
        assert before_account["pending_noncash_responsibility"] == 200
        assert before_account["cod_cash_collected"] == before_account["cod_cash_custody"] == 0
        assert before_account["net_due_from_driver"] == 180
        await review_service.review_payment(db, owner="owner", actor="owner", assignment_id=assignment_id,
                                           payload=payload, clock=NOW)
        saved = await read(db, "owner")
        after_account = (await read_accounts(db, "owner"))["drivers"]["driver"]
        assert after_account["pending_noncash_responsibility"] == 0
        assert after_account["net_due_to_driver"] == 20
        assert after_account["cod_cash_collected"] == after_account["cod_cash_custody"] == 0
        assert await read(db, "owner") == saved
    run(scenario)


@pytest.mark.asyncio
async def test_revision_change_during_read_never_returns_a_mixed_account(monkeypatch):
    from test_operational_balance_paged_format import ReadDatabase, ReadCollection
    db = ReadDatabase()
    await db.seed(account_state())
    find_one = ReadCollection.find_one
    changed = False
    async def changing(collection, query, projection=None, **kw):
        nonlocal changed
        value = await find_one(collection, query, projection, **kw)
        if collection.name == STATES and not changed:
            changed = True
            await db.raw[STATES].update_one({"_id": "owner"}, {"$inc": {"revision": 1}})
        return value
    monkeypatch.setattr(ReadCollection, "find_one", changing)
    with pytest.raises(HTTPException) as error:
        await read_accounts(db, "owner")
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_reversed_cash_is_not_counted_as_a_second_remittance():
    from operational_movement_reversal import build_reverse, reversal_id
    db = AsyncMongoMockClient().driver_shared_reversal
    state = account_state()
    original = state["movements"][0]
    original.update(source="mezan2", actor_id="owner")
    state["movements"].append(build_reverse(original, reversal_id(original["id"]), {"id": "owner"},
                                          "synthetic reversal", NOW))
    await seed(db, state)
    actual = await _totals(db, "owner", "driver")
    assert actual["delivery_earnings_paid"] == actual["cod_cash_remitted"] == 0
    assert actual["net_due_to_driver"] == 45
    assert len((await db[STATES].find_one({"_id": "owner"}))["movements"]) == 2
