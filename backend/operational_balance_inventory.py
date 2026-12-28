"""Purchase obligations in the operational aggregate; physical receipt is separate.

MZ2 catalogues are read-only. Quantities are purchased/received quantities, not
the Accounting warehouse's available stock. Payments use the existing movement
API and its atomic allocations, bank assignment, custody and idempotency checks.
"""
from copy import deepcopy
import unicodedata
from datetime import date
from zoneinfo import ZoneInfo
from decimal import Decimal
from urllib.parse import urlsplit, parse_qsl
from fastapi import HTTPException
from operational_balance_store import read, mutate, fail, digest, now, claim_movement, replay, remember, audit
from operational_balance_service import active_gate, entity, money, fmt
from operational_balance_sources import rows, usable, instant
from operational_inventory_identity import line_identity, compatible_payload
from operational_financial_activity_runtime import prepare_in_thread, preparation_checkpoint, checked_rows
from operational_inventory_purchase_precision import source_currency, precise, price_line, convert_costs, ZERO_COSTS


def image_url(value):
    if not isinstance(value, str):
        return None
    parsed = urlsplit(value)
    return value if parsed.scheme in {'https', 'http'} and parsed.hostname and not parsed.username and not parsed.password else None


def customization_contract(row, variant=None):
    """Only normalized MZ2 options; never infer text fields from labels/raw data."""
    options = row.get('options', [])
    fields = []; issues = []; seen = set()
    if not isinstance(options, list) or type(row.get('options_count', len(options))) is not int or row.get('options_count', len(options)) < 0 or row.get('options_count', len(options)) > len(options):
        return [], ['خيارات المنتج غير مكتملة في ميزان 2']
    for option in options:
        if not isinstance(option, dict):
            issues.append('خيار منتج غير مكتمل في ميزان 2'); continue
        key = option.get('id'); name = option.get('name'); kind = option.get('type')
        if not isinstance(key, str) or not key.strip() or len(key) > 200 or key in seen or not isinstance(name, str) or not name.strip() or not isinstance(kind, str) or type(option.get('required')) is not bool:
            issues.append('هوية أو اسم أو إلزام خيار المنتج غير مكتمل'); continue
        seen.add(key)
        if kind in {'text', 'textarea', 'string'}:
            fields.append({'id':key, 'name':name, 'type':kind, 'required':option['required']})
        elif kind in {'select', 'radio', 'checkbox', 'color', 'image'}:
            selections = (variant or {}).get('selections', [])
            choices = option.get('values', [])
            matches = [selection for selection in selections if isinstance(selection, dict)
                and (selection.get('option_id') == key or selection.get('name') == name)] if isinstance(selections, list) else []
            covered = False
            if len(matches) == 1 and isinstance(choices, list):
                selected = matches[0]
                covered = any(isinstance(choice, dict) and (
                    (isinstance(choice.get('id'), str) and bool(choice['id']) and selected.get('value_id') == choice['id']) or
                    (isinstance(choice.get('name'), str) and bool(choice['name']) and selected.get('value') == choice['name'])) for choice in choices)
            if not covered:
                issues.append('خيار '+name+' غير مثبت في تركيبة المنتج المختارة')
        else:
            issues.append('نوع خيار المنتج غير مدعوم: '+str(kind))
    return fields, issues


async def catalog(db, owner, *, components_only=False):
    result = []
    for collection, kind, identity in [('mezan_products_v2','product','mezan_product_id'),
                                        ('mezan_cost_resources_v2','component','id')]:
        if components_only and kind == 'product':
            continue
        stored = await rows(db, owner, collection)
        result.extend(await prepare_in_thread(_catalog_rows, stored, kind, identity))
    return sorted(result, key=lambda row:(row['kind'], row['name'], row['id'], row.get('variant_id','')))


