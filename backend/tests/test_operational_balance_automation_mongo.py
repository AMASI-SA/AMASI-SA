"""CI real-Mongo gates for opt-in, distributed fencing and saved-state CAS."""
import asyncio
from datetime import datetime, timedelta, timezone
import os
from urllib.parse import urlsplit
from uuid import uuid4

from motor.motor_asyncio import AsyncIOMotorClient
import pytest
import pytest_asyncio

from operational_balance_store import STATES, initial, mutate


@pytest_asyncio.fixture
async def automation_db():
    """Use the operational CI replica only, with no app/Qoyod URI fallback."""
    uri = os.environ.get('OPERATIONAL_TEST_MONGO_URI')
    if not uri:
        pytest.skip('OPERATIONAL_TEST_MONGO_URI required; no production fallback')
    parsed = urlsplit(uri)
    assert parsed.scheme == 'mongodb' and parsed.hostname == '127.0.0.1' and parsed.port
    assert parsed.username is None and parsed.password is None and not parsed.fragment
    # Stay on this explicit loopback server even if its replica advertises
    # other members. No test database exists until the replica check succeeds.
    client = AsyncIOMotorClient(uri, tz_aware=True, directConnection=True,
                               serverSelectionTimeoutMS=3000)
    name, verified = 'operational_automation_test_' + uuid4().hex, False
    try:
        hello = await client.admin.command('hello')
        assert hello.get('setName') and hello.get('isWritablePrimary') is True
        verified = True
        yield client[name]
    finally:
        try:
            if verified:
                assert name.startswith('operational_automation_test_')
                await client.drop_database(name)
        finally:
            client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('hold_seconds', [0, 1.25], ids=['ordinary', 'long-uncheckpointed-source'])
async def test_real_mongo_owner_opt_in_serial_lease_and_single_atomic_result(automation_db, monkeypatch, hold_seconds):
    import operational_balance_automation as automatic
    import operational_balance_service
    import operational_visible_evidence
    from operational_demand_refresh import LEASES
    import operational_demand_refresh as demand

    if hold_seconds:
        monkeypatch.setattr(demand, 'LEASE_SECONDS', .5)
        monkeypatch.setattr(automatic, 'LEASE_SECONDS', .5)
        monkeypatch.setattr(demand, 'SCHEDULED_RENEWAL_SECONDS', .05, raising=False)

    db = automation_db
    owner = 'synthetic-automation-owner'
    state = initial(owner)
    manual = {'id': 'synthetic-correct-manual-movement', 'amount': '17.50'}
    state.update(status='active', revision=1, movements=[manual],
                 started_at=(datetime.now(timezone.utc) - timedelta(days=3)).isoformat())
    await db[STATES].insert_one(state)
    await db.users.insert_one({'id': owner, 'role': 'owner', 'is_active': True})
    assert (await automatic.read_status(db, owner))['enabled'] is False
    entered, released = asyncio.Event(), asyncio.Event()
    calls = []

    async def native(database, identity):
        assert database is db and identity == owner
        calls.append('native')
        entered.set()
        await released.wait()
        return {'status': 'completed'}

    async def refresh(database, identity):
        async def apply(value):
            value['engine']['as_of'] = datetime.now(timezone.utc).isoformat()
            return value
        calls.append('refresh')
        return await mutate(database, identity, apply)

    async def authorized():
        pass

    monkeypatch.setattr(operational_visible_evidence, 'acquire_visible_evidence', native)
    monkeypatch.setattr(operational_balance_service, 'refresh', refresh)
    await automatic.set_enabled(db, owner, True, authorized)
    first = asyncio.create_task(automatic.tick(db))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        if hold_seconds:
            await asyncio.sleep(hold_seconds)
            moment = datetime.now(timezone.utc)
            for collection, identity in ((LEASES, owner), (automatic.SERIAL_LEASES, 'serial')):
                held = await db[collection].find_one({'_id': identity})
                assert held['expires_at'] > moment
        assert await automatic.tick(db) == {'outcome': 'busy'}
        lease = await db[LEASES].find_one({'_id': owner})
        assert lease['owner_id'] == owner and lease['actor_id'] == owner
        released.set()
        assert (await asyncio.wait_for(first, 10))['outcome'] == 'success'
    finally:
        released.set()
        if not first.done():
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
    assert await automatic.tick(db) == {'outcome': 'idle'}
    saved = await db[STATES].find_one({'_id': owner})
    assert saved['revision'] == 2 and saved['movements'] == [manual]
    assert calls == ['native', 'refresh']
    assert await db[LEASES].count_documents({}) == 0
    assert await db[automatic.SERIAL_LEASES].count_documents({}) == 0
    current = await automatic.read_status(db, owner)
    assert current['enabled'] and current['last_outcome'] == 'success'
    assert current['financial_coverage_verified'] is False
    await automatic.set_enabled(db, owner, False, authorized)
    assert await automatic.tick(db) == {'outcome': 'idle'}
    assert (await db[STATES].find_one({'_id': owner}))['revision'] == 2


