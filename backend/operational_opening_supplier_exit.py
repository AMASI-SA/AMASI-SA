"""Owner-only opening lot exits. No HTTP route or activation in wave one."""
from pydantic import BaseModel, ConfigDict, Field

import operational_opening_inventory as stock
import standalone_inventory_entry as entry
from inventory_write_gate import admitted
from operational_atomic import operational_owner
from operational_balance_service import active_gate, entity
from operational_balance_store import STATES, digest, fail
from operational_inventory_purchase_returns import EVENTS, HASH, check, public, persist_exit
from salla_opening_adoption import amount_matches
from standalone_inventory_warehouse import allows_standalone_entry

EVENT = 'opening_supplier_exit_v1'
ENABLED = False


class Request(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, str_strip_whitespace=True)
    expected_session_scope: str = Field(pattern=HASH)
    request_id: str = Field(min_length=8, max_length=160)
    reference: str = Field(min_length=1, max_length=160)
    proof_id: str = Field(pattern=HASH)
    location_id: str = Field(min_length=1, max_length=200)
    quantity: int = Field(gt=0, le=100000)


class Approval(Request):
    preview_hash: str = Field(pattern=HASH)


async def approved_link(db, owner, proof_id):
    # No authoritative invoice-free supplier/lot approval exists in the current
    # opening schema. Never infer one from a product, a client or an ERP draft.
    return None


FIELDS = frozenset('''_id id event_type source_type source_line_id receipt_id proof_id lot_id proof_hash
    inventory_identity warehouse_id location_id supplier_id approval_id currency operational_unit_cost
    operational_total_cost quantity original_quantity remaining_quantity unit request_id reference
    physical_writer financial_writer financial_effect preview_hash user_id recorded_by occurred_at
    request_hash event_hash'''.split())


def valid(event):
    return (set(event) == FIELDS and event['proof_id'] == event['lot_id']
            and event['currency'] == 'SAR' and event['unit'] == 'piece'
            and type(event['original_quantity']) is int and type(event['remaining_quantity']) is int
            and 0 <= event['remaining_quantity'] < event['original_quantity']
            and event.get('event_type') == EVENT and event.get('source_type') in (stock.SOURCE, entry.SOURCE)
            and event.get('financial_effect') == 'none' and event.get('financial_writer') is None
            and event.get('physical_writer') == 'mezan_operational'
            and event.get('supplier_id') and event.get('approval_id')
            and event.get('user_id') == event.get('recorded_by')
            and event.get('id') == event.get('_id') == digest([EVENT, event['user_id'], event['request_id']])
            and type(event.get('quantity')) is int and 0 < event['quantity'] <= event['original_quantity']
            and event.get('event_hash') == digest({k:v for k,v in event.items() if k != 'event_hash'}))


async def read_exit(db, user, event_id):
    owner = (await stock.owner_actor(db, user))['id']
    event = await db[EVENTS].find_one({'_id':event_id, 'user_id':owner, 'event_type':EVENT})
    check(event and valid(event), 'opening_event')
    return public(event)


