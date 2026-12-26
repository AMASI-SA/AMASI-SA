"""Actual native evidence, isolated Mongo, no reader mutations or providers."""
from copy import deepcopy
from decimal import Decimal
import time
from uuid import uuid4

from bson import BSON
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient
import pytest
import pytest_asyncio

from tests.test_google_ads_management import mongo_uri
from tests.test_dashboard_operational_statement_fees import paid_state, accepted_event, accept, OWNER, SNAPSHOT
from operational_balance_store import STATES
from mezan_mcp import ads_order_cost_evidence as evidence


def current_order():
    return {"user_id": OWNER, "order_number": "order-one", "order_id": "one", "salla_order_id": "one",
        "order_status": "delivered", "payment_method": "tabby", "currency": "SAR", "original_currency": "SAR",
        "total_amount": 100, "total_amount_sar": 100, "tax": 0,
        "created_at_utc": SNAPSHOT, "updated_at": SNAPSHOT,
        "raw_by_source": {"salla_direct": {"id": "one", "reference_id": "order-one",
            "created_at": SNAPSHOT, "updated_at": SNAPSHOT, "currency": "SAR"}}}


def native_state():
    state, _ = paid_state()
    state["revision"] = 9
    accept(state, accepted_event(state))
    engine = state["engine"]
    engine["order_versions"] = {"one": SNAPSHOT}
    engine["facts"].update({
        "delivery_event:one": {"schema": "operational_delivery_event_v1", "id": "delivered-one", "order_id": "one",
            "order_number": "order-one", "order_created_at": SNAPSHOT, "delivered_at": SNAPSHOT,
            "party_type": "courier", "party_id": "carrier", "currency": "SAR"},
        "shipping:one": {"id": "carrier", "party_type": "courier", "cost": "12.00", "fee_currency": "SAR",
            "component_mode": False, "delivered_at": SNAPSHOT, "cod_amount": "0.00"},
        "shipping_fee:one": {"cost": "12.00", "currency": "SAR"},
    })
    engine["obligations"]["shipping:one"] = {"id": "shipping:one", "kind": "shipping", "party_id": "carrier",
        "party_type": "courier", "direction": "payable", "currency": "SAR", "confirmed": "12.00", "expected": "0.00"}
    return state


@pytest_asyncio.fixture
async def h(mongo_uri, monkeypatch):
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=1500)
    name = "native_order_cost_evidence_" + uuid4().hex
    db = client[name]
    state = native_state()
    await db[STATES].insert_one(deepcopy(state))
    import httpx
    def forbidden(*args, **kwargs):
        raise AssertionError("Native saved evidence attempted provider I/O")
    monkeypatch.setattr(httpx.AsyncClient, "request", forbidden)
    try:
        yield db, state
    finally:
        await client.drop_database(name)
        client.close()


async def read(h, orders=None, expected=None, **kwargs):
    db, state = h
    return await evidence.load_native_order_cost_evidence(db, OWNER, orders if orders is not None else [current_order()],
        session=None, expected_state=state if expected is None else expected, deadline=time.monotonic()+8, **kwargs)


async def records(db):
    return {name: await db[name].find().sort("_id", 1).to_list(None) for name in await db.list_collection_names()}


@pytest.mark.asyncio
async def test_native_frozen_shipping_and_accepted_fee_are_actual_without_repricing(h):
    before = await records(h[0])
    result = await read(h)
    row = result["orders"]["one"]
    assert row["shipping"]["amount_sar"] == "12.00"
    assert row["shipping"]["complete"] is True
    assert row["payment"].get("fee_net_sar") == "7.00", row
    assert row["payment"]["fee_vat_sar"] == "1.05"
    assert row["payment"]["amount_sar"] == "8.05"
    assert row["payment"]["complete"] is True
    assert row["complete"] and result["complete"]
    assert row["source_revision"]["revision"] == 9
    assert result["read_only"] and result["read_budget"]["bytes"] < 100000
    assert await records(h[0]) == before


@pytest.mark.asyncio
async def test_revision_and_order_version_changes_withhold_actuals(h):
    expected = deepcopy(h[1]); expected["revision"] -= 1
    result = await read(h, expected=expected)
    assert not result["complete"] and "native_state_revision_changed" in result["gaps"]
    order = current_order(); order["raw_by_source"]["salla_direct"]["updated_at"] = "2026-11-02T12:00:00+03:00"
    result = await read(h, orders=[order])
    row = result["orders"]["one"]
    assert not row["complete"] and row["payment"]["amount_sar"] is None and row["shipping"]["amount_sar"] is None
    assert "native_order_version_changed" in row["gaps"]


@pytest.mark.asyncio
async def test_revenue_only_legacy_fact_never_certifies_missing_native_cost(h):
    state = deepcopy(h[1]); state["engine"]["facts"] = {}; state["engine"]["obligations"] = {}
    state["engine"]["provider_fee_inputs"] = {}; state["provider_statement_reconciliation"] = {}
    await h[0][STATES].replace_one({"_id": OWNER}, state)
    order = current_order(); order["profit_facts"] = {"known": True, "revenue_sar":100,"net_profit_sar":50,"shipping_sar":12,"fees_sar":8.05}
    result = await read((h[0],state),orders=[order])
    row = result["orders"]["one"]
    assert row["shipping"]["amount_sar"] is None and row["payment"]["amount_sar"] is None
    assert row["legacy_fallback"]["present"] and not row["legacy_fallback"]["certified"] and not row["legacy_fallback"]["used"]


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [False, True])
async def test_explicit_zero_actual_fee_vat_differs_from_missing_vat(h, missing):
    state = deepcopy(h[1])
    event = accepted_event(state, fee="0.00", vat="0.00", total="0.00")
    if missing: event.pop("fee_vat")
    accept(state, event)
    await h[0][STATES].replace_one({"_id": OWNER}, state)
    row = (await read((h[0], state)))["orders"]["one"]
    assert row["payment"]["amount_sar"] == (None if missing else "0.00")
    assert row["payment"]["complete"] is not missing


@pytest.mark.asyncio
async def test_component_only_shipping_is_known_subtotal_not_missing_commission_zero(h):
    state = deepcopy(h[1]); facts = state["engine"]["facts"]; claims = state["engine"]["obligations"]
    facts["shipping:one"]["component_mode"] = True
    facts["shipping:one:base_shipping"] = {"cost":"12.00","currency":"SAR"}
    claims["shipping:one:base_shipping"] = {**claims.pop("shipping:one"),"id":"shipping:one:base_shipping"}
    await h[0][STATES].replace_one({"_id": OWNER}, state)
    row = (await read((h[0],state)))["orders"]["one"]
    assert row["shipping"]["amount_sar"] is None
    assert row["shipping"]["known_subtotal_sar"] == "12.00"
    assert "native_shipping_component_set_not_certified" in row["gaps"]


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["missing_delivery", "expected_only", "wrong_party", "currency", "issue"])
async def test_shipping_never_uses_forecast_or_unbound_delivery(h, problem):
    state = deepcopy(h[1]); engine = state["engine"]
    if problem == "missing_delivery": engine["facts"].pop("delivery_event:one")
    elif problem == "expected_only": engine["obligations"]["shipping:one"].update(confirmed="0.00",expected="12.00")
    elif problem == "wrong_party": engine["obligations"]["shipping:one"]["party_id"]="different-carrier"
    elif problem == "currency": engine["facts"]["shipping_fee:one"]["currency"]="USD"
    else: engine["issues"].append({"code":"courier_fee_historical_review_required","source_id":"one"})
    await h[0][STATES].replace_one({"_id": OWNER}, state)
    row = (await read((h[0],state)))["orders"]["one"]
    assert row["shipping"]["amount_sar"] is None and row["payment"]["amount_sar"] == "8.05"
    assert not row["complete"]


