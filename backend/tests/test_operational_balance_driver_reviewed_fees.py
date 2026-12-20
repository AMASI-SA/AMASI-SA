"""An accountant's receipt decision does not revoke a completed driver's fee."""
from copy import deepcopy

import pytest

from test_operational_balance_verified_shipping_fees import fixture, calculated, review
from test_operational_balance_delivery_cutover import fee_total, DELIVERED, NOW


def decided_assignment(data, decision):
    assignment = data["store_delivery_assignments"][0]
    assignment.update(financial_source="operational", operational_event_id="a" * 64,
        operational_review_revision=1, operational_approval_status=decision,
        reviewed_at=NOW, reviewed_by="synthetic-accountant", payment_review_status=decision,
        payment_reviewed_at=NOW, payment_reviewed_by="synthetic-accountant")
    return assignment


@pytest.mark.parametrize("decision", ["approved", "rejected"])
def test_review_decision_keeps_original_native_delivery_fee_independent(decision):
    data = fixture()
    decided_assignment(data, decision)
    original = deepcopy(data)
    result = calculated(data)
    assert fee_total(result) == 10
    assert not review(result)
    assert result["engine"]["facts"]["native_driver_earning:100"]["earning_id"] == "earned-one"
    assert data == original
    assert calculated(data, result) == result


def test_rejected_receipt_resubmission_does_not_revoke_the_earned_fee():
    data = fixture()
    assignment = decided_assignment(data, "rejected")
    # Resubmission resets receipt status and retains the completed decision
    # metadata. It does not alter the original delivered service or earning.
    assignment["payment_review_status"] = "pending_accountant_review"
    result = calculated(data)
    assert fee_total(result) == 10
    assert not review(result)


@pytest.mark.parametrize("decision", ["approved", "rejected"])
def test_reviewed_assignment_keeps_the_existing_fee_and_provenance(decision):
    data = fixture()
    previous = calculated(data)
    decided_assignment(data, decision)
    result = calculated(data, previous)
    assert not review(result)
    assert result["engine"]["obligations"] == previous["engine"]["obligations"]
    assert result["engine"]["facts"] == previous["engine"]["facts"]
    assert fee_total(result) == 10


@pytest.mark.parametrize("patch", [
    {"operational_event_id": None}, {"operational_event_id": "unverified"},
    {"operational_review_revision": True}, {"operational_review_revision": 0},
    {"operational_approval_status": "pending"}, {"reviewed_by": ""},
    {"reviewed_at": "2026-10-04T00:00:00+00:00"},
    {"reviewed_at": "2026-10-08T00:00:00+00:00"},
    {"payment_reviewed_at": DELIVERED}, {"payment_reviewed_by": "different-accountant"},
    {"ledger_txn_group_id": "already-posted"}, {"accounting_operation_id": "native-operation"},
])
def test_unproved_operational_handoff_still_holds_the_fee(patch):
    data = fixture()
    decided_assignment(data, "approved").update(patch)
    result = calculated(data)
    assert fee_total(result) == 0
    assert review(result)[0]["reason"] == "driver_fee_evidence_conflict"


@pytest.mark.parametrize("patch", [
    {"amount": "11.00"}, {"driver_id": "other-driver"}, {"earned_at": NOW},
    {"financial_source": "operational"}, {"ledger_txn_group_id": "posted-earning"},
])
def test_review_metadata_cannot_authorize_a_changed_or_posted_native_earning(patch):
    data = fixture()
    decided_assignment(data, "approved")
    data["store_delivery_driver_earnings"][0].update(patch)
    assert fee_total(calculated(data)) == 0


@pytest.mark.parametrize("method", ["bank_transfer", "card_terminal"])
@pytest.mark.parametrize("decision", ["approved", "rejected"])
def test_real_receipt_writer_followed_by_source_refresh_accrues_fee_once(method, decision):
    from .test_operational_driver_review_mongo import run
    from .test_store_delivery_noncash_review import seed, START, NOW as REVIEW_NOW, DELIVERED as REVIEW_DELIVERED
    from operational_balance_store import STATES, read
    from operational_balance_sources import collect_sources
    from operational_balance_engine import reconcile
    import operational_driver_payment_review as service

    async def scenario(db):
        aid, payload = await seed(db, method)
        meta = {"financial_source": "store_delivery_operational",
                "financial_handoff_status": "pending_mz2_driver_balance_link", "accounting_status": "operational_only"}
        await db.store_delivery_assignments.update_one({"user_id": "owner", "id": aid},
            {"$set": {**meta, "delivery_fee_snapshot": 20,
                      "collection_method": method, "collection_amount": "200.00"}})
        await db.store_delivery_collections.update_one({"assignment_id": aid}, {"$set": meta})
        await db.unified_orders.update_one({"user_id": "owner"}, {"$set": {
            "raw_by_source.salla_direct.created_at": "2026-10-06T09:00:00+00:00"}})
        await db.store_delivery_driver_earnings.insert_one({**meta, "user_id": "owner", "id": "original-native-fee",
            "assignment_id": aid, "driver_id": "driver", "order_id": "order-1", "order_number": "1",
            "amount": 20, "status": "due", "earned_at": REVIEW_DELIVERED})
        await db[STATES].update_one({"_id": "owner"}, {"$set": {"engine.obligations": {}}})

        async def calculate(state):
            sources = await collect_sources(db, "owner", START, REVIEW_NOW, operational_state=state)
            return reconcile(state, sources, REVIEW_NOW)

        # The same complete native proof is eligible before the receipt decision.
        assert fee_total(await calculate(await read(db, "owner"))) == 20
        original_earnings = await db.store_delivery_driver_earnings.find({"user_id": "owner"}).to_list(None)
        if decision == "rejected":
            payload = payload.model_copy(update={"decision": decision, "note": "Synthetic receipt rejected"})
        await service.review_payment(db, owner="owner", actor="owner", assignment_id=aid,
                                     payload=payload, clock=REVIEW_NOW)
        saved = await read(db, "owner")
        assignment = await db.store_delivery_assignments.find_one({"user_id": "owner", "id": aid})
        assert assignment["financial_source"] == "operational"
        assert assignment["operational_approval_status"] == decision
        result = await calculate(saved)
        assert fee_total(result) == 20
        assert not review(result)
        assert not any(i["code"] == "operational_driver_responsibility_conflict"
                       for i in result["engine"]["issues"])
        pending = [r for r in result["engine"]["obligations"].values()
                   if r.get("kind") == "driver_review_responsibility"]
        if decision == "rejected":
            assert len(pending) == 1 and pending[0]["confirmed"] == "200.00"
            assert not result.get("driver_payment_review_facts")
        else:
            assert not pending
        assert result["engine"]["facts"]["native_driver_earning:order-1"]["earning_id"] == "original-native-fee"
        assert result["engine"]["obligations"]["shipping:order-1:base_shipping"]["confirmed"] == "20.00"
        assert result["movements"] == saved["movements"] and result["openings"] == saved["openings"]
        assert await calculate(result) == result
        assert await read(db, "owner") == saved
        assert await db.store_delivery_driver_earnings.find({"user_id": "owner"}).to_list(None) == original_earnings
        assert await db.general_ledger.count_documents({}) == 0
        assert await db.mz2_shipping_native_events_v2.count_documents({}) == 0

    run(scenario)
