"""Operator acceptance against native report, with synthetic production-sized groups.

Run explicitly when evaluating a candidate as a final balances release.
The native reference can hydrate the synthetic state in this isolated test.
The candidate must use its real bounded background workers and original budgets.
"""
import pytest
from copy import deepcopy
from decimal import Decimal
from tests.test_google_ads_management import mongo_uri
from tests.test_mezan_mcp_finance_read import OWNER, h
from tests.test_mezan_mcp_finance_snapshot import ready, model, reads, MOVEMENT
from operational_state_pages import prepare, PAGED
from operational_balance_store import initial
from operational_configured_provider_fees import refresh_provider_fee_inputs
from mezan_mcp import finance_evidence_model as evidence


def fixture(seed):
    state = deepcopy(seed)
    state["movements"].append(deepcopy(MOVEMENT))
    engine = state["engine"]
    orders = []
    # Positive captures and configured SAR pricing share the same native order IDs.
    for i in range(500):
        oid, receipt = str(i), "fixture-capture-" + str(i)
        day = "2026-12-03T12:00:00+03:00"
        order = {"id": oid, "currency": "SAR", "created_at": day, "updated_at": day,
                 "payment": {"provider": "tamara", "gross": "100.00", "currency": "SAR",
                             "captures": [{"id": receipt, "amount": "100.00", "captured_at": day}]}}
        orders.append(order)
        engine["facts"]["capture:" + receipt] = {"order_id": oid, "provider": "tamara", "amount": "100.00",
                                                  "note": "x" * 26700}
        for kind, party, direction, amount in (("provider", "tamara", "receivable", "100.00"),
                                                ("supplier", "fixture-supplier-"+str(i%20), "payable", "10.00")):
            key = kind + ":" + oid
            engine["obligations"][key] = {"id": key, "kind": kind, "party_type": kind, "party_id": party,
                  "direction": direction, "currency": "SAR", "expected": "0.00", "confirmed": amount,
                  "business_date": "2026-12-03", "evidence_ids": ["fixture-proof-" + str(i) + "x"*19600]}
    refresh_provider_fee_inputs(state, {"provider_fee_settings": {"payment_methods":[
        {"name": "تمارا", "commission_percent":"6.99","fixed_fee":"1.50","vat_percent":"15"}]}, "orders": orders})
    for order in engine["provider_fee_inputs"]["orders"].values():
        order["note"] = "x" * 26500
    # Synthetic, report-neutral fourth root. Measured production's other keys are unknown.
    engine["fixture_metadata"] = {str(i): "x"*44000 for i in range(101)}
    return state


@pytest.mark.asyncio
async def test_native_parity_above_measured_report_size(ready, monkeypatch):
    db=ready.db
    state=fixture(ready.state)
    from operational_provider_summary import _records
    from mezan_mcp.finance_projection import alias
    from mezan_mcp.finance_order_pages import visit_order
    probe = "137"
    original_records,_ = _records(state, state["engine"]["obligations"].values(), {})
    original_probe = original_records["provider:"+probe]
    del original_records
    expected=model.build_snapshot(state,OWNER)
    assert {p["party_type"] for p in expected["parties"]} >= {"bank","provider","supplier"}
    assert next(p for p in expected["parties"] if p["party_type"]=="bank")["actual"] == "1050.00"
    assert sum(Decimal(p["outstanding_payable"]) for p in expected["parties"] if p["party_type"]=="supplier")==Decimal("5000.00")
    stored,pages=prepare(OWNER, initial(OWNER), initial(OWNER), state, 1_048_576)
    fields=stored[PAGED]["fields"]
    measured=reads.grouped_sizes(fields)
    assert measured["obligations"]>=19_583_998 and measured["facts"]>=13_346_141
    assert measured["provider_fee_inputs"]>=13_214_044 and sum(measured.values())>=50_546_382
    await db[reads.STATES].replace_one({"_id":OWNER},stored)
    await db[reads.PAGES].insert_many(pages)
    del state, stored, pages
    monkeypatch.setenv("MEZAN_FINANCE_EVIDENCE_READ_MODEL_ENABLED","true")
    # Test removes waiting between cycles only. Byte, row, CPU, RSS, revision, and release fences stay.
    monkeypatch.setattr(evidence,"INTERVAL",0)
    for _ in range(400):
        result=await evidence.build_once(db,max_slices=evidence.MAX_SLICES_PER_CLAIM)
        if result=="updated": break
        assert result in {"progress","cleanup","revision_restarted"}, result
    else: pytest.fail("evidence did not finish")
    # Rebuild a single native order record from source pages with independent cursors.
    # This fixture intentionally has no statements, adjustments or foreign currency.
    mini = {"engine":{"facts":{}, "obligations":{}, "provider_fee_inputs":{"orders":{}}}}
    claims = mini["engine"]["obligations"]
    for section, mapping in (("obligations",claims),("facts",mini["engine"]["facts"]),
                             ("provider_fee_orders",mini["engine"]["provider_fee_inputs"]["orders"])):
        joined = await visit_order(db, ready.identity, 7, alias(OWNER,probe), section, mapping.__setitem__)
        assert joined["visited"] == 1 and joined["next_after"] is None
    actual,_ = _records(mini, claims.values(),{})
    assert actual["provider:"+probe] == original_probe
    final=await model.build_once(db)
    saved=await db[model.COLLECTION].find_one({"_id":OWNER})
    print("synthetic report bytes",sum(measured.values()),"result",final,
          "error",saved.get("last_error_code"),"native parties",len(expected["parties"]))
    assert final=="updated" and saved["ready_revision"]==7
    assert saved["snapshot"]==expected
