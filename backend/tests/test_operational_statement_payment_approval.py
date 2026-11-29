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
        'expected_started_at': view['started_at'],
        'preview_hash': view['payment_proof_approval']['approval_hash']}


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


@pytest.mark.parametrize('change', ['updated_at', 'revision', 'as_of', 'financial_fact'])
def test_source_approval_hash_survives_changes_that_stale_the_financial_review(change):
    from tests.test_operational_balance_statement_reconciliation import saved_state, document, PAID
    from operational_provider_statement_reconciliation import build_review

    original, source = saved_state('salla'), document('salla')
    source['uploaded_by'] = 'staff'
    native = {'collection': 'unified_orders', 'record': {'user_id': 'owner', 'order_number': '1001',
        'raw_by_source': {'salla_direct': {'id': 'order-one', 'reference_id': '1001',
            'currency': 'SAR', 'updated_at': PAID, 'status': 'in_progress'}}}}

    def external(record):
        return {'available': True, 'by_number': {'1001': [record]}, 'fingerprint': digest([record])}

    before = build_review(original, source, 'owner', external(native))
    changed, observation = deepcopy(original), deepcopy(native)
    if change == 'updated_at':
        observation['record']['raw_by_source']['salla_direct']['updated_at'] = NOW
    elif change == 'revision':
        changed['revision'] += 1
    elif change == 'as_of':
        changed['engine']['as_of'] = NOW
    else:
        changed['engine']['facts']['capture:paid-one']['amount'] = '90.00'
        changed['engine']['obligations']['provider:order-one']['confirmed'] = '90.00'
        changed['engine']['provider_fee_inputs']['orders']['order-one']['payment']['captures'][0]['amount'] = '90.00'
    after = build_review(changed, source, 'owner', external(observation))
    assert before['preview_hash'] != after['preview_hash']
    assert before['payment_proof_approval']['required'] is True
    assert before['payment_proof_approval']['approved'] is False
    assert before['payment_proof_approval']['allowed'] is True
    approval_hash = before['payment_proof_approval']['approval_hash']
    assert len(approval_hash) == 64 and set(approval_hash) <= set('0123456789abcdef')
    assert approval_hash == after['payment_proof_approval']['approval_hash']
    assert approval_hash != before['preview_hash']
    if change == 'updated_at':
        assert all(row['status'] == 'matched' for row in before['rows'])
        assert before['rows'] == after['rows'] and before['counts'] == after['counts']


def test_pure_approval_binds_owner_document_and_current_operational_period():
    original, document = state(), staff_document()
    before = deepcopy((original, document))
    result = payment_proof_approval(original, document, 'owner')
    assert {key: value for key, value in result.items() if key != 'approval_hash'} == {
        'required': True, 'approved': False, 'allowed': True, 'document_hash': document['content_hash']}
    assert isinstance(result['approval_hash'], str) and len(result['approval_hash']) == 64
    assert payment_proof_approval(original, document, 'staff')['allowed'] is False
    original.setdefault('provider_statement_reconciliation', {})['payment_proof_approvals'] = {
        document['id']: {'statement_id': document['id'], 'owner_id': 'owner', 'approved_by': 'owner',
            'approved_at': '2026-11-11T12:00:00+00:00', 'started_at': START,
            'file_hash': document['statement']['file_hash'], 'content_hash': document['content_hash']}}
    assert payment_proof_approval(original, document, 'staff')['approved'] is True
    original['started_at'] = '2026-11-02T00:00:00+00:00'
    assert payment_proof_approval(original, document, 'owner')['approved'] is False
    assert document == before[1]


