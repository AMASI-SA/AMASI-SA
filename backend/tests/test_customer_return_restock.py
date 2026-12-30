"""Isolated loopback replica only. No Salla, ERP, ledger or production writes."""
import asyncio
from copy import deepcopy
import os
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient
import pytest

from fulfillment_v2_routes import (_consume_order_inventory_reservations, _inventory_identity_snapshot,
                                   _load_inventory_evidence, _inventory_rows)
from inventory_write_gate import admitted
from purchase_receiving_service import stable_id
from return_decision_routes import make_return_decision_router
from .test_operational_salla_release import consumed_product_fixture


def isolated(fn):
    async def run():
        uri = os.environ['MZ2_TEST_MONGO_URI']
        url = urlsplit(uri)
        assert url.hostname == '127.0.0.1' and not url.username and not url.password
        assert parse_qs(url.query)['replicaSet'] and ',' not in url.netloc
        client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
        db = client['customer_restock_test_' + uuid4().hex]
        try:
            assert (await client.admin.command('hello'))['setName']
            async with AsyncClient(transport=ASGITransport(app=app_for(db)), base_url='http://test') as api:
                await fn(db, api)
        finally:
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


def app_for(db):
    app = FastAPI()
    app.include_router(make_return_decision_router(db, lambda: {'id': 'test', 'role': 'owner'}), prefix='/api')
    return app


def path(case):
    return '/api/returns-v2/cases/' + case


async def inspect(db, api, case, amount, damaged=0, option='return_refund'):
    await db.return_cases.insert_one(dict(user_id='test', id=case, status='approved', version=2, order_number='order',
        approval={'selected_option': option}, events=[], execution_gates={'inventory': 'blocked_until_inspection'},
        selected_items=[dict(order_item_id='line', quantity_ordered=8, quantity_return=amount+damaged,
                             product_id='123', sku='fixture-v1')]))
    result = await api.post(path(case) + '/inspect', json=dict(expected_version=2, employee_note='verified',
        items=[dict(order_item_id='line', received_quantity=amount+damaged, accepted_quantity=amount+damaged,
                    sellable_quantity=amount, damaged_quantity=damaged)]))
    assert result.status_code == 200, result.text


async def seed(db, api, quantity=3):
    _, owner, loc, rid, _, _ = await consumed_product_fixture(db)
    await db.warehouse_locations_warehouses.update_one({"id": "w"}, {"$set": {"status": "active"}})
    await db.mezan_products_v2.update_one({"user_id": owner}, {"$set": {"name": "product"}})
    await db.users.insert_one(dict(id=owner, role='owner', is_active=True))
    await db.mz2_atomic_owners.insert_one(dict(_id=owner, physical_inventory_writes_paused=False,
                                             inventory_control_revision=1, writes_paused=True))
    item = loc['occupancy']['items'][0]
    allocation = dict(receipt_id=rid, lot_id=rid, inventory_row_key='receipt:'+rid, location_id='l',
                      warehouse_id='w', quantity=quantity, eligibility_identity=_inventory_identity_snapshot(item))
    hold = dict(id='hold', user_id=owner, order_number='order', line_key='line', status='active',
                product_id='123', mezan_product_id='product', sku='fixture-v1',
                quantity=quantity, allocations=[allocation])
    await db.mezan_inventory_reservations_v2.insert_one(hold)
    await admitted(db, owner, 'fixture', lambda: _consume_order_inventory_reservations(
        db, user_id=owner, order_numbers=['order'], actor_id=owner, batch_id='batch'))
    await db.unified_orders.insert_one(dict(user_id=owner, order_number='order'))
    await inspect(db, api, 'case', 2, 1)
    from inventory_stocktake_service import movements
    audit = await movements(db, {'id': owner, 'role': 'owner'})
    issue, = [r for r in audit['items'] if r['source_type'] == 'order_fulfillment']
    assert issue['source_id'] == 'order' and issue['direction'] == 'out'
    return dict(expected_version=3, order_item_id='line', original_issue_id=issue['id'],
                receipt_id=rid, location_id='l', quantity=2)


async def stock(db):
    return await db.warehouse_locations.find_one({'id': 'l'})


def test_committed_return_and_retry():
    async def scenario(db, api):
        payload = await seed(db, api)
        assert (await stock(db))['occupancy']['total_quantity'] == 5
        url = path('case') + '/restock'
        response = await api.post(url, json=payload)
        assert response.status_code == 200, response.text
        event = response.json()
        assert event['status'] == 'committed' and event['quantity'] == 2
        assert event['original_issue_id'] == payload['original_issue_id']
        assert event['proof_id'] == payload['receipt_id'] and event['financial_effect'] == 'none'
        assert (await api.post(url, json=payload)).json() == event
        assert (await stock(db))['occupancy']['total_quantity'] == 7
    isolated(scenario)