def _catalog_rows(stored, kind, identity):
    result = []
    seen = set()
    for row in checked_rows(stored):
        if not usable(row) or row.get('archived') or row.get('deleted_at'):
            continue
        if kind == 'component' and row.get('track_inventory') is not True:
            continue
        key = str(row.get(identity) or '').strip()
        if not key or key in seen or not str(row.get('name') or '').strip():
            fail('inventory_catalog_ambiguous', 'هوية أو اسم المنتج غير مكتمل في ميزان 2')
        seen.add(key)
        base = {'id':key, 'kind':kind, 'name':str(row['name']),
            'sku':str(row.get('sku') or row.get('code') or ''),
            'image_url':image_url(row.get('main_image') if kind == 'product' else row.get('image_url')),
            'unit':str(row.get('unit') or 'piece')}
        if kind == 'product':
            base['customization_fields'], base['customization_issues'] = customization_contract(row)
        variants = row.get('variants') if kind == 'product' else []
        if variants is None:
            variants = []
        if kind == 'product':
            count = row.get('variants_count')
            if count is None:
                count = 0
            if type(count) is not int or count < 0 or not isinstance(variants, list) or count > len(variants):
                fail('inventory_variants_incomplete', 'خيارات المنتج غير مكتملة في ميزان 2؛ أكمل بيانات المنتج قبل الشراء')
        if not variants:
            result.append(base)
            continue
        seen_variants = set()
        for variant in checked_rows(variants):
            if not isinstance(variant, dict):
                fail('inventory_variant_ambiguous', 'خيارات المنتج غير مكتملة في ميزان 2')
            variant_id = str(variant.get('id') or '').strip()
            # These labels are canonical MZ2 normalized fields; do not read
            # a raw provider/Legacy fallback or accept a client-supplied name.
            label = str(variant.get('display_name') or variant.get('name') or '').strip()
            if not label:
                selections = variant.get('selections') or []
                label = ' — '.join(f"{s['name']}: {s['value']}" for s in selections
                    if isinstance(s, dict) and s.get('name') and s.get('value')) if isinstance(selections, list) else ''
            if not variant_id or variant_id in seen_variants or not label or label.isdigit():
                fail('inventory_variant_ambiguous', 'هوية أو اسم خيار المنتج غير مكتمل في ميزان 2')
            seen_variants.add(variant_id)
            fields, issues = customization_contract(row, variant)
            result.append({**base, 'customization_fields':fields, 'customization_issues':issues, 'variant_id':variant_id, 'variant_name':label,
                'name':base['name']+' — '+label,
                'sku':str(variant.get('sku') or base['sku']),
                'image_url':image_url(variant.get('image')) or base['image_url']})
    return result


def project_inventory(state):
    from operational_supplier_adjustments import adjusted_gross
    obligations = state.setdefault('engine', {}).setdefault('obligations', {})
    for invoice in checked_rows(state.get('inventory_purchases', [])):
        key = invoice['obligation_id']
        obligations[key] = {'id':key, 'kind':'supplier', 'party_type':'supplier',
            'party_id':invoice['supplier_id'], 'name':invoice['supplier_name'],
            'currency':'SAR', 'direction':'payable', 'expected':'0.00', 'confirmed':adjusted_gross(state,invoice),
            'business_date':invoice['invoice_date'], 'invoice_id':invoice['id'],
            'invoice_number':invoice['invoice_number'], 'net_amount':invoice['net'],
            'tax_amount':invoice['tax'], 'gross_amount':invoice['gross'],
            'label':'شراء مخزون — '+invoice['invoice_number']}


def purchase_view(state, invoice):
    from operational_supplier_adjustments import invoice_view
    result = invoice_view(state,'inventory',invoice)
    result['physical_stock_status'] = 'unproven'
    for line in checked_rows(result['lines']):
        line['physical_stock_status'] = 'unproven'
        line.setdefault('personalizations', [])
        # Original purchase distribution, not an attribution of subsequent returns.
        line['unallocated_quantity'] = line['quantity'] - sum(p['quantity'] for p in line['personalizations'])
    return result


