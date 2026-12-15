"""Explicit accountant receipt confirmation, independent of bank import rows.

The legacy Android picker requires a nonempty approval-choice list. Its
receipt-only choice is context-bound and visibly labeled; it is never inserted
into a statement collection or represented as a matched bank movement.
"""
from operational_balance_store import digest, fail
from store_delivery_bank_identity import find_collection_bank, require_saved_bank_identity, SNAPSHOT_FIELDS

PREFIX = 'receipt-confirmation:'
BASIS = 'accountant_receipt_confirmation'
LABEL = 'اعتماد الإيصال دون مطابقة كشف البنك'


def is_receipt_confirmation(reference):
    return reference is None or isinstance(reference, str) and reference.startswith(PREFIX)


def choice_id(owner, actor, review, started_at):
    return PREFIX + digest([owner, actor, 'operational-driver-receipt-confirmation-v1',
        started_at, review.get('id'), review.get('assignment_id'), review.get('revision', 1),
        review.get('payment_method'), review.get('amount'), review.get('bank_account_id'),
        review.get('receipt_reference'), {key: review.get(key) for key in SNAPSHOT_FIELDS}])


async def receiving_bank(db, owner, review, collection):
    bank = await find_collection_bank(db, owner, review.get('bank_account_id'))
    if bank is None or bank.get('bank_financial_source') != 'operational':
        fail('driver_payment_bank_context_changed')
    require_saved_bank_identity(bank, review, collection)
    return bank


def approval_choice(owner, actor, review, state, value):
    return {'id': choice_id(owner, actor, review, state['started_at']),
        'option_type': 'receipt_confirmation', 'amount': value,
        'bank_account_id': review['bank_account_id'], 'movement_date': None,
        'reference': LABEL, 'description': 'مراجعة الإيصال فقط؛ لا يثبت ربطه بحركة كشف بنك.',
        'source_namespace': 'store_delivery_receipts'}


async def proof(db, *, owner, actor, review, collection, receipt, state, reference):
    if reference is not None and reference != choice_id(owner, actor, review, state['started_at']):
        fail('operational_driver_receipt_confirmation_context_changed', 'تغيرت بيانات الإيصال؛ أعد فتح خيارات الاعتماد')
    bank = await receiving_bank(db, owner, review, collection)
    return bank, None, {'source_namespace': 'store_delivery_receipts',
        'source_record_id': receipt['token'],
        'source_revision': digest([owner, BASIS, review['id'], review.get('revision', 1),
            bank['id'], {key: bank.get(key) for key in SNAPSHOT_FIELDS}, receipt['sha256'], state['started_at']]),
        'approval_basis': BASIS, 'bank_reconciliation_status': 'unmatched'}


def decision_note(note):
    canonical = 'تم اعتماد إيصال التحويل دون ربط بحركة كشف البنك.'
    # These are canned strings sent by older clients, not reviewer-entered
    # evidence that a statement was matched. Save the actual decision basis.
    if note in {'', 'تمت المطابقة', 'تمت مطابقة الإيصال',
                'تمت مطابقة إيصال التحويل مع حركة البنك الواردة.'}:
        return canonical
    return canonical + ' ملاحظة المراجع: ' + note
