"""Isolated Mezan refresh -> source-audit recheck. Synthetic Salla transport only."""
import os
from copy import deepcopy

import pytest

from operational_balance_service import create_movement, refresh
from operational_monitor_native_salla_audit_store import stage_native_salla_source_audit, COLLECTION
from operational_monitor_native_salla_gaps import FLAG as SCAN, collect_native_salla_day_windows
from operational_monitor_paid_page_probe import FLAG, read_one_paid_page
from salla_integration import service
from test_operational_balance_order_page_payment_flow import (
    START, T1, T2, T3, T4, movement, order_document, remaining_action, run, start,
)

URI = "mongodb://127.0.0.1:27306/?replicaSet=monitoracceptance"


async def inventory(db):
    return {name: await db[name].find({}).sort("_id").to_list(None)
            for name in await db.list_collection_names()}


@pytest.mark.parametrize("scenario", [
    "absent", "synced_unposted", "synced_posted", "increment", "foreign_copy",
    "tampered_audit", "wrong_number", "foreign_owner", "changed_ledger", "settled", "part_settled", "pooled",
])
def test_paid_detail_is_rechecked_after_original_discovery_without_any_writes(monkeypatch, scenario):
    assert os.environ.get("MONITOR_TEST_MONGO_URI") == os.environ.get("OPERATIONAL_TEST_MONGO_URI") == URI
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(SCAN, "1")

    async def execute(db):
        await start(db, "salla")
        await refresh(db, "owner", clock=T1)
        await db.salla_integrations.insert_one({"user_id": "owner", "status": "connected", "store_id": "123456"})
        doc = order_document("mada", "100.00", None)
        raw = doc["raw_by_source"]["salla_direct"]
        raw["customer"] = {"name": "HIDDEN CUSTOMER"}
        oid, number = raw["id"], doc["order_number"]
        calls = []

        async def authorize():
            return "owner"

        async def get(database, owner, method, path, **kwargs):
            assert database is db and owner == "owner" and method == "GET"
            calls.append(path)
            if path == "/orders":
                return {"success": True, "data": [{k: raw[k] for k in ("id", "reference_id", "created_at")}],
                    "pagination": {"total": 1, "currentPage": 1, "totalPages": 1}}
            assert path == "/orders/" + oid
            if scenario == "changed_ledger" and len(calls) == 3:
                await refresh(db, "owner", clock=T4)  # Simulate a concurrent normal posting.
            return {"success": True, "data": deepcopy(raw)}

        monkeypatch.setattr(service, "call_salla", get)
        auth = dict(owner_id="owner", bound_owner_id="owner", authorize_owner=authorize)
        source = await collect_native_salla_day_windows(db, **auth, opening_at=START,
            from_date="2026-10-05", to_date="2026-10-05")
        audit = await stage_native_salla_source_audit(db, owner_id="owner", bound_owner_id="owner",
            source=source, observed_at=T1)
        args = dict(**auth, order_id=oid, order_number=number, audit_generation=audit["generation"])
        settling = scenario in ("settled", "part_settled", "pooled")
        if settling or scenario.startswith("synced") or scenario in ("increment", "changed_ledger"):
            await db.unified_orders.insert_one(deepcopy(doc))
        if scenario == "pooled":
            peer = order_document("mada", "100.00", None, number="8102")
            await db.unified_orders.insert_one(peer)
        if settling or scenario in ("synced_posted", "increment", "changed_ledger"):
            await refresh(db, "owner", clock=T2)
        if settling:
            gross, net = ("100.00", "97.00") if scenario == "settled" else ("50.00", "47.00")
            payout = movement()
            payout.update(request_id="mock-payout", party_type="provider", party_id="salla",
                          direction="incoming", kind="settlement", amount=net, actual_fee_amount="3.00",
                          reference="SYNTHETIC-BANK-REFERENCE",
                          allocations=[{"obligation_id": "provider:" + oid, "amount": gross}])
            if scenario == "pooled":
                payout.update(amount="194.00", actual_fee_amount="6.00", allocations=[
                    {"obligation_id": "provider:" + peer["salla_order_id"], "amount": "100.00"},
                    {"obligation_id": "provider:" + oid, "amount": "100.00"},
                ])
            original = await create_movement(db, "owner", "owner", payout, clock=T3)
            assert (await create_movement(db, "owner", "owner", payout, clock=T3))["id"] == original["id"]
            await refresh(db, "owner", clock=T4)
        if scenario == "increment":
            raw["total"]["amount"] = "132.68"
            raw["updated_at"] = T2
            raw["payment_actions"]["remaining_action"] = remaining_action("132.68", "0.00")
            await db.unified_orders.update_one({"order_number": number},
                {"$set": {"raw_by_source.salla_direct": deepcopy(raw)}})
            await refresh(db, "owner", clock=T3)
        if scenario == "foreign_copy":
            await db.unified_orders.insert_one(dict(doc, user_id="another"))
        if scenario in ("tampered_audit", "foreign_owner"):
            patch = {"fingerprint": "0" * 64} if scenario == "tampered_audit" else {"owner_id": "other"}
            await db[COLLECTION].update_one({"_id": audit["generation"]}, {"$set": patch})
        if scenario == "wrong_number":
            args["order_number"] = "999"
        before = await inventory(db)
        if scenario in ("tampered_audit", "foreign_owner", "wrong_number"):
            with pytest.raises(ValueError):
                await read_one_paid_page(db, **args)
            assert calls == ["/orders"]
        elif scenario == "changed_ledger":
            from fastapi import HTTPException
            with pytest.raises(HTTPException) as error:
                await read_one_paid_page(db, **args)
            assert error.value.status_code == 409
            return
        else:
            result = await read_one_paid_page(db, **args)
            assert result["saved_absence_rechecked"] and not result["financial_posting_performed"]
            assert "HIDDEN CUSTOMER" not in repr(result) and result["count"] is None
            assert calls == ["/orders", "/orders/" + oid, "/orders/" + oid]
            if scenario == "pooled":
                assert result["saved_provider_allocation"] == {
                    "currency": "SAR", "allocated": "100.00", "actual_fee": None, "bank_net": None,
                    "allocation_scope": "full", "bank_statement_verified": False, "pooled_movements": 1,
                }
                assert "SYNTHETIC-BANK-REFERENCE" not in repr(result)
            elif settling:
                assert result["saved_provider_allocation"] == {
                    "currency": "SAR", "allocated": gross, "actual_fee": "3.00", "bank_net": net,
                    "allocation_scope": "full" if scenario == "settled" else "partial",
                    "bank_statement_verified": False,
                }
                assert "SYNTHETIC-BANK-REFERENCE" not in repr(result)
            if settling or scenario in ("synced_posted", "increment"):
                assert result["recorded_principal_matched"] is True, result
                assert not result["findings"]
            else:
                code = ("paid_page_recording_unverified" if scenario == "synced_unposted"
                        else "paid_page_order_absent_from_mezan")
                assert result["findings"][0]["reason_code"] == code, result
        assert before == await inventory(db)

    run(execute)
