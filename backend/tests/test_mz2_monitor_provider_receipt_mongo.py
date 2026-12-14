"""Real isolated provider receipts, native settlement lifecycle and sealed journals."""
import os
from decimal import Decimal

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


@pytest.mark.parametrize("variation,requires_review", [
    ("same_bank_reference", True),
    ("case_and_whitespace", True),
    ("same_reference_different_amount", True),
    ("different_bank", False),
    ("different_owner", False),
    ("different_reference", False),
])
def test_on_account_credit_flags_native_voucher_overlap_without_new_posting(monkeypatch, variation, requires_review):
    from operational_financial_position_state import read_financial_position_state

    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        movement_id = await account_inflow(db)
        state = await read_financial_position_state(db, "owner")
        movement_row = next(row for row in state["movements"] if row["id"] == movement_id)
        native = dict(user_id="owner", id="other-native-voucher", provider="tamara",
                      bank_account_id=movement_row["bank_id"], bank_reference=REF,
                      amount="10000.00", received_on=DAY)
        if variation == "case_and_whitespace":
            native["bank_reference"] = "  hidden-ref-10000  "
        elif variation == "same_reference_different_amount":
            native["amount"] = "9999.99"
        elif variation == "different_bank":
            native["bank_account_id"] = "another-bank"
        elif variation == "different_owner":
            native["user_id"] = "another-owner"
        elif variation == "different_reference":
            native["bank_reference"] = "OTHER-REF"
        await db.mz2_bank_receipts.insert_one(native)
        result = await read(db, movement_id=movement_id)
        assert result["receipt_recorded"] is True and result["amount"] == "10000.00", result
        assert result["provider"] == "tamara" and result["currency"] == "SAR"
        if requires_review:
            assert result["status"] == "needs_review"
            assert result["reason_code"] == "account_receipt_native_overlap"
        else:
            assert result["status"] == "recorded_on_account"
            assert "reason_code" not in result
        assert result["journal_verified"] is None and result["financial_posting_performed"] is False
    run(execute)