@pytest.mark.asyncio
async def test_native_state_change_during_source_read_discards_every_amount(h, monkeypatch):
    actual = evidence._state
    async def changed(budget, header):
        value = await actual(budget, header)
        await h[0][STATES].update_one({"_id":OWNER},{"$inc":{"revision":1}})
        return value
    monkeypatch.setattr(evidence,"_state",changed)
    result = await read(h)
    assert "native_state_revision_changed" in result["gaps"]
    assert all(result["orders"]["one"][key]["amount_sar"] is None for key in ("shipping","payment"))


@pytest.mark.asyncio
@pytest.mark.parametrize("storage", ["paged", "packed"])
async def test_bounded_native_archive_decoders_preserve_actuals_without_audit_hydration(h, storage):
    from operational_balance_archive import compact_financial_snapshot
    from operational_state_pages import prepare
    state=deepcopy(h[1]); state["engine"]["facts"]["unused"]={"padding":"x"*20000}
    if storage=="paged":
        state["engine"]["audit"]=[{"notes":"unused audit "+"x"*15000} for _ in range(12)]
        stored,pages=prepare(OWNER,h[1],h[1],state,5000)
        await h[0][evidence.AUDIT_PAGES].insert_many(pages)
    else: stored=compact_financial_snapshot(state,5000)
    await h[0][STATES].replace_one({"_id":OWNER},stored)
    before=await records(h[0])
    result=await read((h[0],state))
    assert result["orders"]["one"]["payment"]["amount_sar"]=="8.05",result
    assert result["orders"]["one"]["shipping"]["amount_sar"]=="12.00",result
    assert result["read_budget"]["bytes"]<100000
    assert await records(h[0])==before


@pytest.mark.asyncio
@pytest.mark.parametrize("storage", ["inline", "paged", "packed"])
async def test_large_indivisible_native_root_returns_gap_before_payload_transfer(h, storage):
    from operational_balance_archive import compact_financial_snapshot
    from operational_state_pages import prepare
    state=deepcopy(h[1]); state["engine"]["facts"]["unused"]={"padding":"x"*(evidence.MAX_STATE_BYTES+10000)}
    if storage=="paged":
        stored,pages=prepare(OWNER,h[1],h[1],state,5000)
        await h[0][evidence.AUDIT_PAGES].insert_many(pages)
    elif storage=="packed": stored=compact_financial_snapshot(state,20000)
    else: stored=state
    await h[0][STATES].replace_one({"_id":OWNER},stored)
    result=await read((h[0],state))
    assert not result["complete"] and any("capacity" in gap for gap in result["gaps"]),result
    assert result["orders"]["one"]["payment"]["amount_sar"] is None
    assert result["read_budget"]["bytes"]<10000


@pytest.mark.asyncio
async def test_foreign_owner_and_duplicate_orders_rejected_before_any_read(h):
    class Forbidden:
        def __getitem__(self,key): raise AssertionError("Invalid scope reached Mongo")
    foreign=current_order();foreign["user_id"]="foreign-owner"
    for rows in ([foreign],[current_order(),current_order()]):
        with pytest.raises(ValueError):
            await evidence.load_native_order_cost_evidence(Forbidden(),OWNER,rows,session=None,expected_state=None,deadline=time.monotonic()+5)
    result=await evidence.load_native_order_cost_evidence(Forbidden(),OWNER,[],session=None,expected_state=None,deadline=time.monotonic()+5)
    assert result["orders"]=={} and not result["complete"] and result["read_budget"]["reads"]==0


async def seed_sealed_shipping(db, *, rich=False):
    """Native core emits a synthetic journal in memory; only fixture rows enter the test DB."""
    import accounting_ledger_v2 as core
    from accounting_shipping_native_contract import digest,quote,SOURCE
    from tests.test_accounting_ledger_v2 import _DB
    proof={"user_id":OWNER,"order_id":"one","order_number":"order-one","order_created_at":SNAPSHOT,
        "delivery_event_at":SNAPSHOT,"source_revision":SNAPSHOT,"source_record_id":"one","source_hash":"a"*64,
        "party_type":"courier","party_id":"carrier","delivery_status":"delivered","currency":"SAR",
        "sale_total":"100.00","cod_amount":"0.00","status":"sealed","payment_method":"tabby"}
    proof["seal"]=digest(proof);proof["_id"]="native-evidence-one"
    await db[evidence.SHIPPING_EVIDENCE].insert_one(proof)
    rate={"id":"native-rate-one","delivery_fee":"12.00","cod_fixed_fee":"0.00","cod_percent":"0",
        "vat_percent":"15","vat_included":False,"vat_treatment":"net_expense_with_input_vat"}
    costs=quote(rate,Decimal("0"))
    if rich:
        rate["kind"]="rich"
        costs.update(shipping_net="10.00",shipping_vat="1.50",cod_commission="2.00",cod_commission_vat="0.30")
        names=[("shipping_net","expense","shipping"),("shipping_vat","tax","input_vat"),
            ("cod_commission","expense","courier_cod_commission"),("cod_commission_vat","tax","input_vat")]
    else: names=[("expense","expense","shipping"),("input_vat","tax","input_vat")]
    legs=[{"leg_key":name,"entity_type":kind,"entity_id":identity,"side":"debit","amount":costs[name],"entry_type":"shipping_fee_accrual"} for name,kind,identity in names]
    legs.append({"leg_key":"payable","entity_type":"courier","entity_id":"carrier","sub_account":"payable",
        "side":"credit","amount":costs["gross"],"entry_type":"shipping_fee_accrual"})
    metadata={"party_type":"courier","party_id":"carrier","order_number":"order-one",
        "evidence_id":proof["_id"],"rate":rate,"costs":costs}
    prepared=core._prepare_journal(user_id=OWNER,idempotency_key="native-shipping-test",txn_type="shipping_fee_accrual",
        source=SOURCE,effective_at=SNAPSHOT,entries=legs,notes="",metadata=metadata)
    memory=_DB()
    await core._insert_prepared_journal(memory,prepared=prepared,actor_id=OWNER,actor_name="Synthetic owner",
        write_mode=core._OPERATIONAL_WRITE_MODE,session=None)
    for name in (core.GROUPS_COLLECTION,core.GENERAL_LEDGER_COLLECTION,core.AUDIT_COLLECTION):
        await db[name].insert_many(memory.rows[name])
    event={"_id":digest([OWNER,"fee",proof["_id"]]),"user_id":OWNER,"kind":"fee",**metadata,
        "txn_group_id":prepared["txn_group_id"],"created_at":SNAPSHOT}
    await db[evidence.SHIPPING_EVENTS].insert_one(event)
    return event,proof


