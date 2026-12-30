"""Return one unit group from a specific standalone purchase lot. No finance here."""
from copy import deepcopy
from datetime import date
from decimal import Decimal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from inventory_write_gate import admitted
from operational_atomic import operational_owner
from operational_balance_inventory import purchase_view
from operational_balance_service import active_gate
from operational_balance_sources import instant
from operational_balance_store import digest, fail, now, STATES
from operational_inventory_identity import line_identity
import operational_inventory_purchase_receipts as purchases
import operational_opening_inventory as stock
from standalone_inventory_warehouse import allows_standalone_entry

EVENTS = 'warehouse_location_events'
RETURN = 'standalone_inventory_purchase_return'
WRITER = 'mezan_operational'
HASH = r'^[a-f0-9]{64}$'


class ReturnRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    request_id: str = Field(min_length=8, max_length=160)
    expected_session_scope: str = Field(pattern=HASH)
    return_date: str = Field(min_length=10, max_length=10)
    reference: str = Field(min_length=1, max_length=160)
    line_id: str = Field(pattern=HASH)
    proof_id: str | None = Field(default=None, pattern=HASH)
    location_id: str = Field(min_length=1, max_length=200)
    quantity: int = Field(gt=0, le=100000, strict=True)


class ReturnApproval(ReturnRequest):
    preview_hash: str = Field(pattern=HASH)


def check(condition, code='evidence'):
    if not condition:
        fail('purchase_return_' + code, 'تعذرت مطابقة المرتجع مع الاستلام الأصلي أو الرصيد المتبقي', 409)


def event_valid(row):
    fields = {'_id','id','user_id','event_type','source_type','invoice_id','supplier_id',
        'receipt_id','invoice_line_id','source_line_id','proof_id','location_id','warehouse_id',
        'quantity','original_quantity','unit','reference','return_date','amounts','request_hash',
        'preview_hash','recorded_by','occurred_at','financial_effect','financial_writer','currency'}
    return (set(row) == fields and row['event_type'] == RETURN and row['source_type'] == purchases.SOURCE
        and row['user_id'] == row['recorded_by'] and row['_id'] == row['id']
        and row['financial_writer'] == WRITER and row['financial_effect'] == 'none'
        and row['currency'] == 'SAR' and type(row['quantity']) is int and type(row['original_quantity']) is int
        and 0 < row['quantity'] <= row['original_quantity'] and isinstance(row['source_line_id'],str)
        and row['source_line_id'].isdigit() and len(row['source_line_id']) <= 3
        and row['proof_id'] == digest([purchases.SOURCE,row['user_id'],row['receipt_id'],int(row['source_line_id'])])
        and isinstance(row['amounts'],dict) and set(row['amounts']) == {'net','tax','gross'})


async def events(db, owner, invoice_ids):
    if not invoice_ids:
        return []
    rows = await db[EVENTS].find({'user_id': owner, 'event_type': RETURN,
        'invoice_id': {'$in': list(invoice_ids)}}).limit(20001).to_list(20001)
    check(len(rows) <= 20000 and all(event_valid(r) for r in rows))
    return rows


def receipt_line(owner, batch, index, line):
    proof = digest([purchases.SOURCE,owner,batch['id'],index])
    return dict(invoice_id=batch['invoice_id'], receipt_id=batch['id'], invoice_line_id=line['invoice_line_id'],
        proof_id=proof, source_line_id=str(index), original_quantity=line['quantity'], unit=line['unit'],
        warehouse_id=line['warehouse_id'], location_id=line['location_id'])


def public(event):
    return {key:value for key,value in event.items() if key not in ('_id','preview_hash','request_hash','user_id')}


