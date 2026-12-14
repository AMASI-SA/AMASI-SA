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


def statement(*, amount="194.00", day="2026-10-06", provider="salla", direction="in",
              ref="SYNTHETIC-BANK-REFERENCE", currency="SAR", memo="HIDDEN MEMO"):
    from io import BytesIO
    from openpyxl import Workbook
    book = Workbook()
    book.active.append(["date", "amount", "direction", "description", "reference", "currency", "provider"])
    book.active.append([day, amount, direction, memo, ref, currency, provider])
    data = BytesIO()
    book.save(data)
    book.close()
    return data.getvalue()


@pytest.mark.parametrize("case", [
    "disabled", "unclassified", "auto", "bad_receipt", "second_receipt", "wrong_binding",
    "absent", "other_owner", "other_bank", "other_reference", "other_provider", "text_only",
    "outgoing", "wrong_date", "foreign", "gross", "order_share", "tampered_bytes",
    "tampered_row", "duplicate", "consumed", "courier", "inactive", "changed", "revoked",
    "two_legs", "one_leg_missing", "linked_receipt_changed", "direct", "partial",
    "duplicate_account", "courier_claim", "described_other", "shipping_claim", "same_content_other_file",
    "reference_reused", "statement_file_changed", "bank_closed", "missing_blob", "file_error",
])
def test_bank_evidence_uses_original_pooled_net_only(monkeypatch, case):
    from accounting_daily_movements import import_daily_movement_file, parse_daily_movement_xlsx
    from operational_driver_bank_store import MOVEMENTS
    assert os.environ.get("OPERATIONAL_TEST_MONGO_URI") == URI
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv("MEZAN_MONITOR_PROVIDER_BANK_EVIDENCE_READ_ENABLED", "0" if case == "disabled" else "1")

    async def execute(db):
        await start(db, "salla")
        await refresh(db, "owner", clock=T1)
        await db.salla_integrations.insert_one({"user_id": "owner", "status": "connected", "store_id": "123456"})
        doc = order_document("mada", "100.00", None)
        peer = order_document("mada", "100.00", None, number="8102")
        await db.unified_orders.insert_many([deepcopy(doc), peer])
        raw = doc["raw_by_source"]["salla_direct"]
        oid = raw["id"]
        await refresh(db, "owner", clock=T2)
        direct = case in ("direct", "partial")
        split = case in ("two_legs", "one_leg_missing")
        for i in range(2 if split else 1):
            share = "50.00" if split else "100.00"
            payout = movement()
            payout.update(request_id=f"payout-{i}", party_type="provider", party_id="salla",
                          direction="incoming", kind="settlement", amount="97.00" if split else "194.00",
                          actual_fee_amount="3.00" if split else "6.00",
                          reference="synthetic-bank-reference" if not i else "BANK-SECOND",
                          allocations=[{"obligation_id": "provider:" + identity, "amount": share}
                                       for identity in (oid, peer["salla_order_id"])])
            if direct:
                payout.update(amount="97.00" if case == "direct" else "47.00", actual_fee_amount="3.00",
                              allocations=[{"obligation_id": "provider:" + oid,
                                            "amount": "100.00" if case == "direct" else "50.00"}])
            await create_movement(db, "owner", "owner", payout, clock=T3)
        await refresh(db, "owner", clock=T4)
        auto = case in ("auto", "bad_receipt", "linked_receipt_changed")
        if auto:
            assert db.name.startswith("operational_balance_test_")
            await db.mz2_atomic_owners.insert_one({"_id": "owner", "revision": 0, "writes_paused": False})
        if auto or case == "wrong_binding":
            await db.accounting_provider_bank_bindings_v2.insert_one(dict(
                user_id="owner", provider="salla", verification_status="verified", identity_contract_version=1,
                bank_account_source="mz2_financial_accounts", bank_account_id="bank" if auto else "other"))
        changes = {
            "other_reference": {"ref": "WRONG"}, "other_provider": {"provider": "tabby"},
            "text_only": {"provider": "", "memo": "salla"}, "outgoing": {"direction": "out"},
            "wrong_date": {"day": "2026-10-05"}, "foreign": {"currency": "USD"},
            "gross": {"amount": "200.00"}, "order_share": {"amount": "100.00"},
            "direct": {"amount": "97.00"}, "partial": {"amount": "47.00"},
            "described_other": {"memo": "tabby"},
        }
        for i in range(0 if case == "absent" else 2 if case == "two_legs" else 1):
            content = statement(**({"ref": "BANK-SECOND" if i else "SYNTHETIC-BANK-REFERENCE",
                                    "amount": "97.00"} if split else changes.get(case, {})))
            imported = await import_daily_movement_file(db, owner="owner", actor={"id": "owner"},
                bank_account_id="bank", filename="HIDDEN.xlsx", content=content,
                parsed=parse_daily_movement_xlsx(content))
            assert imported["provider_receipts_created"] == int(auto)
        if case in ("other_owner", "other_bank", "tampered_row", "consumed"):
            await db.mz2_daily_movements.update_one({}, {"$set": {
                "other_owner": {"user_id": "another"}, "other_bank": {"bank_account_id": "wrong"},
                "tampered_row": {"row_no": 4}, "consumed": {"operational_event_id": "claimed"},
            }[case]})
        if case in ("duplicate", "courier"):
            other = await db.mz2_daily_movements.find_one({}, {"_id": 0})
            await db[MOVEMENTS if case == "courier" else "mz2_daily_movements"].insert_one(other)
        if case == "bad_receipt":
            await db.mz2_bank_receipts.update_one({}, {"$set": {"amount": "100.00"}})
        if case == "second_receipt":
            await db.mz2_bank_receipts.insert_one(dict(user_id="owner", bank_account_id="bank",
                                                       bank_reference="SYNTHETIC-BANK-REFERENCE"))
        if case == "duplicate_account":
            account = await db.mz2_financial_accounts.find_one({"id": "bank"}, {"_id": 0})
            await db.mz2_financial_accounts.insert_one(account)
        if case == "bank_closed":
            await db.mz2_financial_accounts.update_one({"id": "bank"}, {"$set": {"status": "archived"}})
        if case == "courier_claim":
            from operational_balance_store import digest
            from operational_driver_review_store import EVENTS
            key = digest(["owner", "bank", "bank_reference", "SYNTHETIC-BANK-REFERENCE"])
            await db[EVENTS].insert_one({"user_id": "owner", "_id": digest([
                "owner", "operational-driver-review-claim", "bank_reference", key])})
        if case == "shipping_claim":
            origin = await db.mz2_daily_movements.find_one({})
            await db.mz2_shipping_native_events_v2.insert_one({"user_id": "owner", "destination": {
                "source_namespace": "mz2_daily_movements", "source_record_id": origin["id"]}})
        if case in ("same_content_other_file", "reference_reused"):
            if case == "same_content_other_file":
                copy = await db.accounting_source_files.find_one({}, {"_id": 0})
                await db.accounting_source_files.insert_one(copy)
            else:
                copy = await db.mz2_daily_movements.find_one({}, {"_id": 0})
                await db.mz2_daily_movements.insert_one(dict(copy, reference="UNRELATED", id="different"))
        if case == "missing_blob":
            await db.accounting_source_files.delete_one({})
        if case == "file_error":
            await db.mz2_daily_movement_files.update_one({}, {"$set": {"error_count": 1}})
        if case == "tampered_bytes":
            await db.accounting_source_files.update_one({}, {"$set": {"content": statement(amount="100.00")}})
        if case == "inactive":
            await db.users.update_one({"id": "owner"}, {"$set": {"is_active": False}})
        calls = []

        async def get(database, owner, method, path, **kwargs):
            assert database is db and owner == "owner" and method == "GET" and path == "/orders/" + oid
            calls.append(path)
            if len(calls) == 2:
                if case == "changed":
                    await db.accounting_source_files.update_one({}, {"$set": {"content": b"changed"}})
                if case == "statement_file_changed":
                    await db.mz2_daily_movement_files.update_one({}, {"$set": {"uploaded_by": "other"}})
                if case == "linked_receipt_changed":
                    await db.mz2_bank_receipts.update_one({}, {"$set": {"status": "posted"}})
                if case == "revoked":
                    await db.users.update_one({"id": "owner"}, {"$set": {"role": "employee"}})
            return {"success": True, "data": deepcopy(raw)}

        async def authorize():
            return "owner"

        monkeypatch.setattr(service, "call_salla", get)
        before = await inventory(db)
        result = await read_one_paid_page(db, owner_id="owner", bound_owner_id="owner",
            authorize_owner=authorize, order_id=oid, order_number=doc["order_number"])
        assert len(calls) == 2 and result["recorded_principal_matched"] is True
        assert not result["financial_posting_performed"] and not result["findings"]
        assert all(secret not in repr(result).upper() for secret in ("HIDDEN", "SYNTHETIC-BANK", "BANK-SECOND"))
        allocation = result["saved_provider_allocation"]
        if direct:
            assert allocation["allocated"] == ("100.00" if case == "direct" else "50.00")
            assert allocation["bank_net"] == ("97.00" if case == "direct" else "47.00")
            assert allocation["actual_fee"] == "3.00"
            assert allocation["allocation_scope"] == ("full" if case == "direct" else "partial")
        else:
            assert allocation["allocated"] == "100.00" and allocation["bank_net"] is allocation["actual_fee"] is None
        matched = direct or case in ("unclassified", "auto", "two_legs")
        assert allocation["bank_statement_verified"] is matched, result
        if case == "disabled":
            assert "bank_evidence" not in result
        elif matched:
            assert result["bank_evidence"] == {"status": "matched", "scope": "imported_payout_net",
                                               "verified_movements": 2 if split else 1}
        else:
            assert result["bank_evidence"]["status"] in ("needs_review", "source_unavailable")
            assert result["bank_evidence"]["verified_movements"] is None
        if case in ("revoked", "changed", "linked_receipt_changed", "statement_file_changed"):
            assert result["bank_evidence"]["reason_code"] == "statement_evidence_changed"
        else:
            assert before == await inventory(db)

    run(execute)