async def evidence(db):
    names = ['return_cases', 'warehouse_locations', 'warehouse_location_events', 'mezan_inventory_receipts_v2',
             'mezan_inventory_reservations_v2', 'mezan_component_consumption_units_v1', 'general_ledger',
             'operational_balance_states_v1', 'mz2_inventory_cost_states', 'unified_orders']
    return {name: await db[name].find({}).sort('_id', 1).to_list(None) for name in names}


def test_concurrent_requests_and_existing_holds():
    from operational_inventory_projection import projection

    async def scenario(db, api):
        payload = await seed(db, api)
        original = await db.mezan_inventory_reservations_v2.find_one({'id': 'hold'})
        active = deepcopy(original)
        del active['_id']
        active.update(id='active', order_number='other', status='active', quantity=1)
        active['allocations'][0]['quantity'] = 1
        await db.mezan_inventory_reservations_v2.insert_one(active)
        before = await evidence(db)
        url = path('case') + '/restock'
        results = await asyncio.gather(*(api.post(url, json=payload) for _ in range(4)))
        assert all(r.status_code in {200, 429} for r in results)
        ids = {r.json()['id'] for r in results if r.status_code == 200}
        assert len(ids) == 1
        after = await evidence(db)
        for name in before.keys() - {'return_cases', 'warehouse_location_events', 'warehouse_locations'}:
            assert before[name] == after[name]
        assert len(after['warehouse_location_events']) == len(before['warehouse_location_events']) + 1
        assert await db.warehouse_location_events.count_documents({'event_type': 'customer_return_restock'}) == 1
        workspace = (await api.get('/api/returns-v2/orders/order')).json()
        case, = workspace['cases']
        assert case['execution_gates']['inventory'] == 'committed'
        assert case['version'] == 4 and case['events'][-1]['id'] in ids
        assert case['events'][-1]['status'] == 'committed'
        assert case['events'][-1]['recorded_by'] == 'test'
        row, = (await projection(db, 'test'))['items']
        assert (row['physical'], row['reserved'], row['available']) == (7, 1, 6), row
        assert (await api.post(url, json={**payload, 'quantity': 1})).status_code == 409
        assert await evidence(db) == after
    isolated(scenario)


def test_exhausted_bin_and_next_sale():
    async def scenario(db, api):
        payload = await seed(db, api, 8)
        assert (await stock(db))['state'] == 'empty'
        result = await api.post(path('case') + '/restock', json=payload)
        assert result.status_code == 200, result.text
        loc = await stock(db)
        assert loc['state'] == 'occupied'
        rows = _inventory_rows([loc], await _load_inventory_evidence(db, 'test', [loc]))
        assert rows[0]['remaining'] == 2
        from fulfillment_v2_routes import _persist_order_inventory_reservations
        allocation = (await db.mezan_inventory_reservations_v2.find_one({'id': 'hold'}))['allocations'][0]
        await admitted(db, 'test', 'reserve', lambda: _persist_order_inventory_reservations(
            db, user_id='test', order_number='resale', lines=[dict(order_item_id='next', quantity=1,
            requires_branch_inventory=True, inventory_available=True, mezan_product_id='product', salla_product_id='123',
            inventory_allocations=[{**allocation, 'quantity': 1}])]))
        await admitted(db, 'test', 'consume', lambda: _consume_order_inventory_reservations(
            db, user_id='test', order_numbers=['resale'], actor_id='test', batch_id='second'))
        loc = await stock(db)
        rows = _inventory_rows([loc], await _load_inventory_evidence(db, 'test', [loc]))
        assert rows[0]['remaining'] == 1
    isolated(scenario)


def test_separate_cases_cannot_overcredit_issue():
    async def scenario(db, api):
        payload = await seed(db, api)
        assert (await api.post(path('case')+'/restock', json=payload)).status_code == 200
        await inspect(db, api, 'second', 2)
        result = await api.post(path('second')+'/restock', json=payload)
        assert result.status_code == 409 and result.json()['detail'] == 'return_restock_exceeds_issue'
        await inspect(db, api, 'third', 1, option='return_replace')
        result = await api.post(path('third')+'/restock', json={**payload, 'quantity': 1})
        assert result.status_code == 200
        assert (await stock(db))['occupancy']['total_quantity'] == 8
        assert (await api.post(path('case')+'/restock', json=payload)).status_code == 200
        assert (await stock(db))['occupancy']['total_quantity'] == 8
    isolated(scenario)


