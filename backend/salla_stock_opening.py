"""Read cached Salla counts. Never distribute a parent count among options."""
from hashlib import sha256
import json


def _provider_id(value):
    return str(value).strip() if type(value) in (str, int) else ''


def _option_values(product):
    raw = product.get('raw_salla')
    raw = raw if isinstance(raw, dict) else {}
    options = product.get('options') or raw.get('options') or []
    return _option_index(options)


def _option_index(options):
    owners, labels = {}, {}
    for option in options if isinstance(options, list) else []:
        if not isinstance(option, dict):
            continue
        oid = _provider_id(option.get('id'))
        values = option.get('values', option.get('options', []))
        for value in values if isinstance(values, list) else []:
            if not isinstance(value, dict):
                continue
            vid = _provider_id(value.get('id'))
            if not oid or not vid:
                continue
            owners.setdefault(vid, []).append(oid)
            labels[(oid, vid)] = str(value.get('name') or value.get('label') or value.get('value') or '')
    return owners, labels


def provider_selections(row, owners):
    """Resolve value identities by catalog membership, never array position."""
    values = row.get('related_option_values')
    if not isinstance(values, list) or not values:
        return None
    ids = [_provider_id(value) for value in values]
    if any(not vid or len(owners.get(vid, [])) != 1 for vid in ids):
        return None
    pairs = [(owners[vid][0], vid) for vid in ids]
    fields = {oid for oid, _ in pairs}
    if len(fields) != len(pairs):
        return None
    if 'related_options' in row:
        declared = row['related_options']
        if (not isinstance(declared, list) or len(declared) != len(fields)
                or {_provider_id(value) for value in declared} != fields):
            return None
    return [{'option_id': oid, 'value_id': vid} for oid, vid in pairs]


def stock_option_source(product):
    """Recover stale detail definitions only from one complete, identified SKU snapshot.

    A product-list sync can retain old top-level options while replacing its
    raw provider SKUs and option IDs. Never infer mappings from names, positions
    or a shared parent balance, and never modify the stored catalog here.
    """
    raw = product.get('raw_salla')
    if ('options' not in product or not isinstance(raw, dict)
            or raw.get('customized_sku_quantity') is not True
            or not _provider_id(raw.get('id'))
            or _provider_id(raw.get('id')) != _provider_id(product.get('salla_product_id'))):
        return product
    rows = raw.get('variants') or raw.get('skus') or raw.get('product_variants')
    stored = product.get('variants')
    if (not isinstance(rows, list) or not rows or not isinstance(stored, list)
            or len(rows) != len(stored) or product.get('variants_count') != len(stored)):
        return product
    from operational_opening_options import opening_option_source
    fresh = opening_option_source({k: v for k, v in product.items() if k != 'options'})
    options = fresh.get('options')
    if (not isinstance(options, list) or not options
            or product.get('options_count', len(options)) != len(options)
            or len({o['id'] for o in options}) != len(options)):
        return product
    owners, _ = _option_index(options)
    if any(len(option_ids) != 1 for option_ids in owners.values()):
        return product
    current_owners, _ = _option_values(product)
    def identity(items, index):
        result = {}
        for row in items:
            if not isinstance(row, dict):
                return None
            vid = _provider_id(row.get('id'))
            selected = provider_selections(row, index)
            if not vid or vid in result or not selected:
                return None
            result[vid] = sorted((item['option_id'], item['value_id']) for item in selected)
        return result

    provider = identity(rows, owners)
    if not provider or identity(stored, owners) != provider:
        return product
    if identity(stored, current_owners) == provider:
        return product
    return fresh


def normalize_variants(product, *, stock_options=False):
    if stock_options:
        product = stock_option_source(product)
    variants = product.get('variants') or []
    if not isinstance(variants, list):
        return product
    owners, _ = _option_values(product)
    raw = product.get('raw_salla')
    raw = raw if isinstance(raw, dict) else {}
    # Detail normalization historically discarded related IDs. Recover only
    # from provider rows with the exact same stable variant identity.
    details = product.get('raw_salla_details')
    details = details if isinstance(details, dict) else {}
    sources = {}
    for data in (raw, details):
        rows = data.get('variants') or data.get('skus') or data.get('product_variants') or []
        for item in rows if isinstance(rows, list) else []:
            if isinstance(item, dict) and _provider_id(item.get('id')):
                sources.setdefault(_provider_id(item['id']), []).append(item)
    normalized = []
    for row in variants:
        if not isinstance(row, dict):
            normalized.append(row)
            continue
        vid = _provider_id(row.get('id'))
        candidates = [row] if 'related_option_values' in row else sources.get(vid, [])
        evidence = [provider_selections(item, owners) for item in candidates
                    if 'related_option_values' in item]
        if evidence:
            first = evidence[0]
            same = first and all(item is not None and
                sorted((v['option_id'], v['value_id']) for v in item) ==
                sorted((v['option_id'], v['value_id']) for v in first) for item in evidence)
            row = {**row, 'selections': first if same else []}
        if vid:
            row = {**row, 'id': vid}
        normalized.append(row)
    return {**product, 'variants': normalized}


