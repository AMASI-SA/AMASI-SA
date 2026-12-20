"""A later real synthetic approval cannot erase the delivered month's reserve."""
import pytest

from operational_balance_access import load_access, OWNER_RESOURCE
from operational_balance_service import report
from operational_balance_store import STATES, read
from operational_driver_monthly import build_month, driver_monthly_rows
from operational_workspace_projection import statement
import operational_driver_payment_review as review_service
from .test_store_delivery_noncash_review import seed, START, NOW
from .test_operational_driver_review_mongo import run


async def prepare(db, method):
    from operational_driver_responsibility import register_pending
    assignment, payload = await seed(db, method)
    await db.unified_orders.update_one({"user_id": "owner", "order_number": "1"},
        {"$set": {"raw_by_source.salla_direct.created_at": "2026-10-06T09:00:00+00:00"}})
    state = await read(db, "owner")
    review, _, collection, _, event, _ = await review_service._evidence(db, "owner", assignment, state, NOW)
    key, _ = register_pending(state, event, review, collection,
        event_id="synthetic-new-delivery", cutoff=START, as_of=NOW)
    await db[STATES].replace_one({"_id": "owner", "owner_id": "owner"}, state)
    return assignment, payload, key, state


@pytest.mark.parametrize("method", ["bank_transfer", "card_terminal"])
def test_original_reserve_and_approval_release_remain_in_their_actual_riyadh_months(method):
    async def scenario(db):
        assignment, payload, source_key, before = await prepare(db, method)
        await review_service.review_payment(db, owner="owner", actor="owner", assignment_id=assignment,
            payload=payload, clock="2026-11-03T12:00:00+00:00")
        saved = await read(db, "owner")
        computed = report(saved)
        resource = {"kind": "store_driver", "id": "driver", "name": "Synthetic driver", "currency": "SAR",
                    "access": dict(OWNER_RESOURCE), "balance": {"amount": "20.00", "side": "for_party"}}
        policy = await load_access(db, {"id": "owner"}, "owner")
        rows = driver_monthly_rows(saved, computed, resource, policy, require_complete=True)
        reserve = next(row for row in rows if row["id"] == source_key)
        release = next(row for row in rows if row["reason"] == "driver_responsibility_release")
        assert reserve["amount"] == release["amount"] == "200.00"
        assert reserve["business_date"] == "2026-10-06" and release["business_date"] == "2026-11-03"
        assert reserve["side"] == "for_us" and release["side"] == "for_party"
        assert release["source_entry_id"] == reserve["id"]
        october = build_month(rows, driver_id="driver", name="Synthetic driver", month="2026-10",
            revision=saved["revision"], as_of=saved["engine"]["as_of"], started_at=saved["started_at"],
            session_scope="test", current_month="2026-11")
        november = build_month(rows, driver_id="driver", name="Synthetic driver", month="2026-11",
            revision=saved["revision"], as_of=saved["engine"]["as_of"], started_at=saved["started_at"],
            session_scope="test", current_month="2026-11", predecessor=october)
        assert october["closing"]["pending"] == "200.00" and october["closing"]["net"] == "-180.00"
        assert november["opening"] == october["closing"]
        assert november["monthly"]["pending_released"] == "200.00"
        assert november["closing"]["net"] == "20.00" and november["pending_count"] == 0
        assert november["through_date"] == "2026-11-03"
        assert november["source_through_date"] == "2026-10-07" and not november["can_close"]
        arbitrary = statement(resource, rows, date_from="2026-11-02", date_to="2026-11-04", actor={"id": "owner"},
            generated_at="2026-11-04T12:00:00+00:00", purpose="print", started_at=saved["started_at"], already_projected=True)
        assert arbitrary["opening_balance"] == "-180.00" and arbitrary["closing_balance"] == "20.00"
        assert saved["openings"] == before["openings"]
        assert saved["engine"]["obligations"]["shipping:order-1"] == before["engine"]["obligations"]["shipping:order-1"]
    run(scenario)