def inventory_view(state):
    stock = {}
    for invoice in checked_rows(state.get('inventory_purchases', [])):
        for line in checked_rows(purchase_view(state,invoice)['lines']):
            key = (*line_identity(line), line['unit'])
            row = stock.setdefault(key, {k:line[k] for k in ('item_id','kind','name','image_url','unit','variant_id','variant_name','purchase_line_key','purchase_configuration','purchase_option_labels','location','location_name','physical_stock_status') if k in line} | {'quantity':0,'returned_quantity':0,'remaining_quantity':0})
            row['quantity'] += line['quantity']
            row['returned_quantity'] += line['returned_quantity']
            row['remaining_quantity'] += line['remaining_quantity']
    return {'items':[purchase_view(state,p) for p in checked_rows(reversed(state.get('inventory_purchases', [])))],
            'stock':list(stock.values())}


async def assert_no_source_collision(db, owner, state):
    """A later canonical invoice requires explicit reconciliation, never two debts."""
    from operational_invoice_numbers import supplier_reference
    keys = {(p['supplier_id'],supplier_reference(p)) for p in state.get('inventory_purchases', []) if supplier_reference(p)}
    if keys and any((r.get('supplier_id'),str(r.get('invoice_number') or '').strip()) in keys
                    for r in await rows(db,owner,'mezan_supplier_invoices_v2')):
        fail('inventory_invoice_source_conflict', 'فاتورة المخزون أصبحت موجودة في ميزان 2؛ يلزم مطابقتها قبل تحديث الأرصدة')


def personalize(line, quantity, item):
    allocations = line.get('personalizations', [])
    if not isinstance(allocations, list) or len(allocations) > 100:
        fail('inventory_personalizations_invalid', 'توزيع الخيارات غير صالح', 422)
    if allocations and line['kind'] != 'product':
        fail('inventory_personalizations_product_only', 'توزيع الخيارات للمنتجات فقط', 422)
    fields = {f['id']:f for f in item.get('customization_fields', [])}
    if allocations and (not fields or item.get('customization_issues')):
        fail('inventory_customization_unavailable', 'خيارات التخصيص غير متاحة أو غير مكتملة في ميزان 2', 422)
    normalized = []; combinations = set()
    for allocation in allocations:
        if not isinstance(allocation, dict) or set(allocation) not in ({'name', 'quantity'}, {'values', 'quantity'}):
            fail('inventory_personalizations_invalid', 'توزيع الخيارات غير صالح', 422)
        count = allocation['quantity']
        old_name = 'name' in allocation
        if old_name:
            if len(fields) != 1 or next(iter(fields.values()))['type'] == 'textarea':
                fail('inventory_customization_required', 'حدد حقول المنتج المعتمدة', 422)
            values = [{'option_id':next(iter(fields)), 'value':allocation['name']}]
        else:
            values = allocation['values']
        if not isinstance(values, list) or not values or len(values) > 100:
            fail('inventory_customization_invalid', 'قيم خيارات المنتج غير صالحة', 422)
        selected = {}; snapshots = []
        for value in values:
            if not isinstance(value, dict) or set(value) != {'option_id','value'} or not isinstance(value['option_id'], str):
                fail('inventory_customization_invalid', 'قيم خيارات المنتج غير صالحة', 422)
            field = fields.get(value['option_id']); text = value['value']
            if field is None or value['option_id'] in selected or not isinstance(text, str) or any(unicodedata.category(c).startswith('C') and not c.isspace() for c in text):
                fail('inventory_customization_invalid', 'خيار المنتج أو قيمته غير صالح', 422)
            text = ' '.join(unicodedata.normalize('NFC', text).split())
            if not text or len(text) > (1000 if field['type'] == 'textarea' else 100):
                fail('inventory_customization_invalid', 'قيمة خيار المنتج فارغة أو أطول من المسموح', 422)
            selected[field['id']] = text.casefold()
            snapshots.append({'option_id':field['id'], 'option_name':field['name'], 'type':field['type'], 'value':text})
        if any(f['required'] and f['id'] not in selected for f in fields.values()):
            fail('inventory_customization_required', 'أكمل خيارات المنتج المطلوبة لهذا التوزيع', 422)
        combination = tuple(sorted(selected.items()))
        if combination in combinations or type(count) is not int or count <= 0 or count > 100000:
            fail('inventory_personalization_quantity_invalid', 'أدخل توزيعًا دون تكرار وكمية صحيحة أكبر من صفر', 422)
        combinations.add(combination)
        # Existing clients with a single canonical name field retain their readback.
        normalized.append({'name':snapshots[0]['value'], 'quantity':count} if old_name else {'quantity':count, 'values':snapshots})
    if sum(p['quantity'] for p in normalized) > quantity:
        fail('inventory_personalizations_exceed_quantity', 'توزيع الخيارات يتجاوز كمية الخيار المحدد', 422)
    return normalized


