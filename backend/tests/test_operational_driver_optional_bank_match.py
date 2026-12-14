"""Receipt approval may rely on the accountant without a statement match."""
from copy import deepcopy

from .test_store_delivery_noncash_review import seed, NOW, run_mock
from .test_operational_driver_review_mongo import run, snapshot
from operational_balance_store import STATES, read
from operational_balance_service import report
from operational_driver_review_store import EVENTS
import operational_driver_payment_review as service


async def remove_statement(db):
    for name in ('mz2_daily_movements', 'mz2_daily_movement_files', 'accounting_source_files'):
        await db[name].delete_many({})


def test_options_offer_explicit_receipt_confirmation_without_statement():
    async def scenario(db):
        assignment, _ = await seed(db, 'bank_transfer')
        await remove_statement(db)
        before = await snapshot(db)
        options = await service.options(db, owner='owner', actor='owner', assignment_id=assignment, clock=NOW)
        assert options['can_approve'] is True
        assert options.get('bank_match_required') is False
        choices = [row for row in options['bank_movements'] if row.get('option_type') == 'receipt_confirmation']
        assert len(choices) == 1
        choice = choices[0]
        assert choice['id'].startswith('receipt-confirmation:')
        assert choice['bank_account_id'] == 'bank' and choice['amount'] == '200.00'
        assert 'دون مطابقة' in choice['reference']
        assert choice.get('movement_date') is None
        assert choice.get('source_namespace') not in {'mz2_daily_movements', 'operational_driver_bank_movements_v1'}
        assert await snapshot(db) == before
    run_mock(scenario)


def test_accountant_can_approve_without_statement_and_replay_exactly_once():
    async def scenario(db):
        assignment, payload = await seed(db, 'bank_transfer')
        await remove_statement(db)
        payload.settlement_reference = None
        before = await read(db, 'owner')
        preserved = deepcopy((before['openings'], before['engine']['obligations']['shipping:order-1']))
        result = await service.review_payment(db, owner='owner', actor='owner', assignment_id=assignment,
                                              payload=payload, clock=NOW)
        assert result['decision'] == 'approved'
        assert await service.review_payment(db, owner='owner', actor='owner', assignment_id=assignment,
                                             payload=payload, clock=NOW) == result
        after = await read(db, 'owner')
        facts = list(after[service.FACTS].values())
        assert len(facts) == 1
        assert facts[0]['bank_movement_id'] is None
        assert facts[0]['bank_reconciliation_status'] == 'unmatched'
        assert facts[0]['approval_basis'] == 'accountant_receipt_confirmation'
        assert len(after['movements']) == 1 and after['movements'][0]['amount'] == '200.00'
        assert (after['openings'], after['engine']['obligations']['shipping:order-1']) == preserved
        assert report(after)['summary']['actual_liquidity'] == '1200.00'
        assert await db[EVENTS].count_documents({'kind': 'decision'}) == 1
        assert await db.mz2_daily_movements.count_documents({}) == 0
        assert await db.general_ledger.count_documents({}) == 0
        assert await db.mz2_shipping_native_events_v2.count_documents({}) == 0
    run(scenario)