@pytest.mark.parametrize('change', ['actor', 'owner', 'period', 'content', 'file', 'uploaded_at', 'uploaded_by'])
def test_source_approval_hash_binds_identity_period_and_upload_provenance(change):
    original, document = state(), staff_document()
    before = deepcopy((original, document))
    old = payment_proof_approval(original, document, 'owner')['approval_hash']
    changed, source, actor = deepcopy(original), deepcopy(document), 'owner'
    if change == 'actor':
        actor = 'staff'
    elif change == 'owner':
        changed['owner_id'] = source['owner_id'] = 'other-owner'
    elif change == 'period':
        changed['started_at'] = CREATED
    elif change in {'content', 'file'}:
        source['statement']['statement_date' if change == 'content' else 'file_hash'] = (
            '2026-11-09' if change == 'content' else 'e' * 64)
        source['content_hash'] = digest(source['statement'])
    elif change == 'uploaded_at':
        source['uploaded_at'] = '2026-11-10T12:00:01+00:00'
    else:
        source['uploaded_by'] = 'another-staff'
    view = payment_proof_approval(changed, source, actor)
    assert view['approval_hash'] != old
    if change in {'actor', 'owner'}:
        assert view['allowed'] is False
    assert (original, document) == before


def test_owner_upload_is_trusted_but_foreign_or_corrupt_document_is_not():
    original, document = state(), statement()
    assert payment_proof_approval(original, document, 'owner')['approved'] is True
    for field, value in [('owner_id', 'foreign'), ('content_hash', '0' * 64)]:
        changed = {**document, field: value}
        assert payment_proof_approval(original, changed, 'owner')['approved'] is False
        assert payment_proof_approval(original, changed, 'owner')['allowed'] is False
        assert payment_proof_approval(original, changed, 'owner')['approval_hash'] is None


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['live_updated_at', 'saved_snapshot', 'financial_change'])
async def test_source_approval_survives_financial_review_churn_and_only_reads_native_evidence_after_commit(monkeypatch, change):
    import operational_provider_statement_reconciliation as statements

    db, client, document = await approval_client()
    await db.unified_orders.insert_one({'user_id': 'owner', 'order_number': '1001',
        'raw_by_source': {'salla_direct': {'id': 'order-one', 'reference_id': '1001',
            'currency': 'SAR', 'created_at': CREATED, 'updated_at': CREATED, 'status': 'in_progress'}}})
    async with client:
        view = (await client.get(BASE + '/' + document['id'] + '/review')).json()
        payload = approval_payload(view)
        current = await read(db, 'owner')
        if change == 'live_updated_at':
            await db.unified_orders.update_one({'user_id': 'owner', 'order_number': '1001'},
                {'$set': {'raw_by_source.salla_direct.updated_at': NOW}})
        else:
            current['revision'] += 1
            if change == 'saved_snapshot':
                current['engine']['as_of'] = '2026-11-13T12:00:00+00:00'
            else:
                current['engine']['facts']['capture:unrelated-payment'] = {
                    'order_id': 'unrelated-order', 'provider': 'tabby', 'amount': '50.00'}
                current['engine']['obligations']['provider:unrelated-order'] = {
                    'id': 'provider:unrelated-order', 'kind': 'provider', 'party_type': 'provider',
                    'party_id': 'tabby', 'currency': 'SAR', 'confirmed': '50.00', 'expected': '0.00',
                    'direction': 'receivable', 'business_date': '2026-11-05'}
            await db[STATES].replace_one({'_id': 'owner'}, current)
        fresh = (await client.get(BASE + '/' + document['id'] + '/review')).json()
        assert view['preview_hash'] != fresh['preview_hash']
        assert payload['preview_hash'] == fresh['payment_proof_approval']['approval_hash']
        before = await read(db, 'owner')
        native_reads, review_builds = [], []
        original_evidence, original_review = statements._external_evidence, statements.build_review

        async def presentation_evidence(database, owner, source, saved):
            assert payment_proof_approval(saved, source, 'owner')['approved'] is True
            native_reads.append(True)
            return await original_evidence(database, owner, source, saved)

        def presentation_review(saved, source, actor, external=None):
            assert payment_proof_approval(saved, source, actor)['approved'] is True
            review_builds.append(True)
            return original_review(saved, source, actor, external)

        monkeypatch.setattr(statements, '_external_evidence', presentation_evidence)
        monkeypatch.setattr(statements, 'build_review', presentation_review)
        response = await client.post(BASE + '/' + document['id'] + '/approve-payment-proof', json=payload)
        assert response.status_code == 200, response.text
        assert response.json()['payment_proof_approval']['approval_hash'] == payload['preview_hash']
        assert native_reads == [True] and review_builds == [True]
        after = await read(db, 'owner')
        assert after['engine'] == before['engine']
        assert after['openings'] == before['openings'] and after['movements'] == before['movements']