@pytest.mark.asyncio
@pytest.mark.parametrize("rich",[False,True])
async def test_verified_native_journal_separates_expense_and_input_vat_without_double_charge(h,rich):
    event,proof=await seed_sealed_shipping(h[0],rich=rich)
    before=await records(h[0])
    row=(await read(h))["orders"]["one"]
    assert row["shipping"]["amount_sar"]=="12.00",row
    assert row["shipping"]["input_vat_sar"]=="1.80"
    assert row["shipping"]["gross_payable_sar"]=="13.80"
    assert row["shipping"]["txn_group_id"]==event["txn_group_id"]
    assert row["shipping"]["source"]=="accounting_shipping_native:verified_unreversed_journal"
    assert await records(h[0])==before


@pytest.mark.asyncio
@pytest.mark.parametrize("problem",["seal","event_metadata","journal_leg","reversal","source_revision"])
async def test_unsealed_changed_or_reversed_journal_never_certifies_shipping(h,problem):
    import accounting_ledger_v2 as core
    event,proof=await seed_sealed_shipping(h[0])
    if problem=="seal": await h[0][evidence.SHIPPING_EVIDENCE].update_one({"_id":proof["_id"]},{"$set":{"sale_total":"101.00"}})
    elif problem=="event_metadata": await h[0][evidence.SHIPPING_EVENTS].update_one({"_id":event["_id"]},{"$set":{"costs.expense":"11.00","costs.input_vat":"2.80"}})
    elif problem=="journal_leg": await h[0][core.GENERAL_LEDGER_COLLECTION].update_one({"txn_group_id":event["txn_group_id"],"side":"debit"},{"$set":{"amount":"11.00"}})
    elif problem=="reversal": await h[0][core.GROUPS_COLLECTION].insert_one({"_id":"synthetic-reversal","user_id":OWNER,"operation_id":core.OPERATION_ID,"reversal_of_txn_group_id":event["txn_group_id"]})
    else:
        order=current_order();order["raw_by_source"]["salla_direct"]["updated_at"]="2026-11-03T12:00:00+03:00"
        result=await read(h,orders=[order]);assert result["orders"]["one"]["shipping"]["amount_sar"] is None;return
    row=(await read(h))["orders"]["one"]
    assert row["shipping"]["amount_sar"] is None and not row["shipping"]["complete"],row


async def seed_import(db, *, vat="1.05", gross="100.00"):
    from settlements_import.service import _consolidate_rows
    amount=Decimal(gross)-Decimal("7.00")-Decimal(vat)
    row={"id":"native-entry-one","user_id":OWNER,"file_id":"native-import-one","provider":"tabby",
        "order_number":"order-one","event_type":"sale","matched":True,"actual_payment_method":"tabby",
        "actual_gross_amount":gross,"actual_payment_fee":"7.00","actual_payment_vat":vat,
        "actual_net_amount":str(amount),"actual_refund_amount":"0.00","actual_partial_refund_amount":"0.00",
        "settlement_reference":"official-file-reference","settlement_date":"2026-11-02"}
    await db[evidence.SETTLEMENT_FILES].insert_one({"id":"native-import-one","user_id":OWNER,"provider":"tabby",
        "file_hash":"d"*64,"uploaded_at":"2026-11-02T12:01:00+03:00","header":{"currency":"SAR"},"rows":1,
        "filename":"must-not-read-private@example.test.xlsx","raw_csv":"must-not-read"})
    await db[evidence.SETTLEMENT_ENTRIES].insert_one({**row,"raw_row":{"email":"must-not-read@example.test"}})
    consolidated=_consolidate_rows([row])
    order=current_order()
    order.update(consolidated["actual_fields"],payment_fee_status="actual",last_settlement_file_id="native-import-one",
        last_settlement_applied_at="2026-11-02T12:00:00+03:00",settlement_source="tabby",
        settlement_reference=consolidated["settlement_reference"],settlement_date=consolidated["settlement_date"])
    return order


@pytest.mark.asyncio
async def test_actual_import_trace_works_when_large_engine_cannot_be_read(h):
    import json
    state=deepcopy(h[1]);state["engine"]["facts"]["huge"]={"padding":"x"*(evidence.MAX_STATE_BYTES+1)}
    await h[0][STATES].replace_one({"_id":OWNER},state)
    order=await seed_import(h[0])
    before=await records(h[0])
    result=await read((h[0],state),orders=[order])
    payment=result["orders"]["one"]["payment"]
    assert payment["amount_sar"]=="8.05" and payment["complete"],result
    assert payment["source"]=="settlements_import:consolidated_exact_current_file_rows"
    assert result["read_budget"]["bytes"]<15000
    assert "raw_csv" not in json.dumps(result) and "@example.test" not in json.dumps(result)
    assert await records(h[0])==before


@pytest.mark.asyncio
@pytest.mark.parametrize("problem",["missing_vat","zero_vat","current_fee","current_gross","duplicate","file_missing","wrong_currency","foreign_file","unmatched"])
async def test_import_current_order_file_currency_vat_and_economic_identity_are_required(h,problem):
    order=await seed_import(h[0],vat="0.00" if problem=="zero_vat" else "1.05")
    # Remove the independent accepted-event route, to exercise only the
    # importer's real current-file authority and its own negative checks.
    state=deepcopy(h[1]);state["engine"]["provider_fee_inputs"]={};state["provider_statement_reconciliation"]={}
    await h[0][STATES].replace_one({"_id":OWNER},state)
    if problem=="missing_vat": await h[0][evidence.SETTLEMENT_ENTRIES].update_one({"id":"native-entry-one"},{"$unset":{"actual_payment_vat":""}})
    elif problem=="current_fee": order["actual_payment_fee"]=8
    elif problem=="current_gross": order["total_amount"]=101;order["total_amount_sar"]=101
    elif problem=="duplicate":
        duplicate=await h[0][evidence.SETTLEMENT_ENTRIES].find_one({"id":"native-entry-one"},{"_id":0})
        duplicate["id"]="different-storage-id-same-economics"
        await h[0][evidence.SETTLEMENT_ENTRIES].insert_one(duplicate)
        await h[0][evidence.SETTLEMENT_FILES].update_one({"id":"native-import-one"},{"$set":{"rows":2}})
    elif problem=="file_missing": await h[0][evidence.SETTLEMENT_FILES].delete_many({})
    elif problem=="wrong_currency": await h[0][evidence.SETTLEMENT_FILES].update_one({"id":"native-import-one"},{"$set":{"header.currency":"USD"}})
    elif problem=="foreign_file": await h[0][evidence.SETTLEMENT_FILES].update_one({"id":"native-import-one"},{"$set":{"user_id":"foreign-owner"}})
    elif problem=="unmatched": await h[0][evidence.SETTLEMENT_ENTRIES].update_one({"id":"native-entry-one"},{"$set":{"matched":False}})
    result=await read((h[0],state),orders=[order])
    assert result["orders"]["one"]["payment"]["amount_sar"] is None,result
    assert not result["orders"]["one"]["payment"]["complete"]


