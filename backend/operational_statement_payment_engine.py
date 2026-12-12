"""Statement-backed principal and fee proofs, committed by the normal balance CAS."""
from copy import deepcopy
from decimal import Decimal

from operational_balance_store import digest
from operational_statement_payment import BASIS, PREFIX, RIYADH, SCHEMA, cash, proof_hash, stamp


def context(state):
    from operational_demand_refresh import calculation_checkpoint
    facts = state['engine']['facts']
    result = {'claims': {}, 'claims_by_order': {}, 'captures': {}, 'refunds': {}, 'refund_facts': {},
              'pages': {}, 'allocated': {}, 'manual': set(), 'collections': {}, 'gross_by_order': {}, 'nonplatform': set()}
    for key, row in state['engine']['obligations'].items():
        calculation_checkpoint()
        if row.get('kind') == 'cod' and cash(row.get('confirmed', '0')) > 0:
            result['nonplatform'].add(str(row.get('order_id') or key.removeprefix('cod:')))
        if row.get('kind') != 'provider' or row.get('superseded') or row.get('derived_credit'):
            continue
        party = row.get('party_id')
        oid = str(row.get('order_id') or key.removeprefix('provider:').removesuffix(':' + str(party)))
        result['claims'].setdefault((oid, party), []).append(key)
        result['claims_by_order'].setdefault(oid, {})[party] = result['claims'][oid, party]
    for key, row in facts.items():
        calculation_checkpoint()
        if not isinstance(row, dict):
            continue
        if key.startswith('cod_collection:') and cash(row.get('amount', '0')) > 0:
            result['nonplatform'].add(key.removeprefix('cod_collection:'))
        oid = str(row.get('order_id') or '')
        if key.startswith('capture:') and oid:
            pair = oid, row.get('provider')
            result['captures'][pair] = result['captures'].get(pair, Decimal(0)) + cash(row['amount'])
        elif key.startswith('refund:') and oid:
            pair = oid, key.split(':', 2)[1]
            result['refunds'][pair] = result['refunds'].get(pair, Decimal(0)) + cash(row['amount'])
            result['refund_facts'].setdefault(pair, {})[key] = row
        elif key == 'provider_order_balance:' + oid:
            result['pages'][oid, row.get('provider')] = row
    for movement in state.get('movements', []):
        calculation_checkpoint()
        if movement.get('automatic_order_bank') is True and movement.get('order_id'):
            result['nonplatform'].add(str(movement['order_id']))
        if movement.get('order_id'):
            result['manual'].add(str(movement['order_id']))
        for allocation in movement.get('allocations', []):
            key = allocation.get('obligation_id')
            result['allocated'][key] = result['allocated'].get(key, Decimal(0)) + cash(allocation['amount'])
    for case in state.get('customer_collections', []):
        calculation_checkpoint()
        if case.get('status') == 'confirmed' and case.get('destination_type') == 'provider':
            result['collections'].setdefault((str(case.get('order_id')), case.get('destination_id')), []).append(case)
    for (oid, party), value in result['captures'].items():
        result['gross_by_order'].setdefault(oid, {})[party] = value
    for (oid, party), page in result['pages'].items():
        gross = result['gross_by_order'].setdefault(oid, {})
        gross[party] = max(gross.get(party, Decimal(0)), cash(page['paid']))
    for (oid, party), keys in result['claims'].items():
        gross = result['gross_by_order'].setdefault(oid, {})
        gross[party] = max(gross.get(party, Decimal(0)), cash(state['engine']['obligations'][keys[0]]['confirmed'])
                           + result['refunds'].get((oid, party), Decimal(0)))
    from operational_statement_payment import statement_records
    for record in statement_records(state):
        result['gross_by_order'].setdefault(record['order_id'], {})[record['provider']] = max(
            cash(record['amount']), result['captures'].get((record['order_id'], record['provider']), Decimal(0)))
    return result


def _event(record):
    from operational_statement_fx import record_basis
    conversion = record_basis(record)
    principal = record['statement_amount'] if conversion else record['amount']
    source = record['sources'][0]
    identity = PREFIX + record['order_id'] + ':' + record['provider']
    event_key = 'statement_principal:' + digest([record['owner_id'], record['order_id'], record['provider']])
    return {'event_key': event_key, 'provider': record['provider'], 'order_id': record['order_id'],
        'native_currency': record.get('statement_currency', record['currency']), 'kind': 'capture', 'principal_amount': principal,
        **{key: record[key] for key in ('fee_net', 'fee_vat', 'fee_total')},
        'event_date': None, 'date_precision': 'snapshot_interval',
        'covered_event': {'kind': 'fact', 'id': identity, 'fingerprint': digest(record),
            'amount': principal, 'financial_effect': 'fee_only'},
        'source': {'file_hash': source['file_hash'],
            'row_fingerprint': source['row_fingerprint'] if len(record['sources']) == 1 else digest(record['sources']),
            'statement_ref': source.get('statement_reference') or 'file:' + source['file_hash'],
            'statement_payment_proof': record['proof_hash']},
        **({'statement_fx': deepcopy(conversion)} if conversion else {}),
        'confirmation': 'exact_match',
        'accepted_at': max((row.get('principal_authorized_at', row['file_received_at']) for row in record['sources']), key=stamp)}


