"""Pending receipts must not depend on the prospective inbox activation date."""
from copy import deepcopy
from decimal import Decimal

import pytest
from mongomock_motor import AsyncMongoMockClient

from operational_balance_engine import reconcile
from operational_balance_service import report
from operational_balance_sources import collect_sources
from operational_driver_account_read import project_accounts
from test_operational_balance_delivery_cutover import active, START, NOW, DELIVERED
from test_operational_balance_verified_shipping_fees import fixture


def receipt_data(method="card_terminal", status="pending"):
    data = fixture()
    raw = data["unified_orders"][0]["raw_by_source"]["salla_direct"]
    raw["created_at"] = "2026-10-06T09:00:00+00:00"
    assignment = data["store_delivery_assignments"][0]
    assignment.update(collection_method=method, collection_amount="200.00")
    collection = data["store_delivery_collections"][0]
    collection.update(payment_method=method, cod_custody_amount="0.00",
        receipt_reference="synthetic-receipt", payment_confirmed=False,
        financial_source="store_delivery_operational", accounting_status="operational_only",
        financial_handoff_status="pending_mz2_driver_balance_link")
    data["store_delivery_payment_reviews"] = [{
        **{k: collection[k] for k in ("user_id", "assignment_id", "order_id", "order_number", "driver_id",
            "payment_method", "amount", "receipt_reference")},
        "id": "synthetic-review", "status": status, "submitted_at": DELIVERED}]
    return data


async def seed(db, data):
    for name, rows in data.items():
        if rows:
            await db[name].insert_many(deepcopy(rows))


async def calculate(db, state):
    sources = await collect_sources(db, "owner", state["started_at"], NOW, operational_state=state)
    return reconcile(state, sources, NOW)


def driver(state):
    return next(p for p in report(state)["parties"] if p["party_type"] == "store_driver")


def prior_state():
    state = active()
    state.update(revision=1, engine={"as_of": NOW})
    return state


def rejected_operational_receipt():
    from operational_balance_store import digest
    data = receipt_data(status="rejected")
    assignment = data["store_delivery_assignments"][0]
    collection = data["store_delivery_collections"][0]
    review = data["store_delivery_payment_reviews"][0]
    meta = dict(financial_source="operational", operational_event_id=digest([
        "owner", "operational-driver-review", review["id"], 1]), operational_review_revision=1,
        operational_approval_status="rejected", reviewed_at=NOW, reviewed_by="accountant")
    for row in (assignment, collection, review):
        row.update(meta)
    assignment.update(payment_reviewed_at=NOW, payment_reviewed_by="accountant",
        payment_review_status="rejected", payment_status="payment_evidence_rejected", payment_confirmed=False)
    collection.update(review_status="rejected", payment_status="payment_evidence_rejected")
    return data


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["valid", "event", "revision", "decision", "reviewer", "time",
    "unreviewed_collection", "confirmed", "posted", "resubmitted", "resubmission_revision",
    "mixed_native_collection", "mixed_native_time"])
