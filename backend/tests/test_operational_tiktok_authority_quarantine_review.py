"""Synthetic only: no production reads, posts, or financial oracle changes."""
from datetime import datetime, timezone
from hashlib import sha256
import json

import pytest

from operational_balance_sources import _advertising, _tiktok_conflicted_binding_indexes
from integrations_control_center.ad_daily_close_proof import close_proof


def binding(identity, advertiser, integration, **extra):
    return {'_id': identity, 'platform': 'tiktok', 'integration_account_id': integration,
            'platform_account_id': advertiser, 'funding_mode': 'prepaid',
            'confirmed_by': 'synthetic-owner', 'confirmed_at': '2026-11-01T00:00:00Z',
            'status': 'active', **extra}


def account(advertiser, integration):
    return {'mezan_integration_account_id': integration, 'provider': 'tiktok_ads',
            'external_account_id': advertiser, 'connection_status': 'connected',
            'currency': 'SAR', 'timezone': 'Asia/Riyadh'}


def fact(advertiser, identity, amount, **extra):
    observed = '2026-11-25T04:00:00+00:00'
    proof = close_proof(account_id=advertiser, business_date='2026-11-24',
                        timezone='Asia/Riyadh', currency='SAR', spend=amount,
                        provider_row_count=1, complete_response=True,
                        explicit_spend_present=True, identity_proven=True,
                        source_mode='daily_api', observed_at=observed)
    return {'_id': identity, 'provider': 'tiktok_ads', 'ad_account_id': advertiser,
            'date': '2026-11-24', 'spend_native': amount, 'currency_native': 'SAR',
            'spend_sar': amount, 'source_mode': 'daily_api',
            'observed_at': observed, 'account_timezone': 'Asia/Riyadh',
            'source_close_proof': proof, **extra}


def project(bindings, accounts, facts):
    data = {'mz2_ad_account_bindings_v2': bindings, 'mezan_integration_accounts_v2': accounts,
            'mezan_tiktok_performance_daily_v2': facts}
    out = {'issues': [], 'ad_snapshots': [], 'ad_balance_sar_basis': {}}
    _advertising(data, out, datetime(2026, 11, 1, tzinfo=timezone.utc),
                 datetime(2026, 11, 26, tzinfo=timezone.utc))
    return out


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('reconnect', [False, True])
def test_duplicate_authority_does_not_emit_new_obligations(reverse, reconnect):
    bindings = [binding('b1', 'a1', 'i1'),
                binding('b2', 'a1', 'i2' if reconnect else 'i1'),
                binding('b3', 'a2', 'i3')]
    accounts = [account('a1', 'i1'), account('a2', 'i3')]
    if reconnect:
        accounts.append(account('a1', 'i2'))
    if reverse:
        bindings.reverse()
    out = project(bindings, accounts, [fact('a1', 'f1', '100'), fact('a2', 'f2', '50')])
    assert [(row['account_id'], row['sar_amount'], row['closed'])
            for row in out['ad_snapshots']] == [('b3', '50', True)]
    assert {row['source_id'] for row in out['issues']
            if row['code'] == 'tiktok_ad_binding_authority_conflict'} == {'b1', 'b2'}


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('alias', [False, True])
def test_duplicate_source_day_is_unknown_not_zero_or_first_row(reverse, alias):
    facts = [fact('a1', 'f1', '100'),
             fact('a1', 'f2', '120', date='20261124' if alias else '2026-11-24'),
             fact('a2', 'f3', '50')]
    if reverse:
        facts.reverse()
    out = project([binding('b1', 'a1', 'i1'), binding('b2', 'a2', 'i2')],
                  [account('a1', 'i1'), account('a2', 'i2')], facts)
    assert [(row['account_id'], row['sar_amount']) for row in out['ad_snapshots']] == [('b2', '50')]
    assert {row['source_id'] for row in out['issues']
            if row['code'] == 'tiktok_ad_daily_source_ambiguous'} == {'f1', 'f2'}


def test_distinct_accounts_and_inactive_binding_remain_independent():
    out = project([binding('b1', 'a1', 'i1'), binding('old', 'a1', 'i0', status='inactive'),
                   binding('b2', 'a2', 'i2')],
                  [account('a1', 'i1'), account('a2', 'i2')],
                  [fact('a1', 'f1', '100'), fact('a2', 'f2', '50')])
    assert [(row['account_id'], row['sar_amount'], row['closed'])
            for row in out['ad_snapshots']] == [('b1', '100', True), ('b2', '50', True)]
    assert not out['issues']


def test_binding_id_and_integration_collisions_do_not_alias_two_advertisers():
    assert _tiktok_conflicted_binding_indexes([
        binding('same', 'a1', 'i1'), binding('same', 'a2', 'i2'),
        binding('b3', 'a3', 'i3'), binding('b4', 'a4', 'i3'),
        binding('b5', 'a5', 'i5'), binding('other', 'a5', 'i5', platform='meta'),
    ]) == {0, 1, 2, 3}


@pytest.mark.parametrize('change', ['row_count', 'source_mode', 'version', 'non_dict'])
def test_invalid_canonical_proof_cannot_close_a_tiktok_day(change):
    row = fact('a1', 'f1', '100')
    proof = row['source_close_proof']
    if change == 'non_dict':
        row['source_close_proof'] = ['invalid']
    else:
        if change == 'row_count':
            proof['provider_row_count'] = 0
        elif change == 'source_mode':
            proof['source_mode'] = 'different_source'
        elif change == 'version':
            proof['version'] = True
        proof['fingerprint'] = sha256(json.dumps(
            {key: value for key, value in proof.items() if key != 'fingerprint'},
            sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    out = project([binding('b1', 'a1', 'i1')], [account('a1', 'i1')], [row])
    assert len(out['ad_snapshots']) == 1
    assert out['ad_snapshots'][0]['closed'] is False
    assert out['ad_snapshots'][0]['complete'] is False
    assert any(issue['code'] == 'ad_daily_close_evidence_incomplete' for issue in out['issues'])

@pytest.mark.parametrize('saved,closed', [
    (0.1, True),
    ('0.10000000000000001', True),
    ('0.1', False),
    (0.10000000000000002, False),
    (0.09999999999999999, False),
])
def test_native_float_roundtrip_agrees_with_reporting_without_changing_ledger_amount(saved, closed):
    from dashboard_tiktok_coverage import _source_proof_matches_row
    from decimal import Decimal

    row = fact('a1', 'f1', '0.10000000000000001', spend_native=saved)
    assert _source_proof_matches_row(row, 'a1', '2026-11-24') is closed
    out = project([binding('b1', 'a1', 'i1')], [account('a1', 'i1')], [row])
    assert len(out['ad_snapshots']) == 1
    snapshot = out['ad_snapshots'][0]
    assert snapshot['closed'] is closed and snapshot['complete'] is closed
    assert Decimal(snapshot['amount']) == Decimal(str(saved))
    assert Decimal(snapshot['sar_amount']) == Decimal(str(saved))
    assert any(i['code'] == 'ad_daily_close_evidence_incomplete' for i in out['issues']) is (not closed)