@pytest.mark.parametrize("location", ["courier", "company"])
def test_corrected_cash_uses_original_reserve_and_new_locked_amount_at_approval(location, monkeypatch):
    from uuid import uuid4
    from .test_courier_payment_corrections import correction_seed
    import operational_driver_payment_correction as correction
    monkeypatch.setattr(correction, "now", lambda: "2026-11-03T12:00:00+00:00")
    async def scenario(db):
        assignment = await correction_seed(db)
        # A separately proved earlier payment changed the source remaining COD.
        await db.unified_orders.update_one({"user_id": "owner"}, {"$set": {
            "remaining_amount": 150, "raw_by_source.salla_direct.payment.paid_amount": "150.00"}})
        choice = await correction.options(db, principal={"id": "owner"}, assignment_id=assignment)
        assert choice["amount"] == "150.00"
        common = {"expected_review_revision": choice["expected_review_revision"],
            "expected_source_hash": choice["expected_source_hash"], "expected_financial_source": "operational",
            "expected_session_scope": choice["session_scope"]}
        await correction.save(db, principal={"id": "owner"}, assignment_id=assignment,
            payload=correction.CorrectionInput(request_id=uuid4(), payment_method="cash", cash_location=location,
                destination_id="cash" if location == "company" else None, cash_received_confirmed=location == "company",
                reason="Synthetic source payment correction", **common))
        fresh = await correction.options(db, principal={"id": "owner"}, assignment_id=assignment)
        await correction.finalize(db, principal={"id": "owner"}, assignment_id=assignment,
            payload=correction.FinalizeInput(request_id=uuid4(), expected_review_revision=fresh["expected_review_revision"],
                expected_source_hash=fresh["expected_source_hash"], expected_financial_source="operational",
                expected_session_scope=fresh["session_scope"]))
        state = await read(db, "owner")
        cash = "150.00" if location == "courier" else "0.00"
        net = "-130.00" if location == "courier" else "20.00"
        resource = {"kind": "store_driver", "id": "driver", "name": "Synthetic driver", "currency": "SAR",
            "access": dict(OWNER_RESOURCE), "position_balance": "130.00" if location == "courier" else "-20.00"}
        policy = await load_access(db, {"id": "owner"}, "owner")
        rows = driver_monthly_rows(state, report(state), resource, policy, require_complete=True)
        reserve = next(row for row in rows if row["reason"] == "driver_review_responsibility")
        release = next(row for row in rows if row["reason"] == "driver_responsibility_release")
        assert reserve["amount"] == release["amount"] == "200.00"
        november = build_month(rows, driver_id="driver", name="Synthetic driver", month="2026-11",
            revision=state["revision"], as_of=state["engine"]["as_of"], started_at=state["started_at"],
            session_scope="test", current_month="2026-11")
        assert november["opening"]["pending"] == "200.00" and november["opening"]["cash"] == "0.00"
        assert november["monthly"]["cash_collected"] == "150.00"
        assert november["closing"]["cash"] == cash and november["closing"]["net"] == net
        assert november["monthly"]["pending_released"] == "200.00"
    run(scenario)


@pytest.mark.parametrize("amount", ["150.00", "200.00"])
def test_existing_manual_full_or_partial_release_preserves_original_month_and_residual(amount):
    from operational_manual_receipt_review import approve, process_one
    async def scenario(db):
        assignment, _, source_key, _ = await prepare(db, "bank_transfer")
        await db.store_delivery_payment_reviews.update_one({"assignment_id": assignment}, {"$set": {"amount": amount}})
        ack = await approve(db, principal={"id": "owner"}, assignment_id=assignment, clock="2026-11-03T12:00:00+00:00")
        result = await process_one(db, owner="owner", event_id=ack["event_id"])
        assert result["status"] == "posted", result
        state = await read(db, "owner")
        from decimal import Decimal
        remaining = Decimal(200) - Decimal(amount)
        net = Decimal(20) - remaining
        resource = {"kind": "store_driver", "id": "driver", "name": "Synthetic driver", "currency": "SAR",
            "access": dict(OWNER_RESOURCE), "balance": {"amount": format(abs(net), ".2f"),
                "side": "for_party" if net >= 0 else "for_us"}}
        policy = await load_access(db, {"id": "owner"}, "owner")
        rows = driver_monthly_rows(state, report(state), resource, policy, require_complete=True)
        reserve = next(row for row in rows if row["id"] == source_key)
        release = next(row for row in rows if row["reason"] == "driver_responsibility_release")
        assert reserve["amount"] == "200.00" and release["amount"] == amount
        november = build_month(rows, driver_id="driver", name="Synthetic driver", month="2026-11",
            revision=state["revision"], as_of=state["engine"]["as_of"], started_at=state["started_at"],
            session_scope="test", current_month="2026-11")
        assert november["opening"]["pending"] == "200.00"
        assert november["closing"]["pending"] == format(remaining, ".2f")
        assert november["closing"]["net"] == format(net, ".2f")
        assert november["monthly"]["pending_released"] == amount
        if remaining:
            assert november["pending_cases"] == [{"assignment_id": assignment, "order_number": "1",
                "amount": "50.00", "currency": "SAR", "review_status": "approved",
                "can_correct": False, "can_approve": False,
                "reason": "approved_partial_responsibility_remaining"}]
            assert november["pending_count"] == 1
        else:
            assert november["pending_cases"] == [] and november["pending_count"] == 0
    run(scenario)
