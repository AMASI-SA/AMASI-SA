"""Repeated owner stock counts, isolated from fulfillment and financial writers.

Each command records one physical receipt with pending valuation. The independent
admission switch never changes the existing physical/financial writer switches.
"""
from pydantic import BaseModel, ConfigDict, Field
from operational_balance_store import digest, fail, now
from operational_opening_inventory import (
    OpeningRequest, OpeningApproval, owner_actor, compile_preview, place_compiled,
    SCHEMA, validate_insert as opening_insert, validate_update as opening_update,
)
from operational_purchase_metadata import products, locations
from operational_opening_inventory import components
from inventory_write_gate import admitted, read_control, root_db, standalone_writes_paused
from operational_atomic import operational_owner
from standalone_inventory_warehouse import allows_standalone_entry

SOURCE = 'standalone_inventory_entry'
ENTRIES = 'mz2_standalone_inventory_entries_v1'


class EntryControl(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=0, strict=True)
    paused: bool = Field(strict=True)


def request_body(payload, approval=False):
    request = (OpeningApproval if approval else OpeningRequest).model_validate(payload).model_dump()
    if len(request['lines']) != 1:
        fail('standalone_inventory_single_line', 'احفظ منتجًا واحدًا في كل مرة', 422)
    return request


async def context(db, user, *, salla_review=False):
    actor = await owner_actor(db, user); owner = actor['id']
    warehouses = await db['warehouse_locations_warehouses'].find(
        {'user_id': owner, 'status': 'active'}, {'_id': 0}).to_list(20001)
    if len(warehouses) > 20000:
        fail('inventory_locations_incomplete', 'تعذر قراءة المخازن كاملة', 409)
    ids = {w['id'] for w in warehouses if allows_standalone_entry(w)}
    control = await read_control(root_db(db), owner) or {}
    entries = await db[ENTRIES].find({'user_id': owner}, {'_id': 0}).sort('recorded_at', -1).limit(100).to_list(100)
    return {'products': await products(db, owner, opening_cached_options=True, salla_review=salla_review),
            'components': await components(db, owner),
            'locations': [l for l in await locations(db, owner, with_occupancy=True) if l['warehouse_id'] in ids],
            'writer_disabled': standalone_writes_paused(control),
            'control_revision': control.get('standalone_inventory_control_revision', 0),
            'entries': [{'id': e['id'], 'recorded_at': e['recorded_at'], **e['result']} for e in entries],
            'financial_effect': 'none', 'fulfillment_eligible': False}


async def set_control(db, user, payload):
    from accounting_atomic import _owner_transaction
    command = EntryControl.model_validate(payload)
    actor = await owner_actor(db, user); owner = actor['id']
    async def commit(scoped):
        await owner_actor(scoped, user, owner)
        state = await scoped.mz2_atomic_owners.find_one({'_id': owner}) or {}
        if state.get('standalone_inventory_control_revision', 0) != command.revision:
            fail('standalone_inventory_control_changed', 'تغير إعداد المخزون؛ أعد تحميل الصفحة', 409)
        await scoped.mz2_atomic_owners.update_one({'_id': owner}, {'$set': {
            'standalone_inventory_writes_paused': command.paused,
            'standalone_inventory_control_revision': command.revision + 1}})
        await scoped.mz2_inventory_control_audit.insert_one({
            'id': digest([SOURCE, owner, 'control', command.revision + 1]), 'user_id': owner,
            'actor_id': owner, 'scope': SOURCE, 'paused': command.paused,
            'revision': command.revision + 1, 'at': now()})
        return {'paused': command.paused, 'revision': command.revision + 1}
    return await _owner_transaction(root_db(db), owner, commit, control=True)


async def preview(db, user, payload):
    request = request_body(payload)
    actor = await owner_actor(db, user)
    if request['request_id'].startswith('salla-opening-'):
        await check_review(db, actor['id'], request['request_id'])
        key = digest([SOURCE, actor['id'], request['request_id']])
        if await db[ENTRIES].find_one({'_id': key, 'user_id': actor['id']}):
            fail('salla_opening_recorded', 'سبق تثبيت الرصيد الافتتاحي لهذا الصنف.', 409)
    result = await compile_preview(db, actor['id'], request, standalone=True)
    result['writer_disabled'] = standalone_writes_paused(await read_control(root_db(db), actor['id']))
    return result


