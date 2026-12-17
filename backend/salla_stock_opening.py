"""Read cached Salla counts. Never distribute a parent count among options."""
from hashlib import sha256
import json


def normalize_variants(product):
    variants = product.get('variants') or []
    if not isinstance(variants, list):
        return product
    normalized = []
    for row in variants:
        if not isinstance(row, dict) or 'selections' in row:
            normalized.append(row)
            continue
        fields = row.get('related_options')
        values = row.get('related_option_values')
        if (isinstance(fields, list) and isinstance(values, list) and fields
                and len(fields) == len(values) and row.get('id')):
            row = {**row, 'id': str(row['id']), 'selections': [
                {'option_id': str(field), 'value_id': str(value)}
                for field, value in zip(fields, values)]}
        normalized.append(row)
    return {**product, 'variants': normalized}


def cached_counts(product):
    pid = product.get('salla_product_id')
    if not pid or product.get('archived') or product.get('deleted_at'):
        return []
    variants = normalize_variants(product).get('variants') or []
    if not isinstance(variants, list) or str(product.get('variants_count', len(variants))) != str(len(variants)):
        return []
    raw = product.get('raw_salla')
    raw = raw if isinstance(raw, dict) else {}
    options = product.get('options') or raw.get('options') or []
    if not isinstance(options, list):
        return []
    labels = {(str(o.get('id')), str(v.get('id'))): str(v.get('name') or '')
              for o in options if isinstance(o, dict) and isinstance(o.get('values'), list)
              for v in o['values'] if isinstance(v, dict)}
    if not variants and (raw.get('skus') or raw.get('customized_sku_quantity') or raw.get('variants_count') or raw.get('has_variants')):
        return []
    result, seen = [], set()
    for row in variants or [product]:
        if not isinstance(row, dict):
            return []
        vid = str(row.get('id') or '') if variants else ''
        if (variants and not vid) or vid in seen:
            return []
        seen.add(vid)
        selections = row.get('selections') if variants else []
        if not isinstance(selections, list):
            selections = []
        pairs = [(str(s.get('option_id')), str(s.get('value_id')))
                 for s in selections if isinstance(s, dict)]
        names = [labels.get(pair) or str(s.get('value') or '') for pair, s in
                 zip(pairs, (s for s in selections if isinstance(s, dict)))]
        label = (' / '.join(names) if names and all(names) else 'خيار ' + vid) if vid else 'إجمالي المنتج'
        quantity = row.get('stock_quantity', row.get('quantity')) if variants else product.get('quantity')
        unlimited = bool(row.get('unlimited_quantity') or row.get('is_infinite'))
        if isinstance(quantity, str) and quantity.isascii() and quantity.isdigit() and len(quantity) <= 12:
            quantity = int(quantity)
        if unlimited or (not variants and isinstance(raw.get('quantity'), bool)) or type(quantity) not in (int, float) or not 0 <= quantity <= 10**12 or int(quantity) != quantity:
            quantity = None
        else:
            quantity = int(quantity)
        key = json.dumps([str(pid), vid], separators=(',', ':')).encode()
        token = 'salla-opening-' + sha256(key).hexdigest()
        saved = (product.get('salla_openings_v1') or {}).get(token) or {}
        result.append({'review': saved.get('review'), 'initial': saved.get('quantity'), 'captured': saved.get('captured'),
                       'variant': vid, 'label': label, 'quantity': quantity,
                       'unlimited': unlimited, 'synced': str(product.get('last_synced_at') or ''),
                       'choices': dict(pairs), 'opening': token})
    return result


def valid_opening(product, variant, line, request_id, locations):
    vid = str(variant or '')
    target = next((r for r in cached_counts(product) if r['variant'] == vid), None)
    if not target or target['opening'] != request_id or not target['quantity'] or target['initial'] != target['quantity'] or target['quantity'] != line['quantity']:
        return False
    identifiers = {str(product.get(k)) for k in ('mezan_product_id', 'salla_product_id') if product.get(k)}
    for location in locations:
        for item in (location.get('occupancy') or {}).get('items') or []:
            if item.get('resource_id'):
                continue
            same = any(str(item.get(k)) in identifiers for k in ('product_id', 'mezan_product_id', 'salla_product_id'))
            other = str(item.get('salla_variant_id') or item.get('variant_id') or '')
            if (same or (vid and vid == other) or (product.get('sku') and item.get('sku') == product['sku'])):
                if not vid or not other or other == vid:
                    return False
    return True


