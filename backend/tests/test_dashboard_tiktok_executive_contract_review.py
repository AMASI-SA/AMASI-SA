"""Independent acceptance of unknown TikTok portfolio spend (no DB/network)."""
import ast
from copy import deepcopy
import hashlib
from pathlib import Path
import subprocess
import types
import unittest

from dashboard_tiktok_coverage import verified_tiktok_reporting_rows
from dashboard_v2_ads_executive import (
    build_salla_ads_executive_breakdown,
    build_salla_ads_executive_breakdown_cooperative,
)


ROOT = Path(__file__).resolve().parents[2]
APPROVED_PRODUCTION = '12ef59c513eab74c0efdb2aafb6a456171ad392b'
FIRST_DAY, LAST_DAY = '2026-11-26', '2026-11-27'
ACCOUNT_IDS = ['synthetic-a', 'synthetic-b']
SALLA_ORDERS = [
    {'order_number': 'synthetic-tiktok-1', 'source': 'tiktok',
     'currency': 'SAR', 'total_amount': 300.0},
    {'order_number': 'synthetic-tiktok-2', 'source': 'tiktok',
     'currency': 'SAR', 'total_amount': 200.0},
]


def fact(account, day, amount, orders):
    from integrations_control_center.ad_daily_close_proof import close_proof

    return {
        'ad_account_id': account, 'date': day,
        'spend_native': amount, 'spend_sar': amount,
        'currency_native': 'SAR', 'account_timezone': 'Asia/Riyadh',
        'orders': orders,
        'source_mode': 'tiktok_marketing_reporting_v2', 'observed_at': day + 'T12:00:00+03:00',
        'source_close_proof': close_proof(
            account_id=account, business_date=day, timezone='Asia/Riyadh', currency='SAR',
            spend=amount, provider_row_count=1, complete_response=True,
            explicit_spend_present=True, identity_proven=True,
            source_mode='tiktok_marketing_reporting_v2', observed_at=day + 'T12:00:00+03:00',
        ),
    }


def executive_input(known_subtotal, coverage_complete, platform_orders=10):
    # The production reader intentionally retains this compatibility subtotal.
    # The executive consumer must use the independent coverage flag before
    # treating it as full portfolio spend. An incomplete flag also overrides
    # a stale amount_complete=True from a prior consumer payload.
    return {
        'breakdown': {
            'snapchat': 0.0, 'tiktok': known_subtotal,
            'meta': 0.0, 'google_transitional': 0.0,
        },
        'providers': {
            'tiktok': {
                'coverage_complete': coverage_complete,
                'amount_complete': True, 'orders': platform_orders,
                'data_state': 'complete' if coverage_complete else 'incomplete',
            },
        },
    }