def test_no_stock_from_refund_inspection_invalid_or_ambiguous_evidence():
    async def scenario(db, api):
        payload = await seed(db, api)
        url = path('case')+'/restock'
        await inspect(db, api, 'keep', 2, option='keep_refund')
        await inspect(db, api, 'damaged', 0, 2)
        before = await evidence(db)
        for case in ['keep', 'damaged', 'absent']:
            assert (await api.post(path(case)+'/restock', json=payload)).status_code == 409
        for changed in [dict(quantity=3), dict(quantity=1), dict(location_id='different'), dict(receipt_id='f'*64),
                        dict(expected_version=2), dict(order_item_id='wrong'),
                        dict(original_issue_id=stable_id('inventory-issue', 'other', 0))]:
            assert (await api.post(url, json={**payload, **changed})).status_code == 409
        for invalid in [dict(quantity=True), dict(quantity=1.5), dict(quantity=-1), dict(unit_cost=5)]:
            assert (await api.post(url, json={**payload, **invalid})).status_code == 422
        assert await evidence(db) == before
        for collection, attrs, expected in [
                ('users', {'role': 'staff'}, 403),
                ('mz2_atomic_owners', {'physical_inventory_writes_paused': True}, 423),
                ('return_cases', {'status': 'received'}, 409),
                ('warehouse_locations', {'max_items': 6}, 409),
                ('warehouse_locations', {'cabinet_archive': {}}, 409),
                ('warehouse_locations', {'occupancy.items.0.condition': 'damaged'}, 409),
                ('warehouse_locations_warehouses', {'status': 'disabled'}, 409),
                ('mezan_inventory_reservations_v2', {'status': 'active'}, 409),
                ('mezan_inventory_reservations_v2', {'allocations.0.eligibility_identity.sku': 'other'}, 409),
                ('mezan_inventory_receipts_v2', {'quantity': 9}, 409),
                ('mezan_inventory_receipts_v2', {'user_id': 'another'}, 409)]:
            query = {'id': 'case'} if collection == 'return_cases' else {}
            doc = await db[collection].find_one(query)
            await db[collection].update_one({'_id': doc['_id']}, {'$set': attrs})
            before = await evidence(db)
            result = await api.post(url, json=payload)
            assert result.status_code == expected, (collection, attrs, result.text)
            assert await evidence(db) == before
            await db[collection].replace_one({'_id': doc['_id']}, doc)
    isolated(scenario)


def test_abort_after_both_stock_writes(monkeypatch):
    import customer_return_restock as module
    from fastapi import HTTPException
    actual = module.authorized

    def interrupt(db, name, method, args):
        if name == 'return_cases':
            raise HTTPException(409, 'injected')
        return actual(db, name, method, args)

    async def scenario(db, api):
        payload = await seed(db, api)
        before = await evidence(db)
        monkeypatch.setattr(module, 'authorized', interrupt)
        result = await api.post(path('case')+'/restock', json=payload)
        assert result.status_code == 409 and result.json()['detail'] == 'injected'
        assert await evidence(db) == before
    isolated(scenario)


def test_writer_and_history_fail_closed():
    from fastapi import HTTPException
    from operational_atomic import operational_owner
    from customer_return_restock import EVENT
    from operational_inventory_projection import projection

    async def scenario(db, api):
        payload = await seed(db, api)
        before = await evidence(db)

        async def bypass(scoped):
            await scoped.warehouse_locations.update_one({'user_id': 'test'}, {'$inc': {'occupancy.total_quantity': 1}})

        async def direct():
            return await operational_owner(db, 'test', bypass, profile=EVENT)

        with pytest.raises(HTTPException):
            await direct()
        with pytest.raises(HTTPException):
            await admitted(db, 'test', 'bypass', direct)
        assert await evidence(db) == before
        result = await api.post(path('case')+'/restock', json=payload)
        assert result.status_code == 200
        await db.warehouse_location_events.update_one({'id': result.json()['id']}, {'$set': {'proof_id': 'bad'}})
        row, = (await projection(db, 'test'))['items']
        assert row['available'] == 0 and row['availability_issues']
        assert (await api.post(path('case')+'/restock', json=payload)).status_code == 409
    isolated(scenario)