async def save(db, user, payload):
    request = request_body(payload, approval=True)
    expected = request.pop('preview_hash')
    actor = await owner_actor(db, user); owner = actor['id']
    entry_id = digest([SOURCE, owner, request['request_id']]); fingerprint = digest(request)
    async def commit(scoped):
        await owner_actor(scoped, user, owner)
        previous = await scoped[ENTRIES].find_one({'_id': entry_id, 'user_id': owner})
        if previous:
            if previous['request_hash'] != fingerprint or previous['preview_hash'] != expected:
                fail('standalone_inventory_request_conflict', 'مرجع الحفظ مستخدم لبيانات مختلفة', 409)
            return previous['result']
        await check_review(scoped, owner, request['request_id'])
        compiled = await compile_preview(scoped, owner, request, standalone=True)
        if compiled['preview_hash'] != expected:
            fail('opening_inventory_preview_changed', 'تغير المنتج أو الموقع؛ أعد تحميل بيانات الحفظ', 409)
        timestamp = now()
        result = {**compiled, 'status': 'approved', 'batch_id': entry_id}
        await scoped[ENTRIES].insert_one({'_id': entry_id, 'id': entry_id, 'user_id': owner,
            'source_type': SOURCE, 'schema_version': SCHEMA, 'request_hash': fingerprint,
            'preview_hash': expected, 'result': result, 'financial_effect': 'none',
            'recorded_by': owner, 'recorded_at': timestamp})
        await place_compiled(scoped, owner, compiled, timestamp, entry_id, source=SOURCE)
        return result
    return await admitted(db, owner, SOURCE,
        lambda: operational_owner(db, owner, commit, profile='standalone_inventory'), standalone=True)


def validate_insert(name, doc):
    from operational_opening_inventory import RECEIPTS
    if name == RECEIPTS and (not doc.get('idempotency_key') or doc['idempotency_key'] != doc.get('id')):
        return False
    return opening_insert(name, doc, source=SOURCE, batches=ENTRIES)


async def validate_update(db, owner, name, query, update):
    if name == 'warehouse_locations':
        loc = await db[name].find_one({'user_id': owner, 'id': query.get('id')})
        warehouse = await db['warehouse_locations_warehouses'].find_one(
            {'user_id': owner, 'id': (loc or {}).get('warehouse_id')})
        if not allows_standalone_entry(warehouse):
            return False
    return await opening_update(db, owner, name, query, update, source=SOURCE)


REVIEWS = 'mezan_salla_opening_reviews_v1'


