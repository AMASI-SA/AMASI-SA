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


@pytest.mark.parametrize("method", ["bank_transfer", "card_terminal"])
@pytest.mark.parametrize("storage", ["inline", "packed", "paged"])
def test_refreshed_name_allows_evidenced_approval_and_replay_without_changing_prior_money(method, storage, monkeypatch):
    from copy import deepcopy
    from operational_balance_service import _apply_refreshed_party_names
    from operational_balance_archive import compact_financial_snapshot, stage_pages
    from operational_driver_responsibility import checked
    from operational_state_pages import PAGED, prepare as prepare_pages

    monkeypatch.setenv("OPERATIONAL_STATE_PAGES_WRITE_ENABLED", "true")

    async def scenario(db):
        aid, payload, key, state = await prepare(db, method)
        original_claim = deepcopy(state["engine"]["obligations"][key])
        state["engine"]["facts"] = {"unrelated": {"amount": "17.25", "proof": "retained"}}
        state["engine"]["audit"] = [{"id": "prior-reconciliation", "proof": "retained"}]
        state["engine"]["issues"] = []
        _apply_refreshed_party_names(state, {"store_driver": {"driver": "Refreshed driver name"}})
        if storage == "packed":
            encoded = compact_financial_snapshot(state, MAX_STATE_BYTES)
        elif storage == "paged":
            encoded, pages = prepare_pages("owner", state, state, state, 2500)
            assert "engine.obligations" in encoded[PAGED]["fields"]
            await stage_pages(db, pages)
        else:
            encoded = state
        await db[STATES].replace_one({"_id": "owner", "owner_id": "owner"}, encoded)
        before = await read(db, "owner")
        assert before == state
        options = await service.options(db, owner="owner", actor="owner", assignment_id=aid, clock=NOW)
        assert options["can_approve"] and options["can_reject"] and not options["blocker"]
        assert await read(db, "owner") == before
        assert before["engine"]["obligations"][key]["responsibility_seal"] == original_claim["responsibility_seal"]
        result = await service.review_payment(db, owner="owner", actor="owner", assignment_id=aid,
                                              payload=payload, clock=NOW)
        saved = await read(db, "owner")
        assert saved["openings"] == before["openings"]
        assert saved["engine"]["facts"] == before["engine"]["facts"]
        assert saved["engine"]["audit"] == before["engine"]["audit"]
        assert saved["engine"]["obligations"]["shipping:order-1"] == before["engine"]["obligations"]["shipping:order-1"]
        released = saved["engine"]["obligations"][key]
        assert released["responsibility_status"] == "released" and released["confirmed"] == "0.00"
        assert released["responsibility_source"] == original_claim["responsibility_source"]
        assert checked(released, "owner") == original_claim["responsibility_source"]
        assert len(validated_review_facts(saved)[0]) == 1
        assert report(saved)["summary"]["actual_liquidity"] == ("1200.00" if method == "bank_transfer" else "1000.00")
        assert await service.review_payment(db, owner="owner", actor="owner", assignment_id=aid,
                                            payload=payload, clock=NOW) == result
        assert await read(db, "owner") == saved
        # A later catalogue rename cannot undo the exact completed release.
        _apply_refreshed_party_names(saved, {"store_driver": {"driver": "Later driver name"}})
        verified, issues = validated_review_facts(saved)
        assert len(verified) == 1 and not issues
        assert checked(saved["engine"]["obligations"][key], "owner") == original_claim["responsibility_source"]
        assert await db.general_ledger.count_documents({}) == 0
        assert await db[service.EVENTS].count_documents({"kind": "decision"}) == 1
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


# The delivery producer records immutable local identities, without financial
# posting. A future prospective consumer must read only these exact source rows.
from test_mz2_driver_physical_cash import cash, prepare_delivery
from test_mz2_driver_pos_manual_review import manual
from test_mz2_shipping_native import OWNER


