import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from integrations.qoyod import manual_header_summary as header
from integrations.qoyod_manual import client, send


def test_comparison_wins_on_read_and_refresh_without_recount():
    proof = {'orders_user_id': 'owner', 'complete': True, 'count': 856}
    saved = {'orders_user_id': 'owner', 'updated_at': '2026-12-21T18:48:00Z',
             'generation': 'g', 'invoice_presence': proof,
             'unsent_meta': {'from_date': '2026-07-01', 'to_date': '2026-12-21',
                             'scan_truncated': False}}
    reader = AsyncMock(return_value={'last_success': saved})
    db = SimpleNamespace(qoyod_full_scans=SimpleNamespace(find_one=reader),
                         qoyod_header_counts=SimpleNamespace(find_one=AsyncMock(
                             return_value={'summary': {'count': 931}})))
    for method in (header.read_manual_summary, header.refresh_manual_summary):
        result = asyncio.run(method(db, tenant='main', owner='owner'))['local_summary']
        assert result['source'] == 'reconciliation_snapshot' and result['count'] == 856
        query, projection = reader.await_args.args
        assert query == {'_id': 'main', 'last_success.orders_user_id': 'owner'}
        assert 'last_success.report' not in projection
    db.qoyod_header_counts.find_one.assert_not_awaited()
    for node, key, bad in [(proof, 'count', True), (proof, 'complete', False),
                           (proof, 'orders_user_id', 'other'),
                           (saved['unsent_meta'], 'scan_truncated', True),
                           (saved['unsent_meta'], 'from_date', '2026-11-01')]:
        old, node[key] = node[key], bad
        assert asyncio.run(header._saved_comparison(db, 'main', 'owner')) is None
        node[key] = old


def test_extended_reference_scan_requires_consistent_total_and_unique_ids():
    async def scan(last, enabled=True):
        api = object.__new__(client.ManualQoyodClient)
        api._request = AsyncMock(side_effect=[
            {'invoices': [{'id': 1, 'reference': 'a'}], 'meta': {'total': 2}}, last])
        return await api._load_complete_invoice_reference_snapshot(prepaid_only=enabled)

    final = {'invoices': [{'id': 2, 'reference': 'b'}], 'meta': {'total': 2}}
    with patch.multiple(client, _INVOICE_SCAN_MAX_PAGES=1, _INVOICE_SCAN_PAGE_SIZE=1,
                        _INVOICE_SCAN_DELAY_SECONDS=0):
        assert set(asyncio.run(scan(final))) == {'a', 'b'}
        for page, enabled in [(final, False), ({'invoices': final['invoices']}, True),
                              ({**final, 'meta': {'total': 3}}, True),
                              ({**final, 'invoices': [{'id': 1}]}, True),
                              ({**final, 'invoices': []}, True)]:
            try:
                asyncio.run(scan(page, enabled))
            except client.ManualQoyodError:
                continue
            raise AssertionError('Unconfirmed absence')


def test_wire_precision_preserves_net_only_in_prepaid_scope():
    line = {'unit_price': 10.004, 'quantity': 5, 'discount': 1,
            'discount_type': 'amount', 'tax_percent': 15}
    def check(count, target):
        payload = {'invoice': {'line_items': [dict(line)]}}
        result = send._preflight_qoyod_invoice_payload(
            payload, salla_total=target, prepaid_products=count)
        return result, payload['invoice']['line_items'][0]

    result, wire = check(1, 56.37)
    assert result['difference'] == 0
    assert wire == {**line, 'unit_price': 10, 'discount': 0.98}
    for count, target in [(0, 56.37), (1, 56.39)]:
        try:
            check(count, target)
        except send.ManualSendRefused as exc:
            assert exc.code == 'qoyod_preflight_total_mismatch'
            continue
        raise AssertionError('Tolerance was widened')
    assert send._exact_product_nets([{**line, 'discount': 0}], 1, 57.52) is None
    assert send._exact_product_nets([{**line, 'quantity': 1}], 1, 10.35) is None


def test_rejected_wire_total_is_visible_and_stays_blocked():
    from integrations.qoyod_manual import diagnose
    canon = {'items': [{'sku': 'example'}], 'total_amount': 100}
    db = SimpleNamespace(
        integration_inbox=SimpleNamespace(find_one=AsyncMock(return_value={'canonical_payload': canon})),
        qoyod_settings=SimpleNamespace(find_one=AsyncMock(return_value={})))
    rejection = send.ManualSendRefused('qoyod_preflight_total_mismatch', 'blocked', {
        'qoyod_predicted_total': 99.98, 'salla_total': 100, 'difference': -0.02,
        'qoyod_write_performed': False})
    with patch.multiple(diagnose, get_order_payment_facts=AsyncMock(return_value={}),
                        _overlay_order_engine_facts=lambda *args: canon,
                        _prepare_sar_invoice_canon_from_inbox=AsyncMock(return_value=canon),
                        _salla_order_created_date=lambda row: None, _assert_sar_currency=lambda x: None,
                        _normalized_recovery_items=lambda items: items,
                        _build_invoice_payload=lambda **kw: ({}, 100, {'expected_qoyod_total': 100})), \
            patch.object(diagnose, '_preflight_qoyod_invoice_payload', side_effect=rejection):
        result = asyncio.run(diagnose.diagnose_totals(db, user_id='main', order_number='example'))
    assert result['diagnosis_status'] == 'blocked' and result['read_only']
    assert result['difference'] == -0.02 and not result['within_tolerance']
    assert result['breakdown']['expected_qoyod_total'] == 99.98


def test_same_day_unknown_is_visible_but_not_confirmed_absent():
    proof = {'orders_user_id': 'owner', 'complete': True, 'count': 865,
             'verification_required': 1}
    saved = {'orders_user_id': 'owner', 'updated_at': '2026-12-21T20:41:11Z',
             'generation': 'g', 'invoice_presence': proof,
             'report': {'counts': {'يحتاج إرسال Plan B': 866}},
             'unsent_meta': {'from_date': '2026-07-01', 'to_date': '2026-12-21',
                             'scan_truncated': False}}
    read = AsyncMock(return_value={'last_success': saved})
    db = SimpleNamespace(qoyod_full_scans=SimpleNamespace(find_one=read))
    for method in (header.read_manual_summary, header.refresh_manual_summary):
        result = asyncio.run(method(db, tenant='main', owner='owner'))['local_summary']
        assert result['count'] == 866
        assert result['confirmed_absent'] == 865 and result['verification_required'] == 1
        assert 'last_success.report.counts.يحتاج إرسال Plan B' in read.await_args.args[1]
    proof['count'] = 864
    result = asyncio.run(header._saved_comparison(db, 'main', 'owner'))
    assert result['count'] == 866 and result['breakdown_unavailable']
    assert 'confirmed_absent' not in result
    proof['verification_required'] = True
    assert asyncio.run(header._saved_comparison(db, 'main', 'owner')) is None
