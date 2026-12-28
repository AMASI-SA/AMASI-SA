"""Independent purchase drafts; never stored in the payable/stock aggregate."""
from copy import deepcopy

from bson import BSON
from pymongo.errors import DuplicateKeyError

from operational_balance_inventory import compile_purchase, normalize_purchase_payload
from operational_balance_store import check_authorization, digest, fail, now, read
from operational_invoice_numbers import references

DRAFTS = 'mz2_operational_inventory_purchase_drafts_v1'
MAX_DRAFT_BYTES = 2 * 1024 * 1024


def _key(owner, draft_id):
    return digest(['inventory-purchase-draft-v1', owner, draft_id])


def _registered(state, body):
    ref = (body.get('supplier_invoice_number') or body.get('invoice_number') or '').strip().casefold()
    return bool(ref) and any(
        invoice.get('supplier_id') == body['supplier_id'] and
        any(isinstance(value, str) and value.strip().casefold() == ref for value in references(invoice))
        for invoice in state.get('inventory_purchases', [])
    )


def _view(doc, *, registered=False):
    return {
        'draft_id': doc['draft_id'], 'revision': doc['revision'],
        'saved_at': doc['saved_at'], 'status': 'registered' if registered else 'draft',
        'payload': deepcopy(doc['payload']), 'preview': deepcopy(doc['preview']),
        'financial_effect': 'none', 'physical_receipt_recorded': False,
    }


async def save_draft(db, owner, actor, draft_id, expected_revision, payload, *, source='mezan2', clock=None):
    payload = normalize_purchase_payload(payload)
    if payload.get('expected_session_scope') != digest([owner, actor]):
        fail('operational_actor_scope_changed', 'تغير نطاق الحساب؛ أعد فتح الصفحة', 409)
    col = db[DRAFTS]
    key = _key(owner, draft_id)
    previous = await col.find_one({'_id': key, 'owner_id': owner})
    state = await read(db, owner)
    if _registered(state, payload):
        fail('inventory_invoice_duplicate', 'فاتورة المورد مسجلة بالفعل', 409)
    if previous and previous['revision'] == expected_revision + 1 and previous['payload'] == payload:
        # Same request after an uncertain response: no second draft revision.
        return _view(previous)
    if expected_revision != (previous['revision'] if previous else 0):
        fail('inventory_purchase_draft_conflict', 'تغيرت المسودة؛ افتح أحدث نسخة قبل الحفظ', 409)
    stamp = clock or now()
    preview = await compile_purchase(db, owner, actor, payload, deepcopy(state), stamp, source)
    # No payable identity, invoice sequence, receiving or payment capability is
    # persisted in the draft; the approval path must compile again from source.
    snapshot = {k: deepcopy(preview[k]) for k in (
        'supplier_id', 'supplier_name', 'invoice_date', 'lines', 'net', 'tax', 'gross',
        'currency', 'invoice_currency', 'exchange_rate', 'source_landed_costs',
        'landed_costs', 'merchandise_net') if k in preview}
    doc = {'_id': key, 'owner_id': owner, 'actor_id': actor, 'draft_id': draft_id,
           'revision': expected_revision + 1, 'saved_at': stamp,
           'payload': payload, 'preview': snapshot}
    if len(BSON.encode(doc)) > MAX_DRAFT_BYTES:
        fail('inventory_purchase_draft_too_large', 'المسودة كبيرة؛ قسّمها إلى فواتير مستقلة', 422)
    await check_authorization()
    if previous is None:
        try:
            await col.insert_one(doc)
        except DuplicateKeyError:
            fail('inventory_purchase_draft_conflict', 'تغيرت المسودة؛ افتح أحدث نسخة قبل الحفظ', 409)
    else:
        result = await col.replace_one({'_id': key, 'owner_id': owner, 'revision': expected_revision}, doc)
        if result.matched_count != 1:
            fail('inventory_purchase_draft_conflict', 'تغيرت المسودة؛ افتح أحدث نسخة قبل الحفظ', 409)
    return _view(doc)


async def load_draft(db, owner, draft_id):
    doc = await db[DRAFTS].find_one({'_id': _key(owner, draft_id), 'owner_id': owner})
    if doc is None:
        fail('inventory_purchase_draft_missing', 'مسودة الشراء غير موجودة', 404)
    return _view(doc, registered=_registered(await read(db, owner), doc['payload']))


async def list_drafts(db, owner, offset=0, limit=50):
    # Read only page summaries, never the full invoice or a financial report.
    projection = {'_id': 0, 'draft_id': 1, 'revision': 1, 'saved_at': 1,
                  'payload.supplier_id': 1, 'payload.invoice_number': 1,
                  'payload.supplier_invoice_number': 1, 'preview.supplier_name': 1,
                  'preview.invoice_date': 1, 'preview.gross': 1, 'preview.invoice_currency': 1}
    rows = await db[DRAFTS].find({'owner_id': owner}, projection).sort(
        [('saved_at', -1), ('draft_id', 1)]).skip(offset).limit(limit+1).to_list(limit+1)
    state = await read(db, owner)
    return {'items': [{
        'draft_id': row['draft_id'], 'revision': row['revision'], 'saved_at': row['saved_at'],
        'supplier_name': row['preview']['supplier_name'], 'invoice_date': row['preview']['invoice_date'],
        'invoice_number': row['payload'].get('supplier_invoice_number') or row['payload'].get('invoice_number'),
        'gross': row['preview']['gross'], 'currency': 'SAR',
        'status': 'registered' if _registered(state, row['payload']) else 'draft',
    } for row in rows[:limit]], 'next_offset': offset+limit if len(rows)>limit else None}