def changed_occupancy(location, event, *, source=purchases.SOURCE):
    occupancy = deepcopy(location['occupancy'])
    items = occupancy['items']
    matches = [x for x in items if x.get('receipt_id') == event['proof_id']]
    check(len(matches) == 1 and matches[0]['source_type'] == source)
    target = matches[0]
    check(target['source_id'] == event['receipt_id'] and target['source_line_id'] == event['source_line_id']
          and target['quantity'] >= event['quantity'] and target['unit'] == event['unit'])
    total = sum(Decimal(str(x['quantity'])) for x in items)
    check(total == Decimal(str(occupancy['total_quantity'])))
    target['quantity'] -= event['quantity']
    if target['quantity'] == 0:
        items.remove(target)
    occupancy['total_quantity'] = stock.stored_quantity(total - event['quantity'])
    return {'$set':{'occupancy':occupancy, 'state':'occupied' if items else 'empty',
                    'updated_at':event['occurred_at']}}


async def validate_release(db, owner, query, update):
    # Accept only the exact decrement proven by the immutable return in this transaction.
    if set(query) != {'id','user_id','occupancy'} or query['user_id'] != owner:
        return False
    loc = await db[stock.LOCATIONS].find_one(query)
    if not loc or loc.get('state') != 'occupied' or 'cabinet_archive' in loc:
        return False
    matches = await db[EVENTS].find({'user_id':owner, 'event_type':RETURN, 'location_id':loc['id'],
        'occurred_at':update['$set'].get('updated_at')}).limit(2).to_list(2)
    if not matches:
        from operational_opening_supplier_exit import validate_decrement
        return await validate_decrement(db, owner, loc, update)
    if len(matches) != 1 or not event_valid(matches[0]):
        return False
    event = matches[0]
    proof = await db[stock.RECEIPTS].find_one({'_id':event['proof_id'],'user_id':owner})
    rows = await events(db, owner, [event['invoice_id']])
    spent = sum(r['quantity'] for r in rows if r['proof_id'] == event['proof_id'])
    current = sum(i['quantity'] for i in loc['occupancy']['items'] if i['receipt_id'] == event['proof_id'])
    return (proof and proof['location_id'] == loc['id'] and proof['warehouse_id'] == loc['warehouse_id']
            and proof['quantity'] - spent == current - event['quantity'] and update == changed_occupancy(loc,event))


async def origin(db, owner, row, batch, line):
    pid = row['proof_id']
    proof = await db[stock.RECEIPTS].find_one({'user_id':owner,'_id':pid,'id':pid})
    check(proof and stock.validate_insert(stock.RECEIPTS,proof,source=purchases.SOURCE)
        and proof['source_id'] == batch['id'] and proof['source_line_id'] == row['source_line_id']
        and proof['inventory_identity'] == line['inventory_identity']
        and proof['operational_unit_cost'] == line['unit_cost'] and proof['operational_total_cost'] == line['total_cost']
        and proof['quantity'] == row['original_quantity'] and proof['currency'] == 'SAR'
        and proof['warehouse_id'] == row['warehouse_id'] and proof['location_id'] == row['location_id']
        and proof['recorded_by'] == owner and proof['created_at'] == batch['recorded_at'])
    check(await db[EVENTS].find_one({'_id':pid,'id':pid,'user_id':owner,'event_type':purchases.SOURCE,
        'receipt_id':pid,'quantity':row['original_quantity'],'recorded_by':owner,'occurred_at':batch['recorded_at']}))
    return proof