def supplier_url(value):
    """Record an HTTPS supplier product link as metadata; never fetch it."""
    if value is None:
        return None
    try:
        if not isinstance(value, str) or not value or len(value) > 2048 or any(
                c.isspace() or unicodedata.category(c).startswith('C') for c in value):
            raise ValueError()
        parsed = urlsplit(value)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError()
        # Trigger port validation (urlsplit alone accepts malformed ports).
        _ = parsed.port
        # Do not store obvious authenticated/signed links in an invoice.
        sensitive = {'access_token','token','auth','authorization','api_key','apikey','secret',
                     'password','session','sessionid','credential','signature','sign'}
        if any(key.casefold() in sensitive or key.casefold().startswith(('x-amz-', 'x-goog-'))
               for key,_ in parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=100)):
            raise ValueError()
    except (TypeError, ValueError):
        fail('inventory_purchase_supplier_url_invalid', 'رابط منتج المورد يجب أن يكون رابط HTTPS صالحًا دون بيانات دخول', 422)
    return value


def _allocate_cents(total, weights):
    """Largest remainder using exact integers; ties resolved in input order."""
    denominator = sum(weights)
    shares = [divmod(total * weight, denominator) for weight in weights]
    result = [q for q, _ in shares]
    for index in sorted(range(len(shares)), key=lambda i: (-shares[i][1], i))[:total - sum(result)]:
        result[index] += 1
    return result


def allocate_landed_costs(lines, costs):
    """Invoice-included charges/discount only; confirmed tax is not inferred."""
    amounts = {key: money(costs[key], zero=True) for key in ('shipping', 'discount', 'payment_fee')}
    weights = [int(Decimal(line['net']) * 100) for line in lines]
    if int(amounts['discount'] * 100) > sum(weights):
        fail('inventory_purchase_discount_exceeded', 'الخصم يتجاوز صافي قيمة البضائع', 422)
    shares = {key: _allocate_cents(int(value*100), weights) for key, value in amounts.items()}
    normalized = []; totals = {key:Decimal(0) for key in ('net','tax','gross')}
    for index, line in enumerate(lines):
        allocation = {key: Decimal(values[index])/100 for key, values in shares.items()}
        cents = weights[index] + shares['shipping'][index] + shares['payment_fee'][index] - shares['discount'][index]
        # Physical writer supports positive two-decimal unit costs only.
        if cents < line['quantity']:
            fail('inventory_purchase_landed_cost_invalid', 'التكلفة الموزعة يجب ألا تقل عن هللة لكل قطعة', 422)
        net = money(Decimal(cents)/100); tax = money(line['tax'], zero=True)
        values = {'net':net, 'tax':tax, 'gross':money(net + tax)}
        for key, value in values.items():
            totals[key] += value
            money(totals[key], zero=True)
        normalized.append({**line, 'merchandise_net':line['net'],
            'landed_cost_allocation':{key:fmt(value) for key,value in allocation.items()},
            'landed_unit_cost':format(net / line['quantity'], '.6f'),
            **{key:fmt(value) for key,value in values.items()}})
    return normalized, totals, {key:fmt(value) for key,value in amounts.items()}