@pytest.mark.asyncio
async def test_source_and_financial_preview_tokens_cannot_authorize_each_others_routes():
    db, client, document = await approval_client()
    async with client:
        view = (await client.get(BASE + '/' + document['id'] + '/review')).json()
        before = await read(db, 'owner')
        source = await client.post(BASE + '/' + document['id'] + '/approve-payment-proof',
            json={**approval_payload(view), 'preview_hash': view['preview_hash']})
        assert source.status_code == 409 and source.json()['detail']['code'] == 'provider_statement_preview_stale'
        confirmation = await client.post(BASE + '/' + document['id'] + '/confirm', json={
            'request_id': 'financial-confirmation-token-boundary', 'expected_session_scope': view['session_scope'],
            'expected_preview_hash': view['payment_proof_approval']['approval_hash'], 'confirmed': True,
            'decisions': [{'row_id': view['rows'][0]['id'], 'action': 'accept_statement'}]})
        assert confirmation.status_code == 409 and confirmation.json()['detail']['code'] == 'provider_statement_preview_stale'
        assert await read(db, 'owner') == before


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
        assert record['approval_hash'] == payload['preview_hash']
        assert payment_proof_approval(after, document, 'owner')['approved'] is True
        assert payment_proof_approval(after, document, 'staff')['approved'] is True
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
@pytest.mark.parametrize('change', ['preview', 'period', 'session', 'foreign', 'corrupt',
    'content', 'file', 'uploaded_at', 'uploaded_by', 'inactive', 'accounting'])
async def test_approval_rejects_stale_or_unowned_evidence_without_writing(change):
    db, client, document = await approval_client()
    async with client:
        view = (await client.get(BASE + '/' + document['id'] + '/review')).json()
        payload = approval_payload(view)
        if change == 'preview':
            payload['preview_hash'] = '0' * 64
        elif change == 'period':
            payload['expected_started_at'] = CREATED
        elif change == 'session':
            payload['expected_session_scope'] = digest(['owner', 'staff'])
        elif change == 'foreign':
            await db[STATEMENTS].update_one({'_id': document['id']}, {'$set': {'owner_id': 'foreign'}})
        elif change == 'corrupt':
            await db[STATEMENTS].update_one({'_id': document['id']}, {'$set': {'content_hash': '0' * 64}})
        elif change in {'content', 'file'}:
            content = deepcopy(document['statement'])
            content['statement_date' if change == 'content' else 'file_hash'] = (
                '2026-11-09' if change == 'content' else 'e' * 64)
            await db[STATEMENTS].update_one({'_id': document['id']},
                {'$set': {'statement': content, 'content_hash': digest(content)}})
        elif change in {'uploaded_at', 'uploaded_by'}:
            await db[STATEMENTS].update_one({'_id': document['id']}, {'$set': {change:
                '2026-11-10T12:00:01+00:00' if change == 'uploaded_at' else 'another-staff'}})
        elif change == 'inactive':
            await db[STATES].update_one({'_id': 'owner'}, {'$set': {'status': 'frozen'}})
        else:
            await db.mz2_atomic_owners.insert_one({'_id': 'owner', 'ledger_backend_state': 'v2_active'})
        before = await read(db, 'owner')
        response = await client.post(BASE + '/' + document['id'] + '/approve-payment-proof', json=payload)
        assert response.status_code == (404 if change == 'foreign' else 409), response.text
        assert await read(db, 'owner') == before


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['content', 'uploaded_at', 'uploaded_by'])
async def test_exact_replay_rejects_a_changed_document_instead_of_extending_old_approval(change):
    db, client, document = await approval_client()
    async with client:
        view = (await client.get(BASE + '/' + document['id'] + '/review')).json()
        payload = approval_payload(view)
        response = await client.post(BASE + '/' + document['id'] + '/approve-payment-proof', json=payload)
        assert response.status_code == 200, response.text
        if change == 'content':
            changed = deepcopy(document['statement'])
            changed['statement_date'] = '2026-11-09'
            update = {'statement': changed, 'content_hash': digest(changed)}
        else:
            update = {change: '2026-11-10T12:00:01+00:00' if change == 'uploaded_at' else 'another-staff'}
        await db[STATEMENTS].update_one({'_id': document['id']}, {'$set': update})
        before = await read(db, 'owner')
        rejected = await client.post(BASE + '/' + document['id'] + '/approve-payment-proof', json=payload)
        assert rejected.status_code == 409, rejected.text
        assert await read(db, 'owner') == before