@pytest.mark.asyncio
async def test_foreign_currency_import_requires_exact_canonical_sar_conversion(h):
    order=await seed_import(h[0],gross="500.00")
    state=deepcopy(h[1]);state["engine"]["provider_fee_inputs"]={};state["provider_statement_reconciliation"]={}
    await h[0][STATES].replace_one({"_id":OWNER},state)
    order.update(original_currency="USD",currency="USD",original_total_amount=100,total_amount=100,
        total_amount_sar=500,currency_conversion_status="verified",accounting_currency="SAR",exchange_rate_to_sar="5")
    good=await read((h[0],state),orders=[order])
    assert good["orders"]["one"]["payment"]["amount_sar"]=="8.05",good
    order.update(currency_conversion_status="unverified_rate",exchange_rate_to_sar=None)
    bad=await read((h[0],state),orders=[order])
    assert bad["orders"]["one"]["payment"]["amount_sar"] is None


@pytest.mark.asyncio
async def test_native_salla_timezone_object_binds_to_same_source_instant(h):
    order=current_order()
    order["raw_by_source"]["salla_direct"]["updated_at"]={"date":"2026-11-01 12:00:00","timezone":"Asia/Riyadh"}
    result=await read(h,orders=[order])
    assert result["orders"]["one"]["payment"]["amount_sar"]=="8.05"
    assert result["source_revision"]["as_of"].endswith("+00:00")


@pytest.mark.asyncio
async def test_source_projection_does_not_transfer_unrelated_large_import_payload(h):
    order=await seed_import(h[0])
    state=deepcopy(h[1]);state["engine"]["provider_fee_inputs"]={};state["provider_statement_reconciliation"]={}
    await h[0][STATES].replace_one({"_id":OWNER},state)
    await h[0][evidence.SETTLEMENT_FILES].update_one({"id":"native-import-one"},{"$set":{"unused_raw_payload":"x"*(evidence.MAX_BYTES+100)}})
    result=await read((h[0],state),orders=[order])
    assert result["orders"]["one"]["payment"]["amount_sar"]=="8.05",result
    assert result["read_budget"]["bytes"]<20000


@pytest.mark.asyncio
async def test_missing_native_header_never_reads_or_invents_large_state(h):
    await h[0][STATES].delete_one({"_id":OWNER})
    result=await read(h)
    assert result["gaps"]==["native_state_header_unavailable"]
    assert not result["complete"] and result["orders"]["one"]["payment"]["amount_sar"] is None


@pytest.mark.asyncio
async def test_deadline_returns_closed_gap_without_source_refresh(h):
    result=await evidence.load_native_order_cost_evidence(h[0],OWNER,[current_order()],session=None,expected_state=h[1],deadline=time.monotonic()-1)
    assert "native_cost_read_timeout" in result["gaps"] and not result["complete"]


def test_read_capability_has_no_writers_and_denies_unscoped_or_secret_collections():
    budget=evidence._Budget(None,OWNER,None,time.monotonic()+5)
    adapter=evidence._NativeDB(budget)
    for name in ("users","settings","general_ledger","mezan_google_ads_credentials_v2"):
        with pytest.raises(evidence.EvidenceGap): adapter[name]
    collection=adapter[evidence.STATES]
    assert not any(hasattr(collection,method) for method in ("insert_one","update_one","delete_one","create_index","bulk_write"))
    with pytest.raises(evidence.EvidenceGap): budget.guard(evidence.STATES,{"_id":OWNER,"owner_id":"foreign"})


@pytest.mark.asyncio
async def test_later_explicit_native_fee_can_complete_originally_unpriced_delivery(h):
    state=deepcopy(h[1]);state["engine"]["facts"]["shipping:one"]["cost"]=None
    await h[0][STATES].replace_one({"_id":OWNER},state)
    row=(await read((h[0],state)))["orders"]["one"]
    assert row["shipping"]["amount_sar"]=="12.00" and row["shipping"]["complete"]


@pytest.mark.asyncio
async def test_current_imported_refund_cannot_be_hidden_by_older_accepted_fee_snapshot(h):
    from settlements_import.service import _consolidate_rows
    order=await seed_import(h[0])
    capture=await h[0][evidence.SETTLEMENT_ENTRIES].find_one({"id":"native-entry-one"},{"_id":0,"raw_row":0})
    refund={**capture,"id":"native-refund-one","event_type":"refund","transaction_id":"refund-reference",
        "actual_gross_amount":"0.00","actual_payment_fee":"-2.00","actual_payment_vat":"-0.30",
        "actual_net_amount":"-37.70","actual_partial_refund_amount":"40.00"}
    await h[0][evidence.SETTLEMENT_ENTRIES].insert_one(refund)
    await h[0][evidence.SETTLEMENT_FILES].update_one({"id":"native-import-one"},{"$set":{"rows":2}})
    order.update(_consolidate_rows([capture,refund])["actual_fields"])
    row=(await read(h,orders=[order]))["orders"]["one"]
    assert row["payment"]["source"]=="settlements_import:consolidated_exact_current_file_rows",row
    assert row["payment"]["amount_sar"]=="5.75" and row["payment"]["fee_vat_sar"]=="0.75"
    order["actual_partial_refund_amount"]=41
    assert (await read(h,orders=[order]))["orders"]["one"]["payment"]["amount_sar"] is None


@pytest.mark.asyncio
async def test_pending_refund_keeps_current_fee_coverage_unproven(h):
    order=await seed_import(h[0]);order["pending_refund_amount"]=10
    row=(await read(h,orders=[order]))["orders"]["one"]
    assert row["payment"]["amount_sar"] is None and not row["payment"]["complete"]


@pytest.mark.asyncio
async def test_corrupt_selected_page_is_never_used_as_actual_fee_or_zero(h):
    from operational_state_pages import prepare
    state=deepcopy(h[1]);state["engine"]["facts"]["padding"]={"value":"x"*20000}
    stored,pages=prepare(OWNER,h[1],h[1],state,5000)
    await h[0][evidence.AUDIT_PAGES].insert_many(pages)
    await h[0][STATES].replace_one({"_id":OWNER},stored)
    target=next(page for page in pages if page["path"]=="engine.facts" and page["kind"]=="state_leaf_v1")
    await h[0][evidence.AUDIT_PAGES].update_one({"_id":target["_id"]},{"$set":{"sha256":"0"*64}})
    result=await read((h[0],state))
    assert "native_state_integrity_unavailable" in result["gaps"]
    assert result["orders"]["one"]["payment"]["amount_sar"] is None


@pytest.mark.asyncio
async def test_caller_snapshot_does_not_hide_newer_owner_revision(h):
    async with await h[0].client.start_session() as session:
        async with session.start_transaction():
            expected=await h[0][STATES].find_one({"_id":OWNER},session=session)
            await h[0][STATES].update_one({"_id":OWNER},{"$inc":{"revision":1}})
            result=await evidence.load_native_order_cost_evidence(h[0],OWNER,[current_order()],session=session,
                expected_state=expected,deadline=time.monotonic()+8)
    assert "native_state_revision_changed" in result["gaps"] and not result["complete"]


