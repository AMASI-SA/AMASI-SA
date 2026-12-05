"""Production route and storage formats on isolated real Mongo; no financial writes."""
from copy import deepcopy

from bson import BSON
from fastapi import APIRouter, FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from operational_balance_archive import AUDIT_PAGES, compact_financial_snapshot
from operational_balance_store import STATES, digest, initial
from operational_payment_evidence_inbox import event_record
from operational_payment_event_policy import PaymentEvent, Evidence, Kind
import operational_payment_integrity_routes as routes
from operational_state_pages import prepare
from test_operational_balance_order_source_batches import db

pytestmark = pytest.mark.asyncio


def client(db, roles=('owner', 'owner')):
    app, router = FastAPI(), APIRouter(prefix='/api')
    async def user():
        return {'id': 'owner'}
    calls = []
    async def scope(db, user, permission):
        assert permission == 'reports'
        calls.append(1)
        return {**user, 'role': roles[min(len(calls), len(roles)) - 1]}, 'owner', 'mezan2'
    routes.attach_payment_integrity_routes(router, db, user, scope)
    app.include_router(router)
    return AsyncClient(transport=ASGITransport(app=app), base_url='https://isolated.invalid')


URL = '/api/payment-events/integrity-preview'


def evidence(ref, order, value):
    payment = PaymentEvent(order, 'salla', value, Kind.PAYMENT, Evidence.PROVIDER_SUCCESS, transaction_id=ref)
    row = event_record(payment, owner='owner', source='salla_native_transactions', source_ref='source')
    return {**row, 'status':'already_recognized'}


def sample():
    state = initial('owner')
    state.update(status='active', revision=9, openings={'one':{'amount':'1.00'}}, movements=[{'id':'legacy'}])
    facts = {'order:' + str(i): {'basis':'other-source', 'test':'xxx'*10} for i in range(20340)}
    for ref, order, value, provider in [('a', '1','8.70','salla'), ('b','1','1.30','salla'),
                                         ('kw','2','3.125','tabby'), ('unknown','3','3.9','salla')]:
        facts['capture:'+ref] = {'order_id': order, 'amount': value, 'provider':provider}
    states = [evidence('a','1','8.70'), evidence('b','1','1.30')]
    state['payment_event_evidence_inbox'] = {v['key']:v for v in states}
    state['engine'] = {'facts':facts, 'as_of':'2026-12-04T00:00:00Z','obligations':{
        'provider:2':{'id':'provider:2','kind':'provider','party_type':'provider','party_id':'tabby','currency':'KWD'}}}
    return state


async def stored(db):
    # Byte comparison also covers archive pages and the untouched other owner.
    return {name: [BSON.encode(r) async for r in db[name].find({}).sort('_id',1)]
            for name in await db.list_collection_names()}


@pytest.mark.parametrize('storage', ['inline','packed','paged'])
async def test_owner_snapshot_real_formats_groups_original_units_and_does_not_write(db, storage):
    state = sample()
    if storage == 'packed':
        packet = compact_financial_snapshot(state, 12 * 1024**2)
    elif storage == 'paged':
        packet, pages = prepare('owner', initial('owner'), initial('owner'), state, 340 * 1024)
        assert 'engine.facts' in packet['paged_operational_state_v1']['fields']
        await db[AUDIT_PAGES].insert_many(pages)
    else:
        packet = state
    await db[STATES].insert_many([packet, initial('other')])
    baseline = await stored(db)
    async with client(db) as api:
        response = await api.get(URL, params={'expected_revision':9})
        assert response.status_code == 200, response.text
        assert 'no-store' in response.headers['cache-control']
        result = response.json()
        assert result['scope'] == 'saved_operational_snapshot_only' and result['status'] == 'complete'
        assert result['revision'] == 9 and result['safe_for_automatic_posting'] is False
        assert result['counts']['canonical_capture_facts'] == 4
        assert result['counts']['capture_currency_unverified'] == 1
        assert result['canonical_receipts'] == {'unique_capture_orders_with_valid_identity':3,
            'unclassified_captures':1,'currency_grouping_complete':False,'groups':[
                {'provider':'salla','currency':'SAR','captures':2,'orders':1,'amount':'10.00'},
                {'provider':'tabby','currency':'KWD','captures':1,'orders':1,'amount':'3.125'}]}
        assert result['preservation'] == {key: {'count':1, 'sha256':digest(state[key])} for key in ('movements','openings')}
        assert (await api.get(URL, params={'expected_revision':8})).status_code == 409
    async with client(db, ('employee',)) as api:
        assert (await api.get(URL)).status_code == 403
    async with client(db, ('owner','employee')) as api:
        assert (await api.get(URL)).status_code == 403
    assert await stored(db) == baseline


async def test_duplicate_or_conflicting_receipts_across_observations_are_not_second_money(db):
    state = sample()
    inbox = state['payment_event_evidence_inbox']
    for i in range(312):
        inbox[str(i)] = {'status':'evidence_received','kind':'refund'}
    inbox['wrong-duplicate-key'] = deepcopy(evidence('a','1','8.70'))
    inbox['wrong-conflict-key'] = deepcopy(evidence('b','wrong-order','1.30'))
    malformed = evidence('m','9','1.00')
    malformed['order_id'] = []
    inbox[malformed['key']] = malformed
    state['engine']['facts']['capture:malformed'] = []
    await db[STATES].insert_one(state)
    baseline = await stored(db)
    async with client(db) as api:
        result = (await api.get(URL)).json()
        assert result['counts']['payment_receipt_duplicate'] == result['counts']['payment_receipt_conflict'] == 1
        assert result['counts']['payment_receipt_invalid'] == 3
        assert result['counts']['capture_fact_invalid'] == 1
        assert result['canonical_receipts']['unclassified_captures'] == 4
        assert [r['currency'] for r in result['canonical_receipts']['groups']] == ['KWD']
        assert all('wrong' not in str(row) for row in result['issues'])
    assert await stored(db) == baseline


