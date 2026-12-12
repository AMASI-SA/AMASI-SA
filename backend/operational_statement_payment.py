"""Owner-uploaded statements prove provider principal independently of capture time.

Order creation is an explicit recognition policy, not an invented capture date.
The immutable source/file dates remain available in each proof's sources.
"""
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re


def digest(value):
    """Keep the canonical store identity contract without its web/DB imports."""
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), default=str).encode()).hexdigest()


SCHEMA = 'operational_statement_payment_v1'
PREFIX = 'provider_statement_payment:'
BASIS = 'statement_order_created_at'
# Keep the existing financial statement scope; other importers are review-only.
PROVIDERS = frozenset({'salla', 'tabby', 'tamara'})
RESOLVED_PAYMENT_ISSUES = frozenset({
    'provider_original_capture_date_unproven', 'provider_capture_evidence_incomplete',
    'provider_capture_evidence_missing', 'provider_split_payment_review_required',
    'provider_payment_method_conflict', 'provider_payment_reference_missing',
    'provider_capture_original_basis_required', 'provider_capture_acquisition_pending',
})
MAX_DOCUMENTS = 128
MAX_ROWS = 20000
RIYADH = timezone(timedelta(hours=3))


def cash(value):
    if value is None or isinstance(value, bool):
        raise ValueError('provider_statement_amount_invalid')
    try:
        result = Decimal(str(value))
        if not result.is_finite() or abs(result) > Decimal('999999999999.99') or result != result.quantize(Decimal('.01')):
            raise ValueError('provider_statement_amount_invalid')
        return result
    except (InvalidOperation, TypeError):
        raise ValueError('provider_statement_amount_invalid') from None


def stamp(value):
    result = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise ValueError('provider_statement_date_invalid')
    return result


def proof_hash(record):
    return digest({key: value for key, value in record.items() if key != 'proof_hash'})


def statement_records(value):
    """Validated saved proofs for both state and read-only report consumers."""
    engine = value.get('engine', value.get('details', value))
    owner = value.get('owner_id')
    for key, record in engine.get('facts', {}).items():
        if not isinstance(key, str) or not key.startswith(PREFIX) or not isinstance(record, dict):
            continue
        try:
            if (record.get('schema') != SCHEMA or record.get('recognition_basis') != BASIS
                    or not record.get('owner_id') or owner is not None and owner != record['owner_id']
                    or record.get('provider') not in PROVIDERS or not record.get('order_id')
                    or key != PREFIX + record['order_id'] + ':' + record['provider']
                    or not isinstance(record.get('order_number'), str) or not record['order_number']
                    or record.get('obligation_id') not in {'provider:' + record['order_id'], 'provider:' + record['order_id'] + ':' + record['provider']}
                    or not isinstance(record.get('currency'), str) or len(record['currency']) != 3
                    or not record['currency'].isascii() or record['currency'].upper() != record['currency']
                    or cash(record.get('amount')) <= 0
                    or not 0 <= cash(record.get('refunded_amount', '0')) <= cash(record['amount'])
                    or record.get('business_date') != stamp(record['order_created_at']).astimezone(RIYADH).date().isoformat()
                    or not isinstance(record.get('sources'), list) or not 0 < len(record['sources']) <= MAX_ROWS
                    or not all(isinstance(source, dict) for source in record['sources'])
                    or record.get('proof_hash') != proof_hash(record)):
                continue
            if (min(cash(record.get(field)) for field in ('fee_net', 'fee_vat', 'fee_total')) < 0
                    or cash(record['fee_net']) + cash(record['fee_vat']) != cash(record['fee_total'])):
                continue
            if any(not all(isinstance(source.get(field), str) and re.fullmatch(r'[a-f0-9]{64}', source[field])
                           for field in ('file_hash', 'row_fingerprint', 'statement_id'))
                   or stamp(source.get('file_received_at')) < stamp(record['order_created_at'])
                   or cash(source.get('principal_amount')) <= 0 for source in record['sources']):
                continue
            from operational_statement_fx import record_basis
            conversion = record_basis(record)
            principal_field = 'statement_amount' if conversion else 'amount'
            if any(sum((cash(source.get(field)) for source in record['sources']), Decimal(0)) != cash(record[target])
                   for field, target in (('principal_amount', principal_field), ('fee_net', 'fee_net'), ('fee_vat', 'fee_vat'), ('fee_total', 'fee_total'))):
                continue
            yield record
        except (ValueError, TypeError, KeyError):
            continue


