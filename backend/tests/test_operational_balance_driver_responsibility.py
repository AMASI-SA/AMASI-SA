"""New reserved responsibility lifecycle against disposable replica-set fixtures."""
import pytest
from fastapi import HTTPException
from operational_balance_store import STATES, read
from operational_balance_service import report, outstanding
from operational_driver_responsibility import register_pending, ERROR
import operational_driver_payment_review as service
from operational_driver_review_report import validated_review_facts
from operational_party_projection_state import party_projection_state
from .test_store_delivery_noncash_review import seed, START, NOW
from .test_operational_driver_review_mongo import run


async def prepare(db, method):
    aid, payload = await seed(db, method)
    await db.unified_orders.update_one({"user_id":"owner", "order_number":"1"},
        {"$set":{"raw_by_source.salla_direct.created_at":"2026-10-06T09:00:00+00:00"}})
    state = await read(db, "owner")
    review, assignment, collection, order, event, value = await service._evidence(db, "owner", aid, state, NOW)
    key, outcome = register_pending(state, event, review, collection,
                                    event_id="synthetic-new-delivery", cutoff=START, as_of=NOW)
    assert outcome == "recorded"
    assert register_pending(state, event, review, collection, event_id="synthetic-new-delivery",
                            cutoff=START, as_of=NOW) == (key, "already_recorded")
    await db[STATES].replace_one({"_id":"owner", "owner_id":"owner"}, state)
    return aid, payload, key, state


def driver(state):
    return next(row for row in report(state)["parties"] if row["party_type"] == "store_driver")


@pytest.mark.parametrize("method", ["bank_transfer", "card_terminal"])
def test_pending_and_approval_release_exact_driver_amount(method):
    async def scenario(db):
        aid, payload, key, before = await prepare(db, method)
        balance = driver(before)
        assert balance["outstanding_receivable"] == balance["pending_noncash_receivable"] == "200.00"
        assert balance["outstanding_payable"] == "20.00"
        assert report(before)["summary"]["actual_liquidity"] == "1000.00"
        assert not before["movements"]
        assert driver(party_projection_state(before, "store_driver", "driver")) == balance
        row = next(r for r in report(before)["obligations"] if r["id"] == key)
        assert row["available_to_pay"] == "0.00" and row["pending_confirmation"]
        with pytest.raises(HTTPException) as e:
            outstanding(before, key, used={}, advances={})
        assert e.value.detail["code"] == "operational_driver_review_only_allocation"
        result = await service.review_payment(db, owner="owner", actor="owner",
            assignment_id=aid, payload=payload, clock=NOW)
        saved = await read(db, "owner")
        row = saved["engine"]["obligations"][key]
        assert row["responsibility_status"] == "released" and row["confirmed"] == "0.00"
        assert row["original_amount"] == "200.00"
        assert saved["engine"]["obligations"]["shipping:order-1"] == before["engine"]["obligations"]["shipping:order-1"]
        assert driver(saved)["outstanding_receivable"] == "0.00"
        assert driver(saved)["outstanding_payable"] == "20.00"
        assert report(saved)["summary"]["actual_liquidity"] == ("1200.00" if method == "bank_transfer" else "1000.00")
        facts, issues = validated_review_facts(saved)
        assert not issues and len(facts) == 1 and facts[0]["responsibility_id"] == key
        assert await service.review_payment(db, owner="owner", actor="owner",
            assignment_id=aid, payload=payload, clock=NOW) == result
        assert await read(db, "owner") == saved
        if method == "card_terminal":
            assert saved["engine"]["obligations"][result["obligation_id"]]["confirmed"] == "200.00"
        assert (await db.store_delivery_assignments.find_one({"id":aid}))["status"] == "delivered"
        assert await db.general_ledger.count_documents({}) == 0
    run(scenario)


def test_rejection_keeps_original_responsibility():
    async def scenario(db):
        aid, payload, key, before = await prepare(db, "card_terminal")
        await service.review_payment(db, owner="owner", actor="owner", assignment_id=aid,
            payload=payload.model_copy(update={"decision":"rejected", "note":"Synthetic receipt rejected"}), clock=NOW)
        saved = await read(db, "owner")
        assert saved["engine"]["obligations"][key] == before["engine"]["obligations"][key]
        assert driver(saved)["outstanding_receivable"] == "200.00"
        assert driver(saved)["outstanding_payable"] == "20.00"
        assert saved["movements"] == before["movements"]
    run(scenario)


@pytest.mark.parametrize("block", ["changed_source", "cash_allocation", "tampered_seal"])
def test_conflict_never_releases_or_credits_destination(block):
    async def scenario(db):
        aid, payload, key, _ = await prepare(db, "card_terminal")
        if block == "changed_source":
            await db.store_delivery_collections.update_one({"assignment_id":aid}, {"$set":{"id":"different"}})
        elif block == "cash_allocation":
            await db[STATES].update_one({"_id":"owner"}, {"$push":{"movements":{
                "id":"incorrect", "direction":"outgoing", "amount":"1.00", "allocations":[
                    {"obligation_id":key,"amount":"1.00"}]}}})
        else:
            await db[STATES].update_one({"_id":"owner"}, {"$set":{
                "engine.obligations."+key+".responsibility_seal":"tampered"}})
        before = await db[STATES].find_one({"_id":"owner"})
        with pytest.raises(HTTPException) as e:
            await service.review_payment(db, owner="owner", actor="owner",
                assignment_id=aid, payload=payload, clock=NOW)
        assert e.value.detail["code"] == ERROR
        assert await db[STATES].find_one({"_id":"owner"}) == before
        assert await db[service.EVENTS].count_documents({"kind":"decision"}) == 0
    run(scenario)


@pytest.mark.parametrize("method", ["bank_transfer", "card_terminal"])
def test_unproved_destination_retains_original_exposure(method):
    async def scenario(db):
        aid, payload, key, _ = await prepare(db, method)
        result = await service.review_payment(db, owner="owner", actor="owner",
            assignment_id=aid, payload=payload, clock=NOW)
        state = await read(db, "owner")
        if method == "bank_transfer":
            state["movements"] = []
        else:
            state["engine"]["obligations"].pop(result["obligation_id"])
        assert any(r.get("code") == ERROR for r in report(state)["issues"])
        assert driver(state)["pending_noncash_receivable"] == "200.00"
    run(scenario)


def test_cash_remittance_does_not_reduce_reserved_claim():
    async def scenario(db):
        _, _, key, state = await prepare(db, "card_terminal")
        state["movements"].append({"id":"ordinary-cash", "party_type":"store_driver", "party_id":"driver",
            "name":"Synthetic driver", "currency":"SAR", "direction":"incoming", "kind":"collection",
            "amount":"50.00", "allocations":[], "actual_fee_amount":"0.00", "settlement_scope":"account"})
        balance = driver(state)
        assert balance["pending_noncash_receivable"] == balance["outstanding_receivable"] == "200.00"
        assert balance["outstanding_payable"] == "70.00"
        assert next(r for r in report(state)["obligations"] if r["id"] == key)["available_to_pay"] == "0.00"
    run(scenario)