def cached_counts(product):
    pid = product.get('salla_product_id')
    if not pid or product.get('archived') or product.get('deleted_at'):
        return []
    product = normalize_variants(product, stock_options=True)
    variants = product.get('variants') or []
    if not isinstance(variants, list) or str(product.get('variants_count', len(variants))) != str(len(variants)):
        return []
    raw = product.get('raw_salla')
    raw = raw if isinstance(raw, dict) else {}
    options = product.get('options') or raw.get('options') or []
    if not isinstance(options, list):
        return []
    _, labels = _option_values(product)
    shared = raw.get('customized_sku_quantity') is False
    if shared:
        variants = []
    if not shared and not variants and (raw.get('skus') or raw.get('customized_sku_quantity') or raw.get('variants_count') or raw.get('has_variants')):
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
        pairs = [(_provider_id(s.get('option_id')), _provider_id(s.get('value_id')))
                 for s in selections if isinstance(s, dict)]
        if (len(pairs) != len(selections) or len({oid for oid, _ in pairs}) != len(pairs)
                or any(pair not in labels for pair in pairs)):
            pairs = []
        names = [labels[pair] for pair in pairs]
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
        cost = row.get('cost_price', row.get('cost')) if vid else product.get('cost_price_from_salla')
        if isinstance(cost, dict):
            cost = cost.get('amount') if cost.get('currency', 'SAR') == 'SAR' else None
        if type(cost) not in (int, float, str):
            cost = None
        result.append({'cost': cost, 'initial': saved.get('quantity'), 'captured': saved.get('captured'),
                       'variant': vid, 'label': label, 'quantity': quantity,
                       'unlimited': unlimited, 'synced': str(product.get('last_synced_at') or ''),
                       'choices': dict(pairs), 'opening': token})
    return result


def valid_opening(product, variant, line, request_id, locations):
    vid = str(variant or '')
    target = next((r for r in cached_counts(product) if r['variant'] == vid), None)
    if not target or target['opening'] != request_id or not target['quantity'] or not target['initial'] or target['initial'] > target['quantity'] or target['initial'] != line['quantity']:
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


async def capture_openings(collection, product, previous):
    """Only freshly fetched quantities qualify. Retry absent keys on unchanged syncs."""
    prior = (previous or {}).get('salla_openings_v1') or {}
    if not product.get('variants') and ((previous or {}).get('variants') or (previous or {}).get('variants_count')):
        return
    for row in cached_counts(product):
        if any(saved.get('quantity') is not None and bool(saved.get('variant')) != bool(row['variant']) for saved in prior.values()):
            continue  # Conversion between shared and split stock needs reconciliation.
        if not row['quantity'] or prior.get(row['opening'], {}).get('quantity') is not None:
            continue
        path = 'salla_openings_v1.' + row['opening']
        await collection.update_one(
            {'user_id': product['user_id'], 'salla_product_id': product['salla_product_id'],
             'source_revision': product['source_revision'], path + '.quantity': {'$exists': False}},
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
                           'option': row['label'], 'initial': row['initial'], 'salla': row['quantity'],
                           'unlimited': row['unlimited'], 'captured': row['captured'],
                           'physical': total('physical'), 'reserved': total('reserved'), 'available': total('available')})
    return result


def service_candidate(product):
    """A local stock decision never changes the provider's product type."""
    raw = product.get('raw_salla')
    raw = raw if isinstance(raw, dict) else {}
    kinds = [product.get('product_type'), product.get('type'), raw.get('type'), raw.get('product_type')]
    return (any(k == 'service' for k in kinds)
            and all(k in (None, '', 'service', 'product') for k in kinds)
            and product.get('status') not in ('deleted', 'archived', 'suspended')
            and not any(product.get(k) for k in ('deleted', 'deleted_at', 'archived', 'is_deleted', 'is_archived'))
            and bool(product.get('salla_product_id') and product.get('mezan_product_id')))


def physical_key(owner, product):
    identity = [owner, str(product['mezan_product_id']), str(product['salla_product_id'])]
    return 'physical-' + sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()


def physical_allowed(product, definition, policy):
    return (service_candidate(product) and (definition or {}).get('product_type') not in ('bundle', 'composite', 'digital')
            and policy.get('physical') is True and policy.get('revision', 0) > 0
            and policy.get('product') == product.get('mezan_product_id')
            and policy.get('provider_id') == str(product.get('salla_product_id')))