class TikTokExecutiveContractReview(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        # Compare with a real immutable deployed source, not a second formula
        # written to agree with the candidate under test.
        source = subprocess.check_output([
            'git', 'show', APPROVED_PRODUCTION + ':backend/dashboard_v2_ads_executive.py',
        ], cwd=ROOT, text=True, encoding='utf8')
        function = next(node for node in ast.parse(source).body
                        if getattr(node, 'name', None) == 'build_salla_ads_executive_breakdown')
        segment = ast.get_source_segment(source, function)
        if hashlib.sha256(segment.encode('utf8')).hexdigest() != (
                'f5cee5a805a89be37057afd1f573b62b7500c884e73f1fa11123dfbcfe1302e3'):
            raise AssertionError('historical executive function no longer matches the original pin')
        cls.historical = types.ModuleType('reviewed_production_executive')
        exec(compile(source, 'reviewed_production_executive', 'exec'), cls.historical.__dict__)

    async def assert_behavior(self, ads, *, expected_spend, expected_cpa, expected_roas):
        orders = deepcopy(SALLA_ORDERS)
        before = deepcopy((orders, ads))
        result = build_salla_ads_executive_breakdown(orders, ads)
        cooperative = await build_salla_ads_executive_breakdown_cooperative(orders, ads)
        self.assertEqual(result, cooperative)
        self.assertEqual((orders, ads), before)
        tiktok = result['providers']['tiktok']
        self.assertEqual(tiktok['spend_sar'], expected_spend)
        self.assertEqual(tiktok['platform_cost_per_order_sar'], expected_cpa)
        self.assertEqual(tiktok['actual_roas'], expected_roas)
        self.assertEqual(tiktok['salla_orders'], 2)
        self.assertEqual(tiktok['salla_sales_sar'], 500.0)
        self.assertEqual(result['total']['spend_sar'], expected_spend)
        self.assertEqual(result['total']['platform_cost_per_order_sar'], expected_cpa)
        self.assertEqual(result['total']['actual_roas'], expected_roas)
        self.assertIs(result['coverage']['spend_amount_complete'], expected_spend is not None)
        self.assertFalse(result['accounting_write_reached'])
        self.assertFalse(result['qoyod_write_reached'])
        historical = self.historical.build_salla_ads_executive_breakdown(orders, ads)
        for provider in ('snapchat', 'meta', 'google'):
            self.assertEqual(result['providers'][provider], historical['providers'][provider])
        return result, historical

    async def test_missing_account_day_duplicate_and_unverified_zero_are_unknown(self):
        complete = [
            fact('synthetic-a', FIRST_DAY, 10.0, 1),
            fact('synthetic-b', FIRST_DAY, 20.0, 2),
            fact('synthetic-a', LAST_DAY, 15.0, 3),
            fact('synthetic-b', LAST_DAY, 25.0, 4),
        ]
        unverified = deepcopy(complete)
        unverified[0]['source_close_proof']['complete'] = False
        unconfirmed_zero = [fact(account, day, 0.0, 0)
                            for account in ACCOUNT_IDS for day in (FIRST_DAY, LAST_DAY)]
        unconfirmed_zero[0]['source_close_proof']['zero_confirmed'] = False
        cases = [
            ('missing_all', [], 0.0, 0),
            ('missing_account', [complete[0], complete[2]], 25.0, 2),
            ('missing_account_day', complete[:3], 45.0, 3),
            ('duplicate', complete + [complete[0]], 60.0, 3),
            ('unverified_source', unverified, 60.0, 3),
            ('unconfirmed_zero', unconfirmed_zero, 0.0, 3),
        ]
        for label, rows, expected_known, expected_days in cases:
            with self.subTest(case=label):
                coverage, verified = verified_tiktok_reporting_rows(ACCOUNT_IDS, FIRST_DAY, LAST_DAY, rows)
                self.assertFalse(coverage['coverage_complete'])
                self.assertEqual(coverage['expected_account_days'], 4)
                self.assertEqual(coverage['covered_account_days'], expected_days)
                known = sum(row['spend_sar'] for row in verified)
                self.assertEqual(known, expected_known)
                result, historical = await self.assert_behavior(
                    executive_input(known, False),
                    expected_spend=None, expected_cpa=None, expected_roas=None,
                )
                self.assertIsNone(result['providers']['tiktok']['platform_reported_orders'])
                self.assertFalse(result['providers']['tiktok']['amount_complete'])
                self.assertIsNone(result['total']['platform_reported_orders'])
                self.assertFalse(result['coverage']['platform_cpa_denominator_complete'])
                # This assertion witnesses the original defect: the old pinned
                # reducer promoted the incomplete subtotal (including 0).
                self.assertEqual(historical['providers']['tiktok']['spend_sar'], expected_known)

    async def test_complete_positive_and_explicit_zero_preserve_original_results(self):
        cases = [
            ('positive', [10.0, 20.0, 15.0, 25.0], 70.0, 10, 7.0, 7.14),
            ('verified_zero', [0.0, 0.0, 0.0, 0.0], 0.0, 0, None, None),
        ]
        for label, amounts, expected_spend, orders, cpa, roas in cases:
            with self.subTest(case=label):
                rows = [fact(account, day, amount, 0) for (account, day), amount in zip(
                    [('synthetic-a', FIRST_DAY), ('synthetic-b', FIRST_DAY),
                     ('synthetic-a', LAST_DAY), ('synthetic-b', LAST_DAY)], amounts)]
                coverage, verified = verified_tiktok_reporting_rows(ACCOUNT_IDS, FIRST_DAY, LAST_DAY, rows)
                self.assertTrue(coverage['coverage_complete'])
                self.assertEqual(coverage['covered_account_days'], 4)
                self.assertEqual(sum(row['spend_sar'] for row in verified), expected_spend)
                result, historical = await self.assert_behavior(
                    executive_input(expected_spend, True, orders),
                    expected_spend=expected_spend, expected_cpa=cpa, expected_roas=roas,
                )
                self.assertEqual(result, historical)

    async def test_legacy_complete_payload_and_other_provider_unknowns_keep_original_policy(self):
        for unknown_provider in (None, 'snapchat', 'meta', 'google_transitional'):
            with self.subTest(unknown_provider=unknown_provider):
                ads = executive_input(70.0, True)
                del ads['providers']['tiktok']['coverage_complete']
                if unknown_provider:
                    ads['breakdown'][unknown_provider] = None
                result = build_salla_ads_executive_breakdown(SALLA_ORDERS, ads)
                self.assertEqual(result, await build_salla_ads_executive_breakdown_cooperative(SALLA_ORDERS, ads))
                self.assertEqual(result, self.historical.build_salla_ads_executive_breakdown(SALLA_ORDERS, ads))


if __name__ == '__main__':
    unittest.main()