@pytest.mark.asyncio
async def test_shared_parent_bills_all_actual_source_reads_exactly_once_across_batches(h):
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    class Parent(DecisionDatabase):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**kwargs);self.actual=[]
        def consume(self,collection,rows):
            self.actual.extend((collection,deepcopy(row)) for row in rows)
            return super().consume(collection,rows)
    parent=Parent(h[0],OWNER,deadline=time.monotonic()+20)
    first=await read(h,shared_budget=parent)
    assert first["complete"]
    assert parent.bytes==first["read_budget"]["bytes"]
    assert parent.rows==first["read_budget"]["rows"]
    second=await read(h,shared_budget=parent)
    assert second["complete"]
    assert parent.bytes==sum(row["read_budget"]["bytes"] for row in (first,second))
    assert parent.rows==sum(row["read_budget"]["rows"] for row in (first,second))
    assert parent.bytes==sum(len(BSON.encode(row)) for collection,row in parent.actual)
    assert parent.rows==len(parent.actual)
    # The two outside-snapshot header rechecks are actual source reads too.
    assert parent.evidence[STATES]["records_read"]>=6
    assert sum(collection==STATES and set(row)=={"_id","owner_id","revision","status","started_at","engine"}
               and set(row["engine"])=={"as_of"} for collection,row in parent.actual)==4


@pytest.mark.asyncio
async def test_nearly_exhausted_parent_rejects_before_large_native_payload(h):
    from mezan_mcp.ads_decision_sources import DecisionDatabase,MAX_BYTES
    state=deepcopy(h[1]);state["engine"]["facts"]["padding"]={"value":"x"*100000}
    await h[0][STATES].replace_one({"_id":OWNER},state)
    class Collection:
        def __init__(self,inner):self.inner=inner
        def aggregate(self,*args,**kwargs):return self.inner.aggregate(*args,**kwargs)
        def find(self,query,projection=None,**kwargs):
            assert not (projection or {}).get("engine.facts"),"Exhausted parent allowed the large state payload"
            return self.inner.find(query,projection,**kwargs)
    class Database:
        def __getitem__(self,name):return Collection(h[0][name])
    parent=DecisionDatabase(h[0],OWNER,deadline=time.monotonic()+15)
    parent.bytes=MAX_BYTES-5000
    with pytest.raises(HTTPException) as error:
        await evidence.load_native_order_cost_evidence(Database(),OWNER,[current_order()],session=None,
            expected_state=state,deadline=time.monotonic()+8,shared_budget=parent)
    assert error.value.detail["code"]=="finance_mcp_decision_source_capacity"
    assert parent.bytes<MAX_BYTES and parent.bytes>MAX_BYTES-5000


@pytest.mark.asyncio
async def test_second_batch_cannot_reset_remaining_parent_row_budget(h):
    from mezan_mcp.ads_decision_sources import DecisionDatabase,MAX_ROWS
    parent=DecisionDatabase(h[0],OWNER,deadline=time.monotonic()+20)
    first=await read(h,shared_budget=parent)
    assert first["complete"]
    # Prior tool work has legitimately used all but one remaining row. The
    # next batch shares that same counter instead of obtaining a fresh cap.
    parent.rows=MAX_ROWS-1
    with pytest.raises(HTTPException) as error:await read(h,shared_budget=parent)
    assert error.value.detail["code"]=="finance_mcp_decision_source_capacity"


@pytest.mark.asyncio
async def test_parent_owner_exception_inside_verified_journal_is_not_qualified_as_missing_cost(h):
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    await seed_sealed_shipping(h[0])
    denial=HTTPException(403,{"code":"finance_mcp_binding_revoked"})
    class Parent(DecisionDatabase):
        def consume(self,collection,rows):
            if collection==evidence.GROUPS_COLLECTION:raise denial
            return super().consume(collection,rows)
    parent=Parent(h[0],OWNER,deadline=time.monotonic()+15)
    with pytest.raises(HTTPException) as error:await read(h,shared_budget=parent)
    assert error.value is denial


@pytest.mark.asyncio
async def test_parent_deadline_denial_propagates_before_any_source_read(h):
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    parent=DecisionDatabase(h[0],OWNER,deadline=time.monotonic()-1)
    with pytest.raises(HTTPException) as error:await read(h,shared_budget=parent)
    assert error.value.detail["code"]=="finance_mcp_decision_read_timeout"
    assert parent.rows==0 and parent.bytes==0


@pytest.mark.asyncio
async def test_shared_budget_cannot_be_reused_for_another_owner(h):
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    parent=DecisionDatabase(h[0],"foreign-owner",deadline=time.monotonic()+15)
    with pytest.raises(HTTPException) as error:await read(h,shared_budget=parent)
    assert error.value.status_code==403 and parent.rows==0 and parent.bytes==0


def _native_statement_case(shares, wallet=None):
    """Use the actual statement intake/engine/reducer proof, not a certificate."""
    from tests.test_operational_statement_payment import calculate, sources, state, statement
    from tests.test_dashboard_statement_payment_fees import dashboard_order
    snapshot=calculate(state(),sources([statement(*share) for share in shares],wallet=wallet))
    return snapshot,dashboard_order(shares,wallet)


@pytest.mark.asyncio
@pytest.mark.parametrize("shares,wallet,expected", [
    ([("salla","100.00","3.45")],None,"3.45"),
    ([("salla","60.00","2.00")],"40.00","2.00"),
    ([("salla","60.00","2.00"),("tabby","40.00","4.00")],None,"6.00"),
    ([("salla","50.00","2.00"),("tabby","30.00","3.00")],"20.00","5.00"),
])
async def test_native_statement_principal_and_wallet_get_trusted_owner_and_source_cutoff(h,shares,wallet,expected):
    from dashboard_operational_statement_fees import build_operational_statement_fee_index
    snapshot,order=_native_statement_case(shares,wallet)
    entry=build_operational_statement_fee_index("owner",snapshot,["1001"],accepted_as_of=snapshot["engine"]["as_of"])["1001"]
    assert entry["available"] is True and entry["payment_coverage_complete"] is True
    assert entry["recognition_basis"]=="statement_order_created_at"
    await h[0][STATES].insert_one(deepcopy(snapshot))
    before=await records(h[0])
    packet=await evidence.load_native_order_cost_evidence(h[0],"owner",[order],session=None,
        expected_state=snapshot,deadline=time.monotonic()+8)
    payment=packet["orders"]["order-one"]["payment"]
    assert payment["complete"] is True,payment
    assert payment["amount_sar"]==expected and payment["fee_vat_sar"]=="0.00"
    assert payment["source"]=="dashboard_operational_statement_fees:accepted_actual_events"
    assert payment["source_event_keys"]==entry["source_event_keys"]
    assert packet["source_revision"]==evidence._binding(snapshot,"owner")
    assert await records(h[0])==before


