"""A printed courier statement must reconcile without importing native fee money."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from fastapi import HTTPException

from operational_driver_statement_pdf import delivery_metadata, render_pdf, statement_model


def period():
    def row(identity, reason, side, amount, order='', day='2026-11-02', **extra):
        return {'id': identity, 'reason': reason, 'side': side, 'amount': amount, 'order_number': order,
            'business_date': day, 'recorded_at': day + 'T12:00:00+00:00', 'description': reason,
            'currency': 'SAR', **extra}
    return {'resource': {'kind': 'store_driver', 'id': 'driver', 'name': 'موصل تجريبي', 'currency': 'SAR'},
        'scope': 'all', 'can_print': True, 'balance_status': 'available',
        'opening_balance': '1000.00', 'closing_balance': '530.00',
        'totals': {'for_party': '70.00', 'for_us': '540.00'},
        'date_from': '2026-11-01', 'date_to': '2026-11-30', 'generated_at': '2026-12-01T12:00:00+00:00',
        'items': [row('fee', 'shipping', 'for_party', '20.00', 'ONE'),
            row('cash', 'cod', 'for_us', '100.00', 'ONE'), row('paid', 'payment', 'for_us', '400.00'),
            row('remitted', 'collection', 'for_party', '50.00'),
            row('pending', 'driver_review_responsibility', 'for_us', '40.00', 'TWO', day='2026-11-03'),
            row('approved', 'driver_payment_review', 'informational', '200.00', 'ONE',
                informational=True, description='تحصيل غير نقدي معتمد')],
    }


def deliveries():
    return [{'id': str(index), 'order_id': str(index), 'order_number': number, 'fee_snapshot': fee,
             'delivered_at': '2026-11-02T12:00:00+00:00', 'business_date': '2026-11-02'}
            for index, (number, fee) in enumerate([('ONE', '20.00'), ('TWO', '30.00'), ('THREE', '25.00')])]


def test_grouped_delivery_and_cash_rows_reconcile_to_canonical_totals_and_keep_unbooked_metadata_zero():
    source, native = period(), deliveries(); before = deepcopy((source, native))
    model = statement_model(source, native)
    assert model['closing'] == Decimal('530.00')
    assert (model['fees'], model['cash'], model['paid'], model['remitted'], model['pending'], model['approved']) == (
        Decimal(20), Decimal(100), Decimal(400), Decimal(50), Decimal(40), Decimal(200))
    assert model['native_fees'] == Decimal(75) and model['delivery_count'] == 3
    first = next(row for row in model['rows'] if row['order_number'] == 'ONE')
    assert first['credit'] == 20 and first['debit'] == 100
    missing = next(row for row in model['rows'] if row['order_number'] == 'THREE')
    assert missing['credit'] == missing['debit'] == 0 and missing['unbooked']
    assert model['rows'][-1]['balance_for'] == 530 and model['rows'][-1]['balance_against'] == 0
    assert (source, native) == before


def test_first_financial_row_is_the_before_date_opening_without_turnover_or_order_reference():
    source = period()
    model = statement_model(source, deliveries())
    opening = model['opening_row']
    assert opening['label'] == 'رصيد سابق' and opening['business_date'] == '2026-10-31'
    assert opening['balance_for'] == 1000 and opening['balance_against'] == 0
    assert opening['credit'] == opening['debit'] == 0 and opening['order_number'] == ''
    assert model['closing'] == 530 and model['fees'] == 20
    import fitz
    pdf = fitz.open(stream=render_pdf(source, deliveries()), filetype='pdf')
    page_text = pdf[1].get_text()
    assert page_text.index('2026-10-31') < page_text.index('2026-11-02')


@pytest.mark.parametrize('change', ['closing', 'totals', 'hidden', 'scope', 'print', 'negative', 'currency'])
def test_incomplete_or_unauthorized_statement_is_not_rendered(change):
    source = period()
    if change == 'closing': source['closing_balance'] = '531.00'
    elif change == 'totals': source['totals']['for_party'] = '71.00'
    elif change == 'hidden': source['balance_status'] = 'hidden'
    elif change == 'scope': source['scope'] = 'own'
    elif change == 'print': source['can_print'] = False
    elif change == 'negative': source['items'][0]['amount'] = '-20.00'
    elif change == 'currency': source['resource']['currency'] = 'USD'
    with pytest.raises(HTTPException): statement_model(source, deliveries())


def test_unknown_native_fee_and_duplicate_delivery_never_change_financial_totals():
    native = deliveries(); native[0]['fee_snapshot'] = None
    model = statement_model(period(), native)
    assert model['unknown_fees'] == 1 and model['native_fees'] == 55 and model['closing'] == 530
    with pytest.raises(HTTPException): statement_model(period(), [*native, native[0]])


def test_documented_carry_forward_correction_is_explicit_and_does_not_look_like_cash():
    source = period()
    source['items'].append({'id': 'prior-right', 'reason': 'correction', 'side': 'for_party', 'amount': '100.00',
        'business_date': '2026-11-30', 'recorded_at': '2026-11-30T12:00:00+00:00',
        'description': 'تصحيح استحقاق سابق', 'note': 'استحقاق سابق لم يرحّل'})
    source['closing_balance'] = '630.00'; source['totals']['for_party'] = '170.00'
    model = statement_model(source, deliveries())
    assert model['other_credit'] == 100 and model['closing'] == 630
    assert model['paid'] == 400 and model['cash'] == 100 and model['remitted'] == 50


def test_pdf_is_arabic_landscape_multipage_and_an_empty_period_has_one_page():
    import fitz
    doc = fitz.open(stream=render_pdf(period(), deliveries()), filetype='pdf')
    assert len(doc) == 2 and all(page.rect.width > page.rect.height for page in doc)
    assert len(doc[1].get_text()) > 100
    empty = period(); empty.update(items=[], opening_balance='1000.00', closing_balance='1000.00',
                                  totals={'for_party': '0.00', 'for_us': '0.00'})
    assert len(fitz.open(stream=render_pdf(empty, []), filetype='pdf')) == 1


def test_metadata_uses_inclusive_riyadh_days_for_iso_offsets_and_bson_dates_on_an_owned_replica_set():
    from .test_operational_driver_review_mongo import run
    async def scenario(db):
        common = {'user_id': 'owner', 'driver_id': 'driver', 'active': True, 'status': 'delivered',
                  'order_id': 'order', 'delivery_fee_snapshot': 20}
        clocks = ['2026-10-31T20:59:59+00:00', '2026-10-31T21:00:00+00:00',
                  '2026-11-01T20:59:59.999+00:00', '2026-11-01T21:00:00+00:00',
                  '2026-11-01T12:00:00+03:00', datetime(2026, 11, 1, 10, tzinfo=timezone.utc)]
        await db.store_delivery_assignments.insert_many([{**common, 'id': str(i), 'order_number': str(i),
            'delivered_at': at} for i, at in enumerate(clocks)] + [{**common, 'id': 'foreign',
                'order_number': 'foreign', 'user_id': 'foreign', 'delivered_at': clocks[1]}])
        before = await db.store_delivery_assignments.find({}).to_list(None)
        rows = await delivery_metadata(db, 'owner', 'driver', '2026-11-01', '2026-11-01', '2026-11-02T00:00:00+00:00')
        assert {r['id'] for r in rows} == {'1', '2', '4', '5'}
        assert {r['business_date'] for r in rows} == {'2026-11-01'}
        assert await db.store_delivery_assignments.find({}).to_list(None) == before
    run(scenario)


async def pdf_http_state(db):
    from operational_balance_store import STATES
    await db.store_drivers.insert_one({'user_id': 'owner', 'id': 'driver', 'name': 'موصل تجريبي', 'status': 'active'})
    state = await db[STATES].find_one({'_id': 'owner'})
    state['openings']['driver-opening'] = {'id': 'driver-opening', 'party_type': 'store_driver',
        'party_id': 'driver', 'currency': 'SAR', 'name': 'موصل تجريبي', 'amount': '1000.00', 'direction': 'for_party'}
    state['engine'].update(as_of='2026-11-30T12:00:00+00:00', obligations={'fee': {'id': 'fee', 'kind': 'shipping',
        'party_type': 'store_driver', 'party_id': 'driver', 'currency': 'SAR', 'confirmed': '20.00', 'expected': '0.00',
        'direction': 'payable', 'business_date': '2026-11-02', 'order_number': 'ONE'}})
    await db[STATES].replace_one({'_id': 'owner'}, state)
    await db.store_delivery_assignments.insert_one({'id': 'native-delivery', 'user_id': 'owner', 'driver_id': 'driver',
        'active': True, 'status': 'delivered', 'order_id': 'unbooked', 'order_number': 'UNBOOKED',
        'delivered_at': '2026-11-03T12:00:00+00:00', 'delivery_fee_snapshot': 25})
    return state


def test_http_pdf_is_private_read_only_and_matches_the_authorized_period_statement():
    import fitz
    from .test_operational_balance_workspace import BASE, run
    from operational_balance_store import STATES
    async def scenario(db, client):
        original = await pdf_http_state(db)
        params = {'date_from': '2026-11-01', 'date_to': '2026-11-30'}
        statement = await client.get(BASE + '/statements/store_driver/driver', params=params)
        assert statement.status_code == 200, statement.text
        assert statement.json()['closing_balance'] == '1020.00'
        response = await client.get(BASE + '/statements/store_driver/driver/pdf', params=params)
        assert response.status_code == 200, response.text[:300]
        assert response.headers['content-type'] == 'application/pdf'
        assert response.headers['cache-control'] == 'private, no-store'
        assert response.content.startswith(b'%PDF-') and len(fitz.open(stream=response.content, filetype='pdf')) == 2
        assert await db[STATES].find_one({'_id': 'owner'}) == original
        assert (await client.get(BASE + '/statements/store_driver/foreign/pdf', params=params)).status_code == 404
        invalid = await client.get(BASE + '/statements/store_driver/driver/pdf', params={**params, 'date_from': '2026-10-01'})
        assert invalid.status_code == 422
    run(scenario)


@pytest.mark.parametrize('scope,allow_report,allow_print,status', [('all', True, True, 200),
    ('all', True, False, 403), ('all', False, True, 403), ('own', True, True, 403)])
def test_full_pdf_requires_complete_explicit_report_and_print_grants(scope, allow_report, allow_print, status):
    from .test_operational_balance_workspace import BASE, run, grant, resource
    async def scenario(db, client):
        await pdf_http_state(db)
        await grant(db, operations=[], resources=[{**resource('store_driver', 'driver', movements=scope, balance=True),
            'report': allow_report, 'print': allow_print}])
        response = await client.get(BASE + '/statements/store_driver/driver/pdf', headers={'x-test-user': 'staff'},
                                    params={'date_from': '2026-11-01', 'date_to': '2026-11-30'})
        assert response.status_code == status, response.text[:300]
    run(scenario)


def test_print_revocation_during_pdf_render_cannot_return_the_file(monkeypatch):
    from .test_operational_balance_workspace import BASE, run, grant, resource
    import operational_balance_workspace as workspace
    async def scenario(db, client):
        await pdf_http_state(db)
        access = {**resource('store_driver', 'driver', movements='all', balance=True), 'report': True, 'print': True}
        await grant(db, operations=[], resources=[access])
        original = workspace.prepare_in_thread
        async def revoke(function, *args, **kwargs):
            result = await original(function, *args, **kwargs)
            if function.__name__ == 'render_pdf':
                await grant(db, operations=[], resources=[{**access, 'print': False}], version=2)
            return result
        monkeypatch.setattr(workspace, 'prepare_in_thread', revoke)
        response = await client.get(BASE + '/statements/store_driver/driver/pdf', headers={'x-test-user': 'staff'},
                                    params={'date_from': '2026-11-01', 'date_to': '2026-11-30'})
        assert response.status_code in {403, 409} and not response.content.startswith(b'%PDF-')
    run(scenario)
