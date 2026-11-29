"""Uploading a statement does not delegate the owner's principal authority."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from operational_balance_engine import reconcile
from operational_balance_store import STATES, digest, read
from operational_provider_statement_reconciliation import STATEMENTS
from operational_statement_payment_approval import payment_proof_approval
from tests.test_operational_statement_payment import (
    CREATED, NOW, START, provider_claims, sources, state, statement,
)
from tests.test_operational_balance_statement_intake import content, workbook
from tests.test_provider_statement_employee_access import setup, grant, post_file


BASE = '/api/operational-balances/provider-statements'


def staff_document():
    document = statement()
    document['uploaded_by'] = 'staff'
    return document


def approval_payload(view, *, request='approve-staff-proof-one'):
    return {'request_id': request, 'expected_session_scope': view['session_scope'],
        'expected_started_at': view['started_at'], 'preview_hash': view['preview_hash']}


async def approval_client():
    db, client = await setup()
    original = state()
    inputs = sources([])
    original['engine'] = {'as_of': NOW, 'facts': {}, 'obligations': {}, 'issues': [],
        'provider_reports': {}, 'provider_fee_inputs': {'settings': {}, 'policies': [],
            'orders': {'order-one': {key: deepcopy(inputs['orders'][0][key]) for key in
                ('order_number', 'currency', 'created_at', 'updated_at', 'payment')}}}}
    await db[STATES].replace_one({'_id': 'owner'}, original)
    document = staff_document()
    await db[STATEMENTS].insert_one(document)
    return db, client, document


def test_pure_approval_binds_owner_document_and_current_operational_period():
    original, document = state(), staff_document()
    before = deepcopy((original, document))
    result = payment_proof_approval(original, document, 'owner')
    assert result == {'required': True, 'approved': False, 'allowed': True,
                      'document_hash': document['content_hash']}
    assert payment_proof_approval(original, document, 'staff')['allowed'] is False
    original.setdefault('provider_statement_reconciliation', {})['payment_proof_approvals'] = {
        document['id']: {'statement_id': document['id'], 'owner_id': 'owner', 'approved_by': 'owner',
            'approved_at': '2026-11-11T12:00:00+00:00', 'started_at': START,
            'file_hash': document['statement']['file_hash'], 'content_hash': document['content_hash']}}
    assert payment_proof_approval(original, document, 'staff')['approved'] is True
    original['started_at'] = '2026-11-02T00:00:00+00:00'
    assert payment_proof_approval(original, document, 'owner')['approved'] is False
    assert document == before[1]


def test_owner_upload_is_trusted_but_foreign_or_corrupt_document_is_not():
    original, document = state(), statement()
    assert payment_proof_approval(original, document, 'owner')['approved'] is True
    for field, value in [('owner_id', 'foreign'), ('content_hash', '0' * 64)]:
        changed = {**document, field: value}
        assert payment_proof_approval(original, changed, 'owner')['approved'] is False
        assert payment_proof_approval(original, changed, 'owner')['allowed'] is False


@pytest.mark.asyncio
async def test_approval_preserves_existing_financial_facts_movements_and_openings():
    db, client, document = await approval_client()
    async with client:
        original = await read(db, 'owner')
        original['engine']['facts']['capture:prior-payment'] = {
            'order_id': 'unrelated-order', 'provider': 'tabby', 'amount': '50.00'}
        original['engine']['obligations']['provider:unrelated-order'] = {
            'id': 'provider:unrelated-order', 'kind': 'provider', 'party_type': 'provider', 'party_id': 'tabby',
            'currency': 'SAR', 'confirmed': '50.00', 'expected': '0.00', 'direction': 'receivable',
            'business_date': '2026-11-05'}
        original['openings']['bank-opening'] = {'id': 'bank-opening', 'party_type': 'bank',
            'party_id': 'bank', 'currency': 'SAR', 'direction': 'for_us', 'amount': '9.00'}
        original['movements'] = [{'id': 'manual-bank-correction', 'kind': 'correction', 'direction': 'incoming',
            'party_type': 'bank', 'party_id': 'bank', 'currency': 'SAR', 'amount': '7.00',
            'actor_id': 'owner', 'occurred_at': NOW, 'allocations': []}]
        await db[STATES].replace_one({'_id': 'owner'}, original)
        view = (await client.get(BASE + '/' + document['id'] + '/review')).json()
        response = await client.post(BASE + '/' + document['id'] + '/approve-payment-proof',
            json=approval_payload(view))
        assert response.status_code == 200, response.text
        after = await read(db, 'owner')
        assert after['engine'] == original['engine']
        assert after['openings'] == original['openings'] and after['movements'] == original['movements']
        assert payment_proof_approval(after, document, 'owner')['approved'] is True


@pytest.mark.asyncio
async def test_owner_approval_is_source_only_and_later_explicit_calculation_uses_staff_proof_once():
    db, client, document = await approval_client()
    async with client:
        before = await read(db, 'owner')
        assert provider_claims(reconcile(before, sources([document]), NOW)) == {}
        response = await client.get(BASE + '/' + document['id'] + '/review')
        assert response.status_code == 200, response.text
        payload = approval_payload(response.json())
        approved = await client.post(BASE + '/' + document['id'] + '/approve-payment-proof', json=payload)
        assert approved.status_code == 200, approved.text
        after = await read(db, 'owner')
        assert after['engine'] == before['engine']
        assert after['openings'] == before['openings'] and after['movements'] == before['movements']
        assert await db[STATEMENTS].find_one({'_id': document['id']}) == document
        record = after['provider_statement_reconciliation']['payment_proof_approvals'][document['id']]
        assert record['approved_by'] == record['owner_id'] == 'owner'
        assert record['started_at'] == START and record['content_hash'] == document['content_hash']
        assert payment_proof_approval(after, document, 'owner')['approved'] is True
        # Approval is new evidence. Its source time cannot enter the earlier
        # fixture snapshot, even though the business day remains order creation.
        assert provider_claims(reconcile(after, sources([document]), NOW)) == {}
        calculation_at = record['approved_at']
        calculated = reconcile(after, sources([document]), calculation_at)
        assert provider_claims(calculated)['salla']['confirmed'] == '100.00'
        assert provider_claims(calculated)['salla']['business_date'] == '2026-11-03'
        assert reconcile(calculated, sources([document]), calculation_at)['engine']['facts'] == calculated['engine']['facts']
        replay = await client.post(BASE + '/' + document['id'] + '/approve-payment-proof', json=payload)
        assert replay.status_code == 200 and replay.json()['replayed'] is True
        assert await read(db, 'owner') == after
        conflict = await client.post(BASE + '/' + document['id'] + '/approve-payment-proof',
            json={**payload, 'preview_hash': '0' * 64})
        assert conflict.status_code == 409
        assert await read(db, 'owner') == after


@pytest.mark.asyncio
async def test_owner_approval_does_not_authorize_a_snapshot_before_its_approval_instant():
    db, client, document = await approval_client()
    async with client:
        view = (await client.get(BASE + '/' + document['id'] + '/review')).json()
        response = await client.post(BASE + '/' + document['id'] + '/approve-payment-proof',
            json=approval_payload(view))
        assert response.status_code == 200, response.text
        approved = await read(db, 'owner')
        at = approved['provider_statement_reconciliation']['payment_proof_approvals'][document['id']]['approved_at']
        earlier = (datetime.fromisoformat(at) - timedelta(microseconds=1)).isoformat()
        assert provider_claims(reconcile(approved, sources([document]), earlier)) == {}
        assert provider_claims(reconcile(approved, sources([document]), at))['salla']['confirmed'] == '100.00'
        assert await read(db, 'owner') == approved


@pytest.mark.asyncio
async def test_upload_only_staff_cannot_approve_own_file_or_gain_principal_through_refresh():
    db, client, _ = await approval_client()
    async with client:
        assert (await grant(client, providers=['salla']))[0].status_code == 200
        book = workbook('salla')
        book.active.title = 'Invoice # 9002'
        raw = content(book)
        uploaded = await post_file(client, raw, provider='salla', request_id='upload-only-staff-proof')
        assert uploaded.status_code == 200, uploaded.text
        identity = uploaded.json()['statement']['id']
        document = await db[STATEMENTS].find_one({'_id': identity})
        assert document['uploaded_by'] == 'staff'
        view = (await client.get(BASE + '/' + identity + '/review')).json()
        before = await read(db, 'owner')
        rejected = await client.post(BASE + '/' + identity + '/approve-payment-proof',
            headers={'X-Actor': 'staff'}, json={**approval_payload(view), 'expected_session_scope': digest(['owner', 'staff'])})
        assert rejected.status_code == 403, rejected.text
        assert await read(db, 'owner') == before
        now = datetime.now(timezone.utc).isoformat()
        assert provider_claims(reconcile(before, sources([document]), now)) == {}
        assert not before.get('provider_statement_reconciliation', {}).get('payment_proof_approvals')


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['preview', 'period', 'foreign', 'corrupt'])
async def test_approval_rejects_stale_or_unowned_evidence_without_writing(change):
    db, client, document = await approval_client()
    async with client:
        view = (await client.get(BASE + '/' + document['id'] + '/review')).json()
        payload = approval_payload(view)
        if change == 'preview':
            payload['preview_hash'] = '0' * 64
        elif change == 'period':
            payload['expected_started_at'] = CREATED
        elif change == 'foreign':
            await db[STATEMENTS].update_one({'_id': document['id']}, {'$set': {'owner_id': 'foreign'}})
        else:
            await db[STATEMENTS].update_one({'_id': document['id']}, {'$set': {'content_hash': '0' * 64}})
        before = await read(db, 'owner')
        response = await client.post(BASE + '/' + document['id'] + '/approve-payment-proof', json=payload)
        assert response.status_code == (404 if change == 'foreign' else 409), response.text
        assert await read(db, 'owner') == before


@pytest.mark.asyncio
async def test_exact_replay_rejects_a_changed_document_instead_of_extending_old_approval():
    db, client, document = await approval_client()
    async with client:
        view = (await client.get(BASE + '/' + document['id'] + '/review')).json()
        payload = approval_payload(view)
        response = await client.post(BASE + '/' + document['id'] + '/approve-payment-proof', json=payload)
        assert response.status_code == 200, response.text
        changed = deepcopy(document['statement'])
        changed['statement_date'] = '2026-11-09'
        await db[STATEMENTS].update_one({'_id': document['id']}, {'$set': {'statement': changed, 'content_hash': digest(changed)}})
        before = await read(db, 'owner')
        rejected = await client.post(BASE + '/' + document['id'] + '/approve-payment-proof', json=payload)
        assert rejected.status_code == 409, rejected.text
        assert await read(db, 'owner') == before


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['document', 'owner'])
async def test_approval_rechecks_source_and_real_owner_before_the_state_cas(monkeypatch, change):
    import operational_provider_statement_reconciliation as statements

    db, client, document = await approval_client()
    async with client:
        view = (await client.get(BASE + '/' + document['id'] + '/review')).json()
        payload = approval_payload(view)
        before = await read(db, 'owner')
        original = statements._external_evidence
        changed = False

        async def evidence(*args, **kwargs):
            nonlocal changed
            result = await original(*args, **kwargs)
            if not changed:
                changed = True
                if change == 'document':
                    source = deepcopy(document['statement'])
                    source['statement_date'] = '2026-11-09'
                    await db[STATEMENTS].update_one({'_id': document['id']},
                        {'$set': {'statement': source, 'content_hash': digest(source)}})
                else:
                    await db.users.update_one({'id': 'owner'}, {'$set': {'is_active': False}})
            return result

        monkeypatch.setattr(statements, '_external_evidence', evidence)
        rejected = await client.post(BASE + '/' + document['id'] + '/approve-payment-proof', json=payload)
        assert rejected.status_code == (409 if change == 'document' else 403), rejected.text
        assert await read(db, 'owner') == before