def normalize_purchase_payload(payload):
    payload = compatible_payload(payload)
    # Preserve old durable request hashes after optional schema insertion.
    for key in ('supplier_invoice_number', 'receipt_tracking_version', 'landed_costs', 'invoice_currency', 'exchange_rate'):
        if payload.get(key) is None:
            payload.pop(key, None)
    for line in payload['lines']:
        for key in ('supplier_product_url', 'unit_price', 'line_total'):
            if line.get(key) is None:
                line.pop(key, None)
    if 'receipt_tracking_version' in payload and (
            type(payload['receipt_tracking_version']) is not int or payload['receipt_tracking_version'] != 1):
        fail('inventory_receipt_tracking_invalid', 'إصدار تتبع الاستلام غير صالح', 422)
    if 'landed_costs' in payload:
        costs = payload['landed_costs']
        if not isinstance(costs, dict) or set(costs) != {'shipping','discount','payment_fee'}:
            fail('inventory_purchase_landed_cost_invalid', 'حدد الشحن والخصم ورسوم الدفع بدقة', 422)
    source_currency(payload)
    if ('landed_costs' in payload or precise(payload) or any(l.get('supplier_product_url') is not None for l in payload['lines'])) and payload.get('receipt_tracking_version') != 1:
        fail('inventory_receipt_tracking_required', 'استخدم دورة شراء المخزون ذات الاستلام المنفصل', 422)
    return payload


def purchase_confirmation_digest(preview):
    # The preview includes canonical invoice identity, computed totals, and
    # catalogue snapshots. Exclude only the server-assigned timestamp.
    return digest(['inventory-purchase-confirmation-v1', {k:v for k,v in preview.items() if k != 'recorded_at'}])


def require_confirmation(result, confirmation_digest):
    if confirmation_digest is not None and confirmation_digest != purchase_confirmation_digest(result):
        fail('inventory_purchase_preview_changed', 'تغيرت بيانات الشراء بعد المعاينة؛ أعد تأكيد الفاتورة', 409)


async def preview_purchase(db, owner, actor, payload, *, source='mezan2', clock=None):
    """No claim, obligation, payment or stock movement; compile on a private copy."""
    payload = normalize_purchase_payload(payload)
    if payload.get('expected_session_scope') != digest([owner, actor]):
        fail('operational_actor_scope_changed', 'تغير نطاق الحساب؛ أعد فتح الصفحة', 409)
    state = deepcopy(await read(db, owner))
    prior = replay(state, 'inventory_purchase:'+actor, payload)
    if prior is not None:
        return prior
    invoice = await compile_purchase(db, owner, actor, payload, state, clock or now(), source)
    return purchase_view(state, invoice)


