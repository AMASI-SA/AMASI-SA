"""Exercise the actual close, warehouse, return and journal reads on loopback only."""
import pytest
from fastapi import HTTPException
from test_supplier_native_invoice_v2 import (
    env, http, identities, mapping, receiving_session, OWNER, ACTOR, legs,
)
from preparation_piece_barcode import preparation_piece_id
from supplier_custody_evidence import require_handoff


async def closed(db, http):
    import supplier_receiving_routes as receiving
    await identities(db)
    await mapping(db)
    await db.mezan_products_v2.update_one({"user_id": OWNER}, {"$set": {"variants": []}})
    session, body = await receiving_session(db)
    pid = preparation_piece_id(user_id=OWNER, order_number="123456789", order_item_id="1", unit_index=1)
    for table in (receiving.PIECES, receiving.RECEIVING_EVENTS, receiving.PIECE_EVENTS):
        await db[table].update_one({"piece_id": "piece"}, {"$set": {"piece_id": pid}})
    body["invoice_lines"][0]["piece_ids"] = [pid]
    res = await http.post(f"/supplier-receiving-v1/sessions/{session['id']}/close", json=body)
    assert res.status_code == 200, res.text
    iid = res.json()["supplier_invoice"]["id"]
    await db.mz2_atomic_owners.update_one({"_id": OWNER}, {"$set": {
        "physical_inventory_writes_paused": False, "inventory_control_revision": 1}})
    await db.warehouse_locations.insert_one(dict(id="loc", warehouse_id="w", user_id=OWNER,
        purpose="permanent_storage", barcode_value="LOC-1", state="available", max_items=2,
        occupancy={"items": [], "total_quantity": 0}))
    return f"/supplier-receiving-v1/invoices/{iid}/warehouse", pid


@pytest.mark.asyncio
@pytest.mark.parametrize("action,state", [("supplier_return","returned"), ("issue_to_order","issued")])
async def test_cycle(env, http, action, state):
    db, _ = env
    path, pid = await closed(db, http)
    original = await legs(db)
    assert len(original) == 2
    read = {"piece_barcode": "MEZAN-PIECE:" + pid}
    before = await http.get(path, params=read)
    assert before.status_code == 200, before.text
    assert before.json()["state"] == "not_received"
    assert await db.mezan_inventory_receipts_v2.count_documents({}) == 0
    scan = dict(read, location_barcode="LOC-1", action="receive")
    assert (await http.post(path, json=dict(scan, quantity=2))).status_code == 422
    assert (await http.post(path, json=dict(scan, location_barcode="wrong"))).status_code == 409
    held = await http.post(path, json=scan)
    assert held.status_code == 200, held.text
    proof = held.json()
    assert proof["state"] == "held" and proof["writer"] == "v2" and proof["erp_payable_allowed"] is False
    assert proof["product_unit_price_halalas"] == 10000 and proof["piece_id"] == pid
    assert proof["contract"] == "supplier_warehouse_v1" and proof["source_line_id"] == pid
    assert proof["receipt_event_id"] == proof["receipt_id"] and proof["configuration_key"]
    assert proof["source_document_id"] == proof["invoice_id"] and proof["unit"] == "piece"
    from preparation_piece_operations import _receive_preparation_piece_impl
    from operational_atomic import operational_owner

    async def handoff(scoped):
        return await _receive_preparation_piece_impl(scoped, user_id=OWNER, piece_id=pid,
            client_request_id="synthetic-handoff", actor_id=OWNER, actor_name="Owner")

    with pytest.raises(HTTPException) as blocked:
        await operational_owner(db, OWNER, handoff)
    assert blocked.value.detail["code"] == "supplier_custody_order_issue_required"
    assert (await http.post(path, json=scan)).json() == proof
    assert (await db.warehouse_locations.find_one({"id": "loc"}))["occupancy"]["total_quantity"] == 1
    piece = await db.mezan_preparation_pieces_v1.find_one({"piece_id": pid})
    with pytest.raises(HTTPException):
        await require_handoff(db, OWNER, piece)
    close = dict(scan, action=action, receipt_id=proof["receipt_id"])
    wrong = dict(close, receipt_id="physical-receipt:" + "0"*64)
    assert (await http.post(path, json=wrong)).status_code == 409
    ret = await http.post(path, json=close)
    assert ret.status_code == 200, ret.text
    result = ret.json()
    assert result["state"] == state and result["exit_event_id"] and not result["credit_proven"]
    assert result["receipt_id"] == proof["receipt_id"] and result["txn_group_id"] == proof["txn_group_id"]
    assert (await http.post(path, json=close)).json() == result
    observed = (await http.get(path, params=read)).json()
    assert observed.pop("operational_acceptances", []) == [] and observed == result
    assert (await http.post(path, json=scan)).json() == result
    opposite = "issue_to_order" if state == "returned" else "supplier_return"
    assert (await http.post(path, json=dict(close, action=opposite))).status_code == 409
    if state == "returned":
        with pytest.raises(HTTPException):
            await require_handoff(db, OWNER, piece)
    else:
        await require_handoff(db, OWNER, piece)
    assert (await db.warehouse_locations.find_one({"id": "loc"}))["occupancy"]["total_quantity"] == 0
    assert await db.warehouse_location_events.count_documents({}) == 2
    assert await db.mezan_inventory_receipts_v2.count_documents({}) == 1
    assert await legs(db) == original
    for table in ("purchase_invoices", "liabilities", "general_ledger"):
        assert await db[table].count_documents({}) == 0