async def test_operational_rejection_provenance_preserves_one_responsibility_without_approval(case):
    data = rejected_operational_receipt()
    assignment, collection, review = (data[k][0] for k in
        ("store_delivery_assignments", "store_delivery_collections", "store_delivery_payment_reviews"))
    if case == "event": collection["operational_event_id"] = "0" * 64
    elif case == "revision": review["operational_review_revision"] = True
    elif case == "decision": collection["operational_approval_status"] = "approved"
    elif case == "reviewer": collection["reviewed_by"] = "another-accountant"
    elif case == "time": review["reviewed_at"] = DELIVERED
    elif case == "unreviewed_collection": collection.pop("reviewed_at")
    elif case == "confirmed": collection["payment_confirmed"] = True
    elif case == "posted": collection["ledger_txn_group_id"] = "original-posting"
    elif case == "mixed_native_collection":
        collection.update(financial_source="store_delivery_operational", operational_event_id="wrong", reviewed_by="wrong")
    elif case == "mixed_native_time":
        collection.update(financial_source="store_delivery_operational", reviewed_at="2099-01-01T00:00:00+00:00")
    elif case in {"resubmitted", "resubmission_revision"}:
        review.update(status="pending", revision=2 if case == "resubmitted" else 3,
                      submitted_at=NOW, resubmitted_at=NOW, reviewed_at=None, reviewed_by=None,
                      receipt_reference="replacement-receipt")
        collection.update(review_status="pending_accountant_review", payment_status="pending_accountant_review",
                          receipt_reference="replacement-receipt")
        assignment.update(payment_review_status="pending_accountant_review", payment_status="pending_accountant_review")
    db = AsyncMongoMockClient().operational_rejection_provenance
    await seed(db, data)
    before = prior_state()
    result = await calculate(db, before)
    valid = case in {"valid", "resubmitted"}
    assert driver(result).get("pending_noncash_receivable", "0.00") == ("200.00" if valid else "0.00")
    assert any(i["code"] == "operational_driver_responsibility_conflict"
               for i in result["engine"]["issues"]) is not valid
    assert result["movements"] == before["movements"] and result["openings"] == before["openings"]
    assert await calculate(db, result) == result
    assert (await db.store_delivery_payment_reviews.find_one({}))["status"] == review["status"]
    assert not await db.general_ledger.count_documents({})


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["bank_transfer", "card_terminal"])
async def test_existing_poststart_pending_receipt_reconciles_into_the_common_balance_once(method):
    db = AsyncMongoMockClient().pending_receipt_regression
    await seed(db, receipt_data(method))
    prior = prior_state()
    before = deepcopy(prior)
    result = await calculate(db, prior)
    party = driver(result)
    assert party["pending_noncash_receivable"] == "200.00"
    assert party["outstanding_receivable"] == "240.00"  # Preserved opening 40 + pending 200.
    assert party["outstanding_payable"] == "10.00"
    account = project_accounts(result)["drivers"]["driver"]
    assert account["net_due_from_driver"] == 230
    assert account["pending_noncash_responsibility"] == 200
    assert account["cod_cash_custody"] == 0
    assert_statement(result, "-230.00")
    assert await calculate(db, result) == result
    assert prior == before
    assert result["openings"] == prior["openings"] and result["movements"] == prior["movements"]
    assert (await db.store_delivery_payment_reviews.find_one({}))["status"] == "pending"
    assert not await db.general_ledger.count_documents({})


def assert_statement(state, closing):
    from operational_balance_access import AccessPolicy
    from operational_balance_workspace import _balance, ledger_items
    from operational_workspace_projection import statement
    resource = {"kind": "store_driver", "id": "driver", "name": "Synthetic driver", "currency": "SAR",
                "access": {"movements": "all", "balance": True, "report": True, "print": True},
                "balance": _balance(driver(state), "store_driver")}
    policy = AccessPolicy({"id": "owner"}, "owner", True, True, 1, (), [])
    rows = ledger_items(state, report(state), resource, policy)
    body = statement(resource, rows, date_from="2026-10-05", date_to="2026-10-07",
                     actor={"id": "owner"}, generated_at=NOW, purpose="view", started_at=START)
    assert body["closing_balance"] == body["items"][-1]["balance_after"] == closing
    assert any(row["side"] == "for_party" for row in body["items"])


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["pending", "rejected"])
async def test_missing_responsibility_is_recovered_without_rebooking_a_saved_fee(status):
    db = AsyncMongoMockClient().pending_receipt_recovery
    data = receipt_data(status=status)
    await seed(db, {k: v for k, v in data.items() if k != "store_delivery_payment_reviews"})
    prior = await calculate(db, prior_state())
    original_facts = deepcopy(prior["engine"]["facts"])
    original_fee = deepcopy(prior["engine"]["obligations"]["shipping:100:base_shipping"])
    await db.store_delivery_payment_reviews.insert_many(data["store_delivery_payment_reviews"])
    result = await calculate(db, prior)
    assert driver(result)["pending_noncash_receivable"] == "200.00"
    assert result["engine"]["facts"] == original_facts
    assert result["engine"]["obligations"]["shipping:100:base_shipping"] == original_fee
    assert result["openings"] == prior["openings"] and result["movements"] == prior["movements"]
    assert await calculate(db, result) == result