@pytest.mark.asyncio
@pytest.mark.parametrize("method,value", [("card_terminal", "500.00"), ("bank_transfer", "500.00"), (None, "0.00")])
async def test_real_noncash_delivery_binds_source_rows_once(cash, method, value):
    aid, payload = await prepare_delivery(cash, expected=value, method=method)
    result = await cash.driver_http.post("/store-delivery/app/deliveries/status", json=payload)
    assert result.status_code == 200, result.text
    scope = {"user_id": OWNER, "assignment_id": aid}
    event_scope = {**scope, "event_type": "store_delivery_delivered"}
    event = await cash.db.store_delivery_events.find_one(event_scope)
    collection = await cash.db.store_delivery_collections.find_one(scope)
    earning = await cash.db.store_delivery_driver_earnings.find_one(scope)
    review = await cash.db.store_delivery_payment_reviews.find_one(scope)
    assert event["operational_noncash_source"] == {"version": 1,
        "collection_id": collection["id"], "earning_id": earning["id"],
        "review_id": review["id"] if review else None}
    assert bool(review) == (method is not None)
    assert event["payment_method"] == method
    assert collection["cod_custody_amount"] == 0
    assert earning["status"] == "due"
    assert event["occurred_at"] == collection["collected_at"] == earning["earned_at"]
    replay = await cash.driver_http.post("/store-delivery/app/deliveries/status", json=payload)
    assert replay.status_code == 200, replay.text
    assert await cash.db.store_delivery_events.count_documents(event_scope) == 1
    assert await cash.db.store_delivery_events.find_one(event_scope) == event


@pytest.mark.parametrize("method,review_id", [(None, None), ("card_terminal", "review"), ("bank_transfer", "review")])
def test_noncash_source_allowlist_accepts_only_bound_delivery(method, review_id):
    from operational_atomic import _valid_noncash_insert
    event = {"event_type": "store_delivery_delivered", "payment_method": method,
        "operational_noncash_source": {"version": 1, "collection_id": "collection",
            "earning_id": "earning", "review_id": review_id}}
    assert _valid_noncash_insert("store_delivery_events", event)
    for event_type in ("store_delivery_out_for_delivery", "store_delivery_status_evidence"):
        assert not _valid_noncash_insert("store_delivery_events", {**event, "event_type": event_type})
    assert not _valid_noncash_insert("store_delivery_events", {**event, "payment_method": "cash"})
    for patch in ({"version": True}, {"earning_id": "collection"}, {"collection_id": ""},
                  {"unexpected_financial_effect": "posted"}, {"review_id": "collection"}):
        assert not _valid_noncash_insert("store_delivery_events", {**event,
            "operational_noncash_source": {**event["operational_noncash_source"], **patch}})
    wrong = None if review_id else "unexpected-review"
    assert not _valid_noncash_insert("store_delivery_events", {**event,
        "operational_noncash_source": {**event["operational_noncash_source"], "review_id": wrong}})


import store_delivery_noncash_post_inbox as noncash_inbox
import operational_new_driver_noncash_posting as noncash_writer
from test_operational_balance_driver_direct_cash import seed as seed_cash, META
from test_operational_balance_delivery_cutover import DELIVERED
from operational_balance_sources import instant
from operational_balance_engine import reconcile


def noncash_enabled(monkeypatch):
    monkeypatch.setenv(noncash_inbox.FLAG, "1")
    monkeypatch.setenv(noncash_inbox.INBOX_FLAG, "1")
    monkeypatch.setenv(noncash_inbox.CUTOFF, START)