@pytest.mark.asyncio
async def test_real_statement_partial_principal_never_becomes_complete_order_payment_or_raw_zero(h):
    from dashboard_operational_statement_fees import build_operational_statement_fee_index
    snapshot,order=_native_statement_case([("salla","60.00","2.00")])
    entry=build_operational_statement_fee_index("owner",snapshot,["1001"],accepted_as_of=snapshot["engine"]["as_of"])["1001"]
    # Native dashboards may present the actual fee on an incomplete principal.
    # A full-order cost decision cannot certify the remaining payment as zero.
    assert entry["available"] is True and entry["payment_coverage_complete"] is False
    order.update(payment_fee_status="actual",actual_payment_fee=0,actual_payment_vat=0,
        profit_facts={"known":True,"revenue_sar":100,"fees_sar":0})
    await h[0][STATES].insert_one(deepcopy(snapshot))
    before=await records(h[0])
    packet=await evidence.load_native_order_cost_evidence(h[0],"owner",[order],session=None,
        expected_state=snapshot,deadline=time.monotonic()+8)
    payment=packet["orders"]["order-one"]["payment"]
    assert payment["complete"] is False and payment["amount_sar"] is None
    assert payment["gaps"]==["provider_statement_fee_coverage_incomplete"]
    assert await records(h[0])==before


@pytest.mark.parametrize("flag", [None,False,1,"true"])
def test_statement_entry_requires_exact_true_full_payment_coverage(flag):
    from dashboard_operational_statement_fees import build_operational_statement_fee_index
    snapshot,order=_native_statement_case([("salla","60.00","2.00")],"40.00")
    entry=build_operational_statement_fee_index("owner",snapshot,["1001"],accepted_as_of=snapshot["engine"]["as_of"])["1001"]
    assert entry["available"] is True and entry["payment_coverage_complete"] is True
    entry=deepcopy(entry)
    if flag is None:entry.pop("payment_coverage_complete")
    else:entry["payment_coverage_complete"]=flag
    payment=evidence._payment(order,entry,snapshot,"order-one",owner="owner",as_of=snapshot["engine"]["as_of"])
    assert payment["complete"] is False and payment["amount_sar"] is None
    assert payment["gaps"]==["provider_statement_fee_coverage_incomplete"]


@pytest.mark.parametrize("owner,as_of", [("foreign-owner",None),(None,None),("owner","2026-11-01T00:00:00+00:00"),("owner",None)])
def test_statement_payment_never_uses_entry_identity_or_timestamp_in_place_of_trusted_context(owner,as_of):
    from dashboard_operational_statement_fees import build_operational_statement_fee_index
    snapshot,order=_native_statement_case([("salla","60.00","2.00")],"40.00")
    entry=build_operational_statement_fee_index("owner",snapshot,["1001"],accepted_as_of=snapshot["engine"]["as_of"])["1001"]
    assert entry["available"] is True and entry["payment_coverage_complete"] is True
    # Native entry still carries valid owner and snapshot clocks. Neither may
    # silently replace the caller's deliberately wrong or absent context.
    assert entry["owner_id"]=="owner" and entry["snapshot_as_of"]
    with pytest.raises(ValueError):
        evidence._payment(order,entry,snapshot,"order-one",owner=owner,as_of=as_of)


def test_native_accepted_capture_branch_does_not_require_statement_only_coverage_flag():
    from dashboard_operational_statement_fees import build_operational_statement_fee_index
    snapshot=native_state()
    entry=build_operational_statement_fee_index(OWNER,snapshot,["order-one"],accepted_as_of="2026-11-12T12:00:00+00:00")["order-one"]
    assert entry["available"] is True and "payment_coverage_complete" not in entry
    payment=evidence._payment(current_order(),entry,snapshot,"one",owner=OWNER,as_of=snapshot["engine"]["as_of"])
    assert payment["complete"] is True and payment["amount_sar"]=="8.05"


@pytest_asyncio.fixture
async def charge_h(mongo_uri,monkeypatch,request):
    """Reuse an actual ready ordinary report + native finance export job."""
    from tests.test_operational_order_charge_export import h as native_fixture
    import operational_order_charge_export as charge
    import httpx
    def forbidden(*args,**kwargs):raise AssertionError("Charge reader attempted provider I/O")
    monkeypatch.setattr(httpx.AsyncClient,"request",forbidden)
    generator=native_fixture.__wrapped__(mongo_uri,monkeypatch,request)
    value=await anext(generator)
    try:
        # The ordinary post-success bridge may already have published exactly
        # this generation; repeated publication must be native-idempotent.
        assert await charge.publish_capture(value[0],value[1],principal=value[2]) in {"updated","current"}
        yield value
    finally:
        await generator.aclose()


@pytest_asyncio.fixture
async def large_charge_h(mongo_uri,monkeypatch,request):
    import tests.test_operational_order_charge_export as native
    from operational_balance_archive import compact_financial_snapshot
    original=native_state()
    original["engine"]["facts"]["unrelated-private-archive"]={"padding":"x"*(28*1024*1024)}
    packed=compact_financial_snapshot(original,16*1024*1024)
    monkeypatch.setattr(native,"native_state",lambda:deepcopy(packed))
    generator=charge_h.__wrapped__(mongo_uri,monkeypatch,request)
    value=await anext(generator)
    try:
        assert len(value[1].state["engine"]["facts"]["unrelated-private-archive"]["padding"])==28*1024*1024
        yield value
    finally:
        await generator.aclose()


async def read_charges(h,*,orders=None,release=None,parent=None,session=None,db=None):
    from tests.test_operational_order_charge_export import RELEASE
    return await evidence.load_native_order_cost_evidence(db if db is not None else h[0],OWNER,
        orders if orders is not None else [current_order()],session=session,expected_state=h[1].source,
        deadline=time.monotonic()+8,shared_budget=parent,release=RELEASE if release is None else release)


@pytest.mark.asyncio
async def test_actual_ordinary_export_serves_28mib_state_inside_shared_budget_without_root_fetch(large_charge_h,monkeypatch):
    from tests.test_operational_order_charge_export import RELEASE
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    import operational_order_charge_export as charge
    def forbidden(*args,**kwargs):raise AssertionError("Selected charge export fetched the large native state")
    monkeypatch.setattr(evidence,"_state",forbidden)
    parent=DecisionDatabase(large_charge_h[0],OWNER,deadline=time.monotonic()+15,release=RELEASE)
    before=await records(large_charge_h[0])
    result=await read_charges(large_charge_h,parent=parent,db=parent._db)
    row=result["orders"]["one"]
    assert row["shipping"]["amount_sar"]=="12.00" and row["payment"]["amount_sar"]=="8.05"
    assert row["complete"] and result["complete"] and not result["gaps"]
    assert result["read_budget"]["bytes"]==parent.bytes<50000
    assert result["read_budget"]["rows"]==parent.rows<100
    assert parent.evidence[STATES]["records_read"]==2
    assert {charge.MODELS,charge.PAGES,evidence.FINANCE_MODELS}<=parent.evidence.keys()
    assert await records(large_charge_h[0])==before
    assert set(await large_charge_h[0][charge.PAGES].index_information())=={"_id_"}


@pytest.mark.asyncio
async def test_legacy_no_release_does_not_read_selected_charge_collections(charge_h,monkeypatch):
    import operational_order_charge_export as charge
    async def forbidden(*args,**kwargs):raise AssertionError("Legacy no-release path attempted a charge-cache read")
    monkeypatch.setattr(charge,"read_selected",forbidden)
    result=await evidence.load_native_order_cost_evidence(charge_h[0],OWNER,[current_order()],session=None,
        expected_state=charge_h[1].source,deadline=time.monotonic()+8)
    assert result["complete"] and result["orders"]["one"]["payment"]["amount_sar"]=="8.05"


