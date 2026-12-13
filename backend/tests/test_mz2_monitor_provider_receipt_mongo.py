"""Real isolated provider receipts, native settlement lifecycle and sealed journals."""
import os

import pytest
from fastapi import APIRouter, FastAPI
from httpx import ASGITransport, AsyncClient

from accounting_daily_movements import (
    ManualIncomingMovementIn, ProviderConfirmIn, confirm_daily_movement_provider,
    create_manual_incoming_movement, import_daily_movement_file, parse_daily_movement_xlsx,
)
from accounting_ledger_v2 import bounded_order_evidence_indexes_v2, reverse_journal_v2
from accounting_receipt_service import create_receipt, link_receipt
from accounting_settlement_currency_guard import build_currency_guarded_create
from accounting_settlement_import_guard import import_accounting_settlement_file
from accounting_settlement_lifecycle_routes import install_accounting_settlement_lifecycle_routes
from accounting_settlement_routes import _create_draft_from_file
from accounting_write_control import AccountingDatabase
from mz2_native_fixture import provision_native_opening
from operational_balance_service import create_movement, refresh
from test_mz2_monitor_paid_page_mongo import inventory, statement, URI
from test_operational_balance_order_page_payment_flow import T1, T2, T3, movement, run, start
from test_operational_balance_statement_intake import workbook, content

FLAG = "MEZAN_MONITOR_PROVIDER_RECEIPT_READ_ENABLED"
ACTOR = {"id": "owner"}
REF = "HIDDEN-REF-10000"
DAY = "2026-10-06"


def isolated():
    assert os.environ.get("OPERATIONAL_TEST_MONGO_URI") == os.environ.get("MONITOR_TEST_MONGO_URI") == URI


async def authorize():
    return "owner"


async def read(db, **kwargs):
    from operational_monitor_provider_receipt import read_one_provider_receipt
    before = await inventory(db)
    result = await read_one_provider_receipt(db, owner_id="owner", bound_owner_id="owner",
        authorize_owner=authorize, **kwargs)
    assert before == await inventory(db)
    assert result["financial_posting_performed"] is False and result["count"] is None
    assert not any(t in repr(result) for t in ("HIDDEN", "synthetic-account", "SYNTHETIC-WEEK", "8101", "8102"))
    return result


async def account_inflow(db):
    await start(db, "tamara")
    await refresh(db, "owner", clock=T1)
    payload = movement()
    payload.update(party_type="provider", party_id="tamara", kind="collection", direction="incoming",
                   amount="10000.00", business_date=DAY, reference=REF, note="HIDDEN")
    item = await create_movement(db, "owner", "owner", payload, on_account=True, clock=T2)
    assert not item["allocations"] and item["settlement_scope"] == "account"
    await refresh(db, "owner", clock=T3)
    return item["id"]


def test_accountant_receipt_is_recorded_without_order_assignment_or_any_workbook(monkeypatch):
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        ident = await account_inflow(db)
        result = await read(db, movement_id=ident)
        assert result["receipt_recorded"] is True and result["status"] == "recorded_on_account", result
        assert result["amount"] == "10000.00" and result["provider"] == "tamara"
        assert result["journal_verified"] is None and result["statement_verified"] is None
        assert result["order_allocation_verified"] is None
    run(execute)