async def queued_noncash(db, method):
    original = await seed_cash(db)
    value = 0 if method is None else 200
    collection = await db.store_delivery_collections.find_one({"user_id": "owner"})
    aid = collection["assignment_id"]
    common = {"user_id": "owner", "assignment_id": aid, "order_id": "100",
        "order_number": "10", "driver_id": "driver"}
    receipt = "synthetic-receipt" if method else None
    await db.store_delivery_collections.update_one({"_id": collection["_id"]},
        {"$set": {"amount": value, "cod_custody_amount": 0, "payment_method": method,
            "receipt_reference": receipt, "delivery_proof_reference": "synthetic-proof"},
         "$unset": {"physical_cash_evidence": ""}})
    await db.store_delivery_assignments.update_one({"id": aid, "user_id": "owner"},
        {"$set": {"collection_amount": value, "collection_method": method,
            "delivery_proof_reference": "synthetic-proof"}})
    if method:
        await db.store_delivery_payment_reviews.insert_one({**common, "id": "review", "amount": value,
            "payment_method": method, "receipt_reference": receipt, "status": "pending", "submitted_at": DELIVERED})
    else:
        await db.unified_orders.update_one({"user_id": "owner"}, {"$set": {
            "raw_by_source.salla_direct.payment_method": "mada", "raw_by_source.salla_direct.payment.method": "mada",
            "raw_by_source.salla_direct.paid_amount": "300", "raw_by_source.salla_direct.remaining_amount": "0"}})
    await db.store_delivery_events.update_one({"id": "delivery-event", "user_id": "owner"},
        {"$set": {"payment_method": method, "collection_amount": value,
            "amount_source": "unified_orders.remaining_amount", "receipt_reference": receipt,
            "delivery_proof_reference": "synthetic-proof",
            "operational_noncash_source": {"version": 1, "collection_id": collection["id"],
                "earning_id": "earning", "review_id": "review" if method else None},
            noncash_inbox.JOB: noncash_inbox.initial_job(DELIVERED)},
         "$unset": {"physical_cash_evidence_id": ""}})
    return original, aid


@pytest.mark.parametrize("method", ["bank_transfer", "card_terminal", None])
def test_queued_noncash_fee_and_responsibility_only(monkeypatch, method):
    noncash_enabled(monkeypatch)
    async def scenario(db):
        original, aid = await queued_noncash(db, method)
        await noncash_inbox.ensure_indexes(db)
        counts = await noncash_inbox.run_once(db, clock=lambda: instant(NOW))
        event = await db.store_delivery_events.find_one({"id": "delivery-event"})
        assert counts["done"] == 1, event
        saved = await read(db, "owner")
        assert saved["revision"] == original["revision"] + 1
        assert saved["engine"]["obligations"]["shipping:100:base_shipping"]["confirmed"] == "20.00"
        key = "driver-review-responsibility:" + aid
        if method:
            assert saved["engine"]["obligations"][key]["confirmed"] == "200.00"
        else:
            assert key not in saved["engine"]["obligations"]
        assert saved["engine"]["obligations"].get("cod:100", {}).get("confirmed", "0.00") == "0.00"
        assert saved["movements"] == original["movements"] and saved["openings"] == original["openings"]
        assert saved["engine"]["facts"]["unrelated"] == original["engine"]["facts"]["unrelated"]
        assert event[noncash_writer.MARKER]["responsibility_id"] == (key if method else None)
        assert (await noncash_inbox.run_once(db, clock=lambda: instant(NOW)))["claimed"] == 0
        assert await read(db, "owner") == saved
    run(scenario)


def test_disabled_noncash_queue_has_no_effect(monkeypatch):
    monkeypatch.delenv(noncash_inbox.FLAG, raising=False)
    assert noncash_inbox.initial_job(DELIVERED) is None
    async def scenario(db):
        assert (await noncash_inbox.run_once(db))["claimed"] == 0
    run(scenario)


@pytest.mark.parametrize("mode", ["tampered_collection", "old_event", "native_overlap", "duplicate_review"])
def test_noncash_event_holds_without_financial_change(monkeypatch, mode):
    noncash_enabled(monkeypatch)
    async def scenario(db):
        original, aid = await queued_noncash(db, "card_terminal")
        if mode == "tampered_collection":
            await db.store_delivery_collections.update_one({"assignment_id": aid}, {"$set": {"id": "another"}})
        elif mode == "old_event":
            monkeypatch.setenv(noncash_inbox.CUTOFF, NOW)
        elif mode == "native_overlap":
            await db.mz2_shipping_native_events_v2.insert_one({"user_id": "owner", "kind": "fee", "order_number": "10"})
        else:
            row = await db.store_delivery_payment_reviews.find_one({"assignment_id": aid}, {"_id": 0})
            await db.store_delivery_payment_reviews.insert_one({**row, "id": "another-review"})
        await noncash_inbox.ensure_indexes(db)
        counts = await noncash_inbox.run_once(db, clock=lambda: instant(NOW))
        event = await db.store_delivery_events.find_one({"id": "delivery-event"})
        assert counts["held"] == 1 and noncash_writer.MARKER not in event
        assert await read(db, "owner") == original
    run(scenario)