@pytest.mark.asyncio
async def test_existing_prospective_responsibility_keeps_its_original_proof_and_amount():
    from operational_driver_responsibility import register_pending, PREFIX
    db = AsyncMongoMockClient().pending_receipt_adoption
    data = receipt_data()
    await seed(db, {k: v for k, v in data.items() if k != "store_delivery_payment_reviews"})
    prior = await calculate(db, prior_state())
    delivery = prior["engine"]["facts"]["delivery_event:100"]
    review, collection = data["store_delivery_payment_reviews"][0], data["store_delivery_collections"][0]
    register_pending(prior, delivery, review, collection, event_id="original-native-delivery-event",
                     cutoff=DELIVERED, as_of=NOW)
    original = deepcopy(prior["engine"]["obligations"][PREFIX + "assignment"])
    await db.store_delivery_payment_reviews.insert_one(review)
    result = await calculate(db, prior)
    assert result["engine"]["obligations"][PREFIX + "assignment"] == original
    assert driver(result)["pending_noncash_receivable"] == "200.00"
    assert await calculate(db, result) == result


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["bank_transfer", "card_terminal"])
async def test_resubmitted_receipt_keeps_the_original_delivery_day_and_one_responsibility(method):
    db = AsyncMongoMockClient().pending_resubmitted_receipt
    data = receipt_data(method)
    data["store_delivery_payment_reviews"][0].update(submitted_at=NOW, resubmitted_at=NOW, revision=2,
                                                   receipt_reference="replacement-receipt")
    data["store_delivery_collections"][0]["receipt_reference"] = "replacement-receipt"
    await seed(db, data)
    result = await calculate(db, prior_state())
    assert driver(result)["pending_noncash_receivable"] == "200.00"
    pending = [r for r in result["engine"]["obligations"].values() if r["kind"] == "driver_review_responsibility"]
    assert len(pending) == 1 and pending[0]["business_date"] == "2026-10-06"
    assert_statement(result, "-230.00")
    assert await calculate(db, result) == result


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["amount", "currency", "native_journal", "collection_time", "receipt_binding",
                                 "duplicate_review", "duplicate_collection", "cash", "amount_over_total",
                                 "review_before_delivery", "review_future"])
async def test_conflicting_receipt_sources_are_visible_and_do_not_create_a_driver_debit(case):
    data = receipt_data()
    review, collection = data["store_delivery_payment_reviews"][0], data["store_delivery_collections"][0]
    if case == "amount": review["amount"] = "199.00"
    elif case == "currency": review["currency"] = "USD"
    elif case == "native_journal": review["ledger_txn_group_id"] = "already-posted"
    elif case == "collection_time": collection["collected_at"] = NOW
    elif case == "receipt_binding": review["receipt_reference"] = "another-receipt"
    elif case == "duplicate_review": data["store_delivery_payment_reviews"].append({**review, "id": "another-review"})
    elif case == "duplicate_collection": data["store_delivery_collections"].append({**collection, "id": "another-collection"})
    elif case == "cash":
        review["payment_method"] = collection["payment_method"] = "cash"
        data["store_delivery_assignments"][0]["collection_method"] = "cash"
    elif case == "amount_over_total":
        review["amount"] = collection["amount"] = "301.00"
        data["store_delivery_assignments"][0]["collection_amount"] = "301.00"
    elif case == "review_before_delivery": review["submitted_at"] = START
    elif case == "review_future": review["submitted_at"] = "2026-10-08T12:00:00+00:00"
    db = AsyncMongoMockClient().pending_receipt_conflict
    await seed(db, data)
    result = await calculate(db, prior_state())
    assert driver(result).get("pending_noncash_receivable", "0.00") == "0.00"
    assert any(i["code"] == "operational_driver_responsibility_conflict" for i in result["engine"]["issues"])
    assert result["openings"] == prior_state()["openings"] and result["movements"] == []