async def voucher(db, source="manual", *, provider="tamara", amount="10000.00"):
    await provision_native_opening(db, bank_balances={"bank": 0}, zero_accounts=[("bank", "cash", "main")], entries=[
        dict(entity_type="payment_gateway", entity_id=provider, sub_account="receivable",
             side="debit", amount="10500.00"),
        dict(entity_type="equity", entity_id="opening_balance_equity", sub_account="main",
             side="credit", amount="10500.00")])
    await bounded_order_evidence_indexes_v2(db, install=True)
    await db.accounting_provider_bank_bindings_v2.insert_one(dict(user_id="owner", provider=provider,
        bank_account_id="bank", verification_status="verified", bank_account_source="mz2_financial_accounts",
        identity_contract_version=1))
    if source in ("manual", "no_ref"):
        message = "HIDDEN manual credit"
        if source == "manual":
            message += " | reference: " + REF
        return await create_receipt(db, owner="owner", actor=ACTOR, provider=provider, amount=amount,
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


async def settle(db, receipt, *, post=True, seed_orders=True, data=None, refund_ids=(), matched=2,
                 refund_rows=()):
    if seed_orders:
        await db.unified_orders.insert_many([{"user_id": "owner", "order_number": number}
                                             for number in ("8101", "8102")])
    imported = await import_accounting_settlement_file(db, "owner", filename="HIDDEN.xlsx",
                                                       content=data or provider_file(), provider_hint=receipt["provider"])
    source = await db.settlement_files.find_one({"id": imported["file_id"]})
    assert source["matched"] == matched and Decimal(str(source["totals"]["net"])) == Decimal(receipt["amount"])
    draft = await build_currency_guarded_create(_create_draft_from_file)(
        db, owner_id="owner", actor=ACTOR, file_doc=source, bank_account_id="bank")
    if refund_ids or refund_rows:
        from accounting_order_refunds import link_statement_refund
        if refund_ids:
            row = await db.settlement_entries.find_one({"file_id": source["id"], "event_type": "refund"})
            await link_statement_refund(db, owner="owner", actor=ACTOR, draft_id=draft["id"],
                                        entry_id=row["id"], refund_ids=refund_ids)
        if refund_rows:
            rows = await db.settlement_entries.find({"file_id": source["id"], "event_type": "refund"}).to_list(30)
            used = set()
            for spec in refund_rows:
                assert len(spec) in (2, 3)
                amount, identities = spec[:2]
                event_date = spec[2] if len(spec) == 3 else None
                matches = [row for row in rows if row["id"] not in used
                           and Decimal(str(row["actual_partial_refund_amount"])) == Decimal(str(amount))
                           and (event_date is None or
                                row.get("event_date", row["settlement_date"]) == event_date)]
                assert len(matches) == 1, "ambiguous_refund_row_in_fixture"
                row = matches[0]
                await link_statement_refund(db, owner="owner", actor=ACTOR, draft_id=draft["id"],
                                            entry_id=row["id"], refund_ids=identities)
                used.add(row["id"])
            assert len(used) == len(rows)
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


@pytest.mark.parametrize("variation,needs_review", [
    ("same_ref_different_case", True),
    ("same_ref_surrounding_spaces", True),
    ("same_ref_different_amount", True),
    ("other_bank", False),
    ("other_owner", False),
    ("different_reference", False),
])
def test_native_receipt_normalized_reference_collision_review_only(monkeypatch, variation, needs_review):
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        receipt = await voucher(db)
        await settle(db, receipt)
        duplicate = dict(user_id="owner", id="second-bank-document", provider="tamara",
                         bank_account_id=receipt["bank_account_id"],
                         bank_reference=receipt["bank_reference"], amount=receipt["amount"])
        if variation == "same_ref_different_case":
            duplicate["bank_reference"] = REF.lower()
        elif variation == "same_ref_surrounding_spaces":
            duplicate["bank_reference"] = "  " + REF.lower() + "  "
        elif variation == "same_ref_different_amount":
            duplicate["amount"] = "9999.99"
        elif variation == "other_bank":
            duplicate["bank_account_id"] = "unrelated-bank"
        elif variation == "other_owner":
            duplicate["user_id"] = "another-owner"
        elif variation == "different_reference":
            duplicate["bank_reference"] = "OTHER-REFERENCE"
        await db.mz2_bank_receipts.insert_one(duplicate)
        result = await read(db, receipt_id=receipt["id"])
        assert result["financial_posting_performed"] is False
        assert result["amount"] == receipt["amount"] and result["provider"] == receipt["provider"]
        assert result["currency"] == "SAR"
        if needs_review:
            assert result["status"] == "needs_review" and result["receipt_recorded"] is True, result
            assert result["reason_code"] == "receipt_duplicate" and result["journal_verified"] is None
            assert result["statement_verified"] is None
        else:
            assert result["status"] == "posted" and result["receipt_recorded"] is True, result
            assert result["journal_verified"] is True and result["statement_verified"] is True
    run(execute)


def test_native_bank_reference_pattern_is_not_an_unescaped_regular_expression():
    import re
    from operational_monitor_provider_receipt import _ref_pattern
    pattern = _ref_pattern("REF.+(2026)")
    assert re.fullmatch(pattern, "  ref.+(2026)  ", flags=re.IGNORECASE)
    assert not re.fullmatch(pattern, "REFfoo(2026)", flags=re.IGNORECASE)


def test_owner_receipt_batch_reads_native_posted_record_without_new_financial_writes(monkeypatch):
    from operational_monitor_provider_receipt_batch import inspect_provider_receipt_sample

    isolated()
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv("MEZAN_MONITOR_PROVIDER_RECEIPT_BATCH_ENABLED", "1")

    async def execute(db):
        receipt = await voucher(db)
        await settle(db, receipt)
        before = await inventory(db)
        result = await inspect_provider_receipt_sample(
            db, owner_id="owner", bound_owner_id="owner", authorize_owner=authorize)
        assert before == await inventory(db)
        assert result["status"] == "sampled" and result["coverage"] == "partial", result
        assert result["count"] is None and result["inspected_receipts"] == 1
        assert result["observed_count"] == 0 and result["findings"] == []
        assert result["source_reads_performed"] is True
        assert result["source_full_inventory_verified"] is False
        assert result["eligible_for_independent_category_publication"] is False
        assert result["financial_posting_performed"] is False
        assert await db.operational_accounting_monitor_headers_v1.count_documents({}) == 0
    run(execute)


def test_owner_receipt_batch_shows_missing_posted_journal_but_never_reposts(monkeypatch):
    from accounting_ledger_v2 import GROUPS_COLLECTION, OPERATION_ID
    from operational_monitor_provider_receipt_batch import inspect_provider_receipt_sample

    isolated()
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv("MEZAN_MONITOR_PROVIDER_RECEIPT_BATCH_ENABLED", "1")

    async def execute(db):
        receipt = await voucher(db)
        posted = await settle(db, receipt)
        await db[GROUPS_COLLECTION].delete_one({
            "user_id": "owner", "operation_id": OPERATION_ID,
            "txn_group_id": posted["ledger_txn_group_id"]})
        before = await inventory(db)
        result = await inspect_provider_receipt_sample(
            db, owner_id="owner", bound_owner_id="owner", authorize_owner=authorize)
        assert before == await inventory(db)
        assert result["status"] == "sampled" and result["observed_count"] == 1, result
        row = result["findings"][0]
        assert row["status"] == "needs_review"
        assert row["reason_code"] == "posted_receipt_journal_evidence_absent"
        assert row["amount"] == receipt["amount"] and row["currency"] == "SAR"
        assert result["count"] is None and result["financial_posting_performed"] is False
        assert await db.operational_accounting_monitor_headers_v1.count_documents({}) == 0
    run(execute)


def test_receipt_batch_source_inventory_change_does_not_claim_complete_scan(monkeypatch):
    import operational_monitor_provider_receipt as native
    from operational_monitor_provider_receipt_batch import inspect_provider_receipt_sample

    isolated()
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv("MEZAN_MONITOR_PROVIDER_RECEIPT_BATCH_ENABLED", "1")

    async def execute(db):
        await voucher(db)
        original = native.read_one_provider_receipt
        async def concurrent_new_receipt(database, **kw):
            result = await original(database, **kw)
            await database.mz2_bank_receipts.insert_one({
                "user_id": "owner", "id": "synthetic-new-source-inventory"})
            return result
        monkeypatch.setattr(native, "read_one_provider_receipt", concurrent_new_receipt)
        response = await inspect_provider_receipt_sample(
            db, owner_id="owner", bound_owner_id="owner", authorize_owner=authorize)
        assert response["coverage"] == "unavailable" and response["count"] is None
        assert response["reason_code"] == "receipt_sample_inventory_changed"
        assert response["observed_count"] is None and response["findings"] == []
        assert response["financial_posting_performed"] is False
    run(execute)


def test_receipt_batch_refuses_silent_truncation_of_large_owner_inventory(monkeypatch):
    from operational_monitor_provider_receipt_batch import (
        MAX_RECEIPTS, inspect_provider_receipt_sample,
    )

    isolated()
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv("MEZAN_MONITOR_PROVIDER_RECEIPT_BATCH_ENABLED", "1")

    async def execute(db):
        await voucher(db)
        await db.mz2_bank_receipts.insert_many([
            {"user_id": "owner", "id": f"synthetic-extra-{i}"}
            for i in range(MAX_RECEIPTS)])
        result = await inspect_provider_receipt_sample(
            db, owner_id="owner", bound_owner_id="owner", authorize_owner=authorize)
        assert result["status"] == "source_unavailable"
        assert result["reason_code"] == "receipt_sample_inventory_unverified"
        assert result["count"] is None and result["observed_count"] is None
        assert result["findings"] == [] and result["financial_posting_performed"] is False
    run(execute)


def test_saved_settlement_generation_read_and_merge_preserves_unrelated_findings(monkeypatch):
    from operational_monitor_provider_receipt import read_one_provider_receipt
    from operational_monitor_provider_receipt_findings import project_one_provider_receipt
    from operational_monitor_settlement_generation_read import read_exact_saved_settlement_generation
    from operational_monitor_settlements_candidate_merge import compose_verified_saved_settlement_preview
    from operational_monitor_settlements_preview import preview_owner_settlement_receipt_findings
    from operational_monitor_provider_receipt_batch import inspect_provider_receipt_sample
    from operational_monitor_snapshot_publisher import publish_verified_projection

    isolated()
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv("MEZAN_MONITOR_SETTLEMENT_GENERATION_PREVIEW_ENABLED", "1")
    monkeypatch.setenv("MEZAN_MONITOR_PROVIDER_RECEIPT_BATCH_ENABLED", "1")
    monkeypatch.setenv("MEZAN_MONITOR_SETTLEMENTS_COMBINED_PREVIEW_ENABLED", "1")

    async def execute(db):
        receipt = await voucher(db)
        await settle(db, receipt)
        prior_voucher = project_one_provider_receipt(
            owner_id="owner", receipt_id=receipt["id"],
            readback={"enabled": True, "status": "needs_review",
                      "reason_code": "receipt_duplicate", "receipt_recorded": True,
                      "provider": "tamara", "currency": "SAR", "amount": receipt["amount"]},
        )["findings"][0]
        prior_shipping = dict(
            source_id="shipping:other", reference="shipment-other",
            source_type="shipping", expected_effect="shipping_cost",
            status="not_posted", reason_code="shipping_cost_pending",
            reason_label="Shipping charge not posted", amount="50.00",
            currency="SAR", private_customer="DO-NOT-LEAK",
        )
        proof = dict(owner_id="owner", category="settlements",
                     observed_at="2026-10-07T01:00:00+03:00",
                     source_complete=False, effects_complete=False, source_available=True,
                     source_digest="a" * 64, effects_digest="b" * 64)
        published = await publish_verified_projection(
            db, proof, [prior_voucher, prior_shipping])
        before = await inventory(db)
        saved = await read_exact_saved_settlement_generation(
            db, owner_id="owner", bound_owner_id="owner",
            authorize_owner=authorize, expected_generation=published["generation"])
        assert saved["status"] == "verified_saved_generation", saved
        assert saved["coverage"] == "partial" and saved["count"] is None
        assert saved["recorded_prior_rows"] == 2 and len(saved["rows"]) == 2
        assert "DO-NOT-LEAK" not in repr(saved)
        native = await read_one_provider_receipt(
            db, owner_id="owner", bound_owner_id="owner",
            authorize_owner=authorize, receipt_id=receipt["id"])
        assert native["status"] == "posted"
        candidate = compose_verified_saved_settlement_preview(
            saved, [{"receipt_id": receipt["id"], "readback": native}],
            owner_id="owner")
        assert before == await inventory(db)
        assert candidate["category"] == "settlements" and candidate["coverage"] == "partial"
        assert candidate["count"] is None and candidate["resolved_count"] == 1
        assert candidate["observed_count"] == 1
        assert candidate["findings"][0]["source_id"] == "shipping:other"
        assert candidate["eligible_for_independent_category_publication"] is False
        assert candidate["financial_posting_performed"] is False
        summary = await inspect_provider_receipt_sample(
            db, owner_id="owner", bound_owner_id="owner", authorize_owner=authorize)
        assert summary["status"] == "sampled"
        assert "_verified_readings" not in summary and "proof_bytes" not in repr(summary)
        combined = await preview_owner_settlement_receipt_findings(
            db, owner_id="owner", bound_owner_id="owner", authorize_owner=authorize,
            expected_generation=published["generation"])
        assert combined["status"] == "preview_only" and combined["coverage"] == "partial", combined
        assert combined["count"] is None and combined["resolved_count"] == 1
        assert combined["findings"][0]["source_id"] == "shipping:other"
        assert combined["inspected_receipts"] == 1
        assert combined["source_reads_performed"] is True
        assert combined["financial_posting_performed"] is False
        assert combined["eligible_for_independent_category_publication"] is False
        assert "_verified_readings" not in combined
        assert before == await inventory(db)
    run(execute)


@pytest.mark.parametrize("fault", ["missing_item", "tampered_sort_key", "tampered_reason", "changed_header", "missing_seal", "other_owner"])
def test_saved_settlement_generation_reader_rejects_missing_or_mixed_snapshot(monkeypatch, fault):
    from operational_monitor_settlement_generation_read import read_exact_saved_settlement_generation
    from operational_monitor_snapshot_publisher import HEADERS, ITEMS, publish_verified_projection

    isolated()
    monkeypatch.setenv("MEZAN_MONITOR_SETTLEMENT_GENERATION_PREVIEW_ENABLED", "1")

    async def execute(db):
        await voucher(db)
        proof = dict(owner_id="owner", category="settlements",
                     observed_at="2026-10-07T01:00:00+03:00",
                     source_complete=False, effects_complete=False, source_available=True,
                     source_digest="c" * 64, effects_digest="d" * 64)
        rows = [dict(source_id="settlement:source-a", reference="voucher-a",
                     status="needs_review", reason_code="statement_unverified"),
                dict(source_id="settlement:source-b", reference="voucher-b",
                     status="needs_review", reason_code="receipt_duplicate")]
        published = await publish_verified_projection(db, proof, rows)
        if fault == "missing_item":
            await db[ITEMS].delete_one({"owner_id": "owner", "sort_key": 0})
        elif fault == "tampered_sort_key":
            await db[ITEMS].update_one({"owner_id": "owner", "sort_key": 0},
                                       {"$set": {"sort_key": 99}})
        elif fault == "tampered_reason":
            # Preserve generation, count and locator: detect silent edits to
            # the underlying exception itself, not only malformed paging.
            await db[ITEMS].update_one({"owner_id": "owner", "sort_key": 0},
                                       {"$set": {"reason_code": "tampered_reason"}})
        elif fault == "changed_header":
            await db[HEADERS].update_one({"owner_id": "owner"},
                                         {"$set": {"generation": "f" * 64}})
        elif fault == "missing_seal":
            await db[HEADERS].update_one({"owner_id": "owner"},
                                         {"$unset": {"items_digest": ""}})
        else:
            await db[ITEMS].update_one({"owner_id": "owner", "sort_key": 0},
                                       {"$set": {"owner_id": "other-owner"}})
        before = await inventory(db)
        saved = await read_exact_saved_settlement_generation(
            db, owner_id="owner", bound_owner_id="owner",
            authorize_owner=authorize, expected_generation=published["generation"])
        assert saved["status"] == "source_unavailable"
        assert saved["count"] is None and saved["observed_count"] is None
        assert saved["rows"] == [] and saved["financial_posting_performed"] is False
        assert before == await inventory(db)
    run(execute)


def test_owner_paged_receipt_manifest_over_25_does_not_drop_the_second_page(monkeypatch):
    from operational_monitor_provider_receipt_paging import (
        FLAG as PAGING_FLAG, inspect_provider_receipt_page,
        _read_private_receipt_page, assemble_verified_receipt_pages,
    )

    isolated()
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(PAGING_FLAG, "1")

    async def execute(db):
        receipt = await voucher(db)
        await settle(db, receipt)
        # Distinct stored IDs are discovered; deliberately incomplete rows
        # stay as review/unknown rather than being discarded as no liability.
        await db.mz2_bank_receipts.insert_many([
            {"user_id": "owner", "id": f"synthetic-source-{n:02d}"}
            for n in range(25)
        ] + [
            {"user_id": "foreign-owner", "id": f"foreign-receipt-{n}"}
            for n in range(5)
        ])
        before = await inventory(db)
        kwargs = dict(owner_id="owner", bound_owner_id="owner", authorize_owner=authorize)
        first = await _read_private_receipt_page(db, **kwargs, offset=0)
        assert first["status"] == "page_inspected", first
        assert first["inspected_receipts"] == 25 and first["next_offset"] == 25
        second = await _read_private_receipt_page(
            db, **kwargs, offset=25,
            expected_manifest_digest=first["manifest_digest"])
        assert second["status"] == "page_inspected", second
        assert second["inspected_receipts"] == 1 and second["has_more"] is False
        combined = assemble_verified_receipt_pages([first, second], owner_id="owner")
        assert combined["inspected_receipts"] == 26
        assert combined["coverage"] == "partial" and combined["count"] is None
        assert combined["source_full_inventory_verified"] is False
        assert combined["eligible_for_independent_category_publication"] is False
        assert len(combined["findings"]) == 25  # One real posted receipt is clean.
        assert all(item["status"] in ("needs_review", "source_unavailable")
                   for item in combined["findings"])
        public = await inspect_provider_receipt_page(
            db, **kwargs, offset=25,
            expected_manifest_digest=first["manifest_digest"])
        assert "_verified_readings" not in public
        assert public["next_offset"] is None and public["count"] is None
        assert before == await inventory(db)
        assert await db.operational_accounting_monitor_headers_v1.count_documents({}) == 0
    run(execute)


def test_owner_receipt_pagination_rejects_changed_inventory_between_pages(monkeypatch):
    from operational_monitor_provider_receipt_paging import (
        FLAG as PAGING_FLAG, inspect_provider_receipt_page,
    )

    isolated()
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(PAGING_FLAG, "1")

    async def execute(db):
        await voucher(db)
        await db.mz2_bank_receipts.insert_many([
            {"user_id": "owner", "id": f"synthetic-source-{n:02d}"}
            for n in range(25)
        ])
        kwargs = dict(owner_id="owner", bound_owner_id="owner", authorize_owner=authorize)
        first = await inspect_provider_receipt_page(db, **kwargs, offset=0)
        assert first["status"] == "page_inspected" and first["next_offset"] == 25
        await db.mz2_bank_receipts.insert_one({
            "user_id": "owner", "id": "synthetic-new-record"})
        before = await inventory(db)
        second = await inspect_provider_receipt_page(
            db, **kwargs, offset=25,
            expected_manifest_digest=first["manifest_digest"])
        assert second["status"] == "source_unavailable"
        assert second["reason_code"] == "receipt_manifest_changed_since_previous_page"
        assert second["count"] is None and second["observed_count"] is None
        assert second["findings"] == [] and second["next_offset"] is None
        assert second["financial_posting_performed"] is False
        assert before == await inventory(db)
    run(execute)


def test_receipt_manifest_over_512_returns_unknown_without_a_truncated_success(monkeypatch):
    from operational_monitor_provider_receipt_paging import (
        FLAG as PAGING_FLAG, MAX_MANIFEST, inspect_provider_receipt_page,
    )

    isolated()
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(PAGING_FLAG, "1")

    async def execute(db):
        await voucher(db)
        await db.mz2_bank_receipts.insert_many([
            {"user_id": "owner", "id": f"synthetic-extra-{i:04d}"}
            for i in range(MAX_MANIFEST)
        ])
        before = await inventory(db)
        result = await inspect_provider_receipt_page(
            db, owner_id="owner", bound_owner_id="owner",
            authorize_owner=authorize, offset=0)
        assert result["status"] == "source_unavailable"
        assert result["reason_code"] == "receipt_manifest_unverified_or_over_limit"
        assert result["coverage"] == "unavailable" and result["count"] is None
        assert result["observed_count"] is None and result["next_offset"] is None
        assert result["findings"] == [] and result["financial_posting_performed"] is False
        assert before == await inventory(db)
    run(execute)


def test_multi_page_candidate_does_not_clear_old_receipt_or_shipping_exception(monkeypatch):
    from operational_monitor_provider_receipt_paging import (
        FLAG as PAGING_FLAG, _read_private_receipt_page,
    )
    from operational_monitor_provider_receipt_findings import project_one_provider_receipt
    from operational_monitor_settlement_generation_read import read_exact_saved_settlement_generation
    from operational_monitor_settlements_candidate_merge import compose_saved_settlements_with_receipt_pages
    from operational_monitor_settlements_paged_preview import (
        FLAG as PAGED_PREVIEW_FLAG, preview_owner_paged_settlement_findings,
    )
    from operational_monitor_snapshot_publisher import publish_verified_projection

    isolated()
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv(PAGING_FLAG, "1")
    monkeypatch.setenv("MEZAN_MONITOR_SETTLEMENT_GENERATION_PREVIEW_ENABLED", "1")
    monkeypatch.setenv(PAGED_PREVIEW_FLAG, "1")

    async def execute(db):
        receipt = await voucher(db)
        await settle(db, receipt)
        await db.mz2_bank_receipts.insert_many([
            {"user_id": "owner", "id": f"synthetic-source-{n:02d}"}
            for n in range(25)
        ])
        old_voucher = project_one_provider_receipt(
            owner_id="owner", receipt_id=receipt["id"],
            readback={"enabled": True, "status": "needs_review",
                      "reason_code": "receipt_duplicate", "receipt_recorded": True,
                      "provider": "tamara", "currency": "SAR", "amount": receipt["amount"]},
        )["findings"][0]
        shipping = dict(source_id="shipping:old", reference="shipment-old",
                        source_type="shipping", expected_effect="shipping_cost",
                        status="not_posted", reason_code="shipping_not_posted")
        proof = dict(owner_id="owner", category="settlements",
                     observed_at="2026-10-07T01:00:00+03:00",
                     source_complete=False, effects_complete=False, source_available=True,
                     source_digest="a" * 64, effects_digest="b" * 64)
        published = await publish_verified_projection(db, proof, [shipping, old_voucher])
        before = await inventory(db)
        auth = dict(owner_id="owner", bound_owner_id="owner", authorize_owner=authorize)
        a = await _read_private_receipt_page(db, **auth, offset=0)
        b = await _read_private_receipt_page(
            db, **auth, offset=25,
            expected_manifest_digest=a["manifest_digest"])
        saved = await read_exact_saved_settlement_generation(
            db, **auth, expected_generation=published["generation"])
        assert saved["status"] == "verified_saved_generation", saved
        preview = compose_saved_settlements_with_receipt_pages(
            saved, [a, b], owner_id="owner")
        assert before == await inventory(db)
        assert preview["status"] == "preview_only" and preview["coverage"] == "partial"
        assert preview["count"] is None and preview["resolved_count"] == 0
        assert preview["observed_count"] == 27
        assert preview["newly_observed_count"] == 25
        assert preview["inspected_receipts"] == 26
        assert any(x["source_id"] == "shipping:old"
                   and x["expected_effect"] == "shipping_cost"
                   and x["reason_code"] == "shipping_not_posted"
                   and x["status"] == "not_posted" for x in preview["findings"])
        assert any(x["source_id"] == old_voucher["source_id"]
                   and x["reason_code"] == "receipt_duplicate"
                   and x["status"] == "needs_review" for x in preview["findings"])
        assert preview["eligible_for_independent_category_publication"] is False
        assert preview["financial_posting_performed"] is False
        assert "_verified_readings" not in preview
        # Exercise the full unmounted read-only orchestrator, which performs
        # fresh saved-generation and provider source reads on both sides.
        protected = await preview_owner_paged_settlement_findings(
            db, **auth, expected_generation=published["generation"])
        assert protected["status"] == "preview_only", protected
        assert protected["coverage"] == "partial" and protected["count"] is None
        assert protected["observed_count"] == 27 and protected["resolved_count"] == 0
        assert protected["inspected_receipts"] == 26
        assert protected["eligible_for_independent_category_publication"] is False
        assert protected["financial_posting_performed"] is False
        assert "_verified_readings" not in protected
        assert before == await inventory(db)
    run(execute)


def test_http_owner_receipt_preview_is_click_only_flagged_and_does_not_post(monkeypatch):
    from operational_monitoring_routes import attach_monitoring_routes

    isolated()
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv("MEZAN_MONITOR_PROVIDER_RECEIPT_PAGING_ENABLED", "1")
    monkeypatch.delenv("MEZAN_MONITOR_PROVIDER_RECEIPT_HTTP_PREVIEW_ENABLED", raising=False)

    async def execute(db):
        receipt = await voucher(db)
        await settle(db, receipt)
        before = await inventory(db)
        session = {"id": "owner", "role": "owner"}
        seen = []

        async def logged_in():
            return dict(session)

        async def workspace_scope(database, user, requested):
            assert database is db and requested == "workspace"
            seen.append((user["id"], user["role"]))
            return dict(user), "owner", "mezan2"

        router = APIRouter(prefix="/operational-balances")
        attach_monitoring_routes(router, db, logged_in, workspace_scope)
        app = FastAPI()
        app.include_router(router)
        url = "/operational-balances/workspace/monitoring/settlements/receipt-preview"

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://synthetic") as client:
            # The default production behavior cannot open the source.
            denied_by_flag = await client.get(url)
            assert denied_by_flag.status_code == 200, denied_by_flag.text
            assert denied_by_flag.json()["enabled"] is False
            assert denied_by_flag.json()["count"] is None
            assert denied_by_flag.json()["source_reads_performed"] is False
            assert denied_by_flag.headers["cache-control"] == "no-store"
            assert (await client.post(url)).status_code == 405
            assert (await client.get(url, params={"offset": 25})).status_code == 422
            assert (await client.get(url, params={"manifest_digest": "invalid"})).status_code == 422

            # Staff or a different account cannot read even a disabled preview.
            session["role"] = "employee"
            denied_by_role = await client.get(url)
            assert denied_by_role.status_code == 403, denied_by_role.text
            session.update(role="owner", id="other-owner")
            assert (await client.get(url)).status_code == 403
            session.update(role="owner", id="owner")

            # Only with the separate HTTP opt-in plus already tested native
            # source switches does a single requested page inspect one voucher.
            monkeypatch.setenv("MEZAN_MONITOR_PROVIDER_RECEIPT_HTTP_PREVIEW_ENABLED", "1")
            allowed = await client.get(url)
            assert allowed.status_code == 200, allowed.text
            payload = allowed.json()
            assert payload["enabled"] is True and payload["status"] == "page_inspected", payload
            assert payload["coverage"] == "partial" and payload["count"] is None
            assert payload["inspected_receipts"] == 1 and payload["observed_count"] == 0
            assert payload["financial_posting_performed"] is False
            assert payload["eligible_for_independent_category_publication"] is False
            assert payload["source_reads_performed"] is True
            assert "_verified_readings" not in payload
            assert "HIDDEN" not in allowed.text
            assert allowed.headers["cache-control"] == "no-store"
            assert await inventory(db) == before
            assert await db.operational_accounting_monitor_headers_v1.count_documents({}) == 0
        # Denied probes deliberately reach the workspace permission guard;
        # their appearance in this local test audit must not count as access.
        assert ("owner", "owner") in seen
        assert ("owner", "employee") in seen
        assert ("other-owner", "owner") in seen
        assert await inventory(db) == before
    run(execute)


def test_receipt_preview_rejects_revoked_owner_or_journal_access_mid_read(monkeypatch):
    from operational_monitoring_routes import attach_monitoring_routes
    import operational_monitor_provider_receipt_common as receipt_common

    isolated()
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv("MEZAN_MONITOR_PROVIDER_RECEIPT_PAGING_ENABLED", "1")
    monkeypatch.setenv("MEZAN_MONITOR_PROVIDER_RECEIPT_HTTP_PREVIEW_ENABLED", "1")

    async def execute(db):
        receipt = await voucher(db)
        await settle(db, receipt)
        before = await inventory(db)

        async def logged_in():
            return {"id": "owner", "role": "owner"}

        scope_calls = [0]
        async def workspace_scope(database, user, target):
            assert database is db and target == "workspace"
            scope_calls[0] += 1
            actor = dict(user)
            if scope_calls[0] >= 5:
                actor["role"] = "employee"
            return actor, "owner", "mezan2"

        router = APIRouter(prefix="/operational-balances")
        attach_monitoring_routes(router, db, logged_in, workspace_scope)
        app = FastAPI()
        app.include_router(router)
        url = "/operational-balances/workspace/monitoring/settlements/receipt-preview"

        async with AsyncClient(transport=ASGITransport(app=app),
                               base_url="http://synthetic") as client:
            response = await client.get(url)
            assert response.status_code == 403, response.text
            assert "HIDDEN" not in response.text
            assert "receipt_recorded" not in response.text
            assert scope_calls[0] >= 5

        # Reset owner status; now simulate an independent journal-view permission
        # loss AFTER native source has been read but before page authorization.
        stable_router = APIRouter(prefix="/operational-balances")
        async def stable_scope(database, user, target):
            return dict(user), "owner", "mezan2"
        attach_monitoring_routes(stable_router, db, logged_in, stable_scope)
        app2 = FastAPI()
        app2.include_router(stable_router)
        original = receipt_common._authorized
        auth_checks = [0]
        async def revoked_journal(database, owner, *, journal=False):
            auth_checks[0] += 1
            if auth_checks[0] == 2:
                raise PermissionError("synthetic_revoked_journal_view")
            return await original(database, owner, journal=journal)
        monkeypatch.setattr(receipt_common, "_authorized", revoked_journal)
        async with AsyncClient(transport=ASGITransport(app=app2),
                               base_url="http://synthetic") as client:
            response = await client.get(url)
            assert response.status_code == 403, response.text
            assert "HIDDEN" not in response.text
            assert "receipt_recorded" not in response.text
            assert auth_checks[0] >= 2
        assert await inventory(db) == before
        assert await db.operational_accounting_monitor_headers_v1.count_documents({}) == 0
    run(execute)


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


@pytest.mark.parametrize("missing", ["deleted", "wrong_owner", "wrong_operation"])
def test_posted_provider_receipt_without_its_verified_journal_is_review_not_a_second_post(monkeypatch, missing):
    from accounting_ledger_v2 import GROUPS_COLLECTION, OPERATION_ID

    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        receipt = await voucher(db)
        posted = await settle(db, receipt)
        groups = db[GROUPS_COLLECTION]
        scope = {"user_id": "owner", "operation_id": OPERATION_ID,
                 "txn_group_id": posted["ledger_txn_group_id"]}
        assert await groups.count_documents(scope) == 1
        if missing == "deleted":
            await groups.delete_one(scope)
        elif missing == "wrong_owner":
            await groups.update_one(scope, {"$set": {"user_id": "other-owner"}})
        else:
            await groups.update_one(scope, {"$set": {"operation_id": "other-operation"}})
        result = await read(db, receipt_id=receipt["id"])
        assert result["status"] == "needs_review", result
        assert result["reason_code"] == "posted_receipt_journal_evidence_absent", result
        assert result["receipt_recorded"] is True and result["provider"] == "tamara"
        assert result["amount"] == receipt["amount"] and result["currency"] == "SAR"
        assert result["journal_verified"] is None and result["statement_verified"] is None
        assert result["financial_posting_performed"] is False and result["coverage"] == "partial"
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


def refund_file(provider, *, full=False, earlier_sale=False):
    day = "2026-10-05"
    if provider == "tamara":
        rows = [[day, "HIDDEN-" + number, number, None, "PAY_BY_INSTALMENTS", "captured",
                 "SAR", gross, "Captured", gross, day, 0, 4, 10, 10, 1.50, gross - 11.50, 4]
                for number, gross in (("8101", 115), ("8102", 885))]
        rows.append([day, "HIDDEN-8101", "8101", None, "PAY_BY_INSTALMENTS",
                     "fully_refunded" if full else "partially_refunded", "SAR", 115, "Refunded",
                     -115 if full else -23, day, 0, 0, 0, 0, 0, -115 if full else -23, 4])
        book = workbook(provider, rows=rows)
        book.active.insert_rows(2)
        book.active["A2"], book.active["B2"] = "Statement Date", DAY
    else:
        rows = [[number, day, "Synthetic", "synthetic-account", "Installments", "sale",
                 "SAR", gross, 4, 10, 0, 0, 10, 1.5, .15, 11.50, gross - 11.50, DAY]
                for number, gross in (("8101", 115), ("8102", 885))]
        rows.append(["8101", day, "Synthetic", "synthetic-account", "Installments",
                     "refund" if full else "partial refund", "SAR", -115 if full else -23,
                     4, -2, 0, 0, -2, -.30, .15, -2.30, -112.70 if full else -20.70, DAY])
        if earlier_sale:
            # No current capture for 8101. The sale on 8102 incurred less
            # commission and VAT than the refund returned for 8101.
            rows = [rows[1], rows[2]]
            rows[0][9:17] = [1, 0, 0, 1, .15, .15, 1.15, 883.85]
        book = workbook(provider, rows=rows)
        book.active["B2"] = DAY
    return content(book)


def multiple_refunds_one_file(provider, amounts, *, dates=None):
    """Real provider-shaped file: one order, several distinct refund rows."""
    dates = dates or tuple("2026-10-05" for _ in amounts)
    assert len(dates) == len(amounts)
    if provider == "tamara":
        rows = [[DAY, "HIDDEN-" + number, number, None, "PAY_BY_INSTALMENTS", "captured",
                 "SAR", gross, "Captured", gross, DAY, 0, 4, 10, 10, 1.50, gross - 11.50, 4]
                for number, gross in (("8101", 115), ("8102", 885))]
        rows.extend([[stamp, "HIDDEN-8101", "8101", None, "PAY_BY_INSTALMENTS", "partially_refunded",
                      "SAR", 115, "Refunded", -amount, stamp, 0, 0, 0, 0, 0, -amount, 4]
                     for amount, stamp in zip(amounts, dates)])
        book = workbook(provider, rows=rows)
        book.active.insert_rows(2)
        book.active["A2"], book.active["B2"] = "Statement Date", DAY
    else:
        rows = [[number, DAY, "Synthetic", "synthetic-account", "Installments", "sale",
                 "SAR", gross, 4, 10, 0, 0, 10, 1.5, .15, 11.50, gross - 11.50, DAY]
                for number, gross in (("8101", 115), ("8102", 885))]
        rows.extend([["8101", stamp, "Synthetic", "synthetic-account", "Installments", "partial refund",
                      "SAR", -amount, 4, -1, 0, 0, -1, -.15, .15, -1.15, 1.15 - amount, DAY]
                     for amount, stamp in zip(amounts, dates)])
        book = workbook(provider, rows=rows)
        book.active["B2"] = DAY
    return content(book)


async def approved_refund(db, provider, amounts, *, days=None):
    from accounting_customer_refunds import create_case, create_bank_payment, post_bank_payment
    from accounting_receivable_service import execute
    from accounting_refund_entitlements import recognize_entitlement
    from accounting_sales_tax_service import save_policy

    await save_policy(db, owner="owner", actor_id="owner", rate="15", revision=0,
                      effective_at="2020-01-01T00:00:00Z", reason="Synthetic test")
    await db.payment_transactions.insert_one(dict(id="local", user_id="owner", provider=provider,
        provider_id="HIDDEN-8101", order_reference_id="8101", amount="115.00", captured_amount="115.00",
        currency="SAR", status="captured", source="synthetic_import", captured_at="2026-10-05T11:00:00Z"))
    await db.orders_db.insert_one(dict(id="8101", user_id="owner", order_number="8101", total_amount="115.00",
        currency="SAR", payment_method=provider, order_status="completed", delivered_at="2026-10-05T12:00:00Z",
        order_created_at="2026-10-05T10:00:00Z"))
    sale = await execute(db, owner="owner", actor_id="owner", actor_name="owner", provider=provider,
                         payment_id="HIDDEN-8101")
    args = dict(owner="owner", actor=ACTOR, original_key=sale["event_key"], case_reference="HIDDEN-CASE")
    facts = dict(amount=str(sum(map(Decimal, amounts))), recognized_at="2026-10-05T13:00:00Z", reason="return")
    case = await create_case(db, **args, **facts)
    await recognize_entitlement(db, owner="owner", actor=ACTOR, case_id=case["id"],
                                evidence_ref="HIDDEN-EVIDENCE", **facts)
    refs = []
    for i, amount in enumerate(amounts):
        rid = f"HIDDEN-REFUND-{i}"
        payment = await create_bank_payment(db, **args, bank_account_id=None, amount=amount,
            paid_at=(days[i] if days else "2026-10-05") + "T14:00:00Z", bank_reference=rid, proof_name="", proof_base64="",
            execution_channel=provider, provider_refund_id=rid)
        await post_bank_payment(db, owner="owner", actor=ACTOR, payment_id=payment["id"])
        refs.append(rid)
    return refs


@pytest.mark.parametrize("provider", ["tamara", "tabby"])
def test_equal_refund_amounts_same_day_are_not_proven_distinct(provider):
    from operational_monitor_provider_receipt_common import _Review
    from operational_monitor_provider_receipt_settlement import _workbook
    data = multiple_refunds_one_file(provider, (10, 10))
    with pytest.raises(_Review, match="statement_lines_review"):
        _workbook(data)


@pytest.mark.parametrize("provider", ["tamara", "tabby"])
def test_equal_refund_amounts_with_distinct_original_dates_can_be_compared(provider):
    from operational_monitor_provider_receipt_settlement import _workbook
    data = multiple_refunds_one_file(provider, (10, 10),
        dates=("2026-10-05", "2026-10-06"))
    parsed, totals, shares, amounts, merchant = _workbook(data)
    assert len(parsed["entries"]) == 4
    assert Decimal(str(amounts["refund_partial"])) == Decimal("20")
    assert len(shares) == 2
    assert Decimal(str(totals["refund_principal"])) == Decimal("20")


@pytest.mark.parametrize("provider,net", [
    ("tamara", "957.00"), ("tabby", "959.30"),
])
def test_equal_refunds_distinct_dates_require_exact_execution_links(monkeypatch, provider, net):
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        dates = ("2026-10-05", "2026-10-06")
        receipt = await voucher(db, provider=provider, amount=net)
        refs = await approved_refund(db, provider, ["10.00", "10.00"], days=dates)
        await settle(db, receipt, data=multiple_refunds_one_file(provider, (10, 10), dates=dates),
                     refund_rows=[("10.00", [refs[0]], dates[0]), ("10.00", [refs[1]], dates[1])])
        valid = await read(db, receipt_id=receipt["id"])
        assert valid["status"] == "posted" and valid["journal_verified"] is True, valid
        assert valid["statement_verified"] is True and valid["receipt_recorded"] is True
        assert valid["amount"] == net and valid["refunds_total"] == "20.00"
        assert valid["verified_refund_payments"] == 2

        # Each same-amount refund is a different posted execution. Swapping
        # its original source row must never reconcile just because totals match.
        links = await db.mz2_statement_refund_links.find({"user_id": "owner"}).to_list(3)
        assert len(links) == 2 and links[0]["entry_id"] != links[1]["entry_id"]
        for left, right in ((links[0], links[1]), (links[1], links[0])):
            await db.mz2_statement_refund_links.update_one(
                {"_id": left["_id"]}, {"$set": {"entry_id": right["entry_id"]}})
        swapped = await read(db, receipt_id=receipt["id"])
        assert swapped["receipt_recorded"] is True and swapped["amount"] == net
        assert swapped["status"] == "needs_review" and swapped["statement_verified"] is None
        assert swapped["journal_verified"] is None and swapped["reason_code"] == "refund_execution_conflict"
    run(execute)


@pytest.mark.parametrize("provider,net", [
    ("tamara", "954.00"), ("tabby", "956.30"),
])
def test_two_partial_refund_rows_of_one_order_in_same_native_statement(monkeypatch, provider, net):
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        receipt = await voucher(db, provider=provider, amount=net)
        refs = await approved_refund(db, provider, ["10.00", "13.00"])
        await settle(db, receipt, data=multiple_refunds_one_file(provider, (10, 13)),
                     refund_rows=[("10.00", [refs[0]]), ("13.00", [refs[1]])])
        result = await read(db, receipt_id=receipt["id"])
        assert result["status"] == "posted" and result["journal_verified"], result
        assert result["statement_verified"] and result["receipt_recorded"], result
        assert result["refunds_total"] == "23.00" and result["verified_refund_payments"] == 2
        assert result["gross"] == "1000.00" and result["amount"] == net
        assert result["order_allocation_verified"] is None
    run(execute)


@pytest.mark.parametrize("fault", ["missing_link", "wrong_entry"])
def test_same_file_refunds_incomplete_identity_remains_under_review(monkeypatch, fault):
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        receipt = await voucher(db, amount="954.00")
        refs = await approved_refund(db, "tamara", ["10.00", "13.00"])
        await settle(db, receipt, data=multiple_refunds_one_file("tamara", (10, 13)),
                     refund_rows=[("10.00", [refs[0]]), ("13.00", [refs[1]])])
        links = await db.mz2_statement_refund_links.find({"user_id": "owner"}).to_list(3)
        assert len(links) == 2
        if fault == "missing_link":
            await db.mz2_statement_refund_links.delete_one({"_id": links[0]["_id"]})
        else:
            await db.mz2_statement_refund_links.update_one(
                {"_id": links[0]["_id"]}, {"$set": {"entry_id": links[1]["entry_id"]}})
        result = await read(db, receipt_id=receipt["id"])
        assert result["receipt_recorded"] and result["amount"] == "954.00"
        assert result["status"] == "needs_review" and result["journal_verified"] is None
        assert result["statement_verified"] is None
    run(execute)


@pytest.mark.parametrize("provider,full,split,net", [
    ("tamara", False, False, "954.00"), ("tamara", True, False, "862.00"),
    ("tabby", False, True, "956.30"), ("tabby", True, False, "864.30"),
])
def test_refund_receipt_matches_posted_execution_and_returns_fees_once(monkeypatch, provider, full, split, net):
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        receipt = await voucher(db, provider=provider, amount=net)
        refund = "115.00" if full else "23.00"
        refs = await approved_refund(db, provider, ["10.00", "13.00"] if split else [refund])
        await settle(db, receipt, data=refund_file(provider, full=full), refund_ids=refs)
        result = await read(db, receipt_id=receipt["id"])
        assert result["status"] == "posted", result
        assert result["receipt_recorded"] and result["journal_verified"] and result["statement_verified"]
        assert result["gross"] == "1000.00" and result["amount"] == net
        assert result["refunds_total"] == refund and result["verified_refund_payments"] == len(refs)
        assert result["charged_fees_including_vat"] == "23.00"
        assert result["fees_returned_including_vat"] == ("2.30" if provider == "tabby" else "0.00")
        assert result["fees_including_vat"] == ("20.70" if provider == "tabby" else "23.00")
        assert result["order_allocation_verified"] is None
    run(execute)


@pytest.mark.parametrize("fault", [
    "link_missing", "link_to_sale", "link_reused", "wrong_link_amount", "wrong_order", "foreign_payment",
    "changed_payment_date", "unapproved", "bank_source", "other_provider", "altered_proof", "advance",
    "legacy_refund", "provider_conflict", "provider_other_execution", "case_conflict", "missing_entitlement",
    "wrong_original", "reversed_execution", "reversed_entitlement", "reversed_sale", "wrong_fee_sign",
    "changed_credit_leg", "changed_credit_evidence", "duplicate_payment", "wrong_paid_total", "other_payment_journal",
])
def test_refund_conflict_preserves_inflow_but_withholds_reconciliation(monkeypatch, fault):
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        receipt = await voucher(db, provider="tabby", amount="956.30")
        refs = await approved_refund(db, "tabby", ["23.00"])
        draft = await settle(db, receipt, data=refund_file("tabby"), refund_ids=refs)
        payments = db.mz2_customer_refund_payments
        links = db.mz2_statement_refund_links
        payment = await payments.find_one({})
        rid = payment["provider_refund_id"]
        gid = draft["ledger_txn_group_id"]
        if fault == "link_missing":
            await links.delete_one({})
        elif fault == "link_to_sale":
            sale = await db.settlement_entries.find_one({"event_type": "sale", "order_number": "8101"})
            await links.update_one({}, {"$set": {"entry_id": sale["id"]}})
        elif fault == "link_reused":
            await links.insert_one(dict(user_id="owner", provider="tabby", draft_id="other", entry_id="other",
                                        event_key="different", refund_id=rid))
        elif fault == "wrong_link_amount":
            await links.update_one({}, {"$set": {"amount": "22.99"}})
        elif fault == "advance":
            await db.mz2_customer_advance_payments.insert_one(dict(user_id="owner", status="posted",
                execution_channel="tabby", provider_refund_id=" " + rid + " "))
        elif fault == "legacy_refund":
            await db.mz2_recognition_events.insert_one(dict(user_id="owner", status="posted",
                proposal={"event": {"kind": "refund", "provider": "tabby", "canonical_event_id": rid}}))
        elif fault in ("provider_conflict", "provider_other_execution"):
            await db.payment_refunds.insert_one(dict(user_id="owner", provider="tabby", currency="SAR",
                provider_payment_id="HIDDEN-8101", provider_refund_id=rid if fault == "provider_conflict" else "other",
                status="refunded", source="provider", amount="23.01", refunded_at=payment["paid_at"]))
        elif fault in ("case_conflict", "wrong_paid_total"):
            await db.mz2_customer_refunds.update_one({}, {"$set":
                {"state": "conflict"} if fault == "case_conflict" else {"paid": "22.99"}})
        elif fault == "missing_entitlement":
            await db.mz2_refund_entitlements.delete_one({})
        elif fault == "wrong_original":
            await db.mz2_recognition_events.update_one({}, {"$set": {"proposal.event.order_number": "8102"}})
        elif fault.startswith("reversed_"):
            sale = await db.mz2_recognition_events.find_one({})
            target = {"reversed_execution": payment["txn_group_id"],
                      "reversed_entitlement": payment["entitlement_txn_group_id"],
                      "reversed_sale": sale["txn_group_id"]}[fault]
            async with await db.client.start_session() as session:
                async with session.start_transaction():
                    await reverse_journal_v2(db, user_id="owner", actor_id="owner", actor_name="owner",
                        original_txn_group_id=target, effective_at="2026-10-07T08:00:00Z",
                        reason="synthetic reversal", mongo_session=session)
        elif fault == "other_payment_journal":
            await db.accounting_journal_groups_v2.insert_one(dict(user_id="owner", operation_id=draft["operation_id"],
                txn_group_id="other", idempotency_key="other", txn_type="customer_refund_payment",
                metadata={"refund_payment_id": payment["id"]}))
        elif fault == "wrong_fee_sign":
            await db.settlement_entries.update_one({"event_type": "refund"}, {"$set": {"actual_payment_fee": 2}})
        elif fault == "changed_credit_leg":
            await db.accounting_general_ledger_v2.update_one({"txn_group_id": gid, "metadata.role": "commission_credit"},
                {"$set": {"metadata.source_signed_amount": "2.0"}})
        elif fault == "changed_credit_evidence":
            await db.accounting_journal_groups_v2.update_one({"txn_group_id": gid},
                {"$set": {"metadata.fee_credit_evidence.0.id": "another-line"}})
        elif fault == "duplicate_payment":
            await payments.insert_one(dict(payment, _id="other", id="other", case_id="other", original_key="other",
                                           txn_group_id="other", provider_refund_id=" " + rid))
        else:
            await payments.update_one({}, {"$set": {
                "wrong_order": {"order_number": "8102"}, "foreign_payment": {"user_id": "other"},
                "changed_payment_date": {"paid_at": "2026-10-06T14:00:00Z"},
                "unapproved": {"status": "awaiting_entitlement_and_approval"},
                "bank_source": {"execution_channel": "bank", "bank_account_id": "bank"},
                "other_provider": {"execution_channel": "tamara"}, "altered_proof": {"proof_bytes": b"changed"},
            }[fault]})
        result = await read(db, receipt_id=receipt["id"])
        assert result["receipt_recorded"] is True and result["amount"] == "956.30", result
        assert result["status"] == "needs_review" and result["statement_verified"] is None, result
        assert result["journal_verified"] is None and "verified_refund_payments" not in result
    run(execute)


def test_refund_does_not_turn_gross_sales_into_verified_order_shares(monkeypatch):
    from operational_monitor_provider_receipt import checked_native_receipt
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        receipt = await voucher(db, amount="954.00")
        refs = await approved_refund(db, "tamara", ["23.00"])
        await settle(db, receipt, data=refund_file("tamara"), refund_ids=refs, post=False)
        result = await read(db, receipt_id=receipt["id"])
        assert result["status"] == "linked" and result["statement_verified"] is True
        assert result["journal_verified"] is None and result["order_allocation_verified"] is None
        checked, _ = await checked_native_receipt(db, "owner", receipt["id"], {},
            expected_shares={"8101": "115.00", "8102": "885.00"})
        assert checked["receipt_recorded"] is True and checked["reason_code"] == "receipt_allocation_conflict"
    run(execute)


def test_refund_cannot_be_confirmed_when_link_changes_between_reads(monkeypatch):
    from operational_monitor_provider_receipt import read_one_provider_receipt
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        receipt = await voucher(db, amount="954.00")
        refs = await approved_refund(db, "tamara", ["23.00"])
        await settle(db, receipt, data=refund_file("tamara"), refund_ids=refs)
        calls = []

        async def change():
            calls.append(True)
            if len(calls) == 2:
                await db.mz2_statement_refund_links.update_one({}, {"$set": {"linked_by": "other"}})
            return "owner"

        result = await read_one_provider_receipt(db, owner_id="owner", bound_owner_id="owner",
                                                authorize_owner=change, receipt_id=receipt["id"])
        assert result["reason_code"] == "receipt_changed_during_read" and result["journal_verified"] is None
    run(execute)


def test_refund_credit_can_exceed_new_charges_without_a_new_capture_for_the_return(monkeypatch):
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        receipt = await voucher(db, provider="tabby", amount="863.15")
        refs = await approved_refund(db, "tabby", ["23.00"])
        await db.payment_refunds.insert_one(dict(user_id="owner", provider="tabby", currency="SAR",
            provider_payment_id="HIDDEN-8101", provider_refund_id=refs[0], status="refunded",
            source="provider", amount="23.00", refunded_at="2026-10-05T17:00:00+03:00"))
        await settle(db, receipt, data=refund_file("tabby", earlier_sale=True), refund_ids=refs)
        result = await read(db, receipt_id=receipt["id"])
        assert result["status"] == "posted" and result["statement_verified"], result
        assert result["amount"] == "863.15" and result["gross"] == "885.00"
        assert result["fees_including_vat"] == "-1.15"
        assert result["fees_returned_including_vat"] == "2.30"
        assert result["charged_fees_including_vat"] == "1.15"
        assert result["refunds_total"] == "23.00" and result["verified_refund_payments"] == 1
    run(execute)


@pytest.mark.parametrize("fault", ["duplicate_refund", "unsigned_principal", "extra_deduction",
                                    "other_transfer_date", "other_tamara_order", "missing_refund_class"])
def test_refund_workbook_rejects_ambiguous_original_lines(fault):
    from io import BytesIO
    from openpyxl import load_workbook
    from operational_monitor_provider_receipt_common import _Review
    from operational_monitor_provider_receipt_settlement import _workbook

    provider = "tamara" if fault in ("other_tamara_order", "missing_refund_class") else "tabby"
    book = load_workbook(BytesIO(refund_file(provider)))
    sheet = book.active
    if fault == "duplicate_refund":
        sheet.append([cell.value for cell in sheet[sheet.max_row]])
    else:
        column, value = {"unsigned_principal": ("H", 23), "extra_deduction": ("P", -2.31),
                         "other_transfer_date": ("R", "2026-10-08"), "other_tamara_order": ("B", "HIDDEN-OTHER"),
                         "missing_refund_class": ("F", "unknown")}[fault]
        sheet[column + str(sheet.max_row)] = value
    with pytest.raises(_Review):
        _workbook(content(book))


REFUND_DAYS = ("2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26")
TRANSFER_DAYS = ("2026-10-06", "2026-10-13", "2026-10-20", "2026-10-27")


def installment_file(provider, index, refund, *, sale_number=None, other_merchant=False):
    day, transfer = REFUND_DAYS[index], TRANSFER_DAYS[index]
    number = sale_number or str(8101 + index)
    gross = 115 if number == "8101" else 215
    if provider == "tamara":
        rows = [[day, "HIDDEN-" + number, number, None, "PAY_BY_INSTALMENTS", "captured",
                 "SAR", gross, "Captured", gross, day, 0, 4, 10, 10, 1.50, gross - 11.50, 4],
                [day, "HIDDEN-8101", "8101", None, "PAY_BY_INSTALMENTS", "partially_refunded",
                 "SAR", 115, "Refunded", -refund, day, 0, 0, 0, 0, 0, -refund, 4]]
        book = workbook(provider, rows=rows)
        book.active.insert_rows(2)
        book.active["A2"] = "Statement Date"
    else:
        rows = [[number, day, "Synthetic", "synthetic-account", "Installments", "sale",
                 "SAR", gross, 4, 10, 0, 0, 10, 1.5, .15, 11.50, gross - 11.50, transfer],
                ["8101", day, "Synthetic", "synthetic-account", "Installments", "partial refund",
                 "SAR", -refund, 4, -1, 0, 0, -1, -.15, .15, -1.15, 1.15 - refund, transfer]]
        book = workbook(provider, rows=rows)
    if other_merchant:
        if provider == "tamara":
            book.active["B3"] = "HIDDEN-other-account"
        else:
            book.active["D4"] = book.active["D5"] = "HIDDEN-other-account"
    book.active["B1"] = "HIDDEN-INSTALLMENT-" + str(index)
    book.active["B2"] = transfer
    return content(book)


async def split_statements(db, provider, *, post_second=True, repeat_capture=False, amounts=(10, 13),
                           other_merchant=False):
    credit = Decimal("1.15") if provider == "tabby" else Decimal("0")
    first = await voucher(db, provider=provider, amount=str(Decimal("103.50") - amounts[0] + credit))
    refs = await approved_refund(db, provider, [str(a) for a in amounts], days=REFUND_DAYS)
    a = await settle(db, first, data=installment_file(provider, 0, amounts[0]), matched=1, refund_ids=refs[:1])
    other_net = Decimal("103.50" if repeat_capture else "203.50") - amounts[1] + credit
    second = await create_receipt(db, owner="owner", actor=ACTOR, provider=provider, amount=str(other_net),
        received_on="2026-10-14", bank_message="HIDDEN credit | reference: SECOND-RECEIPT",
        request_id="synthetic-second-request")
    data = installment_file(provider, 1, amounts[1], sale_number="8101" if repeat_capture else None,
                            other_merchant=other_merchant)
    b = await settle(db, second, data=data, refund_ids=refs[1:], seed_orders=False, post=post_second,
                     matched=1 if repeat_capture else 2)
    return first, second, a, b


@pytest.mark.parametrize("provider,nets", [("tamara", ("93.50", "190.50")), ("tabby", ("94.65", "191.65"))])
def test_split_statement_refund_counts_only_the_current_payout(monkeypatch, provider, nets):
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        first, second, a, b = await split_statements(db, provider)
        assert a["ledger_txn_group_id"] != b["ledger_txn_group_id"]
        for i, receipt in enumerate((first, second)):
            result = await read(db, receipt_id=receipt["id"])
            assert result["status"] == "posted", result.get("reason_code")
            assert result["receipt_recorded"] and result["journal_verified"] and result["statement_verified"]
            assert result["amount"] == nets[i] and result["gross"] == ("115.00", "215.00")[i]
            assert result["refunds_total"] == ("10.00", "13.00")[i]
            assert result["verified_refund_payments"] == 1
            assert result["fees_returned_including_vat"] == ("1.15" if provider == "tabby" else "0.00")
            assert result["order_allocation_verified"] is None
    run(execute)


@pytest.mark.parametrize("fault", [
    "unposted", "other_merchant", "other_tabby_merchant", "owner", "missing_receipt", "receipt_amount",
    "missing_link", "missing_original", "wrong_link_amount", "repeated_capture", "reversed_settlement",
    "reversed_payment", "changed_case_total", "changed_row", "extra_execution", "limit", "payment_limit",
])
def test_split_statement_incomplete_history_keeps_first_inflow_for_review(monkeypatch, fault):
    import operational_monitor_provider_receipt_refunds as refunds
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        provider = "tabby" if fault == "other_tabby_merchant" else "tamara"
        first, second, _, b = await split_statements(db, provider, post_second=fault != "unposted",
            repeat_capture=fault == "repeated_capture", other_merchant=fault.endswith("merchant"))
        other = {"id": second["id"]}
        link = {"draft_id": b["id"]}
        if fault == "owner":
            await db.mz2_bank_receipts.update_one(other, {"$set": {"user_id": "other"}})
        elif fault == "missing_receipt":
            await db.mz2_bank_receipts.delete_one(other)
        elif fault == "receipt_amount":
            await db.mz2_bank_receipts.update_one(other, {"$set": {"amount": "190.51"}})
        elif fault == "missing_link":
            await db.mz2_statement_refund_links.delete_one(link)
        elif fault == "missing_original":
            await db.accounting_source_files.delete_one({"file_id": b["source_file_id"]})
        elif fault == "wrong_link_amount":
            await db.mz2_statement_refund_links.update_one(link, {"$set": {"amount": "12.99"}})
        elif fault.startswith("reversed_"):
            item = b if fault == "reversed_settlement" else await db.mz2_statement_refund_links.find_one(link)
            target = item["ledger_txn_group_id"] if fault == "reversed_settlement" else item["txn_group_id"]
            async with await db.client.start_session() as session:
                async with session.start_transaction():
                    await reverse_journal_v2(db, user_id="owner", actor_id="owner", actor_name="owner",
                        original_txn_group_id=target, effective_at="2026-10-14T08:00:00Z",
                        reason="synthetic reversal", mongo_session=session)
        elif fault == "changed_case_total":
            await db.mz2_customer_refunds.update_one({}, {"$set": {"paid": "10.00"}})
        elif fault == "changed_row":
            await db.settlement_entries.update_one({"file_id": b["source_file_id"], "event_type": "refund"},
                {"$set": {"actual_partial_refund_amount": 12.99}})
        elif fault == "extra_execution":
            payment = await db.mz2_customer_refund_payments.find_one({})
            await db.mz2_customer_refund_payments.insert_one(dict(payment, _id="extra", id="extra",
                provider_refund_id="HIDDEN-extra", txn_group_id="HIDDEN-extra-group"))
        elif fault == "limit":
            monkeypatch.setattr(refunds, "MAX_STATEMENTS", 1)
        elif fault == "payment_limit":
            monkeypatch.setattr(refunds, "MAX_PAYMENTS", 1)
        result = await read(db, receipt_id=first["id"])
        assert result["receipt_recorded"] is True and result["amount"] == first["amount"]
        assert result["status"] == "needs_review" and result["statement_verified"] is None, result
        assert result["journal_verified"] is None and "verified_refund_payments" not in result
    run(execute)


def test_split_statement_identical_amounts_keep_their_own_execution_and_day(monkeypatch):
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        first, _, a, b = await split_statements(db, "tamara", amounts=(10, 10))
        valid = await read(db, receipt_id=first["id"])
        assert valid["status"] == "posted" and valid["refunds_total"] == "10.00"
        links = db.mz2_statement_refund_links
        left, right = [await links.find_one({"draft_id": draft["id"]}) for draft in (a, b)]
        for original, other in ((left, right), (right, left)):
            await links.update_one({"_id": original["_id"]},
                {"$set": {key: other[key] for key in ("entry_id", "draft_id")}})
        swapped = await read(db, receipt_id=first["id"])
        assert swapped["receipt_recorded"] and swapped["status"] == "needs_review"
        assert swapped["reason_code"] == "refund_execution_conflict"
    run(execute)


def test_split_statement_rereads_related_receipt_proof(monkeypatch):
    from operational_monitor_provider_receipt import read_one_provider_receipt
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        first, _, _, b = await split_statements(db, "tabby")
        calls = []

        async def change():
            calls.append(True)
            if len(calls) == 2:
                await db.mz2_statement_refund_links.update_one({"draft_id": b["id"]},
                    {"$set": {"linked_by": "other"}})
            return "owner"

        result = await read_one_provider_receipt(db, owner_id="owner", bound_owner_id="owner",
            authorize_owner=change, receipt_id=first["id"])
        assert result["reason_code"] == "receipt_changed_during_read"
        assert result["statement_verified"] is None and result["journal_verified"] is None
    run(execute)


def test_split_statement_full_refund_over_four_payouts_with_two_executions_on_one_day(monkeypatch):
    isolated()
    monkeypatch.setenv(FLAG, "1")

    async def execute(db):
        amounts = ("10.00", "13.00", "42.00", "50.00")
        nets = ("93.50", "190.50", "161.50", "153.50")
        receipts = [await voucher(db, amount=nets[0])]
        refs = await approved_refund(db, "tamara", ["4", "6", "13", "42", "50"],
                                     days=(REFUND_DAYS[0], *REFUND_DAYS))
        await db.unified_orders.insert_many([{"user_id": "owner", "order_number": str(8101 + i)}
                                             for i in range(4)])
        for i, amount in enumerate(amounts):
            if i:
                receipts.append(await create_receipt(db, owner="owner", actor=ACTOR, provider="tamara",
                    amount=nets[i], received_on=TRANSFER_DAYS[i], bank_message=f"HIDDEN credit | reference: FOUR-{i}",
                    request_id=f"synthetic-multi-request-{i}"))
            await settle(db, receipts[i], data=installment_file("tamara", i, int(Decimal(amount))),
                         refund_ids=refs[:2] if i == 0 else [refs[i + 1]],
                         matched=1 if i == 0 else 2, seed_orders=False)
        results = [await read(db, receipt_id=r["id"]) for r in receipts]
        assert all(r["status"] == "posted" and r["journal_verified"] for r in results), results
        assert tuple(r["amount"] for r in results) == nets
        assert tuple(r["refunds_total"] for r in results) == amounts
        assert [r["verified_refund_payments"] for r in results] == [2, 1, 1, 1]
        assert sum(Decimal(r["refunds_total"]) for r in results) == Decimal("115.00")
    run(execute)