async def original(db, owner, proof, link):
    src, pid = proof['source_type'], proof['id']
    index = proof['source_line_id']
    check(isinstance(index, str) and index.isascii() and index.isdigit() and len(index) <= 6)
    pos = int(index)
    if src == stock.SOURCE:
        collection, key, batch = stock.BATCHES, owner, digest([src, owner])
        check(pid == digest([src, owner, pos]))
    else:
        # A generic standalone entry is not necessarily a Salla opening.
        token = link.get('opening_token')
        product = link.get('salla_product_id')
        variant = str(proof['inventory_identity'].get('salla_variant_id') or '')
        check(product and token == 'salla-opening-' + digest([str(product), variant]) and pos == 0)
        collection = entry.ENTRIES
        key = batch = digest([src, owner, token])
        check(pid == digest([src, owner, batch, pos]))
        check(not await db[entry.REVIEWS].find_one({'user_id':owner, '_id':key, 'excluded':True}))
    doc = await db[collection].find_one({'_id':key, 'id':batch, 'user_id':owner, 'recorded_by':owner})
    check(doc and stock.validate_insert(collection, doc, source=src, batches=collection)
          and proof['source_id'] == batch and doc['recorded_at'] == proof['created_at'])
    result = doc['result']
    check(result.get('batch_id') == batch and result.get('status') == 'approved'
          and result.get('currency') == 'SAR' and result.get('financial_effect') == 'none'
          and pos < len(result.get('lines', [])))
    line = result['lines'][pos]
    check(line.get('kind') == 'product' and line.get('inventory_identity') == proof['inventory_identity']
          and line.get('unit_cost') == proof['operational_unit_cost']
          and line.get('total_cost') == proof['operational_total_cost']
          and all(line.get(k) == proof[k] for k in ('warehouse_id','location_id','quantity','unit',
                                                     'specifications','preparation_state')))
    cost = stock.money(line['unit_cost'])
    if src == entry.SOURCE:
        check(amount_matches(doc, proof, proof['quantity'], cost))
    check(await db[EVENTS].find_one(dict(_id=pid, id=pid, receipt_id=pid, user_id=owner,
        recorded_by=owner, occurred_at=proof['created_at'], event_type=src, quantity=proof['quantity'])))
    return cost


async def compile_exit(db, owner, req):
    pid, lid, q = req['proof_id'], req['location_id'], req['quantity']
    link = await approved_link(db, owner, pid)
    check(link and link.get('approved') is True and link.get('standalone') is True
          and link.get('shared') is False and link.get('owner') == owner and link.get('proof_id') == pid
          and all(isinstance(link.get(k), str) and link[k].strip() for k in ('approval_id','supplier_id')),
          'opening_link')
    state = await db[STATES].find_one({'_id':owner,'owner_id':owner})
    check(state and type(state.get('revision')) is int)
    await active_gate(db, owner, state)
    await entity(db, owner, 'supplier', link['supplier_id'], 'SAR')
    proof = await db[stock.RECEIPTS].find_one(dict(_id=pid, id=pid, user_id=owner, recorded_by=owner))
    check(proof and proof.get('source_type') in (stock.SOURCE, entry.SOURCE)
          and proof.get('currency') == 'SAR' and proof.get('location_id') == lid
          and proof.get('item_type') == 'product' and proof.get('unit') == 'piece'
          and type(proof.get('quantity')) is int and proof['quantity'] > 0
          and stock.validate_insert(stock.RECEIPTS, proof, source=proof['source_type'])
          and digest(proof) == link.get('proof_hash'), 'opening_proof')
    identity = proof['inventory_identity']
    check(set(identity) == stock.identity_fields(proof) and all(proof[k] == v for k,v in identity.items())
          and all(identity[k] for k in ('product_id','mezan_product_id','configuration_key','sku')))
    cost = await original(db, owner, proof, link)
    check(not await db[stock.RECEIPTS].find_one({'user_id':owner,'adopted_receipt_ids':pid}), 'adopted')
    locs = await db[stock.LOCATIONS].find({'user_id':owner,'id':lid}).limit(2).to_list(2)
    check(len(locs) == 1 and locs[0].get('state') == 'occupied' and 'cabinet_archive' not in locs[0], 'location')
    loc = locs[0]
    check(allows_standalone_entry(await db['warehouse_locations_warehouses'].find_one(
        {'user_id':owner, 'id':loc['warehouse_id']})), 'warehouse')
    for coll, rule in [('mezan_inventory_reservations_v2', {'status':{'$ne':'released'}}),
                       ('mezan_component_consumption_units_v1', {'state':{'$ne':'released'}})]:
        check(not await db[coll].find_one({'user_id':owner, **rule, '$or':[
            {prefix+key:value} for prefix in ('', 'allocations.') for key,value in [('lot_id',pid),('receipt_id',pid),
            ('location_id',lid),('inventory_row_key','receipt:'+pid)]]}), 'reserved')
    history = await db[EVENTS].find({'user_id':owner, 'proof_id':pid}).limit(10001).to_list(10001)
    check(len(history) <= 10000 and all(valid(row) and row['proof_hash'] == digest(proof)
          and row['supplier_id'] == link['supplier_id'] and row['reference'] != req['reference']
          for row in history), 'opening_history')
    remaining = proof['quantity'] - sum(row['quantity'] for row in history)
    items = [i for i in loc['occupancy']['items'] if i.get('receipt_id') == pid or i.get('lot_id') == pid]
    check(len(items) == 1 and items[0].get('lot_id') == pid and items[0].get('condition') == 'good'
          and type(items[0]['quantity']) is int and items[0]['quantity'] == remaining >= q
          and stock.projected_evidence(loc, dict(items[0],quantity=proof['quantity']), [proof]), 'balance')
    result = dict(event_type=EVENT, source_type=proof['source_type'], source_line_id=proof['source_line_id'],
        receipt_id=proof['source_id'], proof_id=pid, lot_id=pid, proof_hash=digest(proof),
        inventory_identity=identity, warehouse_id=loc['warehouse_id'], location_id=lid,
        supplier_id=link['supplier_id'], approval_id=link['approval_id'], currency='SAR',
        operational_unit_cost=proof['operational_unit_cost'], operational_total_cost=stock.line_total(cost,q),
        quantity=q, original_quantity=proof['quantity'], remaining_quantity=remaining-q, unit=proof['unit'],
        request_id=req['request_id'], reference=req['reference'], physical_writer='mezan_operational',
        financial_writer=None, financial_effect='none')
    result['preview_hash'] = digest([owner, result, link, loc['occupancy'], state['revision']])
    return result, loc, state['revision']