@pytest.mark.parametrize('broken', ['excess','invalid','corrupt'])
async def test_actual_payment_limits_and_corrupt_inputs_never_return_successful_zero(db, broken):
    state = initial('owner')
    state.update(revision=1)
    if broken == 'excess':
        state['engine']['facts'] = {'capture:' + str(i): {'order_id':str(i),'provider':'salla','amount':'1.00'}
                                     for i in range(20001)}
    elif broken == 'corrupt':
        state['engine']['facts'] = {'stored_in_financial_snapshot_v1': True}
    else:
        state['payment_event_evidence_inbox'] = 'invalid'
    await db[STATES].insert_one(state)
    baseline = await stored(db)
    async with client(db) as api:
        response = await api.get(URL)
        data = response.json()
        if broken == 'excess':
            assert response.status_code == 200 and data['status'] == 'incomplete'
            assert data['reason'] == 'operational_capture_scope_limit'
            assert data['counts'] is None and data['canonical_receipts'] is None and data['revision'] == 1
        else:
            assert response.status_code == 503 and data['detail']['code'] == 'operational_payment_integrity_snapshot_invalid'
    assert await stored(db) == baseline


async def test_revision_changed_inside_read_is_conflict_even_if_data_is_unchanged(db, monkeypatch):
    await db[STATES].insert_one({**initial('owner'), 'revision':7})
    real = routes.read_view
    async def other_committer(database, query, projection):
        state = await real(database, query, projection)
        # Deliberate simulation of another authorized writer, after this read.
        await db[STATES].update_one({'_id':'owner','revision':7},{'$inc':{'revision':1}})
        return state
    monkeypatch.setattr(routes, 'read_view', other_committer)
    async with client(db) as api:
        res = await api.get(URL)
        assert res.status_code == 409 and res.json()['detail']['code'] == 'operational_payment_snapshot_changed'


async def test_owner_missing_and_projected_page_capacity_return_unknown_without_zeros(db, monkeypatch):
    async with client(db) as api:
        unknown = (await api.get(URL)).json()
        assert unknown['reason'] == 'snapshot_missing' and unknown['counts'] is None
        assert unknown['enumeration_complete'] is False
        assert (await api.get(URL, params={'expected_revision':0})).status_code == 409

        state = sample()
        head, pages = prepare('owner', initial('owner'), initial('owner'), state, 340 * 1024)
        await db[STATES].insert_one(head)
        await db[AUDIT_PAGES].insert_many(pages)
        baseline = await stored(db)
        monkeypatch.setattr(routes, 'MAX_PROJECTED_PAGED_BYTES', 1024)
        limited = (await api.get(URL)).json()
        assert limited['reason'] == 'projected_state_byte_limit' and limited['counts'] is None
        assert limited['revision'] == 9 and limited['safe_for_automatic_posting'] is False
        assert await stored(db) == baseline


async def test_exact_bank_reference_and_independent_currency_conflict(db):
    state = sample()
    state['customer_collections'] = [{'id':'c','status':'confirmed','order_number':'7','order_id':'7',
        'destination_type':'bank','destination_id':'r','currency':'SAR','reference':'settlement','amount':'10.00'}]
    state['movements'] = [{'id':str(i), 'bank_kind':'bank','bank_id':'r','kind':'collection',
                           'direction':'incoming','currency':'SAR','amount':'10.00',
                           'reference':'irrelevant','order_id':'7'} for i in range(300)]
    state['movements'].append({**state['movements'][0], 'id':'match','bank_transaction_reference':'settlement'})
    state['engine']['facts']['capture:a']['currency'] = 'KWD'
    await db[STATES].insert_one(state)
    baseline = await stored(db)
    async with client(db) as api:
        res = (await api.get(URL)).json()
        assert res['counts']['collections_source_matched'] == 1
        assert res['counts']['capture_currency_conflict'] == 1
        assert res['canonical_receipts']['groups'][0]['amount'] == '1.30'
    assert await stored(db) == baseline


async def test_receipt_times_and_competing_claims_are_explicit(db):
    state = sample()
    item = evidence('a','1','8.70')
    state['payment_event_evidence_inbox'][item['key']]['captured_at'] = '2026-12-04T00:00:00Z'
    state['payment_event_evidence_inbox']['other-observation'] = {
        **item, 'captured_at':'2026-12-04T03:00:00+03:00'}
    other = evidence('b','1','1.30')
    state['payment_event_evidence_inbox'][other['key']]['captured_at'] = 'invalid'
    claim = state['engine']['obligations']['provider:2']
    state['engine']['obligations']['provider:2:tabby'] = {**claim, 'id':'provider:2:tabby'}
    await db[STATES].insert_one(state)
    async with client(db) as api:
        result = (await api.get(URL)).json()
        assert result['counts']['payment_receipt_duplicate'] == 1
        assert result['counts']['payment_receipt_invalid'] == 2
        assert result['counts']['capture_claim_ambiguous'] == 1
        assert result['canonical_receipts']['groups'] == []
        assert result['external_payment_completeness_verified'] is False