@pytest.mark.asyncio
async def test_preopening_order_is_not_replayed_and_approved_or_foreign_reviews_are_not_read():
    from operational_balance_sources import refresh_source_rows
    db = AsyncMongoMockClient().pending_receipt_scope
    data = receipt_data()
    data["unified_orders"][0]["raw_by_source"]["salla_direct"]["created_at"] = "2026-10-01T09:00:00+00:00"
    review = data["store_delivery_payment_reviews"][0]
    data["store_delivery_payment_reviews"].extend([
        {**review, "id": "approved-review", "status": "approved", "content": b"private", "bank_account_id": "private"},
        {**review, "id": "foreign-review", "user_id": "foreign", "content": b"private"},
    ])
    await seed(db, data)
    rows = await refresh_source_rows(db, "owner", "store_delivery_payment_reviews")
    assert [r["id"] for r in rows] == ["synthetic-review"]
    assert not {"content", "bank_account_id", "receipt_url", "note"}.intersection(rows[0])
    result = await calculate(db, prior_state())
    assert driver(result).get("pending_noncash_receivable", "0.00") == "0.00"
    assert result["openings"] == prior_state()["openings"] and result["movements"] == []


@pytest.mark.asyncio
async def test_fractional_receipts_stay_with_their_driver_and_net_in_both_directions():
    db = AsyncMongoMockClient().pending_receipt_cohort
    combined = {}
    for index, (value, driver_id, fee) in enumerate((("111.11", "driver", 10), ("223.32", "driver", 20),
                                                    ("17.29", "other-driver", 20))):
        data = receipt_data()
        replacements = {"100": "order-" + str(index), "10": "number-" + str(index), "driver": driver_id,
                        "assignment": "assignment-" + str(index), "collection": "collection-" + str(index),
                        "synthetic-review": "review-" + str(index), "earned-one": "earning-" + str(index)}
        def clone(item, key=None):
            if isinstance(item, dict): return {k: clone(v, k) for k, v in item.items()}
            if isinstance(item, list): return [clone(v) for v in item]
            if key in {"id", "order_id", "order_number", "reference_id", "driver_id", "assignment_id"}:
                return replacements.get(item, item)
            return item
        data = clone(data)
        raw = data["unified_orders"][0]["raw_by_source"]["salla_direct"]
        raw.update(paid_amount=str(Decimal(300) - Decimal(value)), remaining_amount=value)
        data["store_delivery_assignments"][0].update(collection_amount=value, delivery_fee_snapshot=fee)
        data["store_delivery_collections"][0]["amount"] = value
        data["store_delivery_payment_reviews"][0]["amount"] = value
        data["store_delivery_driver_earnings"][0]["amount"] = str(fee)
        for name, rows in data.items():
            if index == 0 or name in {"unified_orders", "store_delivery_assignments", "store_delivery_collections",
                                      "store_delivery_payment_reviews", "store_delivery_driver_earnings"}:
                combined.setdefault(name, []).extend(rows)
    await seed(db, combined)
    result = await calculate(db, prior_state())
    accounts = project_accounts(result)["drivers"]
    assert accounts["driver"]["pending_noncash_responsibility"] == 334.43
    assert accounts["driver"]["net_due_from_driver"] == 344.43 and accounts["driver"]["net_due_to_driver"] == 0
    assert accounts["other-driver"]["pending_noncash_responsibility"] == 17.29
    assert accounts["other-driver"]["net_due_to_driver"] == 2.71 and accounts["other-driver"]["net_due_from_driver"] == 0
    assert await calculate(db, result) == result