@pytest.mark.parametrize("method", ["bank_transfer", "card_terminal"])
def test_queued_review_cannot_overtake_responsibility_and_approval_releases_it(monkeypatch, method):
    noncash_enabled(monkeypatch)
    async def scenario(db):
        aid, payload = await seed(db, method)
        await db.unified_orders.update_one({"user_id": "owner", "order_number": "1"},
            {"$set": {"raw_by_source.salla_direct.created_at": "2026-10-06T09:00:00+00:00",
                "raw_by_source.salla_direct.paid_amount": "100.00"}})
        await db.store_delivery_assignments.update_one({"user_id": "owner", "id": aid},
            {"$set": {**META, "delivery_fee_snapshot": 20, "collection_amount": 200,
                "collection_method": method, "delivery_proof_reference": "proof"}})
        await db.store_delivery_collections.update_one({"user_id": "owner", "assignment_id": aid},
            {"$set": {**META, "delivery_proof_reference": "proof"}})
        review = await db.store_delivery_payment_reviews.find_one({"user_id": "owner", "assignment_id": aid})
        collection = await db.store_delivery_collections.find_one({"user_id": "owner", "assignment_id": aid})
        order_id = collection["order_id"]
        delivered_at = collection["collected_at"]
        await db.store_delivery_driver_earnings.insert_one({**META, "user_id": "owner", "id": "earning-new",
            "assignment_id": aid, "driver_id": "driver", "order_id": order_id, "order_number": "1",
            "amount": 20, "earned_at": delivered_at, "status": "due"})
        before = await read(db, "owner")
        # Replace only the synthetic fixture's unrelated manually seeded fee.
        before["engine"]["obligations"].pop("shipping:order-1")
        await db[STATES].replace_one({"_id": "owner", "owner_id": "owner"}, before)
        await db.store_delivery_events.insert_one({"id": "new-noncash-event", "user_id": "owner",
            "event_type": "store_delivery_delivered", "assignment_id": aid, "driver_id": "driver",
            "order_id": order_id, "payment_method": method, "earning_amount": 20, "collection_amount": 200,
            "amount_source": "unified_orders.remaining_amount", "delivery_proof_reference": "proof",
            "receipt_reference": collection["receipt_reference"], "occurred_at": delivered_at,
            "operational_noncash_source": {"version": 1, "collection_id": collection["id"],
                "earning_id": "earning-new", "review_id": review["id"]},
            noncash_inbox.JOB: noncash_inbox.initial_job(delivered_at)})
        with pytest.raises(HTTPException) as error:
            await service.review_payment(db, owner="owner", actor="owner", assignment_id=aid,
                payload=payload, clock=NOW)
        assert error.value.detail["code"] == "operational_driver_responsibility_pending"
        assert await read(db, "owner") == before
        await noncash_inbox.ensure_indexes(db)
        counts = await noncash_inbox.run_once(db, clock=lambda: instant(NOW))
        event = await db.store_delivery_events.find_one({"id": "new-noncash-event"})
        assert counts["done"] == 1, event
        recorded = await read(db, "owner")
        assert driver(recorded)["pending_noncash_receivable"] == "200.00"
        assert driver(recorded)["outstanding_payable"] == "20.00"
        result = await service.review_payment(db, owner="owner", actor="owner", assignment_id=aid,
            payload=payload, clock=NOW)
        saved = await read(db, "owner")
        assert driver(saved)["pending_noncash_receivable"] == "0.00"
        assert driver(saved)["outstanding_payable"] == "20.00"
        assert await service.review_payment(db, owner="owner", actor="owner", assignment_id=aid,
            payload=payload, clock=NOW) == result
        noncash_writer.verify_marker(saved, event, event[noncash_writer.MARKER])
        assert await read(db, "owner") == saved
    run(scenario)


from copy import deepcopy
from datetime import timedelta
from operational_balance_store import initial, MAX_STATE_BYTES
from operational_balance_archive import compact_financial_snapshot
from test_operational_balance_driver_fee_writer import prepare_city_courier_delivery
from test_mz2_shipping_native import AT
from accounting_shipping_native_contract import SETUP