@pytest.mark.asyncio
async def test_concurrent_exit_and_forbidden_shortcuts(env, http):
    import asyncio
    import operational_physical_receipts as physical
    db, _ = env
    path, pid = await closed(db, http)
    original = await legs(db)
    read = {"piece_barcode": "MEZAN-PIECE:" + pid}
    scan = dict(read, location_barcode="LOC-1", action="receive")
    responses = await asyncio.gather(*(http.post(path, json=scan) for _ in range(2)))
    assert sorted(r.status_code for r in responses) in ([200, 429], [200, 200])
    for response in responses:
        if response.status_code == 429:
            assert response.json()["detail"]["code"] == "inventory_owner_busy"
    proof = next(r.json() for r in responses if r.status_code == 200)
    rid = proof["receipt_id"]
    assert (await http.get(path, params=read)).json()["receipt_id"] == rid
    assert await db.mezan_inventory_receipts_v2.count_documents({}) == 1
    with pytest.raises(HTTPException) as error:
        await physical.return_pending(db, user=ACTOR, receipt_id=rid, source_return_id="generic", quantity=1)
    assert "supplier_custody_invoice_route_required" in str(error.value.detail)
    with pytest.raises(HTTPException) as error:
        await physical.adopt_pending(db, OWNER, rid, "loc", {}, 1, {}, {},
            supplier_id=proof["supplier_id"], source_document_id=proof["invoice_id"], source_line_id=pid)
    assert "supplier_invoice_already_posted" in str(error.value.detail)
    exits = await asyncio.gather(*(http.post(path, json=dict(scan, action=a, receipt_id=rid))
                                   for a in ("issue_to_order", "supplier_return")))
    assert sorted(r.status_code for r in exits) in ([200, 409], [200, 429]), [r.text for r in exits]
    winner = next(r.json() for r in exits if r.status_code == 200)
    assert await db.warehouse_location_events.count_documents({}) == 2
    assert await legs(db) == original
    await db.warehouse_location_events.delete_one({"_id": winner["exit_event_id"]})
    assert (await http.get(path, params=read)).status_code == 409


@pytest.mark.asyncio
async def test_employee_does_not_inherit_owner_or_write_a_second_ledger(env, http, monkeypatch):
    db, _ = env
    path, pid = await closed(db, http)
    monkeypatch.setitem(ACTOR, "_session_client", "amasi_mobile")
    monkeypatch.setitem(ACTOR, "_mobile_owner_id", OWNER)
    monkeypatch.setitem(ACTOR, "_mobile_actor_id", "employee")
    monkeypatch.setitem(ACTOR, "_mobile_app_permissions", ["app.page.my_products"])
    scan = dict(piece_barcode="MEZAN-PIECE:" + pid, location_barcode="LOC-1", action="receive")
    assert (await http.post(path, json=scan)).status_code == 403
    await db.users.insert_one({"id": "employee", "created_by": OWNER, "role": "employee",
                               "is_active": True, "accounting_permissions": ["accounting.settlements.view"]})
    assert (await http.post(path, json=scan)).status_code == 403
    await db.mezan_role_assignments_v2.insert_one({"owner_user_id": OWNER, "user_id": "employee",
        "extra_permissions": ["inventory.receipts.write"], "warehouse_ids": ["w"]})
    other = await http.post(path, json=scan)
    assert other.status_code == 404, other.text
    assert await db.mezan_inventory_receipts_v2.count_documents({}) == 0


@pytest.mark.asyncio
async def test_rollback_and_owner_acceptance_is_not_credit(env, http, monkeypatch):
    import operational_physical_receipts as physical
    from operational_balance_store import digest, STATES, RECEIPTS
    db, _ = env
    path, pid = await closed(db, http)
    original = await legs(db)
    read = {"piece_barcode": "MEZAN-PIECE:" + pid}
    scan = dict(read, location_barcode="LOC-1", action="receive")
    proof = (await http.post(path, json=scan)).json()
    exit_scan = dict(scan, action="supplier_return", receipt_id=proof["receipt_id"])
    original_return = physical._return_pending

    async def failed(*args, **kwargs):
        await original_return(*args, **kwargs)
        raise HTTPException(409, "synthetic_abort")

    with monkeypatch.context() as mp:
        mp.setattr(physical, "_return_pending", failed)
        assert (await http.post(path, json=exit_scan)).status_code == 409
    assert (await http.get(path, params=read)).json()["state"] == "held"
    assert await db.warehouse_location_events.count_documents({}) == 1
    assert (await http.post(path, json=exit_scan)).json()["state"] == "returned"
    component = proof["component_id"]
    rid = digest([OWNER, "supplier_return", "ref"])
    row = dict(id=rid, receipt_id=component, request_id="ref", accepted=True, accepted_at="2026-12-01",
               actor_id=OWNER, amount="100.00", evidence_receipt_id="doc")
    await db[STATES].insert_one({"_id": OWNER, "owner_id": OWNER, "supplier_returns": [row],
        "engine": {"facts": {"return:" + rid: {"receipt_id": "receipt:" + component, "amount": "100.00"}}}})
    assert (await http.get(path, params=read)).status_code == 409
    await db[RECEIPTS].insert_one({"_id": "doc", "owner_id": OWNER})
    linked = (await http.get(path, params=read)).json()
    assert linked["operational_acceptances"][0]["id"] == rid
    assert linked["credit_proven"] is linked["erp_credit_allowed"] is False
    assert await legs(db) == original