class PhysicalDecision(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    product: str = Field(min_length=1, max_length=180)
    provider_id: str = Field(pattern=r'^[0-9]{1,30}$')
    physical: bool
    revision: int = Field(ge=0)


async def classify_physical(db, user, decision):
    from accounting_atomic import _owner_transaction
    from salla_stock_opening import service_candidate, physical_key
    owner = (await owner_actor(db, user))['id']

    async def commit(scoped):
        await owner_actor(scoped, user, owner)
        product = await scoped['mezan_products_v2'].find_one(
            {'user_id': owner, 'mezan_product_id': decision.product})
        definition = await scoped['mezan_bundle_definitions_v2'].find_one(
            {'user_id': owner, 'product_id': decision.product})
        if (not service_candidate(product or {}) or str(product['salla_product_id']) != decision.provider_id
                or (definition or {}).get('product_type') in ('bundle', 'composite', 'digital')):
            fail('stock_classification_invalid', 'تغير تعريف المنتج أو يتطلب مسار المكونات.', 409)
        query = {'user_id': owner, '_id': physical_key(owner, product)}
        previous = await scoped[REVIEWS].find_one(query) or {}
        if previous.get('revision', 0) != decision.revision or previous.get('physical', False) == decision.physical:
            fail('stock_classification_stale', 'تغير التصنيف. أعد قراءة المخزون.', 409)
        event = {**decision.model_dump(), 'revision': decision.revision + 1, 'actor': owner, 'at': now()}
        await scoped[REVIEWS].update_one(query, {'$set': event, '$push': {'history': event}}, upsert=True)
        return {'ok': True, 'physical': decision.physical, 'revision': event['revision']}
    return await _owner_transaction(root_db(db), owner, commit, control=True)


class OpeningDecision(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    opening: str = Field(pattern=r'^salla-opening-[a-f0-9]{64}$')
    product: str = Field(min_length=1, max_length=180)
    excluded: bool
    revision: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=240)


async def check_review(db, owner, token):
    if token.startswith('salla-opening-') and await db[REVIEWS].find_one({
            'user_id': owner, '_id': digest([SOURCE, owner, token]), 'excluded': True}):
        fail('opening_excluded', 'هذا الرصيد مستبعد. أعده للمراجعة أولاً.', 409)


async def decide(db, user, decision):
    from accounting_atomic import _owner_transaction
    from salla_stock_opening import cached_counts
    owner = (await owner_actor(db, user))['id']
    key = digest([SOURCE, owner, decision.opening])

    async def commit(scoped):
        await owner_actor(scoped, user, owner)
        product = await scoped['mezan_products_v2'].find_one(
            {'user_id': owner, 'mezan_product_id': decision.product})
        query = {'_id': key, 'user_id': owner}
        previous = await scoped[REVIEWS].find_one(query) or {}
        if (not decision.reason.strip() or previous.get('revision', 0) != decision.revision
                or previous.get('excluded', False) == decision.excluded
                or not any(r['opening'] == decision.opening for r in cached_counts(product or {}))
                or await scoped[ENTRIES].find_one(query)):
            fail('opening_decision_changed', 'تغيرت حالة الرصيد. حدّث الصفحة.', 409)
        event = {'excluded': decision.excluded, 'reason': decision.reason.strip(),
                 'actor': owner, 'at': now(), 'revision': decision.revision + 1}
        await scoped[REVIEWS].update_one(query, {'$set': event, '$push': {'history': event}}, upsert=True)
        return {'ok': True}
    return await _owner_transaction(root_db(db), owner, commit, control=True)


async def opening_review(db, user):
    from operational_balance_inventory import image_url
    from salla_stock_opening import cached_counts
    owner = (await owner_actor(db, user))['id']
    catalog = await context(db, user, salla_review=True)
    # Read-only hints, never posting authority. Keep inspection available on a blocked transition.
    from accounting_writer_transition import transition_state
    from accounting_module_contract import accounting_permissions_for_user
    from fastapi import HTTPException
    try:
        state = (await transition_state(root_db(db), owner))['state']
    except HTTPException:
        state = 'unknown'
    permissions = accounting_permissions_for_user(await owner_actor(db, user, owner))
    catalog['valuation_review'] = {
        'writer': state,
        'posting_granted': 'accounting.opening_balances.post' in permissions,
    }
    products_by_id = {p['id']: p for p in catalog['products']}
    keys = {}
    from salla_stock_opening import service_candidate, physical_key
    policies = {}
    display_only = {}
    async for product in db['mezan_products_v2'].find({'user_id': owner}, {
            'product_type': 1, 'type': 1, 'raw_salla.type': 1, 'raw_salla.product_type': 1,
            'main_image': 1, 'name': 1, 'sku': 1, 'status': 1, 'is_deleted': 1, 'deleted': 1, 'is_archived': 1,
            'mezan_product_id': 1, 'salla_product_id': 1, 'salla_openings_v1': 1,
            'cost_price_from_salla': 1, 'quantity': 1, 'unlimited_quantity': 1,
            'variants': 1, 'variants_count': 1, 'options': 1, 'options_count': 1,
            'raw_salla.id': 1, 'raw_salla.options': 1,
            'raw_salla.quantity': 1, 'raw_salla.customized_sku_quantity': 1,
            'raw_salla.skus.id': 1, 'raw_salla.skus.related_options': 1, 'raw_salla.skus.related_option_values': 1,
            'raw_salla.variants': 1, 'raw_salla.product_variants': 1,
            'raw_salla_details.skus': 1, 'raw_salla_details.variants': 1, 'raw_salla_details.product_variants': 1,
            'raw_salla.has_variants': 1, 'raw_salla.variants_count': 1,
            'last_synced_at': 1, 'archived': 1, 'deleted_at': 1}):
        pid = product.get('mezan_product_id')
        if pid not in products_by_id:
            # Visibility only. Never add these records to the command catalog.
            if (isinstance(pid, str) and pid and product.get('status') in ('inactive', 'hidden')
                    and product.get('name') and not any(product.get(k) for k in
                    ('archived', 'deleted_at', 'is_deleted', 'deleted', 'is_archived'))):
                if pid in display_only:
                    display_only[pid] = None
                else:
                    display_only[pid] = {'id': pid, 'sku': product.get('sku'), 'name': product['name'],
                                         'image_url': image_url(product.get('main_image')),
                                         'options': [], 'variants': [], 'display_only': True,
                                         'salla_counts': cached_counts(product)}
            continue
        rows = cached_counts(product)
        if service_candidate(product):
            classification = {'provider_id': str(product['salla_product_id']), 'physical': False, 'revision': 0}
            products_by_id[pid]['classification'] = classification
            policies[physical_key(owner, product)] = classification
        products_by_id[pid]['salla_counts'] = rows
        for row in rows:
            keys[digest([SOURCE, owner, row['opening']])] = row
    for item in display_only.values():
        if item and item['salla_counts']:
            catalog['products'].append(item)
            for row in item['salla_counts']:
                keys[digest([SOURCE, owner, row['opening']])] = row
    policy_ids = list(policies)
    for offset in range(0, len(policy_ids), 1000):
        query = {'user_id': owner, '_id': {'$in': policy_ids[offset:offset+1000]}}
        async for policy in db[REVIEWS].find(query, {'physical': 1, 'revision': 1}):
            policies[policy['_id']].update(physical=policy.get('physical') is True, revision=policy['revision'])
    ids = list(keys)
    for offset in range(0, len(ids), 1000):
        query = {'user_id': owner, '_id': {'$in': ids[offset:offset+1000]}}
        async for review in db[REVIEWS].find(query, {'history': 0}):
            keys[review['_id']].update(excluded=review['excluded'], revision=review['revision'],
                                       reason=review['reason'])
        from salla_opening_amount import saved_opening
        async for entry in db[ENTRIES].find(query, {'result.lines': 1, 'result.status': 1,
                'result.currency': 1, 'result.financial_effect': 1, 'result.total_quantity': 1,
                'result.total_cost': 1}):
            keys[entry['_id']].update(approved=True, **saved_opening(entry.get('result')))
    return catalog


async def check_source(db, user, product_id, opening):
    """Only capture a missing baseline after a matching live product read."""
    from salla_stock_opening import cached_counts
    from salla_integration.service import call_salla
    from product_v2_routes import normalize_salla_product
    from datetime import datetime, timezone
    owner = (await owner_actor(db, user))['id']
    products = db['mezan_products_v2']
    query = {'user_id': owner, 'mezan_product_id': product_id}
    stored = await products.find_one(query)
    pid = str((stored or {}).get('salla_product_id') or '')
    cached = next((r for r in cached_counts(stored or {}) if r['opening'] == opening), None)
    if not cached or not pid.isascii() or not pid.isdigit() or not cached['quantity']:
        fail('opening_unavailable', 'لم تثبت هوية المنتج أو كميته.', 409)
    response = await call_salla(db, owner, 'GET', '/products/' + pid)
    raw = response.get('data') or {}
    if raw.get('managed_by_branches') is not False or raw.get('customized_sku_quantity') is not bool(cached['variant']):
        fail('opening_scope_changed', 'تعذر تأكيد نطاق مخزون المنتج في سلة.', 409)
    stamp = datetime.now(timezone.utc)
    if not cached['variant'] and (raw.get('quantity') is None or isinstance(raw.get('quantity'), bool)):
        fail('opening_unavailable', 'كمية المنتج غير مؤكدة.', 409)
    remote = normalize_salla_product(raw, user_id=owner, synced_at=stamp)
    live = next((r for r in cached_counts(remote) if r['opening'] == opening), None)
    if (not live or not live['quantity'] or live['quantity'] != cached['quantity']
            or live['choices'] != cached['choices'] or (cached['variant'] and not cached['choices'])):
        fail('opening_source_changed', 'اختلفت بيانات سلة. حدّث المنتجات ثم راجع الكمية.', 409)
    prior = stored.get('salla_openings_v1') or {}
    if any(bool(v.get('variant')) != bool(live['variant']) for v in prior.values()):
        fail('opening_scope_changed', 'تغير توزيع الخيارات. راجع الرصيد السابق.', 409)
    if cached['initial'] is None:
        path = 'salla_openings_v1.' + opening
        result = await products.update_one({**query, 'source_revision': stored['source_revision'],
            'salla_openings_v1': prior if 'salla_openings_v1' in stored else {'$exists': False}},
            {'$set': {path: {'quantity': live['quantity'], 'variant': live['variant'],
                              'label': live['label'], 'captured': stamp.isoformat(),
                              'source_revision': stored['source_revision']}}})
        if result.modified_count != 1:
            fail('opening_source_changed', 'تغيرت البيانات. أعد تحميل الصفحة.', 409)
    return {'cost': live['cost'], 'initial': cached['initial'] or live['quantity']}