@pytest.mark.asyncio
async def test_old_delivery_logs_cannot_block_a_proved_pending_receipt_or_create_an_inbox_job():
    db = AsyncMongoMockClient().pending_legacy_delivery_log
    data = receipt_data()
    data["store_delivery_events"] = [{"id": "legacy-log", "user_id": "owner",
        "event_type": "store_delivery_delivered", "assignment_id": "assignment", "order_id": "100",
        "driver_id": "driver", "occurred_at": NOW, "payment_method": "cash"}]
    await seed(db, data)
    result = await calculate(db, prior_state())
    assert driver(result)["pending_noncash_receivable"] == "200.00"
    assert (await db.store_delivery_events.find_one({}))["occurred_at"] == NOW
    assert not (await db.store_delivery_events.find_one({})).get("operational_noncash_job")
    assert await calculate(db, result) == result


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["valid", "duplicate", "wrong_driver", "wrong_time", "wrong_method"])
async def test_pending_event_read_is_scoped_and_conflicts_do_not_create_money(case):
    from test_operational_balance_sources import HardBoundaryDB
    data = receipt_data()
    event = {"id": "original-delivery-event", "user_id": "owner", "event_type": "store_delivery_delivered",
        "assignment_id": "assignment", "order_id": "100", "order_number": "10", "driver_id": "driver",
        "operational_noncash_source": {"version": 1, "collection_id": "collection", "earning_id": "earned-one",
                                       "review_id": "synthetic-review"},
        "occurred_at": DELIVERED, "payment_method": "card_terminal", "content": b"private", "bank_secret": "private"}
    data["store_delivery_events"] = [event, {**event, "id": "foreign-event", "user_id": "foreign"},
                                     {**event, "id": "unrelated-event", "assignment_id": "unrelated"}]
    if case == "duplicate": data["store_delivery_events"].append({**event, "id": "another-event"})
    elif case == "wrong_driver": event["driver_id"] = "another-driver"
    elif case == "wrong_time": event["occurred_at"] = NOW
    elif case == "wrong_method": event["payment_method"] = "cash"
    before = deepcopy(data)
    boundary = HardBoundaryDB(data)
    sources = await collect_sources(boundary, "owner", START, NOW, operational_state=prior_state())
    result = reconcile(prior_state(), sources, NOW)
    assert data == before and boundary.reads.count("store_delivery_events") == 1
    if case == "valid":
        candidate = sources["orders"][0]["driver_pending_receipt"]
        assert candidate["event_id"] == "original-delivery-event"
        assert "receipt_reference" not in candidate["review"]
        assert driver(result)["pending_noncash_receivable"] == "200.00"
    else:
        assert driver(result).get("pending_noncash_receivable", "0.00") == "0.00"
        assert any(i["code"] == "operational_driver_responsibility_conflict" for i in result["engine"]["issues"])