async def compile_purchase(db, owner, actor, payload, state, stamp, source):
    await active_gate(db, owner, state)
    supplier = await entity(db, owner, 'supplier', payload['supplier_id'], 'SAR')
    from operational_invoice_numbers import references, next_purchase_number, manual_reference_used
    automatic = 'supplier_invoice_number' in payload
    ref = payload.get('invoice_number', '').strip()
    supplier_ref = payload['supplier_invoice_number'].strip() if automatic else ref
    new_invoice = payload.get('landed_costs') is not None or any(l.get('supplier_product_url') is not None for l in payload['lines'])
    if new_invoice and not supplier_ref:
        fail('inventory_purchase_supplier_reference_required', 'أدخل مرجع فاتورة المورد حتى لا تتكرر المشتريات', 422)
    if automatic and ref:
        fail('inventory_invoice_number_invalid', 'رقم ميزان يصدر تلقائيًا؛ أدخل مرجع المورد في خانته', 422)
    try:
        issued = date.fromisoformat(payload['invoice_date'])
        if (not automatic and not ref) or issued > instant(stamp).astimezone(ZoneInfo('Asia/Riyadh')).date() or issued < instant(state['started_at']).astimezone(ZoneInfo('Asia/Riyadh')).date():
            raise ValueError()
    except (ValueError, TypeError):
        fail('inventory_invoice_date_invalid', 'أدخل رقم وتاريخ فاتورة ضمن فترة التشغيل')
    invoices = state.setdefault('inventory_purchases', [])
    other = [p for c in state.get('customer_exchanges', []) for p in c['purchases']]
    def same_ref(value):
        return isinstance(value, str) and value.strip().casefold() == supplier_ref.casefold()
    if manual_reference_used(state, supplier['id'], supplier_ref) or (supplier_ref and any(
            p['supplier_id']==supplier['id'] and any(same_ref(value) for value in references(p)) for p in invoices+other)):
        fail('inventory_invoice_duplicate', 'فاتورة المورد مسجلة بالفعل')
    external_rows = await rows(db, owner, 'mezan_supplier_invoices_v2')
    if supplier_ref and any(r.get('supplier_id')==supplier['id'] and same_ref(r.get('invoice_number'))
           for r in external_rows):
        fail('inventory_invoice_existing_mz2', 'الفاتورة موجودة في ميزان 2؛ لا يمكن تسجيلها مرة أخرى')
    lines = payload['lines']
    if not lines:
        fail('inventory_lines_invalid', 'اختر المنتجات دون تكرار البنود')
    # Configured lines use canonical product/option metadata below. Legacy
    # variant labels are not their identity and must not block this path.
    available = {line_identity(r):r for r in await catalog(db, owner,
        components_only=all(line.get('purchase_configuration') for line in lines))}
    from operational_purchase_metadata import products, locations, describe, require_inventory_option_policy
    tracked = payload.get('receipt_tracking_version') == 1
    landed = payload.get('landed_costs')
    currency, rate = source_currency(payload)
    exact = precise(payload)
    if tracked:
        bases={(p['kind'],p['id']):p for p in await products(db,owner,inventory_purchase=True)}
    else:
        bases={(p['kind'],p['id']):p for p in await products(db,owner)}
    bases.update({(p['kind'],p['id']):p for p in available.values() if p['kind']=='component'})
    location_rows=await locations(db,owner)
    normalized = []; identities=set(); totals = {key:Decimal(0) for key in ('net','tax','gross')}
    for line in lines:
        url = supplier_url(line.get('supplier_product_url'))
        base_product = bases.get((line['kind'], line['item_id']))
        if line['kind'] == 'product' and (landed is not None or url is not None) and not base_product:
            fail('inventory_item_not_mz2', 'المنتج غير متاح في ميزان 2', 422)
        if base_product and line['kind'] == 'product':
            if base_product.get('salla_hidden') or landed is not None or url is not None:
                if not supplier_ref:
                    fail('inventory_purchase_supplier_reference_required', 'أدخل مرجع فاتورة المورد حتى لا تتكرر المشتريات', 422)
                if base_product.get('purchase_nonphysical'):
                    fail('inventory_purchase_nonphysical', 'هذا المنتج لا يقبل مسار شراء مخزون مادي', 422)
                if not tracked:
                    fail('inventory_receipt_tracking_required', 'استخدم دورة شراء المخزون ذات الاستلام المنفصل', 422)
                config = line.get('purchase_configuration')
                if not isinstance(config, dict) or 'deferred_option_ids' not in config:
                    fail('inventory_purchase_configuration_required', 'حدد مواصفات اللون والمقاس الفعليين لهذا البند', 422)
                if base_product.get('purchase_variant_count') and not base_product.get('selection_combinations'):
                    fail('inventory_purchase_configuration_incomplete','تركيبات اللون والمقاس غير مكتملة في ميزان 2',422)
            require_inventory_option_policy(line, base_product)
            if base_product.get('inventory_option_policy_revision', 0) > 0 and not line.get('purchase_configuration'):
                fail('inventory_option_policy_changed', 'صُنفت خيارات هذا المنتج؛ أعد فتح الصنف وراجع مواصفاته قبل الحفظ', 409)
        item = await describe(db,owner,line,bases,location_rows,
            allow_missing_location=payload.get('receipt_tracking_version') == 1) if line.get('purchase_configuration') else available.get(line_identity(line))
        if not line.get('purchase_configuration') and line.get('location_id'):
            location=next((l for l in location_rows if l['id']==line['location_id']),None)
            if not location:fail('inventory_purchase_location_invalid','اختر موقعًا معتمدًا في ميزان 2',422)
            if item:item={**item,'location_id':location['id'],'location':location,'location_name':location['name']}
        quantity = line['quantity']
        if item is None:
            fail('inventory_item_not_mz2', 'المنتج أو خياره أو المكون غير متاح في ميزان 2؛ اختر الخيار الصحيح')
        if type(quantity) is not int or quantity <= 0 or quantity > 100000:
            fail('inventory_quantity_invalid', 'أدخل عدد وحدات صحيحًا أكبر من صفر', 422)
        identity=line_identity(item)
        if identity in identities:fail('inventory_lines_invalid','اختر المنتجات دون تكرار البنود')
        identities.add(identity)
        personalizations = personalize(line, quantity, item)
        unit_price, net, tax, price_metadata = price_line(line, quantity, rate, exact=exact)
        gross = money(net + tax)
        values = {'net':net,'tax':tax,'gross':gross}
        for key, value in values.items():
            totals[key] += value
            money(totals[key], zero=True)
        normalized.append({**{k:v for k,v in item.items() if k not in {'purchase_variant_count','purchase_nonphysical'}},'item_id':item['id'],'quantity':quantity,
            **({'supplier_product_url':url} if url is not None else {}),
            'personalizations':personalizations,
            'unallocated_quantity':quantity-sum(p['quantity'] for p in personalizations),
            'unit_price':unit_price, **price_metadata, **{key:fmt(value) for key,value in values.items()}})
    merchandise_net = totals['net']
    if exact:
        # Even zero charges require exact cent lots for later physical receipt.
        # The financial obligation, credits and receipts continue to use SAR.
        landed, source_landed = convert_costs(landed or ZERO_COSTS, rate)
    if landed is not None:
        normalized, totals, landed = allocate_landed_costs(normalized, landed)
    if automatic:
        ref = next_purchase_number(state, external_rows + [{'invoice_number':supplier_ref}])
        while manual_reference_used(state, supplier['id'], ref):
            ref = next_purchase_number(state, external_rows)
    identity = digest(['inventory-invoice',owner,supplier['id'],ref])
    invoice = {'id':identity,'obligation_id':'inventory-purchase:'+identity,
        'supplier_id':supplier['id'],'supplier_name':supplier['name'],
        'invoice_number':ref,**({'supplier_invoice_number':supplier_ref} if automatic else {}),
        'invoice_date':issued.isoformat(),'lines':normalized,
        **{key:fmt(value) for key,value in totals.items()}, 'currency':'SAR',
        'actor_id':actor,'recorded_at':stamp,'source':source,'note':payload.get('note',''),
        'receipt_basis':'actual_supplier_invoice_operational_only'}
    if payload.get('receipt_tracking_version') == 1:
        invoice['receipt_tracking_version'] = 1
    if landed is not None:
        invoice.update(landed_costs=landed, merchandise_net=fmt(merchandise_net))
    if exact:
        invoice.update(invoice_currency=currency, exchange_rate=format(rate, 'f'),
                       source_landed_costs=source_landed)
    return invoice