async def compile_exit(db, owner, invoice_id, receipt_id, request):
    from operational_supplier_adjustments import return_values
    state, invoice = await purchases.find_invoice(db,owner,invoice_id)
    await active_gate(db,owner,state)
    batches = await purchases.records(db,owner,[invoice_id])
    history = await events(db,owner,[invoice_id])
    view = purchases.decorate(purchase_view(state,invoice), batches, history)
    check(invoice['currency'] == 'SAR' and not any(not r['credit_id'] for r in view['return_history']),
          'pending_credit')
    matches = [(batch,i,l) for batch in batches if batch['id'] == receipt_id
               for i,l in enumerate(batch['result']['lines']) if l['invoice_line_id'] == request['line_id']]
    # Before landed-cost allocation, a batch had at most one lot per invoice line.
    # Older callers can omit the proof only while that binding stays unambiguous.
    if request.get('proof_id') is not None:
        matches = [(b,i,l) for b,i,l in matches
                   if receipt_line(owner,b,i,l)['proof_id'] == request['proof_id']]
    check(len(matches) == 1,'original_line')
    batch,index,line = matches[0]
    binding = receipt_line(owner,batch,index,line)
    check(binding['location_id'] == request['location_id'],'location')
    try:
        day = date.fromisoformat(request['return_date'])
        check(day >= date.fromisoformat(batch['receipt_date']) and
              day <= instant(now()).astimezone(ZoneInfo('Asia/Riyadh')).date(),'date')
    except ValueError:
        check(False,'date')
    original = next(l for l in view['lines'] if l['line_id'] == request['line_id'])
    # Cost may differ from the supplier price by freight, fees, discount and
    # one cent of residual allocation. The immutable receipt proves the exact lot.
    if 'landed_cost_allocation' in original:
        expected = purchases.receipt_cost_lots(dict(original, received_quantity=0),original['quantity'])
        check(any(line['unit_cost'] == cost and line['quantity'] <= count for count,cost in expected)
              and line.get('proof_id') == binding['proof_id'] and line.get('source_line_id') == str(index),'cost')
    else:
        check(line['unit_cost'] == original['unit_price'],'cost')
    check(line['item_id'] == original['item_id']
          and line['kind'] == original['kind'] and binding['original_quantity'] <= original['quantity'])
    check(original['net_received_quantity'] <= original['remaining_quantity'], 'unmatched_prior_credit')
    proof = await origin(db,owner,binding,batch,line)
    check(not any(e['reference'] == request['reference'] for e in history),'duplicate')
    spent = sum(e['quantity'] for e in history if e['proof_id'] == proof['id'])
    remaining = proof['quantity'] - spent
    q = request['quantity']
    check(q <= remaining and q <= original['remaining_quantity'],'quantity')
    locs = await db[stock.LOCATIONS].find({'user_id':owner,'id':line['location_id']}).limit(2).to_list(2)
    check(len(locs) == 1 and locs[0].get('state') == 'occupied' and 'cabinet_archive' not in locs[0]
          and locs[0]['warehouse_id'] == line['warehouse_id'],'location')
    loc = locs[0]
    check(allows_standalone_entry(await db['warehouse_locations_warehouses'].find_one({
        'user_id':owner,'id':loc['warehouse_id']})), 'warehouse')
    items = [x for x in loc['occupancy']['items'] if x.get('receipt_id') == proof['id']]
    check(len(items) == 1 and items[0]['quantity'] == remaining and items[0]['lot_id'] == proof['id']
          and items[0].get('condition') == 'good'
          and stock.projected_evidence(loc,dict(items[0],quantity=proof['quantity']),[proof]), 'balance')
    for name, condition in [('mezan_inventory_reservations_v2',{'status':'active'}),
                            ('mezan_component_consumption_units_v1',{'state':'reserved'})]:
        check(not await db[name].find_one({'user_id':owner, **condition, '$or':[
            {'allocations.location_id':loc['id']},{'allocations.lot_id':proof['id']},
            {'allocations.inventory_row_key':'receipt:'+proof['id']}]}),'reserved')
    amounts = return_values(original,q)
    check(all(Decimal('0') <= Decimal(value) <= Decimal(original['remaining_'+key])
              for key,value in amounts.items()) and Decimal(amounts['gross']) > 0, 'credit_values')
    result = dict(**binding, supplier_id=invoice['supplier_id'], reference=request['reference'],
        quantity=q, return_date=request['return_date'], amounts=amounts, currency='SAR',
        event_type=RETURN, source_type=purchases.SOURCE, financial_effect='none', financial_writer=WRITER)
    result['preview_hash'] = digest([RETURN,owner,request,result,batch['request_hash'],proof,loc['occupancy'],spent])
    return result,loc,state['revision']


