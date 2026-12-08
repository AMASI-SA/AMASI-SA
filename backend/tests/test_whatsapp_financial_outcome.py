"""Actual native journal verification through linked-order review behavior."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import io
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from mongomock_motor import AsyncMongoMockClient

from accounting_ledger_v2 import post_journal_v2, GENERAL_LEDGER_COLLECTION, GROUPS_COLLECTION
from order_engine.whatsapp_financial_outcome import (
    COLLECTION, certify_financial_outcome, install_financial_outcome_indexes,
    read_financial_outcome, verify_financial_outcome_indexes,
)
from order_engine.whatsapp_financial_outcome_sources import EvidenceUnavailable
from order_cost_authority import load_order_cost_authority
from stock_component_consumption_service import PLANS, UNITS
from tests.test_accounting_ledger_v2 import _DB, _open, _atomic

NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)
OWNER = "owner-1"
EMKAN_ID = "3ce7e0dc-1234-4567-89ab-0123456789ab"


async def native_post(native, key, metadata, entries, txn_type="bnpl_sale"):
    return await _atomic(native, lambda session: post_journal_v2(native,
        user_id=OWNER, actor_id=OWNER, actor_name="Synthetic owner", idempotency_key=key,
        txn_type=txn_type, source="synthetic_native_fixture",
        effective_at=native.__dict__.get("_fixture_event_at", "2026-12-01T00:00:00Z"),
        entries=[{**leg, "leg_key": f"{key}:{i}", "entry_type": txn_type} for i, leg in enumerate(entries)],
        metadata=metadata, mongo_session=session))


async def copy_journals(native, db):
    for name, rows in native.rows.items():
        if name.startswith("accounting_"):
            await db[name].delete_many({})
            if rows:
                await db[name].insert_many(deepcopy(rows))


def order_fixture():
    item = {"order_item_id": "line-1", "source_item_id": "line-1", "product_id": "501",
        "quantity": 1, "options_raw": [], "options_normalized": {}}
    return SimpleNamespace(order_id="123", order_number="456", status="completed", items=[item],
        created_at=datetime(2026, 11, 30, tzinfo=timezone.utc),
        totals=SimpleNamespace(currency="SAR", total=115),
        payment=SimpleNamespace(method="mada", method_native="mada", status="paid", paid_amount=115,
            collection_status="paid", remaining_amount=0)), item


async def fixture(refund=0, event_at=None, *, provider="salla", recognition_identity=None,
                  statement_provider_id=EMKAN_ID):
    db = AsyncMongoMockClient(tz_aware=True)["wa_outcome"]
    await install_financial_outcome_indexes(db)
    native = _DB()
    if event_at is not None:
        native._fixture_event_at = event_at.isoformat() if isinstance(event_at, datetime) else event_at
    await _open(native)
    tax = {"gross": "115.00", "net": "100.00", "tax": "15.00"}
    sale_metadata = {"recognition_event_key": "sale-1", "order_reference_id": "456",
        "sales_tax": tax, "original_recognition_key": None}
    if provider == "emkan":
        sale_metadata.update(provider=provider, provider_id=EMKAN_ID)
    if recognition_identity is not None:
        sale_metadata.update(recognition_identity)
    sale = await native_post(native, "sale-1", sale_metadata, [
        {"entity_type": "payment_gateway", "entity_id": provider, "sub_account": "receivable", "side": "debit", "amount": "115.00"},
        {"entity_type": "revenue", "entity_id": "bnpl_sales", "side": "credit", "amount": "100.00"},
        {"entity_type": "tax", "entity_id": "sales_vat_payable", "side": "credit", "amount": "15.00"},
    ])
    await db.mz2_recognition_events.insert_one({"_id": "sale-1", "user_id": OWNER, "status": "posted",
        "txn_group_id": sale["group"]["txn_group_id"], "original_key": None, "proposal": {"tax": tax,
            "event": {"kind": "sale", "currency": "SAR", "order_number": "456", "amount": "115.00",
                      "provider": provider, "canonical_event_id": EMKAN_ID if provider == "emkan" else "capture-1",
                      **({"provider_payment_id": EMKAN_ID} if provider == "emkan" else {})}}})
    shipping = await native_post(native, "shipping-1", {"shipping_event_id": "shipping-1",
        "shipping_event_kind": "courier_fee", "order_reference_id": "456", "tax_treatment": "gross_expense_no_input_vat"}, [
        {"entity_type": "expense", "entity_id": "shipping", "side": "debit", "amount": "10.00"},
        {"entity_type": "courier", "entity_id": "courier-1", "sub_account": "payable", "side": "credit", "amount": "10.00"},
    ], txn_type="mz2_shipping_fee_accrual")
    await db.mz2_shipping_accounting_events.insert_one({"_id": "shipping-1", "user_id": OWNER,
        "status": "posted", "kind": "courier_fee", "txn_group_id": shipping["group"]["txn_group_id"],
        "facts": {"order_number": "456", "total_fee": "10.00", "tax_treatment": "gross_expense_no_input_vat"}})
    import openpyxl
    from settlements_import.parsers.salla import SALLA_AR_HEADERS
    from order_engine.whatsapp_financial_outcome_statement import _parse
    from accounting_source_files import preserve_original
    workbook = openpyxl.Workbook()
    workbook.active.title = "Invoice # 1"
    if provider == "emkan":
        workbook.active.append(["Date:", "2026-12-01", "Settlement Fees:", 0])
        workbook.active.append(["Order ID", "Original bill Amount", "REFUND STATUS",
            "Refunded amount", "Net bill amount", "Total Fee", "VAT amount",
            "Total deduction for EMKAN", "Settelment:"])
        workbook.active.append([statement_provider_id, 115, "PARTIAL REFUND" if refund else "NO REFUND",
            refund, 115 - refund, 5, 0.75, 5.75, 109.25 - refund])
    else:
        workbook.active.append(list(SALLA_AR_HEADERS.values()))
        workbook.active.append([456, 115, "مدى", 5, 110, 0.75, 109.25])
        if refund:
            workbook.active.append([456, -refund, "مدى", 0, -refund, 0, -refund])
    stream = io.BytesIO()
    workbook.save(stream)
    content = stream.getvalue()
    file_hash = hashlib.sha256(content).hexdigest()
    parsed = _parse(content, provider)
    await preserve_original(db, OWNER, "file-1", content)
    settlement = await native_post(native, "fees-1", {"settlement_draft_id": "draft-1",
        "source_file_id": "file-1", "source_file_hash": file_hash, "provider": provider,
        "amounts": {"settlement_fee": "0.00", "settlement_fee_vat": "0.00", "wallet_purchases": "0.00", "other_deductions": "0.00",
            "gross_sales": "115.00", "commission": "5.00", "commission_vat": "0.75",
            "refund_full": "0.00", "refund_partial": format(Decimal(str(refund)), ".2f")}}, [
        {"entity_type": "bank", "entity_id": "bank-1", "sub_account": "main", "side": "debit", "amount": format(Decimal("109.25") - Decimal(str(refund)), ".2f")},
        {"entity_type": "expense", "entity_id": "provider_commission", "side": "debit", "amount": "5.00"},
        {"entity_type": "expense", "entity_id": "provider_commission_vat", "side": "debit", "amount": "0.75"},
        {"entity_type": "payment_gateway", "entity_id": provider, "sub_account": "receivable", "side": "credit", "amount": format(Decimal("115.00") - Decimal(str(refund)), ".2f")},
    ], txn_type="provider_settlement_v2")
    await db.accounting_settlements_v2.insert_one({"id": "draft-1", "user_id": OWNER,
        "source_file_id": "file-1", "source_file_hash": file_hash, "provider": provider, "status": "posted",
        "ledger_txn_group_id": settlement["group"]["txn_group_id"]})
    await db.settlement_files.insert_one({"id": "file-1", "user_id": OWNER, "provider": provider, "file_hash": file_hash})
    if provider == "emkan":
        # The native importer keeps both original UUID fields when it stores
        # the resolved merchant order; these fields alone are not proof.
        parsed["entries"] = [{**row, "source_order_number": row["order_number"],
            "order_number": "456"} for row in parsed["entries"]]
    await db.settlement_entries.insert_many([{**row, "id": "entry-" + str(i + 1), "user_id": OWNER,
        "file_id": "file-1", "matched": True} for i, row in enumerate(parsed["entries"])])
    await copy_journals(native, db)
    order, item = order_fixture()
    if provider == "emkan":
        order.payment.method = order.payment.method_native = "emkan"
    await db[PLANS].insert_one({"_id": "plan-1", "user_id": OWNER, "order_id": "456",
        "bundle_snapshots": {"line-1": {"product_id": "501", "estimated_cost": "40.00"}}})
    await db[UNITS].insert_one({"user_id": OWNER, "plan_id": "plan-1", "order_line_id": "line-1",
        "state": "consumed", "unit_index": 1, "bundle_leaves": [{"actual_cost": "40.00"}]})
    scope = dict(owner=OWNER, order_id=123, order_number="456", binding_ref="b" * 64,
        secret=b"x" * 32, now=NOW, retention_until=NOW + timedelta(days=30), load_order=AsyncMock(return_value=order))
    return db, scope, native


async def certify(db, scope, preview, **changes):
    return await certify_financial_outcome(db, **scope, **dict({"actor_id": OWNER,
        "evidence_digest": preview["evidence_digest"], "finality_confirmed": True,
        "costs_complete_confirmed": True, "authorize": AsyncMock(return_value=True)}, **changes))


@pytest.mark.asyncio
async def test_native_producer_review_and_existing_outcome_consumer_are_connected():
    db, scope, _ = await fixture()
    preview = await read_financial_outcome(db, **scope)
    assert preview["reasons"] == []
    assert preview["payment_observation"] == "paid"
    assert preview["candidate_contribution_sar"] == "44.25"  # 100 - 40 - 10 - 5.75
    assert preview["realized_contribution_sar"] is None
    assert preview["review_status"] == "awaiting_review"
    result = await certify(db, scope, preview)
    assert result["review_status"] == "verified"
    assert result["realized_contribution_sar"] == "44.25"
    assert result["outcome_record"]["outcome"] == "paid_retained"
    assert result["outcome_record"]["contribution_complete"] is True
    from order_engine.whatsapp_sales_outcomes import summarize_outcomes
    assert summarize_outcomes([result["outcome_record"]], coverage_verified=False, cohort_matured=False)["status"] == "unavailable"
    await certify(db, scope, preview, actor_id="another-authorized-reviewer")
    assert await db[COLLECTION].count_documents({}) == 1
    audit = await db[COLLECTION].find_one({})
    assert audit["financial_write"] is False and audit["snapshot_only"] is True
    assert "order_id" not in audit and "actor_id" not in audit
    assert "capture-1" not in str(result) and "bank-1" not in str(result)
    assert result["scope"] == "order_contribution_before_advertising_and_shared_operating_expenses"


@pytest.mark.asyncio
async def test_emkan_original_uuid_is_bound_by_the_sealed_recognition_to_this_merchant_order():
    db, scope, _ = await fixture(provider="emkan")
    # No mutable transaction mapping is available to the outcome reader.
    assert await db.payment_transactions.count_documents({}) == 0
    preview = await read_financial_outcome(db, **scope)
    assert preview["reasons"] == []
    assert preview["payment_observation"] == "paid"
    assert preview["components"]["payment_fees_sar"] == "5.75"
    assert preview["candidate_contribution_sar"] == "44.25"
    result = await certify(db, scope, preview)
    assert result["review_status"] == "verified"
    assert result["realized_contribution_sar"] == "44.25"
    assert EMKAN_ID not in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("identity, reason", [
    ({"provider": "tamara"}, "payment_fee_order_identity_unverified"),
    ({"provider": None}, "payment_fee_order_identity_unverified"),
    ({"provider_id": "another-provider-uuid"}, "payment_fee_order_identity_unverified"),
    ({"provider_id": None}, "payment_fee_order_identity_unverified"),
    ({"order_reference_id": "999"}, "financial_journal_source_conflict"),
])
async def test_emkan_requires_the_matching_sealed_provider_uuid_and_order(identity, reason):
    db, scope, _ = await fixture(provider="emkan", recognition_identity=identity)
    # A correct mutable importer map cannot repair a missing/conflicting seal.
    await db.payment_transactions.insert_one({"user_id": OWNER, "provider": "emkan",
        "provider_id": EMKAN_ID, "order_reference_id": "456"})
    preview = await read_financial_outcome(db, **scope)
    assert reason in preview["reasons"]
    assert preview["payment_observation"] == "unknown"
    assert preview["components"]["payment_fees_sar"] is None
    assert not preview["can_certify"] and preview["realized_contribution_sar"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("field, value", [
    ("provider", "tamara"), ("provider_payment_id", "another-uuid"),
    ("canonical_event_id", "another-uuid"), ("order_number", "999"),
])
async def test_emkan_mutable_recognition_proposal_cannot_replace_the_sealed_identity(field, value):
    db, scope, _ = await fixture(provider="emkan")
    preview = await read_financial_outcome(db, **scope)
    await certify(db, scope, preview)
    await db.mz2_recognition_events.update_one({"_id": "sale-1"},
        {"$set": {"proposal.event." + field: value}})
    changed = await read_financial_outcome(db, **scope)
    assert changed["review_status"] == "invalidated"
    assert changed["evidence_digest"] != preview["evidence_digest"]
    assert changed["realized_contribution_sar"] is None and not changed["can_certify"]
    with pytest.raises(EvidenceUnavailable, match="changed_review_again"):
        await certify(db, scope, preview)


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["missing_seal", "reversed", "tampered_identity"])
async def test_emkan_identity_requires_a_current_verified_native_seal(mutation):
    db, scope, _ = await fixture(provider="emkan")
    preview = await read_financial_outcome(db, **scope)
    await certify(db, scope, preview)
    recognition = await db.mz2_recognition_events.find_one({"_id": "sale-1"})
    query = {"txn_group_id": recognition["txn_group_id"]}
    if mutation == "missing_seal":
        await db[GROUPS_COLLECTION].update_one(query, {"$unset": {"content_hash": 1}})
    elif mutation == "tampered_identity":
        await db[GROUPS_COLLECTION].update_one(query, {"$set": {"metadata.provider_id": "another-uuid"}})
    else:
        from accounting_ledger_v2 import OPERATION_ID
        await db[GROUPS_COLLECTION].insert_one({"user_id": OWNER, "operation_id": OPERATION_ID,
            "reversal_of_txn_group_id": recognition["txn_group_id"]})
    changed = await read_financial_outcome(db, **scope)
    assert changed["review_status"] == "invalidated"
    assert changed["realized_contribution_sar"] is None and not changed["can_certify"]
    assert changed["payment_observation"] == "unknown"
    assert any(reason in changed["reasons"] for reason in
        ("financial_journal_unverified", "financial_journal_reversed"))


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["provider_order_id", "source_order_number"])
async def test_emkan_imported_uuid_fields_cannot_claim_another_orders_statement(field):
    db, scope, _ = await fixture(provider="emkan")
    await db.settlement_entries.update_one({"id": "entry-1"}, {"$set": {field: "another-uuid"}})
    preview = await read_financial_outcome(db, **scope)
    assert "payment_statement_order_rows_changed" in preview["reasons"]
    assert preview["components"]["payment_fees_sar"] is None and not preview["can_certify"]


@pytest.mark.asyncio
async def test_emkan_another_orders_identical_amounts_cannot_supply_this_orders_fees():
    db, scope, _ = await fixture(provider="emkan", statement_provider_id="another-uuid")
    # Both mutable UUID columns can be made to agree, but the original file
    # still contains a different order even when every amount is identical.
    await db.settlement_entries.update_one({"id": "entry-1"}, {"$set": {
        "provider_order_id": EMKAN_ID, "source_order_number": EMKAN_ID}})
    preview = await read_financial_outcome(db, **scope)
    assert "payment_statement_order_rows_changed" in preview["reasons"]
    assert preview["components"]["payment_fees_sar"] is None and not preview["can_certify"]


@pytest.mark.asyncio
@pytest.mark.parametrize("field, value", [
    ("actual_gross_amount", "116.00"), ("actual_partial_refund_amount", "1.00"),
])
async def test_emkan_identity_mapping_does_not_relax_principal_or_refund_reconciliation(field, value):
    db, scope, _ = await fixture(provider="emkan")
    await db.settlement_entries.update_one({"id": "entry-1"}, {"$set": {field: value}})
    preview = await read_financial_outcome(db, **scope)
    assert "payment_settlement_order_reconciliation" in preview["reasons"]
    assert preview["components"]["gross_sales_sar"] == "115.00"
    assert preview["components"]["refunded_gross_sar"] == "0.00"
    assert preview["components"]["payment_fees_sar"] is None and not preview["can_certify"]


@pytest.mark.asyncio
async def test_emkan_identity_mapping_keeps_original_statement_and_posted_totals_equal():
    db, scope, native = await fixture(provider="emkan")
    draft = await db.accounting_settlements_v2.find_one({"id": "draft-1"})
    group = await db[GROUPS_COLLECTION].find_one({"txn_group_id": draft["ledger_txn_group_id"]})
    metadata = deepcopy(group["metadata"])
    metadata["amounts"]["commission"] = "6.00"
    changed = await native_post(native, "different-posted-fees", metadata, [
        {"entity_type": "bank", "entity_id": "bank-1", "sub_account": "main", "side": "debit", "amount": "108.25"},
        {"entity_type": "expense", "entity_id": "provider_commission", "side": "debit", "amount": "6.00"},
        {"entity_type": "expense", "entity_id": "provider_commission_vat", "side": "debit", "amount": "0.75"},
        {"entity_type": "payment_gateway", "entity_id": "emkan", "sub_account": "receivable", "side": "credit", "amount": "115.00"},
    ], txn_type="provider_settlement_v2")
    await copy_journals(native, db)
    await db.accounting_settlements_v2.update_one({"id": "draft-1"},
        {"$set": {"ledger_txn_group_id": changed["group"]["txn_group_id"]}})
    preview = await read_financial_outcome(db, **scope)
    assert "payment_statement_posted_amount_conflict" in preview["reasons"]
    assert preview["components"]["payment_fees_sar"] is None and not preview["can_certify"]


@pytest.mark.asyncio
@pytest.mark.parametrize("settlement_verified", [False, True])
async def test_receivable_recognition_alone_does_not_prove_customer_payment(settlement_verified):
    db, scope, _ = await fixture()
    payment = scope["load_order"].return_value.payment
    payment.method = payment.method_native = "bank_transfer"
    payment.status, payment.collection_status, payment.paid_amount = "pending", "unknown", 0
    if not settlement_verified:
        await db.accounting_source_files.delete_many({})
    preview = await read_financial_outcome(db, **scope)
    assert preview["components"]["gross_sales_sar"] == "115.00"
    assert preview["payment_observation"] == ("paid" if settlement_verified else "unknown")
    if not settlement_verified:
        assert "payment_statement_original_missing" in preview["reasons"]
        assert preview["realized_contribution_sar"] is None and not preview["can_certify"]


@pytest.mark.asyncio
@pytest.mark.parametrize("state, paid, collection", [("pending", 0, "unpaid"), ("partial", 50, "partial")])
@pytest.mark.parametrize("settlement_verified", [False, True])
async def test_canonical_pending_or_partial_amounts_are_preserved(state, paid, collection, settlement_verified):
    db, scope, _ = await fixture()
    payment = scope["load_order"].return_value.payment
    payment.status, payment.collection_status, payment.paid_amount = state, collection, paid
    if not settlement_verified:
        await db.accounting_source_files.delete_many({})
    preview = await read_financial_outcome(db, **scope)
    assert preview["payment_observation"] == state
    assert "outcome_payment_source_conflict" in preview["reasons"]
    assert preview["realized_contribution_sar"] is None and not preview["can_certify"]


@pytest.mark.asyncio
async def test_canonical_confirmed_payment_remains_known_without_fee_proof():
    db, scope, _ = await fixture()
    await db.accounting_source_files.delete_many({})
    preview = await read_financial_outcome(db, **scope)
    assert preview["payment_observation"] == "paid"
    assert preview["components"]["payment_fees_sar"] is None
    assert preview["realized_contribution_sar"] is None and not preview["can_certify"]


@pytest.mark.asyncio
async def test_a_changed_fee_invalidates_the_review_and_stale_digest_cannot_be_approved():
    db, scope, _ = await fixture()
    preview = await read_financial_outcome(db, **scope)
    await certify(db, scope, preview)
    await db.settlement_entries.update_one({"id": "entry-1"}, {"$set": {"actual_payment_fee": "6.00"}})
    changed = await read_financial_outcome(db, **scope)
    assert changed["review_status"] == "invalidated"
    assert changed["realized_contribution_sar"] is None
    assert changed["candidate_contribution_sar"] is None
    assert "payment_statement_order_rows_changed" in changed["reasons"]
    with pytest.raises(EvidenceUnavailable, match="changed_review_again"):
        await certify(db, scope, preview)
    with pytest.raises(EvidenceUnavailable, match="incomplete"):
        await certify(db, scope, changed)  # A new digest cannot legitimize mutable-row fees.
    assert await db[COLLECTION].count_documents({}) == 1


@pytest.mark.asyncio
async def test_native_journal_tampering_and_reversal_never_survive_review():
    for mutation in ("tamper", "reverse"):
        db, scope, _ = await fixture()
        preview = await read_financial_outcome(db, **scope)
        await certify(db, scope, preview)
        source = await db.mz2_shipping_accounting_events.find_one({"_id": "shipping-1"})
        if mutation == "tamper":
            await db[GENERAL_LEDGER_COLLECTION].update_one({"txn_group_id": source["txn_group_id"]}, {"$set": {"amount": "999.00"}})
        else:
            from accounting_ledger_v2 import OPERATION_ID
            await db[GROUPS_COLLECTION].insert_one({"user_id": OWNER, "operation_id": OPERATION_ID,
                "reversal_of_txn_group_id": source["txn_group_id"]})
        changed = await read_financial_outcome(db, **scope)
        assert changed["review_status"] == "invalidated"
        assert changed["realized_contribution_sar"] is None
        assert changed["candidate_contribution_sar"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["salla", "emkan"])
async def test_verified_partial_refund_reduces_revenue_but_missing_inventory_recovery_blocks_profit(provider):
    db, scope, native = await fixture(refund=57.5, provider=provider)
    tax = {"gross": "57.50", "net": "50.00", "tax": "7.50"}
    refund = await native_post(native, "refund-1", {"recognition_event_key": "refund-1",
        "order_reference_id": "456", "sales_tax": tax, "original_recognition_key": "sale-1"}, [
        {"entity_type": "revenue", "entity_id": "bnpl_sales", "side": "debit", "amount": "50.00"},
        {"entity_type": "tax", "entity_id": "sales_vat_payable", "side": "debit", "amount": "7.50"},
        {"entity_type": "payment_gateway", "entity_id": provider, "sub_account": "receivable", "side": "credit", "amount": "57.50"},
    ], txn_type="bnpl_refund")
    await copy_journals(native, db)
    await db.mz2_recognition_events.insert_one({"_id": "refund-1", "user_id": OWNER, "status": "posted",
        "txn_group_id": refund["group"]["txn_group_id"], "original_key": "sale-1", "proposal": {"tax": tax,
            "event": {"kind": "refund", "currency": "SAR", "order_number": "456", "amount": "57.50",
                      "provider": provider, "canonical_event_id": "provider-refund-1"}}})
    preview = await read_financial_outcome(db, **scope)
    assert preview["reasons"] == (["refund_inventory_recovery_unverified"] if provider == "salla" else
        ["payment_fee_evidence_conflict", "refund_inventory_recovery_unverified"])
    assert preview["components"]["refunded_gross_sar"] == "57.50"
    assert preview["components"]["net_revenue_sar"] == "50.00"
    assert preview["candidate_contribution_sar"] is None
    assert preview["realized_contribution_sar"] is None
    with pytest.raises(EvidenceUnavailable, match="incomplete"):
        await certify(db, scope, preview)


@pytest.mark.asyncio
async def test_verified_costs_allow_a_real_negative_contribution_without_clamping():
    db, scope, _ = await fixture()
    await db[UNITS].update_one({}, {"$set": {"bundle_leaves": [{"actual_cost": "100.00"}]}})
    preview = await read_financial_outcome(db, **scope)
    assert preview["candidate_contribution_sar"] == "-15.75"
    assert (await certify(db, scope, preview))["realized_contribution_sar"] == "-15.75"


@pytest.mark.asyncio
async def test_estimate_or_unpaid_refund_never_becomes_actual_or_zero():
    for mutation in ("cost", "refund"):
        db, scope, _ = await fixture()
        if mutation == "cost":
            await db[UNITS].update_one({}, {"$set": {"state": "reserved"}})
        else:
            await db.mz2_customer_refunds.insert_one({"id": "unpaid-refund", "user_id": OWNER,
                "order_number": "456", "amount": "10.00", "state": "due", "original_key": "sale-1"})
        preview = await read_financial_outcome(db, **scope)
        assert preview["realized_contribution_sar"] is None and not preview["can_certify"]
        assert preview["components"]["product_cost_sar" if mutation == "cost" else "refunded_gross_sar"] is None
        with pytest.raises(EvidenceUnavailable, match="incomplete"):
            await certify(db, scope, preview)
        assert await db[COLLECTION].count_documents({}) == 0


@pytest.mark.asyncio
async def test_scope_expiry_permission_and_index_readiness_fail_closed():
    db, scope, _ = await fixture()
    expired = await read_financial_outcome(db, **{**scope, "retention_until": NOW})
    assert expired["reasons"] == ["outcome_binding_expired"]
    wrong = await read_financial_outcome(db, **{**scope, "order_id": 999})
    assert wrong["reasons"] == ["outcome_order_identity_conflict"]
    preview = await read_financial_outcome(db, **scope)
    for authorization in (AsyncMock(return_value=False), AsyncMock(side_effect=[True, False])):
        with pytest.raises(EvidenceUnavailable, match="not_authorized"):
            await certify(db, scope, preview, authorize=authorization)
    assert await db[COLLECTION].count_documents({}) == 0
    index = (await verify_financial_outcome_indexes(db))["sources"]["settlement_entries"]
    await db.settlement_entries.drop_index(index)
    result = await read_financial_outcome(db, **scope)
    assert result["reasons"] == ["financial_source_indexes_missing"]
    assert index not in await db.settlement_entries.index_information()  # GET never installs.


@pytest.mark.asyncio
async def test_financial_evidence_overflow_and_duplicate_sale_are_unavailable():
    db, scope, _ = await fixture()
    row = await db.mz2_recognition_events.find_one({"_id": "sale-1"})
    await db.mz2_recognition_events.insert_many([{**row, "_id": "extra-" + str(index)} for index in range(32)])
    result = await read_financial_outcome(db, **scope)
    assert "financial_order_evidence_limit" in result["reasons"]
    assert result["realized_contribution_sar"] is None


@pytest.mark.asyncio
async def test_single_order_cost_mode_limits_every_read_and_scopes_catalog(monkeypatch):
    import order_cost_bounded_reads as costs
    from bundle_catalog_v2 import BUNDLES
    db, _, _ = await fixture()
    order, item = order_fixture()
    calls = []
    original = costs.bounded_read
    async def observed(database, collection, query, projection, limit, **options):
        calls.append((collection, query, limit))
        return await original(database, collection, query, projection, limit, **options)
    monkeypatch.setattr(costs, "bounded_read", observed)
    await load_order_cost_authority(db, OWNER, [{"order_number": "456", "products": [item]}], bounded_single_order=True)
    assert next(query for name, query, _ in calls if name == BUNDLES)["product_id"] == {"$in": ["501"]}
    assert all(limit <= 200 for _, _, limit in calls)
    with pytest.raises(ValueError, match="scope_too_large"):
        await load_order_cost_authority(db, OWNER, [{"order_number": "456", "products": [{**item, "quantity": 101}]}], bounded_single_order=True)
    await db[UNITS].insert_many([{"user_id": OWNER, "plan_id": "plan-1", "order_line_id": "line-1",
        "state": "consumed", "unit_index": index + 2, "bundle_leaves": [{"actual_cost": "40.00"}]} for index in range(200)])
    with pytest.raises(ValueError, match="read_limit"):
        await load_order_cost_authority(db, OWNER, [{"order_number": "456", "products": [item]}], bounded_single_order=True)


@pytest.mark.asyncio
async def test_cart_change_is_rejected_before_financial_reads_and_strategy_is_bound(monkeypatch):
    import order_engine.whatsapp_financial_outcome as outcome
    db, scope, _ = await fixture()
    collect = AsyncMock()
    with monkeypatch.context() as patch:
        patch.setattr(outcome, "collect_financial_evidence", collect)
        result = await read_financial_outcome(db, **scope, validate_order=lambda _: False)
        assert result["reasons"] == ["outcome_linked_cart_changed"]
        collect.assert_not_awaited()
    scoped = {**scope, "strategy": "coupon", "validate_order": lambda _: True}
    preview = await read_financial_outcome(db, **scoped)
    result = await certify(db, scoped, preview)
    assert result["outcome_record"]["strategy"] == "coupon"
    assert result["outcome_record"]["concession_applied_verified"] is None
    changed = await read_financial_outcome(db, **{**scoped, "strategy": "regular_price"})
    assert changed["review_status"] == "invalidated"


@pytest.mark.asyncio
async def test_original_statement_cannot_be_missing_changed_or_oversize():
    for mutation, reason in (("missing", "payment_statement_original_missing"),
            ("changed", "payment_statement_original_conflict"), ("oversize", "payment_statement_review_limit")):
        db, scope, _ = await fixture()
        if mutation == "missing":
            await db.accounting_source_files.delete_many({})
        elif mutation == "changed":
            await db.accounting_source_files.update_one({}, {"$set": {"content": b"changed source"}})
        else:
            await db.accounting_source_files.update_one({}, {"$set": {"size": 512 * 1024 + 1}})
        preview = await read_financial_outcome(db, **scope)
        assert reason in preview["reasons"]
        assert preview["realized_contribution_sar"] is None and not preview["can_certify"]


@pytest.mark.asyncio
async def test_accounting_day_precision_rejects_old_future_or_unparseable_evidence():
    db, scope, _ = await fixture()
    order = scope["load_order"].return_value
    order.created_at = NOW - timedelta(days=1)
    earlier = await read_financial_outcome(db, **scope)
    assert "financial_event_precedes_order" in earlier["reasons"]
    assert earlier["realized_contribution_sar"] is None
    # Salla exports can carry only an accounting day. A midnight Riyadh
    # posting is not falsely rejected for an order created later that day.
    db, scope, _ = await fixture(event_at=NOW - timedelta(hours=3))
    scope["load_order"].return_value.created_at = NOW - timedelta(hours=1)
    same_day = await read_financial_outcome(db, **scope)
    assert same_day["reasons"] == []
    assert same_day["candidate_contribution_sar"] == "44.25"
    db, scope, _ = await fixture(event_at=NOW + timedelta(days=1))
    future = await read_financial_outcome(db, **scope)
    assert "financial_event_time_conflict" in future["reasons"]
    db, scope, _ = await fixture()
    scope["load_order"].return_value.created_at = "not-a-time"
    malformed = await read_financial_outcome(db, **scope)
    assert "financial_event_time_unverified" in malformed["reasons"]


@pytest.mark.asyncio
async def test_sealed_provider_instants_have_stricter_precision_than_posting_day():
    db, scope, native = await fixture(event_at=NOW - timedelta(minutes=10))
    order = scope["load_order"].return_value
    order.created_at = NOW - timedelta(minutes=20)
    source = {"captured_at": (NOW - timedelta(minutes=30)).isoformat(),
              "delivered_at": (NOW - timedelta(minutes=10)).isoformat()}
    original = await db.mz2_recognition_events.find_one({"_id": "sale-1"})
    journal = await native_post(native, "provider-capture-time", {"recognition_event_key": "sale-1",
        "order_reference_id": "456", "sales_tax": original["proposal"]["tax"],
        "original_recognition_key": None, "recognition_source": source}, [
        {"entity_type": "payment_gateway", "entity_id": "salla", "sub_account": "receivable", "side": "debit", "amount": "115.00"},
        {"entity_type": "revenue", "entity_id": "bnpl_sales", "side": "credit", "amount": "100.00"},
        {"entity_type": "tax", "entity_id": "sales_vat_payable", "side": "credit", "amount": "15.00"},
    ])
    await copy_journals(native, db)
    await db.mz2_recognition_events.update_one({"_id": "sale-1"}, {"$set": {"txn_group_id": journal["group"]["txn_group_id"]}})
    result = await read_financial_outcome(db, **scope)
    assert "financial_event_precedes_order" in result["reasons"]
    assert result["candidate_contribution_sar"] is None


@pytest.mark.parametrize("kind", ["xml_size", "member_count", "rows", "columns"])
def test_original_statement_parser_has_independent_archive_and_cpu_bounds(kind):
    from order_engine.whatsapp_financial_outcome_statement import _parse, MAX_XML_BYTES, MAX_MEMBERS, MAX_ROWS, MAX_COLUMNS
    buffer = io.BytesIO()
    if kind in {"xml_size", "member_count"}:
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            if kind == "xml_size":
                archive.writestr("large.xml", b"x" * (MAX_XML_BYTES + 1))
            else:
                for index in range(MAX_MEMBERS + 1):
                    archive.writestr(str(index) + ".xml", b"x")
    else:
        import openpyxl
        workbook = openpyxl.Workbook()
        workbook.active.title = "Invoice # 1"
        if kind == "rows":
            for index in range(MAX_ROWS + 1):
                workbook.active.append([index])
        else:
            workbook.active.append(list(range(MAX_COLUMNS + 1)))
        workbook.save(buffer)
    with pytest.raises(EvidenceUnavailable, match="payment_statement_review_limit"):
        _parse(buffer.getvalue(), "salla")


@pytest.mark.asyncio
@pytest.mark.parametrize("aggregate", [False, True])
async def test_bounded_read_has_server_budget_hint_and_closes_cursor_on_overflow(aggregate):
    from order_cost_bounded_reads import bounded_read
    calls = {}
    class Cursor:
        def hint(self, value): calls["hint"] = value; return self
        def max_time_ms(self, value): calls["maxTimeMS"] = value; return self
        def limit(self, value): calls["limit"] = value; return self
        async def to_list(self, length): return [{}] * length
        async def close(self): calls["closed"] = True
    class Collection:
        async def index_information(self): return {"existing_scope": {"key": [("user_id", 1), ("order_number", 1)]}}
        def find(self, query, projection): calls["query"] = query; return Cursor()
        def aggregate(self, pipeline, **options): calls.update(options); calls["pipeline"] = pipeline; return Cursor()
    with pytest.raises(ValueError, match="read_limit"):
        await bounded_read({"mezan_component_order_lifecycle_v1": Collection()},
            "mezan_component_order_lifecycle_v1", {"user_id": OWNER, "order_number": "456"},
            {"_id": 0}, 1, aggregate_projection=aggregate)
    assert calls["hint"] == "existing_scope" and calls["maxTimeMS"] == 1000 and calls["closed"] is True
    assert (calls["pipeline"][1]["$limit"] if aggregate else calls["limit"]) == 2