async def save_purchase(db, owner, actor, payload, *, source='mezan2', clock=None, confirmation_digest=None):
    payload = normalize_purchase_payload(payload)
    stamp = clock or now()
    await claim_movement(db, owner, actor, {**payload, '_operation':'inventory_purchase'})
    async def apply(state):
        prior = replay(state, 'inventory_purchase:'+actor, payload)
        if prior is not None:
            require_confirmation(prior, confirmation_digest)
            return prior
        invoice = await compile_purchase(db, owner, actor, payload, state, stamp, source)
        result = purchase_view(state, invoice)
        require_confirmation(result, confirmation_digest)
        state.setdefault('inventory_purchases', []).append(invoice)
        project_inventory(state)
        audit(state,actor,'inventory_purchase_saved',None,invoice,
              'فاتورة شراء مخزون تشغيلية' if payload.get('receipt_tracking_version') == 1 else 'فاتورة شراء واستلام مخزون تشغيلية',source,stamp)
        remember(state,'inventory_purchase:'+actor,payload,result)
        return result
    try:
        return await mutate(db,owner,apply)
    except HTTPException as exc:
        if isinstance(exc.detail,dict) and exc.detail.get('code') not in {'operational_request_conflict','operational_request_scope_conflict','operational_concurrent_change'}:
            exc.detail['not_applied']=True
        raise