@pytest.mark.asyncio
async def test_legacy_approval_and_original_financial_preview_receipt_still_replay_without_rewriting():
    from operational_balance_store import remember

    db, client, document = await approval_client()
    async with client:
        view = (await client.get(BASE + '/' + document['id'] + '/review')).json()
        payload = {**approval_payload(view, request='legacy-source-approval-receipt'), 'preview_hash': view['preview_hash']}
        original = await read(db, 'owner')
        record = {'statement_id': document['id'], 'owner_id': 'owner', 'approved_by': 'owner',
            'approved_at': '2026-11-11T12:00:00+00:00', 'started_at': START,
            'file_hash': document['statement']['file_hash'], 'content_hash': document['content_hash']}
        original.setdefault('provider_statement_reconciliation', {})['payment_proof_approvals'] = {document['id']: record}
        remember(original, 'provider_statement_payment_proof_approval:owner',
            {**payload, 'statement_id': document['id']}, record)
        original['revision'] += 1
        await db[STATES].replace_one({'_id': 'owner'}, original)
        before = await read(db, 'owner')
        response = await client.post(BASE + '/' + document['id'] + '/approve-payment-proof', json=payload)
        assert response.status_code == 200 and response.json()['replayed'] is True, response.text
        assert response.json()['payment_proof_approval']['approved'] is True
        assert await read(db, 'owner') == before


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['document', 'uploaded_at', 'uploaded_by', 'owner'])
async def test_approval_rechecks_source_and_real_owner_before_the_state_cas(monkeypatch, change):
    import operational_balance_store as store

    db, client, document = await approval_client()
    async with client:
        view = (await client.get(BASE + '/' + document['id'] + '/review')).json()
        payload = approval_payload(view)
        before = await read(db, 'owner')
        original = store.stage_pages
        changed = False

        async def stage(*args, **kwargs):
            nonlocal changed
            result = await original(*args, **kwargs)
            if not changed:
                changed = True
                if change == 'document':
                    source = deepcopy(document['statement'])
                    source['statement_date'] = '2026-11-09'
                    await db[STATEMENTS].update_one({'_id': document['id']},
                        {'$set': {'statement': source, 'content_hash': digest(source)}})
                elif change == 'owner':
                    await db.users.update_one({'id': 'owner'}, {'$set': {'is_active': False}})
                else:
                    await db[STATEMENTS].update_one({'_id': document['id']}, {'$set': {change:
                        '2026-11-10T12:00:01+00:00' if change == 'uploaded_at' else 'another-staff'}})
            return result

        monkeypatch.setattr(store, 'stage_pages', stage)
        rejected = await client.post(BASE + '/' + document['id'] + '/approve-payment-proof', json=payload)
        assert rejected.status_code == (403 if change == 'owner' else 409), rejected.text
        assert await read(db, 'owner') == before