@pytest.mark.asyncio
@pytest.mark.parametrize("method,value", [("bank_transfer", "500.00"), ("card_terminal", "500.00"), (None, "0.00")])
async def test_real_mobile_noncash_delivery_posts_via_durable_queue(cash, monkeypatch, method, value):
    noncash_enabled(monkeypatch)
    monkeypatch.setenv(noncash_inbox.CUTOFF, "2026-09-03T00:00:00+00:00")
    db = cash.db
    # Isolated fixtures ONLY: the independent operational phase is authoritative.
    await db.mz2_atomic_owners.update_one({"_id": OWNER},
        {"$set": {"ledger_backend_state": "v2_inactive"}})
    await db.settings.update_one({"user_id": OWNER},
        {"$set": {"mezan2_financial_cutover.status": "inactive"}})
    await db[SETUP].update_one({"user_id": OWNER},
        {"$pull": {"contracts": {"party_type": "store_driver"}}})
    original = {**initial(OWNER), "status": "active",
        "started_at": "2026-09-02T00:00:00+00:00",
        "revision": 1, "engine": {"as_of": "2026-09-02T00:00:00+00:00"}}
    await db[STATES].insert_one(deepcopy(original))
    aid, payload = await prepare_city_courier_delivery(cash, value, method)
    # The shared helper supplies cash fields even for noncash methods.
    payload.pop("physical_cash_amount", None)
    payload.pop("physical_cash_confirmed", None)
    response = await cash.driver_http.post("/store-delivery/app/deliveries/status", json=payload)
    assert response.status_code == 200, response.text
    scope = {"user_id": OWNER, "assignment_id": aid, "event_type": "store_delivery_delivered"}
    event = await db.store_delivery_events.find_one(scope)
    assert event[noncash_inbox.JOB]["status"] == "pending"
    assert noncash_writer.MARKER not in event
    repeated = await cash.driver_http.post("/store-delivery/app/deliveries/status", json=payload)
    assert repeated.status_code == 200, repeated.text
    assert await db.store_delivery_events.count_documents(scope) == 1
    await noncash_inbox.ensure_indexes(db)
    counts = await noncash_inbox.run_once(db, clock=lambda: instant(AT))
    completed = await db.store_delivery_events.find_one(scope)
    assert counts["done"] == 1, (counts, completed.get(noncash_inbox.JOB))
    saved = await read(db, OWNER)
    assert saved["revision"] == original["revision"] + 1
    rows = saved["engine"]["obligations"]
    assert rows["shipping:salla-1:base_shipping"]["confirmed"] == "17.25"
    key = "driver-review-responsibility:" + aid
    if method is not None:
        assert rows[key]["confirmed"] == value
        assert rows[key]["allocation_mode"] == "accountant_review_only"
    else:
        assert key not in rows
    assert rows.get("cod:salla-1", {}).get("confirmed", "0.00") == "0.00"
    assert saved["movements"] == [] and saved["openings"] == {}
    assert await db.store_delivery_driver_earnings.count_documents({"user_id": OWNER, "assignment_id": aid}) == 1
    assert (await noncash_inbox.run_once(db, clock=lambda: instant(AT)))["claimed"] == 0
    assert await read(db, OWNER) == saved


@pytest.mark.parametrize("method", ["bank_transfer", None])
def test_noncash_lease_loss_after_commit_recovers_without_second_effect(monkeypatch, method):
    noncash_enabled(monkeypatch)
    async def scenario(db):
        original, _ = await queued_noncash(db, method)
        await noncash_inbox.ensure_indexes(db)
        settle = noncash_inbox._settle
        async def lost(*args, **kwargs):
            return "lease_lost"
        monkeypatch.setattr(noncash_inbox, "_settle", lost)
        assert (await noncash_inbox.run_once(db, clock=lambda: instant(NOW)))["lease_lost"] == 1
        saved = await read(db, "owner")
        event = await db.store_delivery_events.find_one({"id": "delivery-event"})
        assert saved["revision"] == original["revision"] + 1
        assert event[noncash_inbox.JOB]["status"] == "processing"
        assert noncash_writer.MARKER in event
        monkeypatch.setattr(noncash_inbox, "_settle", settle)
        assert (await noncash_inbox.run_once(db, clock=lambda: instant(NOW)+timedelta(minutes=3)))["done"] == 1
        assert await read(db, "owner") == saved
        recovered = await db.store_delivery_events.find_one({"id": "delivery-event"})
        assert recovered[noncash_inbox.JOB]["outcome"] == "already_posted"
    run(scenario)