@pytest.mark.asyncio
@pytest.mark.parametrize("defect",["missing_page","source","digest","rehash","release","foreign_owner","finance_generation"])
async def test_unusable_charge_export_falls_back_to_native_proofs_without_promoting_cache_amounts(charge_h,monkeypatch,defect):
    import operational_order_charge_export as charge
    from tests.test_operational_order_charge_export import RELEASE
    db=charge_h[0]
    caller_release=dict(RELEASE)
    if defect=="missing_page":await db[charge.PAGES].delete_many({"owner_id":OWNER})
    elif defect=="source":await db[charge.MODELS].update_one({"_id":OWNER},{"$inc":{"source.revision":1}})
    elif defect in {"digest","rehash"}:
        page=await db[charge.PAGES].find_one({"owner_id":OWNER})
        page["payload"]["shipping_facts"]["shipping_fee:one"]["cost"]="0.00"
        update={"payload":page["payload"]}
        if defect=="rehash":update["content_sha256"]=charge._hash(page["payload"])
        await db[charge.PAGES].update_one({"_id":page["_id"]},{"$set":update})
    elif defect=="release":caller_release["source_git_sha"]="f"*40
    elif defect=="foreign_owner":await db[charge.MODELS].update_one({"_id":OWNER},{"$set":{"owner_id":"foreign-owner"}})
    else:await db[evidence.FINANCE_MODELS].update_one({"_id":OWNER},{"$set":{"native_report_generation":"f"*32}})
    native=evidence._state
    calls=[]
    async def live(*args):calls.append(True);return await native(*args)
    monkeypatch.setattr(evidence,"_state",live)
    result=await read_charges(charge_h,release=caller_release)
    assert calls==[True]
    assert result["complete"] and result["orders"]["one"]["shipping"]["amount_sar"]=="12.00"
    assert result["orders"]["one"]["payment"]["amount_sar"]=="8.05"
    assert any(code.startswith("native_charge_export_") for code in result["gaps"])


@pytest.mark.asyncio
async def test_cache_missing_for_28mib_source_remains_unknown_without_packet_payload_fetch(large_charge_h,monkeypatch):
    import operational_order_charge_export as charge
    await large_charge_h[0][charge.PAGES].delete_many({"owner_id":OWNER})
    import motor.motor_asyncio as motor
    native=motor.AsyncIOMotorCollection.find
    def bounded(collection,query=None,projection=None,*args,**kwargs):
        if collection.name==STATES:
            assert not (projection or {}).get(evidence.SNAPSHOT),"Large indivisible native packet was transferred"
        return native(collection,query,projection,*args,**kwargs)
    monkeypatch.setattr(motor.AsyncIOMotorCollection,"find",bounded)
    result=await read_charges(large_charge_h)
    assert not result["complete"] and result["orders"]["one"]["shipping"]["amount_sar"] is None
    assert result["orders"]["one"]["payment"]["amount_sar"] is None
    assert "native_charge_export_selected_rows_unavailable" in result["gaps"]
    assert "native_state_packet_capacity" in result["gaps"]
    assert result["read_budget"]["bytes"]<50000


@pytest.mark.asyncio
async def test_selected_charge_key_is_native_identity_not_internal_order_join(charge_h):
    order=current_order();order["order_id"]="separate-internal-join"
    result=await read_charges(charge_h,orders=[order])
    assert result["complete"] and set(result["orders"])=={"separate-internal-join"}
    assert result["orders"]["separate-internal-join"]["payment"]["amount_sar"]=="8.05"


@pytest.mark.asyncio
async def test_selected_current_order_version_mismatch_cannot_use_cached_actuals(charge_h):
    order=current_order();order["raw_by_source"]["salla_direct"]["updated_at"]="2026-11-03T12:00:00+03:00"
    result=await read_charges(charge_h,orders=[order])
    row=result["orders"]["one"]
    assert not row["complete"] and row["shipping"]["amount_sar"] is None and row["payment"]["amount_sar"] is None
    assert "native_order_version_changed" in row["gaps"]