async def execute(db, user, payload, *, save):
    if not ENABLED:
        fail('opening_supplier_exit_disabled', 'مرتجع الافتتاح المستقل موقوف', 423)
    owner = (await stock.owner_actor(db, user))['id']
    req = (Approval if save else Request).model_validate(payload).model_dump()
    expected = req.pop('preview_hash', None)
    check(req['expected_session_scope'] == digest([owner,owner]), 'scope')
    if not save:
        return (await compile_exit(db, owner, req))[0]
    eid = digest([EVENT, owner, req['request_id']])

    async def commit(scoped):
        await stock.owner_actor(scoped, user, owner)
        prior = await scoped[EVENTS].find_one({'user_id':owner,'_id':eid})
        if prior:
            check(valid(prior) and prior['request_hash'] == digest(req)
                  and prior['preview_hash'] == expected, 'conflict')
            return public(prior)
        result, loc, revision = await compile_exit(scoped, owner, req)
        check(result['preview_hash'] == expected, 'stale')
        return await persist_exit(scoped, owner, result, loc, revision, eid, digest(req), opening=True)

    return await admitted(db, owner, EVENT,
        lambda: operational_owner(db, owner, commit, profile='purchase_receiving'), standalone=True)


async def validate_decrement(db, owner, loc, update):
    if not ENABLED:
        return False
    from operational_inventory_purchase_returns import changed_occupancy
    rows = await db[EVENTS].find(dict(user_id=owner, event_type=EVENT, location_id=loc['id'],
        occurred_at=update['$set'].get('updated_at'))).limit(2).to_list(2)
    if len(rows) != 1 or not valid(rows[0]):
        return False
    event = rows[0]
    pid = event['proof_id']
    proof = await db[stock.RECEIPTS].find_one(dict(user_id=owner, _id=pid))
    link = await approved_link(db, owner, pid)
    items = [i for i in loc['occupancy']['items'] if i.get('receipt_id') == pid]
    return bool(proof and digest(proof) == event['proof_hash'] and link and link.get('approved') is True
        and link.get('approval_id') == event['approval_id'] and link.get('supplier_id') == event['supplier_id']
        and proof['location_id'] == loc['id'] and proof['warehouse_id'] == loc['warehouse_id']
        and len(items) == 1 and items[0]['quantity'] == event['remaining_quantity'] + event['quantity']
        and changed_occupancy(loc, event, source=proof['source_type']) == update)
