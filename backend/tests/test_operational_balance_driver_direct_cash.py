"""Bounded cash delivery posting against a real isolated replica set."""
from copy import deepcopy
import pytest
from operational_balance_store import STATES, initial, read
from operational_balance_sources import collect_sources
from operational_balance_engine import reconcile
from operational_new_driver_cash_posting import FLAG, CUTOFF, EVENTS, MARKER, post_cash_delivery_event
from store_delivery_cash_evidence import build_cash_evidence
from test_operational_balance_integration import run
from test_operational_balance_delivery_cutover import START, NOW, DELIVERED, driver_data

META = {"financial_source": "store_delivery_operational",
        "financial_handoff_status": "pending_mz2_driver_balance_link",
        "accounting_status": "operational_only",
        "ledger_txn_group_id": None, "accounting_operation_id": None}


async def seed(db, *, actual="200.00", old=False):
    data = driver_data()
    data["mz2_shipping_setup_v2"] = []
    source = data["unified_orders"][0]
    raw = source["raw_by_source"]["salla_direct"]
    raw.update(created_at="2026-10-01T09:00:00+00:00" if old else "2026-10-05T10:00:00+00:00",
               currency="SAR", payment_method="cod")
    source.update(order_number="10", order_id="100")
    a, = data["store_delivery_assignments"]
    c, = data["store_delivery_collections"]
    a.update(**META, delivery_fee_snapshot=20, collection_amount=200, collection_method="cash")
    c.update(**META, delivery_proof_reference=None)
    driver = {"id": "driver", "name": "Synthetic driver", "user_id": "owner", "account_user_id": "driver-user"}
    c["physical_cash_evidence"] = build_cash_evidence(owner="owner", driver=driver,
        actor={"id": "driver-user"}, assignment=a, collection=c,
        actual_amount=actual, confirmed_at=DELIVERED)
    data["store_delivery_driver_earnings"] = [{"user_id": "owner", "id": "earning",
        "assignment_id": a["id"], "order_id": "100", "order_number": "10", "driver_id": "driver",
        "amount": 20, "earned_at": DELIVERED, "status": "due", **META}]
    event = {"id": "delivery-event", "user_id": "owner", "event_type": "store_delivery_delivered",
             "assignment_id": a["id"], "order_id": "100", "driver_id": "driver", "payment_method": "cash",
             "earning_amount": 20, "collection_amount": 200, "occurred_at": DELIVERED,
             "physical_cash_evidence_id": c["id"]}
    original = {**initial("owner"), "status": "active", "started_at": START, "revision": 1,
        "engine": {"as_of": START, "facts": {"unrelated": {"proof": "unchanged"}},
                   "obligations": {}, "issues": [{"code": "unrelated", "source_id": "other"}]}}
    await db[STATES].insert_one(deepcopy(original))
    await db[EVENTS].insert_one(event)
    for name, rows in data.items():
        if rows:
            await db[name].insert_many(deepcopy(rows))
    return original


async def post(db):
    return await post_cash_delivery_event(db, owner="owner", event_id="delivery-event", clock=NOW)


def enable(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(CUTOFF, START)


def test_new_cash_fee_and_custody_commit_replay_and_full_reducer_parity(monkeypatch):
    enable(monkeypatch)
    async def scenario(db):
        original = await seed(db)
        result = await post(db)
        assert result["status"] == "posted", result
        saved = await read(db, "owner")
        assert saved["revision"] == 2
        assert saved["engine"]["obligations"]["shipping:100:base_shipping"]["confirmed"] == "20.00"
        assert saved["engine"]["obligations"]["cod:100"]["confirmed"] == "200.00"
        assert saved["engine"]["as_of"] == START
        assert saved["engine"]["facts"]["unrelated"] == original["engine"]["facts"]["unrelated"]
        assert saved["engine"]["issues"] == original["engine"]["issues"]
        assert saved["movements"] == original["movements"] and saved["openings"] == original["openings"]
        assert (await post(db))["status"] == "already_posted"
        assert await read(db, "owner") == saved
        assert (await db[EVENTS].find_one({"id": "delivery-event"}))[MARKER]["revision"] == 2
        sources = await collect_sources(db, "owner", START, NOW, operational_state=saved)
        final = reconcile(saved, sources, NOW)
        for key in ("shipping:100:base_shipping", "cod:100"):
            assert final["engine"]["obligations"][key] == saved["engine"]["obligations"][key]
    run(scenario)


@pytest.mark.parametrize("direction,kind,value", [("outgoing", "payment", "15.00"), ("incoming", "collection", "30.00")])
def test_independent_account_cash_does_not_block_a_new_verified_delivery(monkeypatch, direction, kind, value):
    from test_operational_balance_driver_account_payments import payment
    enable(monkeypatch)
    async def scenario(db):
        await seed(db)
        movement = payment(direction=direction, kind=kind, amount=value, occurred_at=START)
        await db[STATES].update_one({"_id": "owner"}, {"$set": {"movements": [movement]}})
        result = await post(db)
        assert result["status"] == "posted", result
        saved = await read(db, "owner")
        assert saved["engine"]["obligations"]["shipping:100:base_shipping"]["confirmed"] == "20.00"
        assert saved["engine"]["obligations"]["cod:100"]["confirmed"] == "200.00"
        assert saved["movements"] == [movement]
        assert (await post(db))["status"] == "already_posted"
        assert await read(db, "owner") == saved
    run(scenario)


@pytest.mark.parametrize("block", ["disabled", "old_order", "variance", "native", "cutoff", "tamper"])
def test_driver_source_holds_never_post_money(monkeypatch, block):
    enable(monkeypatch)
    async def scenario(db):
        original = await seed(db, old=block == "old_order",
                              actual="199.00" if block == "variance" else "200.00")
        if block == "disabled":
            monkeypatch.delenv(FLAG)
        elif block == "native":
            await db.mz2_shipping_native_events_v2.insert_one({"user_id": "owner",
                "kind": "fee", "order_number": "10"})
        elif block == "cutoff":
            monkeypatch.setenv(CUTOFF, NOW)
        elif block == "tamper":
            await db.store_delivery_collections.update_one({"user_id": "owner"},
                {"$set": {"physical_cash_evidence.physical_cash_amount": "201.00"}})
        result = await post(db)
        assert result["status"] in {"held", "disabled", "outside_period"}, result
        assert await read(db, "owner") == original
        assert MARKER not in await db[EVENTS].find_one({"id": "delivery-event"})
    run(scenario)