@pytest.mark.asyncio
@pytest.mark.parametrize("field",["actual_partial_refund_amount","pending_refund_amount"])
async def test_current_refund_change_after_selected_page_read_invalidates_old_payment(charge_h,monkeypatch,field):
    import operational_order_charge_export as charge
    native=charge.read_selected
    order=current_order()
    async def changed(*args,**kwargs):
        packet=await native(*args,**kwargs)
        order.update(actual_refund_amount=0,actual_partial_refund_amount=0)
        order[field]=40
        return packet
    monkeypatch.setattr(charge,"read_selected",changed)
    result=await read_charges(charge_h,orders=[order])
    row=result["orders"]["one"]
    assert row["shipping"]["amount_sar"]=="12.00" and not row["payment"]["complete"]
    assert row["payment"]["amount_sar"] is None
    expected="native_payment_refund_coverage_changed" if field=="actual_partial_refund_amount" else "native_payment_pending_refund_coverage_unproven"
    assert expected in row["payment"]["gaps"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ambiguity",[False,True])
async def test_cached_aggregate_does_not_bypass_native_journal_or_legacy_authority_guards(charge_h,ambiguity):
    await seed_sealed_shipping(charge_h[0])
    if ambiguity:
        await charge_h[0][evidence.LEGACY_SHIPPING_EVENTS].insert_one({"_id":"legacy-posted-same-order","user_id":OWNER,
            "kind":"courier_fee","status":"posted","facts":{"order_number":"order-one"}})
    result=await read_charges(charge_h)
    shipping=result["orders"]["one"]["shipping"]
    if ambiguity:
        assert shipping["amount_sar"] is None and shipping["gaps"]==["native_shipping_multiple_accounting_authorities"]
    else:
        assert shipping["source"]=="accounting_shipping_native:verified_unreversed_journal"
        assert shipping["amount_sar"]=="12.00" and shipping["input_vat_sar"]=="1.80" and shipping["gross_payable_sar"]=="13.80"


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation",["source_revision","finance_generation","export_generation","export_root","export_job","caller_release"])
async def test_cache_fences_detect_changes_outside_caller_transaction(charge_h,monkeypatch,mutation):
    import operational_order_charge_export as charge
    from tests.test_operational_order_charge_export import RELEASE
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    parent=DecisionDatabase(charge_h[0],OWNER,deadline=time.monotonic()+15,release=RELEASE)
    native=charge.read_selected
    async def changed(*args,**kwargs):
        packet=await native(*args,**kwargs)
        if mutation=="source_revision":await charge_h[0][STATES].update_one({"_id":OWNER},{"$inc":{"revision":1}})
        elif mutation=="finance_generation":await charge_h[0][evidence.FINANCE_MODELS].update_one({"_id":OWNER},{"$set":{"native_report_generation":"f"*32}})
        elif mutation=="export_generation":await charge_h[0][charge.MODELS].update_one({"_id":OWNER},{"$set":{"generation":"f"*32}})
        elif mutation=="export_root":await charge_h[0][charge.MODELS].update_one({"_id":OWNER},{"$set":{"root_sha256":"f"*64}})
        elif mutation=="export_job":await charge_h[0][charge.MODELS].update_one({"_id":OWNER},{"$set":{"job_id":"f"*64}})
        else:parent.release={**RELEASE,"source_git_sha":"f"*40}
        return packet
    monkeypatch.setattr(charge,"read_selected",changed)
    async with await charge_h[0].client.start_session() as session:
        async with session.start_transaction():
            result=await read_charges(charge_h,parent=parent,session=session,db=parent._db)
    assert not result["complete"]
    assert result["orders"]["one"]["shipping"]["amount_sar"] is None and result["orders"]["one"]["payment"]["amount_sar"] is None
    expected={"source_revision":"native_state_revision_changed","finance_generation":"native_charge_export_native_report_not_current",
        "export_generation":"native_charge_export_not_current","export_root":"native_charge_export_not_current",
        "export_job":"native_charge_export_not_current","caller_release":"native_charge_export_not_current"}[mutation]
    assert expected in result["gaps"]


@pytest.mark.asyncio
async def test_parent_budget_refuses_before_selected_charge_payload_and_owner_denial_escapes(charge_h,monkeypatch):
    from tests.test_operational_order_charge_export import RELEASE
    from mezan_mcp.ads_decision_sources import DecisionDatabase,MAX_BYTES
    import operational_order_charge_export as charge
    import motor.motor_asyncio as motor
    native=motor.AsyncIOMotorCollection.find
    def no_page_fetch(collection,*args,**kwargs):
        assert collection.name!=charge.PAGES,"Parent exhaustion allowed a charge-page payload read"
        return native(collection,*args,**kwargs)
    monkeypatch.setattr(motor.AsyncIOMotorCollection,"find",no_page_fetch)
    parent=DecisionDatabase(charge_h[0],OWNER,deadline=time.monotonic()+15,release=RELEASE)
    parent.bytes=MAX_BYTES-2000
    with pytest.raises(HTTPException) as error:await read_charges(charge_h,parent=parent,db=parent._db)
    assert error.value.detail["code"]=="finance_mcp_decision_source_capacity"
    monkeypatch.setattr(motor.AsyncIOMotorCollection,"find",native)
    denial=HTTPException(403,{"code":"finance_mcp_binding_revoked"})
    class Denied(DecisionDatabase):
        def consume(self,collection,rows):
            if collection==charge.PAGES:raise denial
            super().consume(collection,rows)
    parent=Denied(charge_h[0],OWNER,deadline=time.monotonic()+15,release=RELEASE)
    with pytest.raises(HTTPException) as error:await read_charges(charge_h,parent=parent,db=parent._db)
    assert error.value is denial


@pytest.mark.asyncio
async def test_oversize_charge_page_is_rejected_from_size_probe_before_transfer(charge_h,monkeypatch):
    import operational_order_charge_export as charge
    import motor.motor_asyncio as motor
    await charge_h[0][charge.PAGES].update_one({"owner_id":OWNER},{"$set":{"unexpected_private_payload":"x"*50000}})
    native=motor.AsyncIOMotorCollection.find
    def no_page_fetch(collection,*args,**kwargs):
        assert collection.name!=charge.PAGES,"Oversize native charge page was transferred"
        return native(collection,*args,**kwargs)
    monkeypatch.setattr(motor.AsyncIOMotorCollection,"find",no_page_fetch)
    result=await read_charges(charge_h)
    assert not result["complete"] and result["gaps"]==["native_charge_export_page_invalid"]
    assert result["read_budget"]["bytes"]<50000


@pytest.mark.asyncio
async def test_cache_requires_parent_caller_release_and_positive_owner_queries(charge_h):
    from tests.test_operational_order_charge_export import RELEASE
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    parent=DecisionDatabase(charge_h[0],OWNER,release={**RELEASE,"source_git_sha":"f"*40})
    result=await read_charges(charge_h,parent=parent,db=parent._db)
    assert result["complete"] and "native_charge_export_verified_source_required" in result["gaps"]
    assert evidence.CHARGE_MODELS not in parent.evidence
    budget=evidence._Budget(charge_h[0],OWNER,None,time.monotonic()+8)
    for collection in (evidence.CHARGE_MODELS,evidence.CHARGE_PAGES,evidence.FINANCE_MODELS):
        with pytest.raises(evidence.EvidenceGap,match="tenant_scope_denied"):
            await budget.one(collection,{"user_id":OWNER,"_id":OWNER})


@pytest.mark.asyncio
async def test_two_selected_cache_batches_share_one_aggregate_read_budget(charge_h):
    from tests.test_operational_order_charge_export import RELEASE
    from mezan_mcp.ads_decision_sources import DecisionDatabase
    parent=DecisionDatabase(charge_h[0],OWNER,deadline=time.monotonic()+15,release=RELEASE)
    first=await read_charges(charge_h,parent=parent,db=parent._db)
    second=await read_charges(charge_h,parent=parent,db=parent._db)
    assert first["complete"] and second["complete"]
    assert parent.bytes==first["read_budget"]["bytes"]+second["read_budget"]["bytes"]
    assert parent.rows==first["read_budget"]["rows"]+second["read_budget"]["rows"]


@pytest.mark.asyncio
@pytest.mark.parametrize("wallet",["40.00",None])
async def test_selected_cache_preserves_real_statement_wallet_proof_and_partial_payment_flag(mongo_uri,monkeypatch,request,wallet):
    from operational_balance_store import initial
    from tests.test_operational_statement_payment import calculate,sources,statement,START
    from tests.test_dashboard_statement_payment_fees import dashboard_order
    import tests.test_operational_order_charge_export as native
    base=initial(OWNER);base.update(status="active",revision=9,started_at=START)
    shares=[("salla","60.00","2.00")]
    inputs=sources([statement(*shares[0],owner=OWNER)],wallet=wallet)
    inputs["orders"][0]["payment"]["order_page_balance"]["owner_id"]=OWNER
    snapshot=calculate(base,inputs)
    monkeypatch.setattr(native,"native_state",lambda:deepcopy(snapshot))
    generator=charge_h.__wrapped__(mongo_uri,monkeypatch,request)
    fixture=await anext(generator)
    try:
        source=dashboard_order(shares,wallet);source["user_id"]=OWNER
        source.update(payment_fee_status="actual",actual_payment_fee=0,actual_payment_vat=0)
        page=await fixture[0][evidence.CHARGE_PAGES].find_one({"owner_id":OWNER})
        accepted=page["payload"]["payment_entry"]
        assert accepted["recognition_basis"]=="statement_order_created_at" and accepted["components"]
        assert accepted["payment_coverage_complete"] is (wallet is not None)
        def forbidden(*args,**kwargs):raise AssertionError("Selected native statement proof reloaded full state")
        monkeypatch.setattr(evidence,"_state",forbidden)
        result=await read_charges(fixture,orders=[source])
        payment=result["orders"]["order-one"]["payment"]
        assert payment["amount_sar"]==("2.00" if wallet is not None else None)
        assert payment["complete"] is (wallet is not None)
        if wallet is None:assert payment["gaps"]==["provider_statement_fee_coverage_incomplete"]
    finally:
        await generator.aclose()