def apply_statement_payment(state, order, now, put, issue, indexed, *, fee_only=False):
    basis = (order.get('payment') or {}).get('statement_basis')
    if not basis:
        return False
    oid = str(order['id'])
    engine, planned = state['engine'], []
    from operational_order_payment_events import entries, registry
    saved_payments = registry(state, oid) if fee_only else None
    receipt_totals = {}
    if saved_payments:
        for receipt in entries(state, oid):
            party = receipt['provider']
            receipt_totals[party] = receipt_totals.get(party, Decimal(0)) + cash(receipt['amount'])
    mutated = False
    try:
        if (basis.get('schema') != SCHEMA or basis.get('owner_id') != state['owner_id']
                or basis.get('order_id') != oid or basis.get('order_number') != str(order.get('order_number'))
                or basis.get('currency') != order['currency']):
            raise ValueError('provider_statement_identity_conflict')
        if basis.get('review_code'):
            raise ValueError(basis['review_code'])
        if oid in indexed['nonplatform']:
            raise ValueError('provider_statement_nonplatform_overlap')
        if not stamp(state['started_at']) < stamp(order['created_at']) <= now:
            return True
        shares = basis['shares']
        if len({row['provider'] for row in shares}) != len(shares):
            raise ValueError('provider_statement_identity_conflict')
        total = cash(basis['order_total'])
        by_provider = {row['provider']: cash(row['principal_amount']) for row in shares}
        payment = order.get('payment') or {}
        native = list(payment.get('split_captures', [])) if payment.get('split') else [
            {**capture, 'provider': payment.get('provider')} for capture in payment.get('captures', [])]
        native_totals = {}
        native_refs = {}
        for capture in native:
            party = capture.get('provider')
            ref, value = capture.get('id'), cash(capture.get('amount'))
            if not isinstance(ref, str) or not ref or value <= 0:
                raise ValueError('provider_statement_native_tender_review')
            candidate = party, value
            if ref in native_refs and native_refs[ref] != candidate:
                raise ValueError('provider_statement_native_tender_review')
            if ref not in native_refs:
                native_totals[party] = native_totals.get(party, Decimal(0)) + value
                native_refs[ref] = candidate
        if any((party in by_provider and value > by_provider[party])
               or (party not in by_provider and indexed['captures'].get((oid, party), Decimal(0)) < value)
               for party, value in native_totals.items()):
            raise ValueError('provider_statement_native_tender_review')
        if payment.get('refund_allocation_unresolved'):
            raise ValueError('provider_refund_execution_evidence_required')
        refund_updates = {}
        for refund in payment.get('refunds', []):
            if refund.get('status') not in {'executed', 'settled', 'Refund Executed', 'Settled'}:
                continue
            party = refund.get('provider') or (None if payment.get('split') else payment.get('provider'))
            if party not in by_provider or not refund.get('id'):
                raise ValueError('provider_refund_execution_evidence_required')
            ref_key = 'refund:' + party + ':' + str(refund['id'])
            fact = {'order_id': oid, 'amount': format(cash(refund['amount']), '.2f')}
            old_fact = engine['facts'].get(ref_key)
            if cash(fact['amount']) <= 0 or old_fact is not None and old_fact != fact:
                raise ValueError('provider_statement_existing_principal_conflict')
            refund_updates[ref_key] = fact
        # Include previously confirmed other-provider money in the order cap.
        existing_other = sum((value for party, value in indexed['gross_by_order'].get(oid, {}).items()
                              if party not in by_provider), Decimal(0))
        if sum(by_provider.values(), cash(basis['wallet_amount']) + existing_other) > total:
            raise ValueError('provider_statement_order_total_conflict')
        for share in shares:
            party, principal = share['provider'], cash(share['principal_amount'])
            keys = ([saved_payments['obligation_ids'][party]]
                    if saved_payments and party in saved_payments['obligation_ids'] else
                    indexed['claims'].get((oid, party), []))
            if fee_only and (not saved_payments or principal > receipt_totals.get(party, Decimal(0))):
                raise ValueError('provider_statement_existing_principal_conflict')
            if len(keys) > 1:
                raise ValueError('provider_statement_identity_conflict')
            key = keys[0] if keys else 'provider:' + oid + ':' + party
            previous = engine['obligations'].get(key) or {}
            if previous and (previous.get('party_type') != 'provider' or previous.get('direction') != 'receivable'):
                raise ValueError('provider_statement_existing_principal_conflict')
            refunds = dict(indexed['refund_facts'].get((oid, party), {}))
            refunds.update({key: value for key, value in refund_updates.items() if key.startswith('refund:' + party + ':')})
            refunded = sum((cash(value['amount']) for value in refunds.values()), Decimal(0))
            previous_record = engine['facts'].get(PREFIX + oid + ':' + party) or {}
            if (refunded < cash(previous_record.get('refunded_amount', '0'))
                    or any(key not in refunds for key in previous_record.get('refund_fact_ids', []))):
                raise ValueError('provider_statement_existing_principal_conflict')
            confirmed = principal - refunded
            if (confirmed < 0 or indexed['captures'].get((oid, party), Decimal(0)) > principal
                    or not fee_only and indexed['allocated'].get(key, Decimal(0)) > principal
                    or previous and previous.get('currency') != order['currency']):
                raise ValueError('provider_statement_existing_principal_conflict')
            old = cash(previous.get('confirmed', '0'))
            reattributed = None
            if not fee_only and old > confirmed and old + indexed['refunds'].get((oid, party), Decimal(0)) > principal:
                # A page total is not a provider-specific tender. A complete
                # statement split may correct that unallocated attribution,
                # while the original fact stays intact for audit.
                page = indexed['pages'].get((oid, party))
                if (not page or indexed['captures'].get((oid, party))
                        or indexed['allocated'].get(key) or oid in indexed['manual']):
                    raise ValueError('provider_statement_existing_principal_conflict')
                reattributed = {'obligation_id': key, 'previous_confirmed': previous['confirmed'],
                    'source_fact': 'provider_order_balance:' + oid}
            business_day = stamp(order['created_at']).astimezone(RIYADH).date().isoformat()
            record = {'schema': SCHEMA, 'recognition_basis': BASIS, 'owner_id': state['owner_id'],
                'order_id': oid, 'order_number': str(order['order_number']), 'provider': party,
                'currency': order['currency'], 'amount': format(principal, '.2f'),
                'refunded_amount': format(refunded, '.2f'), 'obligation_id': key,
                'refund_fact_ids': sorted(refunds),
                'business_date': business_day, 'order_created_at': order['created_at'],
                'order_total': basis['order_total'], 'wallet_amount': basis['wallet_amount'],
                'wallet_proven': basis['wallet_proven'],
                **{field: share[field] for field in ('fee_net', 'fee_vat', 'fee_total')},
                'sources': deepcopy(share['sources'])}
            from operational_statement_fx import FIELDS as FX_FIELDS, record_basis
            record.update({field: deepcopy(share[field]) for field in FX_FIELDS if field in share})
            record_basis(record)
            intervals, collection_ids = [], []
            for case in indexed['collections'].get((oid, party), []):
                if case.get('currency') != order['currency'] or case.get('order_number') not in (None, str(order['order_number'])):
                    continue
                lower = cash(case.get('destination_paid_basis', case.get('paid_basis')))
                upper = lower + cash(case.get('amount'))
                if lower < 0 or upper <= lower:
                    raise ValueError('provider_statement_manual_collection_conflict')
                if upper <= principal:
                    intervals.append((lower, upper))
                    collection_ids.append(case['id'])
            ordered_intervals = sorted(intervals)
            if any(right[0] < left[1] for left, right in zip(ordered_intervals, ordered_intervals[1:])):
                raise ValueError('provider_statement_manual_collection_conflict')
            if collection_ids:
                record['matched_customer_collection_ids'] = sorted(collection_ids)
            if reattributed:
                record['prior_attribution'] = reattributed
            if previous_record.get('prior_attribution') and not reattributed:
                record['prior_attribution'] = deepcopy(previous_record['prior_attribution'])
            record['proof_hash'] = proof_hash(record)
            retained_day = previous.get('business_date') if old > 0 else None
            retained_date = stamp(retained_day + 'T00:00:00+03:00').date() if retained_day else None
            planned.append((key, party, confirmed, record, retained_date, previous.get('recognition_basis'), _event(record)))
        # All identities, currency, amount caps and prior allocations validated
        # before the first financial state change. Outer engine rollback owns it.
        events = engine.setdefault('provider_fee_inputs', {}).setdefault('statement_payment_events', {})
        mutated = True
        for key, fact in refund_updates.items():
            engine['facts'][key] = fact
        for key, party, confirmed, record, retained_date, retained_basis, event in planned:
            engine['facts'][PREFIX + oid + ':' + party] = record
            if not fee_only:
                put(key, 'provider', party, 'provider', order['currency'], confirmed=confirmed,
                    direction='receivable', business_date=retained_date or stamp(order['created_at']).astimezone(RIYADH).date(),
                    order_id=oid, order_number=order['order_number'], recognition_basis=(retained_basis or 'retained_financial_date') if retained_date else BASIS,
                    evidence_ids=[PREFIX + oid + ':' + party])
            engine['provider_reports'].pop(key, None)
        # Publish fee covers only after all obligations were admitted. A put
        # failure propagates to the engine's complete per-order rollback.
        for key, party, confirmed, record, retained_date, retained_basis, event in planned:
            events[event['event_key']] = event
            indexed['claims'][oid, party] = [key]
            indexed['claims_by_order'].setdefault(oid, {})[party] = [key]
            indexed['gross_by_order'].setdefault(oid, {})[party] = cash(record['amount'])
        return True
    except (ValueError, KeyError, TypeError) as exc:
        if mutated:
            raise
        issue(str(exc), 'provider:' + oid, order_number=order.get('order_number'),
              scope='provider_payment', providers=[row.get('provider') for row in basis.get('shares', [])])
        return True