async def execute(db,user,invoice_id,receipt_id,request,*,save):
    actor = await stock.owner_actor(db,user)
    owner = actor['id']
    request = (ReturnApproval if save else ReturnRequest).model_validate(request).model_dump()
    expected = request.pop('preview_hash',None)
    if request.get('proof_id') is None:
        request.pop('proof_id',None)
    check(request['expected_session_scope'] == digest([owner,owner]),'scope')
    eid = digest([RETURN,owner,request['request_id']])
    fingerprint = digest([invoice_id,receipt_id,request])
    if not save:
        result,_,_ = await compile_exit(db,owner,invoice_id,receipt_id,request)
        return result

    async def commit(scoped):
        await stock.owner_actor(scoped,user,owner)
        prior = await scoped[EVENTS].find_one({'user_id':owner,'_id':eid})
        if prior:
            check(event_valid(prior) and prior['request_hash'] == fingerprint
                  and prior['preview_hash'] == expected,'conflict')
            return public(prior)
        result,loc,revision = await compile_exit(scoped,owner,invoice_id,receipt_id,request)
        check(result['preview_hash'] == expected,'stale')
        return await persist_exit(scoped, owner, result, loc, revision, eid, fingerprint)
    return await admitted(db,owner,RETURN,lambda:operational_owner(db,owner,commit,profile='purchase_receiving'),
                          standalone=True)


async def persist_exit(scoped, owner, result, loc, revision, eid, fingerprint, *, opening=False):
    fence = await scoped[STATES].update_one({'_id':owner,'owner_id':owner,'revision':revision},
                                           {'$inc':{'revision':1}})
    check(fence.matched_count == 1,'stale')
    event = dict(result,_id=eid,id=eid,user_id=owner,recorded_by=owner,occurred_at=now(),request_hash=fingerprint)
    if opening:
        event['event_hash'] = digest(event)
    await scoped[EVENTS].insert_one(event)
    changed = await scoped[stock.LOCATIONS].update_one({'user_id':owner,'id':loc['id'],'occupancy':loc['occupancy']},
                                                       changed_occupancy(loc,event,source=event['source_type'] if opening else purchases.SOURCE))
    check(changed.matched_count == 1,'stale')
    return public(event)


async def residual_evidence(db, owner, locations, evidence):
    """Adjust only the in-memory read projection when original proof and exits agree."""
    import operational_opening_supplier_exit as opening
    sources = {purchases.SOURCE}
    types = [RETURN]
    if opening.ENABLED:
        sources.update((stock.SOURCE, opening.entry.SOURCE))
        types.append(opening.EVENT)
    candidates = {}
    for loc in locations.values():
        occupancy = loc.get('occupancy')
        if not isinstance(occupancy,dict) or not isinstance(occupancy.get('items'), list):
            continue
        for item in occupancy['items']:
            if not isinstance(item,dict) or item.get('source_type') not in sources:
                continue
            pid = item.get('receipt_id')
            key = (str(loc['id']),str(pid))
            rows = evidence.get(key,[])
            if len(rows) == 1 and rows[0].get('quantity') != item.get('quantity') and isinstance(pid,str):
                candidates[pid] = (key,loc,item,rows[0])
    ids = list(candidates)
    for pos in range(0,len(ids),500):
        rows = await db[EVENTS].find({'user_id':owner,'event_type':{'$in':types},
            'proof_id':{'$in':ids[pos:pos+500]}}).limit(20001).to_list(20001)
        check(len(rows)<=20000)
        totals = {}
        for event in rows:
            pid = event['proof_id']
            key,loc,item,proof = candidates[pid]
            if item['source_type'] == purchases.SOURCE:
                check(event_valid(event))
            else:
                check(opening.valid(event) and event['proof_hash'] == digest(proof))
            check(event['receipt_id']==proof['source_id'] and event['source_line_id']==proof['source_line_id']
                  and event['warehouse_id']==loc['warehouse_id'] and event['location_id']==loc['id']
                  and event['original_quantity']==proof['quantity'])
            totals[pid] = totals.get(pid,0)+event['quantity']
        for pid,qty in totals.items():
            key,loc,item,proof = candidates[pid]
            if (item.get('quantity') == proof['quantity']-qty and item['quantity']>0
                    and stock.projected_evidence(loc,dict(item,quantity=proof['quantity']),[proof])):
                cost = stock.money(proof['operational_unit_cost'])
                evidence[key] = [dict(proof,quantity=item['quantity'],
                                      operational_total_cost=stock.line_total(cost,item['quantity']))]