def statement_record(value, order_id, provider):
    engine = value.get('engine', value.get('details', value))
    key = PREFIX + str(order_id) + ':' + str(provider)
    row = engine.get('facts', {}).get(key)
    scoped = {'facts': {key: row}} if row is not None else {'facts': {}}
    if value.get('owner_id') is not None:
        scoped = {'owner_id': value['owner_id'], 'engine': scoped}
    return next(statement_records(scoped), None)


def statement_index(documents, owner, as_of, *, state=None):
    """Deduplicate complete file groups; never sum ambiguous weekly overlap."""
    from operational_demand_refresh import calculation_checkpoint
    from operational_provider_statement_reconciliation import _validate_document
    from operational_statement_payment_approval import payment_proof_approval
    authority = state or {'owner_id': owner}
    if not isinstance(documents, list) or len(documents) > MAX_DOCUMENTS:
        raise ValueError('provider_statement_source_limit')
    groups = defaultdict(list)
    seen, count = {}, 0
    for document in documents:
        calculation_checkpoint()
        if not isinstance(document, dict) or document.get('owner_id') != owner:
            continue  # A foreign file is never evidence for this owner.
        data = _validate_document(document, owner)
        if data.get('provider') not in PROVIDERS or data.get('schema_version') != 'operational_statement_v1':
            continue
        approval = payment_proof_approval(authority, document, owner)
        if not approval['approved']:
            continue
        approved_at = document['uploaded_at']
        if document.get('uploaded_by') != owner:
            record = authority.get('provider_statement_reconciliation', {}).get('payment_proof_approvals', {}).get(document['id'], {})
            approved_at = record.get('approved_at')
        if stamp(approved_at) > stamp(as_of):
            continue
        if document['id'] in seen:
            if seen[document['id']] != document['content_hash']:
                raise ValueError('provider_statement_identity_conflict')
            continue
        seen[document['id']] = document['content_hash']
        received = stamp(document['uploaded_at'])
        if received > stamp(as_of):
            continue
        count += len(data['rows'])
        if count > MAX_ROWS:
            raise ValueError('provider_statement_source_limit')
        file_groups = defaultdict(list)
        for row in data['rows']:
            calculation_checkpoint()
            if row.get('event_type') != 'sale' or not row.get('order_number') or row.get('blockers'):
                continue
            if row.get('provider') != data['provider'] or row['provider'] not in PROVIDERS:
                continue
            principal = cash(row.get('principal_amount'))
            if principal <= 0:
                continue
            currency = row.get('native_currency')
            if not isinstance(currency, str) or len(currency) != 3 or not currency.isascii() or currency.upper() != currency:
                continue
            fee_net, fee_vat, fee_total = (cash(row.get(k)) for k in ('fee_net', 'fee_vat', 'fee_total'))
            if min(fee_net, fee_vat, fee_total) < 0 or fee_net + fee_vat != fee_total:
                continue
            source = {key: deepcopy(row.get(key)) for key in (
                'row_fingerprint', 'event_reference', 'event_date', 'payment_method', 'plan_id',
                'principal_amount', 'fee_net', 'fee_vat', 'fee_total')}
            source.update(statement_id=document['id'], file_hash=data['file_hash'],
                statement_reference=data.get('statement_reference'), statement_date=data.get('statement_date'),
                file_received_at=document['uploaded_at'], principal_authorized_by=owner,
                principal_authorized_at=approved_at)
            file_groups[str(row['order_number']), row['provider'], currency].append(source)
        for pair, rows in file_groups.items():
            # Intakes already flag indistinguishable repeated rows. Reject them
            # again here so a malformed historical document cannot add money.
            if len({r['row_fingerprint'] for r in rows}) != len(rows):
                continue
            terms = tuple(format(sum((cash(r[field]) for r in rows), Decimal(0)), '.2f')
                          for field in ('principal_amount', 'fee_net', 'fee_vat', 'fee_total'))
            groups[pair].append({'terms': terms, 'sources': rows})
    index = defaultdict(list)
    for (number, provider, currency), values in groups.items():
        # Each file describes its own rows; equal re-exports are one effect.
        # Distinct reference-bound parts may be added, unreferenced conflicts
        # remain explicit exceptions rather than guessed installments.
        by_terms = {}
        for value in values:
            by_terms.setdefault(value['terms'], value)
        chosen = list(by_terms.values())
        if len(chosen) > 1:
            rows = [row for value in chosen for row in value['sources']]
            refs = [row.get('event_reference') for row in rows]
            if not all(refs) or len(set(refs)) != len(refs):
                index[number].append({'provider': provider, 'currency': currency,
                    'issue': 'provider_statement_overlap_ambiguous'})
                continue
        rows = [row for value in chosen for row in value['sources']]
        amounts = {field: format(sum((cash(row[field]) for row in rows), Decimal(0)), '.2f')
                   for field in ('principal_amount', 'fee_net', 'fee_vat', 'fee_total')}
        index[number].append({'provider': provider, 'currency': currency, **amounts,
                              'sources': sorted(rows, key=lambda r: (r['statement_id'], r['row_fingerprint']))})
    return dict(index)