def test_noncash_lost_marker_claim_aborts_balance_transaction(monkeypatch):
    noncash_enabled(monkeypatch)
    async def scenario(db):
        original, _ = await queued_noncash(db, "card_terminal")
        await noncash_inbox.ensure_indexes(db)
        real = noncash_inbox.claim_filter
        calls = 0
        def lose_final(row, token, at):
            nonlocal calls
            calls += 1
            query = real(row, token, at)
            if calls == 2:
                query[noncash_inbox.JOB + ".token"] = "lost-token"
            return query
        monkeypatch.setattr(noncash_inbox, "claim_filter", lose_final)
        assert (await noncash_inbox.run_once(db, clock=lambda: instant(NOW)))["retry"] == 1
        assert await read(db, "owner") == original
        assert noncash_writer.MARKER not in await db.store_delivery_events.find_one({"id": "delivery-event"})
        monkeypatch.setattr(noncash_inbox, "claim_filter", real)
        assert (await noncash_inbox.run_once(db, clock=lambda: instant(NOW)+timedelta(minutes=3)))["done"] == 1
        assert (await read(db, "owner"))["revision"] == original["revision"] + 1
    run(scenario)


def test_noncash_post_reads_packed_state_without_losing_unrelated_facts(monkeypatch):
    noncash_enabled(monkeypatch)
    async def scenario(db):
        original, aid = await queued_noncash(db, "card_terminal")
        packed = compact_financial_snapshot(original, MAX_STATE_BYTES)
        await db[STATES].replace_one({"_id": "owner", "owner_id": "owner"}, packed)
        assert await read(db, "owner") == original
        await noncash_inbox.ensure_indexes(db)
        counts = await noncash_inbox.run_once(db, clock=lambda: instant(NOW))
        event = await db.store_delivery_events.find_one({"id": "delivery-event"})
        assert counts["done"] == 1, event.get(noncash_inbox.JOB)
        saved = await read(db, "owner")
        assert saved["engine"]["facts"]["unrelated"] == original["engine"]["facts"]["unrelated"]
        assert saved["engine"]["obligations"]["driver-review-responsibility:" + aid]["confirmed"] == "200.00"
        assert saved["revision"] == original["revision"] + 1
        assert saved["movements"] == original["movements"]
        assert saved["openings"] == original["openings"]
    run(scenario)


@pytest.mark.parametrize("selected,expected_source", [
    ("canonical-bank", "mz2_financial_accounts"),
    ("account:legacy-bank", "accounts"),
    ("operational-bank:dedicated-bank", "mz2_operational_bank_accounts"),
])
def test_selected_driver_bank_only_reads_explicit_namespace(selected, expected_source):
    """The native NoLegacy route fixture stays strict; explicit operational IDs still work."""
    from store_delivery_bank_identity import find_collection_bank
    from operational_driver_payment_review import financial_source
    async def scenario(db):
        owner = "owner"
        await db[STATES].insert_one({**initial(owner), "status":"active", "started_at":START, "revision":1})
        for collection, identity in (("mz2_financial_accounts", "canonical-bank"),
                                     ("accounts", "legacy-bank"),
                                     ("mz2_operational_bank_accounts", "dedicated-bank")):
            await db[collection].insert_one({"user_id":owner, "id":identity, "name":identity,
                "account_type":"bank", "currency":"SAR", "status":"active"})
        assert await financial_source(db, owner) == "operational"
        row = await find_collection_bank(db, owner, selected)
        assert row["id"] == selected and row["bank_identity_source"] == expected_source
        assert row["bank_identity_version"] == 2 and row["bank_operational_started_at"] == START
        assert await find_collection_bank(db, owner, "missing-unprefixed") is None
        assert await find_collection_bank(db, "different-owner", selected) is None
    run(scenario)