async def voucher(db, source="manual"):
    await provision_native_opening(db, bank_balances={"bank": 0}, zero_accounts=[("bank", "cash", "main")], entries=[
        dict(entity_type="payment_gateway", entity_id="tamara", sub_account="receivable",
             side="debit", amount="10500.00"),
        dict(entity_type="equity", entity_id="opening_balance_equity", sub_account="main",
             side="credit", amount="10500.00")])
    await bounded_order_evidence_indexes_v2(db, install=True)
    await db.accounting_provider_bank_bindings_v2.insert_one(dict(user_id="owner", provider="tamara",
        bank_account_id="bank", verification_status="verified", bank_account_source="mz2_financial_accounts",
        identity_contract_version=1))
    if source in ("manual", "no_ref"):
        message = "HIDDEN manual credit"
        if source == "manual":
            message += " | reference: " + REF
        return await create_receipt(db, owner="owner", actor=ACTOR, provider="tamara", amount="10000.00",
            bank_message=message, received_on=DAY, request_id="synthetic-bank-request")
    if source in ("daily", "daily_later"):
        incoming = await create_manual_incoming_movement(db, owner="owner", actor=ACTOR,
            payload=ManualIncomingMovementIn(bank_account_id="bank", amount="10000.00", sender_name="تمارا",
                reference=REF, movement_date=DAY, notes="HIDDEN", request_id="manual-credit"))
        await confirm_daily_movement_provider(db, owner="owner", actor=ACTOR, movement_id=incoming["id"],
                                              payload=ProviderConfirmIn(provider="tamara", reason="confirmed"))
    if source in ("auto", "daily_later"):
        data = statement(amount="10000.00", day=DAY, provider="tamara", ref=REF)
        await import_daily_movement_file(db, owner="owner", actor=ACTOR, bank_account_id="bank",
            filename="HIDDEN-bank.xlsx", content=data, parsed=parse_daily_movement_xlsx(data))
    assert await db.mz2_bank_receipts.count_documents({}) == 1
    return await db.mz2_bank_receipts.find_one({"user_id": "owner"})


def provider_file():
    rows = [["2026-10-05", "HIDDEN-" + number, number, None, "PAY_BY_INSTALMENTS", "captured",
             "SAR", 5250, "Captured", 5250, "2026-10-05", 0, 4, 220, 220, 30, 5000, 4]
            for number in ("8101", "8102")]
    book = workbook("tamara", rows=rows)
    book.active.insert_rows(2)
    book.active["A2"], book.active["B2"] = "Statement Date", DAY
    return content(book)