@pytest.mark.parametrize("pause_after_abort", [False, True], ids=["commits-once", "pause-refused"])
def test_transient_native_commit_rebuilds_restock_scope_and_rechecks_pause(monkeypatch, pause_after_abort):
    from motor.motor_asyncio import AsyncIOMotorClientSession
    from pymongo.errors import OperationFailure
    import customer_return_restock as module
    from inventory_write_gate import ACTIVE

    async def scenario(db, api):
        payload = await seed(db, api)
        before = await evidence(db)
        owner_before = await db.mz2_atomic_owners.find_one({"_id": "test"})
        assert owner_before["writes_paused"] is True
        target_id = module.movement_id("test", "case", payload["original_issue_id"])
        original_commit = AsyncIOMotorClientSession.commit_transaction
        original_authorized = module.authorized
        target_session = None
        target_commits = 0
        successful_target_commits = 0
        writes = []

        def observe_authorized(scoped, name, method, args):
            allowed = original_authorized(scoped, name, method, args)
            if allowed:
                writes.append((scoped, name, method, args[0]["user_id"]))
            return allowed

        async def commit(session):
            nonlocal target_session, target_commits, successful_target_commits
            if target_session is not None and session is not target_session:
                return await original_commit(session)
            pending = await db.warehouse_location_events.find_one({"_id": target_id}, session=session)
            if target_session is None and pending is None:
                return await original_commit(session)
            target_session = session
            target_commits += 1
            assert session.client is db.client and session.in_transaction
            assert pending["event_type"] == module.EVENT and pending["quantity"] == 2
            assert pending["financial_effect"] == "none"
            assert module._authorized.get() is None
            assert ACTIVE.get()[0] == "test" and ACTIVE.get()[2] is False
            if target_commits == 1:
                assert await evidence(db) == before
                await session.abort_transaction()
                assert not session.in_transaction
                assert await evidence(db) == before
                if pause_after_abort:
                    # Separate committed fixture control change, not a business write.
                    # A positive revision alone is not a revocation/CAS oracle.
                    await db.mz2_atomic_owners.update_one({"_id": "test"},
                        {"$set": {"physical_inventory_writes_paused": True}})
                raise OperationFailure("synthetic aborted restock commit conflict", 112,
                    {"errorLabels": ["TransientTransactionError"]})
            result = await original_commit(session)
            successful_target_commits += 1
            return result

        with monkeypatch.context() as patch:
            patch.setattr(module, "authorized", observe_authorized)
            patch.setattr(AsyncIOMotorClientSession, "commit_transaction", commit)
            response = await api.post(path("case") + "/restock", json=payload)
        # Native commit boundaries are not counts of outer admissions or driver callbacks.
        assert module._authorized.get() is None and ACTIVE.get() is None
        expected = [("warehouse_location_events", "insert_one", "test"),
                    ("warehouse_locations", "update_one", "test"),
                    ("return_cases", "update_one", "test")]
        assert [row[1:] for row in writes[:3]] == expected
        assert all(row[0] is writes[0][0] for row in writes[:3])
        owner_after = await db.mz2_atomic_owners.find_one({"_id": "test"})
        assert owner_after["writes_paused"] is True
        assert owner_after["inventory_control_revision"] == owner_before["inventory_control_revision"]
        if pause_after_abort:
            assert response.status_code == 423 and response.json()["detail"] == "physical_inventory_writes_paused"
            assert (target_commits, successful_target_commits, len(writes)) == (1, 0, 3)
            assert owner_after["physical_inventory_writes_paused"] is True
            assert await evidence(db) == before
            return
        assert response.status_code == 200, response.text
        event = response.json()
        assert (target_commits, successful_target_commits, len(writes)) == (2, 1, 6)
        assert [row[1:] for row in writes[3:]] == expected
        assert all(row[0] is writes[3][0] for row in writes[3:])
        assert writes[0][0] is not writes[3][0]
        assert event["id"] == target_id and event["quantity"] == 2 and event["financial_effect"] == "none"
        after = await evidence(db)
        for name in before.keys() - {"return_cases", "warehouse_location_events", "warehouse_locations"}:
            assert after[name] == before[name]
        assert len(after["warehouse_location_events"]) == len(before["warehouse_location_events"]) + 1
        assert await db.warehouse_location_events.count_documents({"event_type": module.EVENT}) == 1
        case, = after["return_cases"]
        assert case["version"] == payload["expected_version"] + 1
        assert len(case["events"]) == len(before["return_cases"][0]["events"]) + 1
        assert case["events"][-1]["id"] == target_id
        assert (await stock(db))["occupancy"]["total_quantity"] == before["warehouse_locations"][0]["occupancy"]["total_quantity"] + 2
    isolated(scenario)
