"""Synthetic only: no production reads, posts, or financial oracle changes."""
from datetime import datetime, timezone
from hashlib import sha256
import json

import pytest

from operational_balance_sources import _advertising, _tiktok_conflicted_binding_indexes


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
    proof = {'version': 1, 'complete': True, 'complete_response': True,
             'explicit_spend_present': True, 'account_id': advertiser,
             'business_date': '2026-11-24', 'timezone': 'Asia/Riyadh', 'currency': 'SAR',
             'spend_native': amount, 'observed_at': observed, 'zero_confirmed': amount == '0'}
    proof['fingerprint'] = sha256(json.dumps(proof, sort_keys=True, ensure_ascii=False,
                                             separators=(',', ':')).encode()).hexdigest()
    return {'_id': identity, 'provider': 'tiktok_ads', 'ad_account_id': advertiser,
            'date': '2026-11-24', 'spend_native': amount, 'currency_native': 'SAR',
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