async def return_index(db, owner):
    """One tenant-scoped scan per sync. Unavailable evidence never authorizes an opening."""
    ids, skus = set(), set()
    try:
        cases = db['return_cases'].find({'user_id': str(owner)}, {
            '_id': 0, 'selected_items.product_id': 1, 'selected_items.sku': 1})
        async for case in cases:
            for item in case.get('selected_items') or []:
                if item.get('product_id'):
                    ids.add(str(item['product_id']))
                if item.get('sku'):
                    skus.add(str(item['sku']).strip().casefold())
    except Exception:
        return None
    return ids, skus


def review_reason(product, evidence):
    if evidence is None:
        return 'unknown'
    ids, skus = evidence
    if (any(str(product.get(field)) in ids for field in ('mezan_product_id', 'salla_product_id'))
            or any(str(v.get('sku') or '').strip().casefold() in skus
                   for v in [product, *(product.get('variants') or [])] if isinstance(v, dict))):
        return 'return'
    # A quantity alone cannot prove whether an earlier sale was restocked.
    raw = product.get('raw_salla') or {}
    sold = raw.get('sold_quantity')
    if type(sold) not in (int, float, str) or sold not in (0, '0'):
        return 'unverified'
    return None


async def capture_openings(collection, product, previous, evidence=None):
    """Only freshly fetched quantities qualify. Retry absent keys on unchanged syncs."""
    prior = (previous or {}).get('salla_openings_v1') or {}
    if not product.get('variants') and ((previous or {}).get('variants') or (previous or {}).get('variants_count')):
        return
    history_reason = review_reason(product, evidence)
    before = {r['opening']: r['quantity'] for r in cached_counts(previous or {})}
    for row in cached_counts(product):
        if any(bool(saved.get('variant')) != bool(row['variant']) for saved in prior.values()):
            continue  # Conversion between shared and split stock needs reconciliation.
        if not row['quantity'] or row['opening'] in prior:
            continue
        path = 'salla_openings_v1.' + row['opening']
        reason = history_reason
        old = before.get(row['opening'])
        if old and row['quantity'] > old and not reason:
            reason = 'unverified'
        if reason:
            # Remember the ambiguity even if the next light response omits sale history.
            await collection.update_one(
                {'user_id': product['user_id'], 'salla_product_id': product['salla_product_id'],
                 'source_revision': product['source_revision'], path: {'$exists': False}},
                {'$set': {path: {'review': reason, 'variant': row['variant'], 'observed': row['synced']}}})
            continue
        await collection.update_one(
            {'user_id': product['user_id'], 'salla_product_id': product['salla_product_id'],
             'source_revision': product['source_revision'], path: {'$exists': False}},
            {'$set': {path: {'quantity': row['quantity'], 'variant': row['variant'],
                             'label': row['label'], 'captured': row['synced'],
                             'source_revision': product['source_revision']}}})


def comparison(products, items):
    from collections import defaultdict
    balances = defaultdict(list)
    for item in items:
        if item.get('kind') == 'product':
            balances[str(item['product_id'])].append(item)
    result = []
    for pid, product in products.items():
        lots = balances[str(pid)]
        for row in cached_counts(product):
            if row['initial'] is None and not lots and not row['quantity']:
                continue
            matching = [lot for lot in lots if not row['variant'] or str(lot.get('variant_id') or '') == row['variant']]
            def total(field):
                if not matching or any(lot.get(field) is None for lot in matching):
                    return None
                return sum(lot[field] for lot in matching)
            result.append({'id': row['opening'], 'name': product.get('name'), 'sku': product.get('sku'),
                           'option': row['label'], 'review': row['review'], 'initial': row['initial'], 'salla': row['quantity'],
                           'unlimited': row['unlimited'], 'captured': row['captured'],
                           'physical': total('physical'), 'reserved': total('reserved'), 'available': total('available')})
    return result