@pytest.mark.asyncio
async def test_real_mongo_quarantines_only_exact_malformed_config(automation_db):
    import operational_balance_automation as automatic
    db = automation_db
    await db[automatic.SETTINGS].insert_one({'_id': 'synthetic-invalid',
        'owner_id': 'synthetic-invalid', 'enabled': True,
        'next_due_at': datetime.now(timezone.utc) - timedelta(days=1)})
    assert await automatic.tick(db) == {'outcome': 'ineligible'}
    row = await db[automatic.SETTINGS].find_one({'_id': 'synthetic-invalid'})
    assert row['enabled'] is False
    assert row['last_error_code'] == 'operational_automation_configuration_invalid'
    assert await automatic.tick(db) == {'outcome': 'idle'}
    assert await db[STATES].count_documents({}) == 0


@pytest.mark.asyncio
async def test_courier_delivery_coalesces_and_survives_an_inflight_refresh(automation_db):
    import operational_balance_automation as automatic
    stamp = datetime.now(timezone.utc)
    owner = "owner"
    settings = automation_db[automatic.SETTINGS]
    shipping = {"company_code": "imile"}
    due = stamp + timedelta(hours=2)
    base = {"_id": owner, "owner_id": owner, "enabled": True, "generation": "g",
            "next_due_at": due, "consecutive_failures": 0, "run_token": "run"}
    await automatic.notify_courier_delivery(automation_db, owner, shipping, "delivered")
    assert await settings.count_documents({}) == 0
    await settings.insert_one(base)
    for company, status in [("imile", "shipped"), ("mandoob", "delivered")]:
        await automatic.notify_courier_delivery(automation_db, owner, {"company_code": company}, status)
    assert "delivery_pending" not in await settings.find_one({"_id": owner})
    await automatic.notify_courier_delivery(automation_db, owner, shipping, "delivered")
    signal = await settings.find_one({"_id": owner})
    assert signal["delivery_pending"] and signal["next_due_at"].replace(tzinfo=timezone.utc) < due
    await automatic.notify_courier_delivery(automation_db, owner, shipping, "delivered")
    assert await settings.find_one({"_id": owner}) == signal
    await automatic._finish_setting(automation_db, owner, "g", "run", base,
        result={"status": "refreshed", "revision": 1, "as_of": stamp.isoformat()})
    finished = await settings.find_one({"_id": owner})
    assert (finished["next_due_at"] - finished["last_finished_at"]).total_seconds() == automatic.DELIVERY_BATCH_SECONDS
    await settings.update_one({"_id": owner}, {"$set": {"delivery_pending": False, "consecutive_failures": 1}})
    await automatic.notify_courier_delivery(automation_db, owner, shipping, "delivered")
    assert (await settings.find_one({"_id": owner}))["delivery_pending"] is False
