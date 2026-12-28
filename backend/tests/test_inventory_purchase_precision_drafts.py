"""Synthetic, isolated purchase invoices. No provider calls or production writes."""
import asyncio
from decimal import Decimal

import httpx
import pytest
from fastapi import FastAPI, Header, HTTPException

from operational_balance_inventory import preview_purchase, save_purchase
from operational_balance_routes import InventoryPurchase, make_operational_balance_router
from operational_balance_store import read, OPERATION_CLAIMS
from operational_inventory_purchase_receipts import receipt_cost_lots, RECEIPTS
from test_operational_inventory_alibaba_purchase import setup, command, OWNER
from test_operational_balance_integration import NOW


def body(**changes):
    result = command()
    result['lines'] = [{**result['lines'][0], 'quantity': 150, 'unit_price': '5.123456', 'tax': '0'}]
    result['landed_costs'] = {'shipping': '100.00', 'discount': '4.35', 'payment_fee': '20.00'}
    result.update(changes)
    return result


def payload(data):
    return InventoryPurchase.model_validate(data).model_dump(exclude_none=True)


def test_sar_150_units_round_only_line_and_exact_receipt_lots():
    async def run():
        db = await setup()
        before = await read(db, OWNER)
        invoice = await preview_purchase(db, OWNER, OWNER, payload(body()), clock=NOW)
        assert invoice['merchandise_net'] == '768.52'
        assert invoice['gross'] == invoice['net'] == '884.17'
        assert invoice['lines'][0]['unit_price'] == '5.123456'
        line = {**invoice['lines'][0], 'received_quantity': 0}
        lots = receipt_cost_lots(line, 150)
        assert sum(n for n, _ in lots) == 150
        assert sum(n * Decimal(cost) for n, cost in lots) == Decimal('884.17')
        assert await read(db, OWNER) == before
        assert await db[OPERATION_CLAIMS].count_documents({}) == 0
    asyncio.run(run())


def test_exact_line_total_and_actual_usd_rate():
    async def run():
        db = await setup()
        data = body(invoice_currency='USD', exchange_rate='3.770000',
                    landed_costs={'shipping':'30.00','discount':'1.99','payment_fee':'3.00'})
        line = data['lines'][0]
        line.pop('unit_price')
        line['line_total'] = '203.516000'
        invoice = await preview_purchase(db, OWNER, OWNER, payload(data), clock=NOW)
        assert invoice['invoice_currency'] == 'USD'
        assert Decimal(invoice['exchange_rate']) == Decimal('3.77')
        assert invoice['currency'] == 'SAR'
        assert invoice['lines'][0]['price_basis'] == 'line_total'
        assert Decimal(invoice['lines'][0]['source_line_total']) == Decimal('203.516000')
        assert invoice['merchandise_net'] == '767.26'
        assert invoice['gross'] == '884.17'
    asyncio.run(run())


def test_reject_both_missing_rate_and_precision_overflow():
    async def run():
        db = await setup()
        for extra, line_changes in [({}, {'line_total':'768.52'}), ({'invoice_currency':'USD'}, {}),
                                    ({}, {'unit_price':'5.1234567'}), ({'invoice_currency':'USD','exchange_rate':'0'}, {})]:
            data=body(**extra)
            data['lines'][0].update(line_changes)
            with pytest.raises(HTTPException):
                await preview_purchase(db, OWNER, OWNER, payload(data), clock=NOW)
    asyncio.run(run())


def test_draft_http_isolated_reopen_revision_and_separate_approval():
    from operational_inventory_purchase_drafts import DRAFTS
    async def run():
        db = await setup()
        await db.users.insert_many([{'id':'other','role':'owner'},
                                    {'id':'viewer','role':'employee','created_by':OWNER,
                                     'operational_balance_permissions':['view']}])
        app = FastAPI()
        async def principal(x_user: str=Header(default=OWNER)):
            return {'id':x_user}
        app.include_router(make_operational_balance_router(db,principal))
        before = await read(db, OWNER)
        draft = {'draft_id':'synthetic-draft-150','expected_revision':0,'invoice':body()}
        path = '/operational-balances/inventory-purchase-drafts'
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://isolated') as client:
            result = await client.post(path,json=draft)
            assert result.status_code == 200, result.text
            saved = result.json()
            assert saved['revision']==1 and saved['status']=='draft'
            assert saved['preview']['gross']=='884.17' and 'obligation_id' not in saved['preview']
            assert saved['financial_effect']=='none' and not saved['physical_receipt_recorded']
            assert await read(db, OWNER)==before
            assert await db[OPERATION_CLAIMS].count_documents({})==0
            assert await db[RECEIPTS].count_documents({})==0
            assert await db.accounting_general_ledger_v2.count_documents({})==0
            assert (await db.warehouse_locations.find_one({'id':'shelf'}))['occupancy'] is None
            assert (await client.get(path)).json()['items'][0]['gross']=='884.17'
            assert (await client.get(path+'/'+draft['draft_id'])).json()==saved
            assert (await client.get(path,headers={'x-user':'other'})).json()['items']==[]
            assert (await client.get(path+'/'+draft['draft_id'],headers={'x-user':'other'})).status_code==404
            assert (await client.post(path,json=draft,headers={'x-user':'viewer'})).status_code==403
            assert (await client.post(path,json=draft)).json()==saved
            changed={**draft,'invoice':{**draft['invoice'],'note':'Changed'}}
            assert (await client.post(path,json=changed)).status_code==409
            changed['expected_revision']=1
            second=await client.post(path,json=changed)
            assert second.status_code==200 and second.json()['revision']==2
            assert await db[DRAFTS].count_documents({})==1
            assert await read(db, OWNER)==before
            # Isolated approval is deliberately separate from draft save.
            posted=await save_purchase(db,OWNER,OWNER,payload(changed['invoice']),clock=NOW)
            assert posted['gross']=='884.17'
            assert (await client.get(path+'/'+draft['draft_id'])).json()['status']=='registered'
            assert (await client.get(path)).json()['items'][0]['status']=='registered'
            assert await db[RECEIPTS].count_documents({})==0
            assert not (await read(db, OWNER))['movements']
    asyncio.run(run())


def test_no_extra_costs_and_half_up_rounding():
    async def run():
        db = await setup()
        invoice = await preview_purchase(db, OWNER, OWNER, payload(body(landed_costs=None)), clock=NOW)
        assert invoice['gross'] == '768.52'
        line = {**invoice['lines'][0], 'received_quantity': 0}
        assert sum(n * Decimal(cost) for n, cost in receipt_cost_lots(line, 150)) == Decimal('768.52')
        data = body(landed_costs=None)
        data['lines'][0].update(quantity=1, unit_price='1.005000')
        invoice = await preview_purchase(db, OWNER, OWNER, payload(data), clock=NOW)
        assert invoice['gross'] == '1.01'
    asyncio.run(run())