@pytest.mark.parametrize("method", ["bank_transfer", "card_terminal"])
@pytest.mark.parametrize("storage", ["inline", "packed", "paged"])
@pytest.mark.parametrize("decision", ["approved", "rejected"])
def test_reconciled_receipt_decision_and_retry_preserve_common_account_and_statement(method, storage, decision):
    from .test_operational_driver_review_mongo import run
    from .test_store_delivery_noncash_review import seed as seed_review, DELIVERED as at
    from operational_balance_store import STATES, read
    from operational_balance_archive import compact_financial_snapshot, stage_pages
    from operational_driver_account_read import read_accounts
    from operational_driver_responsibility import PREFIX
    from operational_manual_receipt_review import approve, process_one
    import operational_driver_payment_review as strict

    async def scenario(db):
        aid, payload = await seed_review(db, method)
        meta = {"financial_source": "store_delivery_operational", "accounting_status": "operational_only",
                "financial_handoff_status": "pending_mz2_driver_balance_link"}
        await db.unified_orders.update_one({"user_id": "owner"}, {"$set": {
            "raw_by_source.salla_direct.created_at": "2026-10-06T09:00:00+00:00"}})
        await db.store_delivery_assignments.update_one({"id": aid}, {"$set": {
            **meta, "delivery_fee_snapshot": 20, "collection_method": method, "collection_amount": "200.00"}})
        await db.store_delivery_collections.update_one({"assignment_id": aid}, {"$set": meta})
        await db.store_delivery_driver_earnings.insert_one({**meta, "id": "original-native-earning", "user_id": "owner",
            "driver_id": "driver", "assignment_id": aid, "order_id": "order-1", "order_number": "1",
            "status": "due", "amount": "20.00", "earned_at": at})
        state = await read(db, "owner")
        state["engine"].update(obligations={}, facts={"retained": {"proof": "unchanged" * 10000, "amount": "17.25"}}, audit=[])
        state["openings"]["driver-opening"] = {"id": "driver-opening", "party_type": "store_driver",
            "party_id": "driver", "name": "Synthetic driver", "currency": "SAR", "direction": "for_us", "amount": "40.00"}
        result = await calculate(db, state)
        assert driver(result)["pending_noncash_receivable"] == "200.00"
        key = PREFIX + aid
        original_fee = deepcopy(result["engine"]["obligations"]["shipping:order-1:base_shipping"])
        raw = deepcopy(result)
        if storage == "packed":
            raw = compact_financial_snapshot(result, 20_000)
        elif storage == "paged":
            from operational_state_pages import prepare
            raw, pages = prepare("owner", result, result, result, 20_000)
            await stage_pages(db, pages)
        await db[STATES].replace_one({"_id": "owner"}, raw)
        original = await read(db, "owner")
        account = (await read_accounts(db, "owner"))["drivers"]["driver"]
        assert account["net_due_from_driver"] == 220 and account["pending_noncash_responsibility"] == 200
        assert await db[STATES].find_one({"_id": "owner"}) == raw  # Account GET never imports or approves.
        assert_statement(original, "-220.00")

        if decision == "approved":
            ack = await approve(db, principal={"id": "owner"}, assignment_id=aid, clock=NOW)
            assert await db[STATES].find_one({"_id": "owner"}) == raw
            assert await approve(db, principal={"id": "owner"}, assignment_id=aid, note="retry", clock=NOW) == ack
            posted = await process_one(db, owner="owner", event_id=ack["event_id"])
            assert posted["status"] == "posted", posted
            saved = await read(db, "owner")
            assert saved["engine"]["obligations"][key]["confirmed"] == "0.00"
            assert await process_one(db, owner="owner", event_id=ack["event_id"]) == posted
            assert await read(db, "owner") == saved
            expected, pending = 20, 0
        else:
            decision_payload = payload.model_copy(update={"decision": "rejected", "note": "Synthetic rejection"})
            await strict.review_payment(db, owner="owner", actor="owner", assignment_id=aid,
                                        payload=decision_payload, clock=NOW)
            saved = await read(db, "owner")
            assert saved["engine"]["obligations"][key] == original["engine"]["obligations"][key]
            expected, pending = 220, 200
        account = (await read_accounts(db, "owner"))["drivers"]["driver"]
        assert account["net_due_from_driver"] == expected and account["pending_noncash_responsibility"] == pending
        assert_statement(saved, f"-{expected}.00")
        refreshed = await calculate(db, saved)
        assert refreshed["engine"]["obligations"][key] == saved["engine"]["obligations"][key]
        assert refreshed["engine"]["obligations"]["shipping:order-1:base_shipping"] == original_fee
        assert refreshed["openings"] == original["openings"]
        assert driver(refreshed).get("pending_noncash_receivable", "0.00") == f"{pending}.00"
        assert await calculate(db, refreshed) == refreshed
        assert await db.general_ledger.count_documents({}) == 0
    run(scenario)


@pytest.mark.parametrize("method", ["bank_transfer", "card_terminal"])
def test_source_refresh_before_queued_delivery_keeps_the_native_job_idempotent(method, monkeypatch):
    from .test_operational_driver_review_mongo import run
    from .test_operational_balance_driver_responsibility import noncash_enabled, queued_noncash
    from operational_balance_store import STATES, read
    from operational_balance_sources import instant
    import store_delivery_noncash_post_inbox as inbox
    noncash_enabled(monkeypatch)

    async def scenario(db):
        original, aid = await queued_noncash(db, method)
        refreshed = await calculate(db, original)
        assert driver(refreshed)["pending_noncash_receivable"] == "200.00"
        await db[STATES].replace_one({"_id": "owner"}, refreshed)
        await inbox.ensure_indexes(db)
        counts = await inbox.run_once(db, clock=lambda: instant(NOW))
        event = await db.store_delivery_events.find_one({"id": "delivery-event"})
        assert counts["done"] == 1, event.get(inbox.JOB)
        saved = await read(db, "owner")
        assert driver(saved)["pending_noncash_receivable"] == "200.00"
        assert saved["openings"] == original["openings"] and saved["movements"] == original["movements"]
        assert (await inbox.run_once(db, clock=lambda: instant(NOW)))["claimed"] == 0
        assert await calculate(db, saved) == saved
    run(scenario)