async def settle(db, receipt, *, post=True, seed_orders=True):
    if seed_orders:
        await db.unified_orders.insert_many([{"user_id": "owner", "order_number": number}
                                             for number in ("8101", "8102")])
    imported = await import_accounting_settlement_file(db, "owner", filename="HIDDEN.xlsx",
                                                       content=provider_file(), provider_hint="tamara")
    source = await db.settlement_files.find_one({"id": imported["file_id"]})
    assert source["matched"] == 2 and source["totals"]["net"] == 10000
    draft = await build_currency_guarded_create(_create_draft_from_file)(
        db, owner_id="owner", actor=ACTOR, file_doc=source, bank_account_id="bank")
    linked = await link_receipt(db, owner="owner", actor=ACTOR, draft_id=draft["id"], receipt_id=receipt["id"])
    if not post:
        return linked
    router, app = APIRouter(), FastAPI()

    async def actor():
        return dict(ACTOR)

    install_accounting_settlement_lifecycle_routes(router, AccountingDatabase(db), actor)
    app.include_router(router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://synthetic") as client:
        for action in ("submit", "review", "post"):
            response = await client.post(f"/accounting-module/settlements/drafts/{draft['id']}/{action}", json={})
            assert response.status_code == 200, response.text
    posted = response.json()
    assert posted["status"] == "posted" and posted["ledger_txn_group_id"]
    return posted


@pytest.mark.parametrize("source", ["manual", "no_ref", "daily", "daily_later", "auto"])
def test_receipt_exists_before_provider_statement(monkeypatch, source):
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        receipt = await voucher(db, source)
        result = await read(db, receipt_id=receipt["id"])
        assert result["status"] == "waiting_statement" and result["receipt_recorded"] is True, result
        assert result["amount"] == "10000.00" and result["journal_verified"] is None
        assert result["statement_verified"] is None
    run(execute)


@pytest.mark.parametrize("source", ["manual", "daily", "auto", "linked"])
def test_native_receipt_tracks_one_inflow_through_real_statement_and_posting(monkeypatch, source):
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        receipt = await voucher(db, "manual" if source == "linked" else source)
        await settle(db, receipt, post=source != "linked")
        result = await read(db, receipt_id=receipt["id"])
        assert result["status"] == ("linked" if source == "linked" else "posted"), result
        assert result["receipt_recorded"] is True and result["statement_verified"] is True
        assert result["journal_verified"] is (None if source == "linked" else True)
        assert result["amount"] == "10000.00" and result["gross"] == "10500.00"
        assert result["fees_including_vat"] == "500.00" and result["order_allocation_verified"] is None
    run(execute)


@pytest.mark.parametrize("case", [
    "reversal", "extra_leg", "missing_leg", "wrong_bank_leg", "wrong_commission", "counterfeit_audit",
    "other_journal", "second_group", "reused_file", "duplicate_receipt", "wrong_link", "missing_file",
    "file_changed", "wrong_amount", "unmatched", "repeated_line", "wrong_order", "wrong_source_fee",
    "currency", "wrong_statement_date", "owner_drift", "tampered_provider", "wrong_bank", "fake_preview",
    "changed_between_reads", "authorization_lost", "request_conflict",
])
def test_one_credit_cannot_be_confirmed_from_conflicting_or_reversed_settlements(monkeypatch, case):
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        receipt = await voucher(db)
        rid = receipt["id"]
        draft = await settle(db, receipt)
        sid = draft["id"]
        fid, gid = draft["source_file_id"], draft["ledger_txn_group_id"]
        legs = db.accounting_general_ledger_v2
        group = {"txn_group_id": gid}
        bank_leg = {**group, "entity_type": "bank"}
        if case == "reversal":
            async with await db.client.start_session() as session:
                async with session.start_transaction():
                    await reverse_journal_v2(db, user_id="owner", actor_id="owner", actor_name="owner",
                        original_txn_group_id=gid, effective_at="2026-10-07T08:00:00Z",
                        reason="synthetic reversal", mongo_session=session)
        elif case == "extra_leg":
            row = await legs.find_one(bank_leg, {"_id": 0})
            row.update(id="second-leg", leg_no=99, entry_no=99999, leg_key="another")
            await legs.insert_one(row)
        elif case == "missing_leg":
            await legs.delete_one(bank_leg)
        elif case == "wrong_bank_leg":
            await legs.update_one(bank_leg, {"$set": {"entity_id": "other"}})
        elif case == "wrong_commission":
            await legs.update_one({**group, "metadata.role": "commission"},
                                  {"$set": {"amount": "500.00", "amount_minor": 50000}})
        elif case == "counterfeit_audit":
            await db.accounting_audit_log_v2.delete_one(group)
        elif case == "second_group":
            await db.accounting_journal_groups_v2.insert_one(dict(user_id="owner", operation_id=draft["operation_id"],
                txn_group_id="second", idempotency_key="other", metadata={"source_file_id": fid,
                "source_file_hash": draft["source_file_hash"]}))
        elif case == "reused_file":
            await db.accounting_settlements_v2.insert_one(dict(id="other", user_id="owner", provider="tamara",
                source_file_id=fid, idempotency_key="second", statement_reference="OTHER"))
        elif case == "request_conflict":
            await db.mz2_bank_receipt_requests.update_one({"receipt_id": rid}, {"$set": {"fingerprint": "wrong"}})
        elif case == "duplicate_receipt":
            await db.mz2_bank_receipts.insert_one(dict(user_id="owner", id="other", bank_account_id="bank",
                                                       bank_reference=REF))
        elif case == "missing_file":
            await db.accounting_source_files.delete_one({"file_id": fid})
        elif case == "file_changed":
            await db.accounting_source_files.update_one({"file_id": fid}, {"$set": {"content": b"invalid"}})
        elif case in ("unmatched", "wrong_order", "wrong_source_fee"):
            await db.settlement_entries.update_one({"file_id": fid}, {"$set": {
                "unmatched": {"matched": False}, "wrong_order": {"order_number": "12345"},
                "wrong_source_fee": {"actual_payment_fee": 221.00}}[case]})
        elif case == "repeated_line":
            row = await db.settlement_entries.find_one({"file_id": fid}, {"_id": 0})
            await db.settlement_entries.insert_one(dict(row, id="repeat"))
        elif case in ("owner_drift", "tampered_provider", "wrong_bank"):
            await db.mz2_bank_receipts.update_one({"id": rid}, {"$set": {
                "owner_drift": {"user_id": "other"}, "tampered_provider": {"provider": "tabby"},
                "wrong_bank": {"bank_account_id": "other"}}[case]})
        elif case not in ("changed_between_reads", "authorization_lost"):
            await db.accounting_settlements_v2.update_one({"id": sid}, {"$set": {
                "other_journal": {"ledger_txn_group_id": "other"},
                "wrong_link": {"bank_receipt_id": "other"},
                "wrong_amount": {"amounts.reported_net": 9999.99},
                "currency": {"currency": "USD"},
                "wrong_statement_date": {"statement_date": "2026-10-05"},
                "fake_preview": {"posted_preview.balanced": False}}[case]})
        if case in ("changed_between_reads", "authorization_lost"):
            from operational_monitor_provider_receipt import read_one_provider_receipt
            calls = []

            async def change():
                calls.append(True)
                if len(calls) == 2:
                    if case == "authorization_lost":
                        await db.users.update_one({"id": "owner"}, {"$set": {"is_active": False}})
                    else:
                        await legs.delete_one(bank_leg)
                return "owner"

            result = await read_one_provider_receipt(db, owner_id="owner", bound_owner_id="owner",
                authorize_owner=change, receipt_id=rid)
            assert len(calls) == 2 and result["receipt_recorded"] is None
        else:
            result = await read(db, receipt_id=rid)
        assert result["status"] in ("needs_review", "source_unavailable"), result
        assert result["journal_verified"] is None
        if case == "reversal":
            assert result["reason_code"] == "receipt_journal_reversed" and result["receipt_recorded"] is True
    run(execute)


def test_disabled_or_unbound_receipt_probe_never_reads_the_database(monkeypatch):
    import asyncio
    from operational_monitor_provider_receipt import read_one_provider_receipt
    args = dict(owner_id="owner", bound_owner_id="owner", authorize_owner=authorize, receipt_id="receipt")
    monkeypatch.delenv(FLAG, raising=False)
    assert asyncio.run(read_one_provider_receipt(None, **args))["enabled"] is False
    monkeypatch.setenv(FLAG, "1")
    for patch in ({"receipt_id": None}, {"receipt_id": {"$gt": ""}}, {"movement_id": "also"},
                  {"bound_owner_id": "another"}):
        with pytest.raises(ValueError):
            asyncio.run(read_one_provider_receipt(None, **{**args, **patch}))


@pytest.mark.parametrize("case", ["posted", "redistributed", "disabled", "reversed"])
def test_paid_page_bank_match_checks_each_statement_share_and_one_journal(monkeypatch, case):
    from copy import deepcopy
    from operational_monitor_paid_page_probe import FLAG as DETAIL, BANK_FLAG, read_one_paid_page
    from salla_integration import service
    from test_operational_balance_order_page_payment_flow import order_document, T4
    isolated()
    monkeypatch.setenv(DETAIL, "1")
    monkeypatch.setenv(BANK_FLAG, "1")
    monkeypatch.setenv(FLAG, "0" if case == "disabled" else "1")

    async def execute(db):
        await start(db, "tamara")
        await refresh(db, "owner", clock=T1)
        await db.salla_integrations.insert_one({"user_id": "owner", "status": "connected", "store_id": "123456"})
        amounts = ("5200.00", "5300.00") if case == "redistributed" else ("5250.00", "5250.00")
        docs, allocations = [], []
        for number, value in zip(("8101", "8102"), amounts):
            doc = order_document("tamara", value, None, number=number)
            doc["raw_by_source"]["salla_direct"]["total"]["amount"] = value
            docs.append(doc)
            allocations.append({"obligation_id": "provider:" + doc["salla_order_id"], "amount": value})
        raw = deepcopy(docs[0]["raw_by_source"]["salla_direct"])
        await db.unified_orders.insert_many(docs)
        await refresh(db, "owner", clock=T2)
        payload = movement()
        payload.update(party_type="provider", party_id="tamara", direction="incoming", kind="settlement",
                       amount="10000.00", actual_fee_amount="500.00", reference=REF, allocations=allocations)
        await create_movement(db, "owner", "owner", payload, clock=T3)
        await refresh(db, "owner", clock=T4)
        receipt = await voucher(db, "auto")
        draft = await settle(db, receipt, seed_orders=False)
        if case == "reversed":
            async with await db.client.start_session() as session:
                async with session.start_transaction():
                    await reverse_journal_v2(db, user_id="owner", actor_id="owner", actor_name="owner",
                        original_txn_group_id=draft["ledger_txn_group_id"], effective_at="2026-10-07T08:00:00Z",
                        reason="synthetic reversal", mongo_session=session)

        async def get(database, owner, method, path, **kwargs):
            assert database is db and owner == "owner" and method == "GET" and path == "/orders/" + raw["id"]
            return {"success": True, "data": deepcopy(raw)}

        monkeypatch.setattr(service, "call_salla", get)
        before = await inventory(db)
        result = await read_one_paid_page(db, owner_id="owner", bound_owner_id="owner", authorize_owner=authorize,
                                          order_id=raw["id"], order_number="8101")
        assert before == await inventory(db)
        assert result["recorded_principal_matched"] is True and not result["financial_posting_performed"], result
        assert result["bank_evidence"]["status"] == ("matched" if case == "posted" else "needs_review"), result
        assert result["saved_provider_allocation"]["bank_statement_verified"] is (case == "posted")
        assert "HIDDEN" not in repr(result)
    run(execute)


@pytest.mark.parametrize("case", ["different", "normalized_duplicate", "no_reference", "another_owner", "stale"])
def test_manual_account_credit_identity_is_independent_of_amount(monkeypatch, case):
    from operational_monitor_provider_receipt import read_one_provider_receipt
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        ident = await account_inflow(db)
        payload = movement()
        payload.update(request_id="second-credit", party_type="provider", party_id="tamara",
                       kind="collection", direction="incoming", amount="10000.00", business_date=DAY,
                       reference=REF.lower() if case == "normalized_duplicate" else "HIDDEN-OTHER")
        if case == "no_reference":
            payload["reference"] = ""
        second = await create_movement(db, "owner", "owner", payload, on_account=True, clock=T3)
        if case == "another_owner":
            async def other():
                return "other"
            result = await read_one_provider_receipt(db, owner_id="other", bound_owner_id="other",
                                                     authorize_owner=other, movement_id=ident)
        elif case == "stale":
            calls = []
            async def refresh_during_check():
                calls.append(True)
                if len(calls) == 2:
                    await refresh(db, "owner", clock="2026-10-06T12:00:00+00:00")
                return "owner"
            result = await read_one_provider_receipt(db, owner_id="owner", bound_owner_id="owner",
                authorize_owner=refresh_during_check, movement_id=ident)
        else:
            result = await read(db, movement_id=second["id"])
        if case in ("different", "no_reference"):
            assert result["status"] == "recorded_on_account", result
            assert result["amount"] == "10000.00" and result["statement_verified"] is None
        else:
            assert result["receipt_recorded"] is None and "amount" not in result, result
            if case == "normalized_duplicate":
                assert result["reason_code"] == "account_receipt_duplicate"
            if case == "stale":
                assert result["reason_code"] == "receipt_changed_during_read"
    run(execute)