def with_statement_payments(state, sources, as_of):
    """Attach exact per-provider proof without altering caller-owned inputs."""
    documents = sources.get('provider_statements') or []
    retained = list(statement_records(state))
    raw_proofs = {key: value for key, value in state.get('engine', {}).get('facts', {}).items()
                  if isinstance(key, str) and key.startswith(PREFIX)}
    valid_keys = {PREFIX + record['order_id'] + ':' + record['provider'] for record in retained}
    invalid_orders = set()
    for key, value in raw_proofs.items():
        if key not in valid_keys:
            invalid_orders.add(key[len(PREFIX):].rsplit(':', 1)[0])
            if isinstance(value, dict) and value.get('order_id'):
                invalid_orders.add(str(value['order_id']))
    retained_by_number = defaultdict(list)
    retained_by_identity = defaultdict(list)
    from operational_statement_fx import FIELDS as FX_FIELDS, normalize_share
    from operational_provider_balance_sar import usable_bases
    saved_bases = None
    for record in retained:
        retained_by_number[record['order_number']].append(record)
        retained_by_identity[record['order_id']].append(record)
    if not documents and not raw_proofs:
        return sources
    indexed = statement_index(documents, state['owner_id'], as_of, state=state)
    # A frozen accepted proof cannot disappear merely because a later source
    # batch has no documents. Route native re-observation through the same
    # obligation identity; never create a second parent claim.
    for record in retained:
        shares = indexed.setdefault(record['order_number'], [])
        if not any(row['provider'] == record['provider'] for row in shares):
            shares.append({'provider': record['provider'], 'currency': record['currency'],
                'principal_amount': record['amount'], **{key: deepcopy(record[key]) for key in
                    ('fee_net', 'fee_vat', 'fee_total', 'sources', *FX_FIELDS) if key in record}})
    orders, issues, accepted = [], deepcopy(sources.get('issues', [])), set()
    numbers = defaultdict(int)
    for order in sources.get('orders', []):
        numbers[str(order.get('order_number'))] += 1
    for source in sources.get('orders', []):
        number = str(source.get('order_number'))
        saved_bindings = [*retained_by_number.get(number, []), *retained_by_identity.get(str(source.get('id')), [])]
        identity_problem = 'provider_statement_proof_invalid' if str(source.get('id')) in invalid_orders else None
        try:
            if not identity_problem and any(record['order_id'] != str(source.get('id'))
                    or record['order_number'] != number or record['currency'] != source.get('currency')
                    or stamp(record['order_created_at']) != stamp(source.get('created_at')) for record in saved_bindings):
                identity_problem = 'provider_statement_identity_conflict'
        except (ValueError, TypeError):
            identity_problem = 'provider_statement_identity_conflict'
        if identity_problem:
            order = deepcopy(source)
            payment = deepcopy(order.get('payment') or {})
            payment['statement_basis'] = {'schema': SCHEMA, 'owner_id': state['owner_id'],
                'order_id': str(order['id']), 'order_number': number, 'currency': order.get('currency'),
                'shares': [], 'review_code': identity_problem}
            order['payment'] = payment
            orders.append(order)
            continue
        shares = indexed.get(number)
        if not shares or numbers[number] != 1:
            orders.append(source)
            continue
        order = deepcopy(source)
        try:
            if not stamp(state['started_at']) < stamp(order['created_at']) <= stamp(as_of):
                orders.append(source)
                continue
            if any(share.get('issue') for share in shares):
                raise ValueError('provider_statement_overlap_ambiguous')
            if any(share['currency'] != order['currency'] for share in shares):
                if saved_bases is None:
                    saved_bases = usable_bases(state)
                proofs = {r['provider']: r for r in retained_by_identity.get(str(order['id']), [])}
                shares = [normalize_share(state, order, share, saved_bases=saved_bases,
                                          retained=proofs.get(share['provider'])) for share in shares]
            total = cash(order.get('statement_order_total', (order.get('payment') or {}).get('gross')))
            wallet = order.get('statement_wallet') or {}
            if not wallet:
                retained_wallets = {record.get('wallet_amount') for record in retained_by_number.get(number, [])
                    if record.get('wallet_proven') is True and record['order_id'] == str(order['id'])
                    and record['currency'] == order['currency'] and stamp(record['order_created_at']) == stamp(order['created_at'])
                    and record.get('order_total') == format(total, '.2f')}
                if len(retained_wallets) > 1:
                    raise ValueError('provider_statement_order_total_conflict')
                if retained_wallets:
                    wallet = {'amount': retained_wallets.pop(), 'source': 'canonical_customer_wallet'}
            wallet_amount = cash(wallet['amount']) if wallet.get('source') == 'canonical_customer_wallet' else Decimal(0)
            if wallet_amount < 0 or sum((cash(s['principal_amount']) for s in shares), wallet_amount) > total:
                raise ValueError('provider_statement_order_total_conflict')
            if order.get('bank_credit'):
                raise ValueError('provider_statement_nonplatform_overlap')
            if order.get('cod_required'):
                cod = state.get('engine', {}).get('facts', {}).get('cod_collection:' + str(order['id'])) or {}
                claim = state.get('engine', {}).get('obligations', {}).get('cod:' + str(order['id'])) or {}
                if (sum((cash(s['principal_amount']) for s in shares), wallet_amount) != total
                        or cash(cod.get('amount', '0')) > 0 or cash(claim.get('confirmed', '0')) > 0):
                    raise ValueError('provider_statement_nonplatform_overlap')
                # An uncollected COD expectation is not customer cash. A full
                # statement/wallet proof supersedes that stale payment label.
                order['cod_required'], order['cod_amount'] = False, '0.00'
                order.pop('cod', None)
            if any(stamp(row['file_received_at']) < stamp(order['created_at']) for s in shares for row in s['sources']):
                raise ValueError('provider_statement_date_invalid')
            payment = deepcopy(order.get('payment') or {})
            payment['statement_basis'] = {'schema': SCHEMA, 'owner_id': state['owner_id'],
                'order_id': str(order['id']), 'order_number': number, 'currency': order['currency'],
                'order_total': format(total, '.2f'), 'wallet_amount': format(wallet_amount, '.2f'),
                'wallet_proven': bool(wallet), 'shares': shares}
            order['payment'] = payment
            accepted.add(str(order['id']))
            orders.append(order)
        except (ValueError, TypeError, KeyError) as exc:
            issues.append({'code': str(exc), 'source_id': str(order['id']), 'order_number': number,
                           'scope': 'provider_payment'})
            if shares:
                # Rejected new files cannot reopen a native route beside an
                # already accepted statement obligation.
                held = deepcopy(source)
                held['payment'] = {**deepcopy(source.get('payment') or {}), 'statement_basis': {
                    'schema': SCHEMA, 'owner_id': state['owner_id'], 'order_id': str(source['id']),
                    'order_number': number, 'currency': source.get('currency'), 'shares': [], 'review_code': str(exc)}}
                orders.append(held)
            else:
                orders.append(source)
    # Statement proof replaces only the payment normalizer's admission gaps
    # for that exact order. Other orders/source families stay untouched.
    issues = [issue for issue in issues if not (str(issue.get('source_id')) in accepted
              and issue.get('code') in RESOLVED_PAYMENT_ISSUES)]
    return {**sources, 'orders': orders, 'issues': issues}