@pytest.mark.asyncio
async def test_mobile_employee_five_units_one_invoice_two_waves(env, http, monkeypatch):
    import supplier_receiving_routes as receiving
    db, _ = env
    await identities(db)
    await mapping(db)
    await db.mezan_products_v2.update_one({"user_id": OWNER}, {"$set": {"variants": []}})
    await db.users.insert_one({"id": "employee", "created_by": OWNER, "role": "employee",
        "is_active": True, "accounting_permissions": ["accounting.settlements.view", "accounting.purchases.post"]})
    await db.mezan_role_assignments_v2.insert_one({"owner_user_id": OWNER, "user_id": "employee",
        "extra_permissions": ["inventory.receipts.write"], "warehouse_ids": ["w"]})
    for key, value in dict(_session_client="amasi_mobile", _mobile_owner_id=OWNER,
                           _mobile_actor_id="employee", _mobile_app_permissions=["app.page.my_products"]).items():
        monkeypatch.setitem(ACTOR, key, value)
    session, body = await receiving_session(db)
    await db[receiving.SESSIONS].update_one({"id": session["id"]},
        {"$set": {"opened_by": "employee", "scan_count": 5}})
    pids = [preparation_piece_id(user_id=OWNER, order_number="123456789", order_item_id="1", unit_index=i)
            for i in range(1, 6)]
    for table in (receiving.PIECES, receiving.RECEIVING_EVENTS, receiving.PIECE_EVENTS):
        base = await db[table].find_one_and_delete({"piece_id": "piece"})
        base.pop("_id")
        for i, pid in enumerate(pids, 1):
            row = dict(base, piece_id=pid, unit_index=i, responsible_employee_id="employee",
                       receipt_event_id=f"scan-{i}")
            if table != receiving.PIECES:
                row["id"] = row["receipt_event_id"]
            await db[table].insert_one(row)
    body["invoice_lines"][0]["piece_ids"] = pids
    body["confirmed_total_halalas"] = 50000
    res = await http.post(f"/supplier-receiving-v1/sessions/{session['id']}/close", json=body)
    assert res.status_code == 200, res.text
    iid = res.json()["supplier_invoice"]["id"]
    path = f"/supplier-receiving-v1/invoices/{iid}/warehouse"
    original = await legs(db)
    assert len(original) == 2
    await db.mz2_atomic_owners.update_one({"_id": OWNER}, {"$set": {
        "physical_inventory_writes_paused": False, "inventory_control_revision": 1}})
    await db.warehouse_locations.insert_one(dict(id="loc", warehouse_id="w", user_id=OWNER,
        purpose="permanent_storage", barcode_value="LOC-1", state="available", max_items=5,
        occupancy={"items": [], "total_quantity": 0}))
    proofs = []
    for wave in (pids[:2], pids[2:]):
        for pid in wave:
            scan = dict(piece_barcode="MEZAN-PIECE:" + pid, location_barcode="LOC-1", action="receive")
            response = await http.post(path, json=scan)
            assert response.status_code == 200, response.text
            proof = response.json()
            assert proof["recorded_by"] == proof["approved_by"] == "employee"
            assert proof["component_id"] == f"{iid}:{pid}:product"
            proofs.append(proof["receipt_id"])
        assert (await db.warehouse_locations.find_one({"id": "loc"}))["occupancy"]["total_quantity"] == len(proofs)
    assert len(set(proofs)) == 5 and (await http.post(path, json=scan)).json() == proof
    wrong = dict(scan, action="supplier_return", receipt_id=proofs[0])
    assert (await http.post(path, json=wrong)).status_code == 409
    returned = await http.post(path, json=dict(wrong, receipt_id=proofs[-1]))
    assert returned.status_code == 200 and returned.json()["exit_actor"] == "employee"
    assert (await db.warehouse_locations.find_one({"id": "loc"}))["occupancy"]["total_quantity"] == 4
    assert await legs(db) == original
    assert await db.mezan_supplier_invoices_v2.count_documents({}) == 1
