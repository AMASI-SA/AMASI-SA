"""Read-only dashboard projection of validated operational fee evidence.

An immutable report state supplies the same order, claim and covered-event
checks used by operational balances. Raw statement rows never authorize an
order fee. Amounts remain in native currency; the dashboard owns conversion.
"""
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation

from operational_provider_statement_fees import (
    _cash, _positive, _check_event, prepare_statement_fee_context, statement_evidence_fingerprint,
)
from operational_statement_payment import BASIS, PREFIX
from provider_fee_weekly_average import RIYADH, _instant, _report_boundary

MAX_COHORT_ORDERS = 20000
MAX_ACCEPTED_EVENTS = 100000
ZERO = Decimal("0.00")
REVIEW = "provider_statement_fee_review_required"


class _IssueWorkCapacity(RuntimeError):
    """The invocation's original issue-work allowance was consumed."""


class _IssueCheckpointFailure(RuntimeError):
    def __init__(self, error):
        self.error = error


class _IssueReviewWork:
    """One local index or legacy fallback; never accepts an external index.

    A unit is one combined structural/index row, one actual _project_order
    entry (including each provider), or one legacy fallback row. Probe work
    remains charged after fallback. No whole-reducer complexity is promised.
    """
    def __init__(self, state, numbers_count, limit, checkpoint):
        if type(limit) is not int or limit < 0:
            raise _IssueWorkCapacity()
        self.state, self.limit, self.checkpoint = state, limit, checkpoint
        self.issues = (state.get("engine") or {}).get("issues", [])
        self.used, self.project_calls, self.index = 0, 0, None
        if type(self.issues) is list:
            index = set()
            for issue in self.issues:
                self.charge()
                if type(issue) is not dict or type(issue.get("code")) not in (str, type(None)):
                    break
                if issue.get("code") == "provider_statement_refund_alias_review":
                    if any(type(issue.get(key)) not in (str, type(None)) for key in ("provider", "order_id", "source_id")):
                        break
                    identity = str(issue.get("order_id") or str(issue.get("source_id") or "").removeprefix("provider:"))
                    index.add((identity, issue.get("provider")))
            else:
                self.index = index
                return
        # Unproved shapes retain the old preflight guard and exact scan.
        # The actual counter additionally charges the probe and every scan.
        if numbers_count * max(1, len(self.issues or [])) > limit:
            raise _IssueWorkCapacity()

    def charge(self):
        if self.used >= self.limit:
            raise _IssueWorkCapacity()
        self.used += 1
        if self.checkpoint is not None and self.used % 128 == 0:
            try:
                self.checkpoint()
            except BaseException as error:
                # The reducer's ordinary ValueError handling must not mask
                # the exporter's original CPU/cancellation/resource refusal.
                raise _IssueCheckpointFailure(error) from None

    def begin_order(self):
        self.project_calls += 1
        self.charge()

    def matches(self, order_id, provider):
        if self.index is not None:
            return (order_id, provider) in self.index
        for issue in self.issues:
            self.charge()
            if (issue.get("code") == "provider_statement_refund_alias_review"
                    and issue.get("provider") == provider
                    and str(issue.get("order_id") or str(issue.get("source_id") or "").removeprefix("provider:")) == order_id):
                return True
        return False


def _unavailable(reason, **details):
    return {"available": False, "reason_code": reason, "plan_id": None, **details}


def _money(value):
    return format(value, ".2f")


def _native_reference(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value)
    if (not text or text != text.strip() or len(text) > 256
            or any(ord(char) < 32 or ord(char) == 127 for char in text)
            or text.startswith("statement:")):
        # Statement-only refund identities are generated bookkeeping keys,
        # not the provider's subsequently observed transaction reference.
        return None
    return text


def _snapshot_references(context, order_id, provider):
    """Return native references from the already validated principal basis.

    The engine writes capture:<normalized capture.id> and
    refund:<provider>:<normalized refund.id> without reinterpreting their IDs.
    A cumulative page fact has no capture ID; only its explicit reference may
    be used. Accepted statement event keys and order IDs are never aliases.
    """
    captures = context["captures"][order_id, provider]
    capture_refs = {_native_reference(key[len("capture:"):]) for key in captures}
    if not captures and (order_id, provider) not in context.get('statement_payments', {}):
        share = context["split_shares"].get((order_id, provider))
        if share:
            capture_refs.add(_native_reference(share["reference"]))
        else:
            page = context["facts"].get("provider_order_balance:" + order_id) or {}
            if page.get("provider") == provider and str(page.get("order_id")) == order_id:
                capture_refs.add(_native_reference(page.get("transaction_reference")))
    prefix = "refund:" + provider + ":"
    refund_refs = {_native_reference(key[len(prefix):])
                   for key in context["refunds"][order_id, provider]}
    # The caller compares complete known reference sets. A native subset plus
    # an unidentified statement-owned refund must not look like the full set.
    return (sorted(capture_refs) if None not in capture_refs else [],
            sorted(refund_refs) if None not in refund_refs else [])


def _plan(checked):
    values = [item["event"].get("source", {}).get("plan_id") for item in checked
              if item["event"]["kind"] == "capture"
              and item["event"].get("source", {}).get("plan_id") not in (None, "")]
    if any(not isinstance(value, str) or value != value.strip() for value in values):
        return None, "provider_statement_plan_invalid"
    values = set(values)
    if len(values) > 1:
        return None, "provider_statement_plan_ambiguous"
    return (next(iter(values)), None) if values else (None, None)


def _verified_wallet_provider_share(state, oid, order, provider, context):
    """Read-only acceptance of an already booked, fully referenced wallet split.

    This does not create capture facts or accept statement rows. It only
    recognizes an existing native provider receivable with independent
    capture facts and a frozen owner-bound split identity. Other split shapes
    remain unsupported; a partial statement cannot become a full order fee.
    """
    payment = order.get("payment") or {}
    split = payment.get("split")
    engine = state.get("engine") or {}
    facts = engine.get("facts") or {}
    saved = facts.get("provider_split:" + oid)
    if (not isinstance(split, dict) or not isinstance(saved, dict)
            or saved.get("evidence") != split
            or payment.get("refund_allocation_unresolved")
            or split.get("owner_id") != state.get("owner_id")
            or split.get("order_id") != oid
            or split.get("order_number") != order.get("order_number")
            or split.get("currency") != "SAR"
            or order.get("currency") != "SAR"):
        return None
    tenders = split.get("tenders")
    if not isinstance(tenders, list) or not 2 <= len(tenders) <= 100:
        return None
    refs, external, wallet = set(), {}, ZERO
    try:
        for leg in tenders:
            if not isinstance(leg, dict):
                return None
            ref = leg.get("reference")
            if not isinstance(ref, str) or not ref or ref != ref.strip() or ref in refs:
                return None
            refs.add(ref)
            amount = _positive(leg.get("amount"))
            if leg.get("method") == "customer_wallet":
                if leg.get("provider") is not None:
                    return None
                wallet += amount
            elif leg.get("provider") == provider:
                external[ref] = amount
            else:
                return None
        principal = sum(external.values(), ZERO)
        if not wallet or not external or wallet + principal != _positive(split.get("gross")):
            return None
        claim = (engine.get("obligations") or {}).get("provider:" + oid + ":" + provider)
        if (not isinstance(claim, dict) or claim.get("incomplete")
                or claim.get("kind") != "provider"
                or claim.get("party_type") != "provider"
                or claim.get("party_id") != provider
                or claim.get("direction") != "receivable"
                or (claim.get("native_balance") or claim).get("currency") != "SAR"
                or _cash((claim.get("native_balance") or claim).get("confirmed")) != principal
                or set(saved.get("booked_providers") or []) != {provider}):
            return None
        # Crucially, the cumulative order page never creates a capture fact.
        # Only exact transaction-bound provider facts permit actual statement
        # coverage; a wallet reference must not be a processor capture.
        captures = context["captures"][oid, provider]
        fee_only = context["split_shares"].get((oid, provider))
        if fee_only:
            if (captures or len(external) != 1
                    or fee_only["principal"] != principal
                    or fee_only["wallet"] != wallet
                    or fee_only["reference"] != next(iter(external))
                    or any("capture:" + ref in facts for ref in refs)):
                return None
            return {"principal_amount": _money(principal),
                    "wallet_principal_amount": _money(wallet),
                    "capture_references": sorted(external)}
        if (set(captures) != {"capture:" + ref for ref in external}
                or any("capture:" + ref in facts for ref in refs - set(external))):
            return None
        for ref, amount in external.items():
            fact = facts.get("capture:" + ref)
            if (not isinstance(fact, dict)
                    or str(fact.get("order_id")) != oid
                    or fact.get("provider") != provider
                    or fact.get("currency", "SAR") != "SAR"
                    or _positive(fact.get("amount")) != amount
                    or captures.get("capture:" + ref) != amount):
                return None
        return {"principal_amount": _money(principal),
                "wallet_principal_amount": _money(wallet),
                "capture_references": sorted(external)}
    except (ValueError, TypeError, KeyError, InvalidOperation, OverflowError):
        return None


def _project_order(state, order_id, order, events, context, *, statement_proof=None):
    checked, validated, by_key, by_cover = [], [], {}, {}
    try:
        issue_work = context.get("_issue_review_work") if isinstance(context, dict) else None
        if type(issue_work) is _IssueReviewWork and issue_work.state is state:
            issue_work.begin_order()
        else:
            issue_work = None
        payment = order.get("payment") or {}
        providers = {event.get("provider") for event in events}
        if len(providers) != 1:
            return _unavailable("provider_statement_fee_provider_conflict")
        provider = next(iter(providers))
        wallet_split = None
        if payment.get("split") and statement_proof is None:
            wallet_split = _verified_wallet_provider_share(
                state, order_id, order, provider, context)
            if wallet_split is None:
                return _unavailable("provider_split_payment_review_required")
        elif statement_proof is None and payment.get("provider") != provider:
            return _unavailable("provider_statement_fee_provider_conflict")
        if issue_work is not None:
            if issue_work.matches(order_id, provider):
                return _unavailable("provider_statement_refund_alias_review")
        else:
            for issue in state.get("engine", {}).get("issues", []):
                if (issue.get("code") == "provider_statement_refund_alias_review"
                        and issue.get("provider") == provider
                        and str(issue.get("order_id") or str(issue.get("source_id") or "").removeprefix("provider:")) == order_id):
                    return _unavailable("provider_statement_refund_alias_review")
        currency = order.get("currency")
        for event in events:
            item = _check_event(state, event, context)
            validated.append(item)
            if event["native_currency"] != currency:
                return _unavailable("provider_statement_fee_currency_conflict")
            economic = (event["kind"], item["principal"], Decimal(event["fee_net"]),
                        Decimal(event["fee_vat"]), item["fee"], item["cover"],
                        event.get("event_date"), event.get("date_precision"))
            if event["event_key"] in by_key and by_key[event["event_key"]] != economic:
                return _unavailable(REVIEW)
            by_key[event["event_key"]] = economic
            if item["cover"] in by_cover:
                if by_cover[item["cover"]] != economic:
                    return _unavailable(REVIEW)
                continue
            by_cover[item["cover"]] = economic
            checked.append(item)
        plan_id, plan_issue = _plan(validated)
        share = context["split_shares"].get((order_id, provider))
        captured = max(sum(context["captures"][order_id, provider].values(), ZERO),
                       context["pages"].get((order_id, provider), ZERO),
                       share["principal"] if share else ZERO)
        refunded = sum(context["refunds"][order_id, provider].values(), ZERO)
        captures = [item for item in checked if item["event"]["kind"] == "capture"]
        refunds = [item for item in checked if item["event"]["kind"] == "refund"]
        capture_amount = sum((item["principal"] for item in captures), ZERO)
        refund_amount = sum((item["principal"] for item in refunds), ZERO)
        if (capture_amount > captured or refund_amount > refunded
                or any(item["cover"][1].startswith("provider_order_balance:") for item in captures)
                and len(captures) != 1):
            return _unavailable(REVIEW)
        capture_refs, refund_refs = _snapshot_references(context, order_id, provider)
        details = {"provider": provider, "native_currency": currency, "order_id": order_id,
            "merchant_account": payment.get("merchant_account"),
            "plan_id": plan_id, "plan_issue": plan_issue,
            "principal_amount": _money(captured), "refunded_amount": _money(refunded),
            "covered_principal_amount": _money(capture_amount),
            "covered_refunded_amount": _money(refund_amount),
            "capture_references": capture_refs, "refund_references": refund_refs,
            "source_event_keys": sorted(by_key), "source_event_count": len(checked),
            "evidence_as_of": max((item["event"]["accepted_at"] for item in checked), key=_instant),
            "snapshot_as_of": state["engine"]["as_of"], "started_at": state["started_at"]}
        if statement_proof is not None:
            details.update(recognition_basis=BASIS, statement_payment_proof=statement_proof['proof_hash'])
        if wallet_split is not None:
            if (captured != Decimal(wallet_split["principal_amount"])
                    or capture_refs != wallet_split["capture_references"] or refunded):
                return _unavailable("provider_statement_fee_coverage_incomplete", **details)
            details["tender_scope"] = "single_provider_wallet_split"
            details["wallet_principal_amount"] = wallet_split["wallet_principal_amount"]
        if captured <= ZERO or capture_amount != captured or refund_amount != refunded:
            # A proved plan remains useful to the existing dated calculator;
            # a partial actual amount is never presented as the full order fee.
            return _unavailable("provider_statement_fee_coverage_incomplete", **details)
        net = sum((Decimal(item["event"]["fee_net"]) for item in checked), ZERO)
        vat = sum((Decimal(item["event"]["fee_vat"]) for item in checked), ZERO)
        return {"available": True, "reason_code": None, **details,
                "fee_net": _money(net), "fee_vat": _money(vat), "fee_total": _money(net + vat)}
    except (ValueError, TypeError, KeyError, InvalidOperation, OverflowError) as exc:
        code = str(exc)
        return _unavailable(code if code.startswith("provider_statement_fee_") else REVIEW)


def _statement_authority(state, key, event, context):
    """Bind a calculated fee event to its validated immutable principal proof.

    This is the sole additional source authority. The ordinary financial and
    covered-event checks still run in _project_order for every selected event.
    """
    oid, provider = str(event.get('order_id') or ''), event.get('provider')
    proof = context['statement_payments'].get((oid, provider))
    order = context['orders'].get(oid) or {}
    source, cover = event.get('source') or {}, event.get('covered_event') or {}
    if (proof is None or key != event.get('event_key') or event.get('kind') != 'capture'
            or proof['order_number'] != str(order.get('order_number'))
            or proof['currency'] != order.get('currency')
            or _instant(proof['order_created_at']) != _instant(order.get('created_at'))
            or not _instant(state['started_at']) < _instant(proof['order_created_at']) <= _instant(state['engine']['as_of'])
            or not isinstance(source, dict) or source.get('statement_payment_proof') != proof['proof_hash']
            or not isinstance(cover, dict) or cover.get('kind') != 'fact'
            or cover.get('id') != PREFIX + oid + ':' + provider
            or cover.get('fingerprint') != statement_evidence_fingerprint(proof)
            or event.get('native_currency') != proof['currency']
            or event.get('date_precision') != 'snapshot_interval' or event.get('event_date') is not None
            or _cash(event.get('principal_amount')) != _cash(proof['amount'])
            or any(_cash(event.get(field)) != _cash(proof.get(field))
                   for field in ('fee_net', 'fee_vat', 'fee_total'))):
        raise ValueError('provider_statement_fee_evidence_changed')
    sources = proof['sources']
    accepted = []
    for row in sources:
        received = _instant(row.get('file_received_at'))
        if 'principal_authorized_by' in row or 'principal_authorized_at' in row:
            authorized = _instant(row.get('principal_authorized_at'))
            if (row.get('principal_authorized_by') != proof['owner_id'] or authorized < received
                    or authorized > _instant(state['engine']['as_of'])):
                raise ValueError('provider_statement_fee_evidence_changed')
            accepted.append(authorized)
        else:
            accepted.append(received)
    if (_instant(event.get('accepted_at')) != max(accepted)
            or source.get('file_hash') != sources[0].get('file_hash')
            or source.get('row_fingerprint') != (sources[0].get('row_fingerprint') if len(sources) == 1
                                                else statement_evidence_fingerprint(sources))):
        raise ValueError('provider_statement_fee_evidence_changed')
    return proof


def _project_statement_order(state, oid, order, events, context):
    groups = defaultdict(list)
    for event in events:
        groups[event.get('provider')].append(event)
    components = []
    for provider, scoped in sorted(groups.items()):
        proof = context['statement_payments'].get((oid, provider))
        if proof is None:
            return _unavailable('provider_statement_fee_provider_conflict')
        part = _project_order(state, oid, order, scoped, context, statement_proof=proof)
        if not part.get('available'):
            return part
        components.append(part)
    if not components:
        return _unavailable(REVIEW)
    payment = order.get('payment') or {}
    basis = payment.get('statement_basis') or {}
    try:
        proofs = [context['statement_payments'][oid, part['provider']] for part in components]
        terms = {field: proofs[0].get(field, basis.get(field, default)) for field, default in (
            ('order_total', payment.get('gross')), ('wallet_amount', '0.00'), ('wallet_proven', False))}
        if (any(field in proof and proof[field] != terms[field] for proof in proofs for field in terms)
                or any(field in basis and basis[field] != terms[field] for field in terms)):
            return _unavailable('provider_statement_fee_evidence_changed')
        total, wallet = _cash(terms['order_total']), _cash(terms['wallet_amount'])
        principal = sum((_cash(part['principal_amount']) for part in components), ZERO)
        if (min(total, wallet) < ZERO or principal + wallet > total
                or wallet and not terms['wallet_proven']):
            return _unavailable('provider_statement_fee_amount_conflict')
        result = dict(components[0])
        for field in ('principal_amount', 'refunded_amount', 'covered_principal_amount',
                      'covered_refunded_amount', 'fee_net', 'fee_vat', 'fee_total'):
            result[field] = _money(sum((_cash(part[field]) for part in components), ZERO))
        result.update(components=components, recognition_basis=BASIS, owner_id=state['owner_id'],
            provider=components[0]['provider'] if len(components) == 1 else None,
            statement_payment_proofs={part['provider']: part['statement_payment_proof'] for part in components},
            order_total=_money(total), wallet_amount=_money(wallet), wallet_proven=bool(terms['wallet_proven']),
            order_created_at=order['created_at'], payment_coverage_complete=principal + wallet == total,
            source_event_keys=sorted({key for part in components for key in part['source_event_keys']}),
            source_event_count=sum(part['source_event_count'] for part in components),
            capture_references=sorted({ref for part in components for ref in part['capture_references']}),
            refund_references=sorted({ref for part in components for ref in part['refund_references']}),
            evidence_as_of=max((part['evidence_as_of'] for part in components), key=_instant))
        if len(components) > 1:
            result.update(plan_id=None, plan_issue=None, merchant_account=None)
        return result
    except (ValueError, TypeError, KeyError, InvalidOperation):
        return _unavailable(REVIEW)


def build_operational_statement_fee_index(owner, state, order_numbers, *, accepted_as_of, issue_work_limit=None, issue_checkpoint=None):
    """Project the selected cohort from a validated, unpacked report state.

    Canonical accepted events or validated statement-principal proofs must
    exactly match the report's frozen fee copies.
    Later acceptance may restate an older dashboard cohort; evidence beyond
    ``accepted_as_of`` never contributes. A missing key means no accepted fee
    proof; an unavailable key is a known validation or coverage issue.
    """
    numbers = {str(value) for value in order_numbers if value is not None}
    if not numbers:
        return {}
    def rejected(reason):
        return {number: _unavailable(reason) for number in sorted(numbers)}
    if len(numbers) > MAX_COHORT_ORDERS:
        return rejected("provider_statement_fee_scope_limit")
    try:
        issue_work = (_IssueReviewWork(state, len(numbers), issue_work_limit, issue_checkpoint)
                      if issue_work_limit is not None else None)
        _, acceptance_limit = _report_boundary(accepted_as_of)
        if (not owner or state.get("owner_id") != owner or state.get("_id") != owner
                or state.get("status") != "active"):
            return rejected("provider_statement_fee_source_invalid")
        engine = state.get("engine") or {}
        if _instant(engine.get("as_of")) > acceptance_limit:
            return rejected("provider_statement_fee_source_future")
        inputs = engine.get("provider_fee_inputs") or {}
        orders = inputs.get("orders") or {}
        canonical = (state.get("provider_statement_reconciliation") or {}).get("events") or {}
        proved = inputs.get('statement_payment_events') or {}
        frozen = inputs.get("statement_events") or []
        if (not isinstance(orders, dict) or not isinstance(canonical, dict) or not isinstance(proved, dict)
                or not isinstance(frozen, list) or len(canonical) > MAX_ACCEPTED_EVENTS
                or len(proved) > MAX_ACCEPTED_EVENTS or len(frozen) > MAX_ACCEPTED_EVENTS):
            return rejected("provider_statement_fee_source_invalid")
        by_number = defaultdict(list)
        for identity, order in orders.items():
            if isinstance(order, dict) and str(order.get("order_number")) in numbers:
                by_number[str(order["order_number"])].append(str(identity))
        wanted_ids = {identity for ids in by_number.values() for identity in ids}
        frozen_by_key = defaultdict(list)
        for event in frozen:
            if isinstance(event, dict) and str(event.get("order_id")) in wanted_ids:
                frozen_by_key[event.get("event_key")].append(event)
        context = prepare_statement_fee_context(state)
        if issue_work is not None:
            context["_issue_review_work"] = issue_work
        events, failures, proof_pairs = defaultdict(list), {}, set()
        for key, event in proved.items():
            if not isinstance(event, dict) or str(event.get('order_id')) not in wanted_ids:
                continue
            oid = str(event['order_id'])
            if _instant(event.get('accepted_at')) > acceptance_limit:
                continue
            try:
                _statement_authority(state, key, event, context)
                if frozen_by_key.get(key) != [event]:
                    raise ValueError('provider_statement_fee_evidence_changed')
            except (ValueError, TypeError, KeyError, InvalidOperation):
                failures[oid] = 'provider_statement_fee_evidence_changed'
                continue
            proof_pairs.add((oid, event['provider']))
            events[oid].append(event)
        for key, event in canonical.items():
            if not isinstance(event, dict) or str(event.get("order_id")) not in wanted_ids:
                continue
            oid = str(event["order_id"])
            if _instant(event.get("accepted_at")) > acceptance_limit:
                continue
            if event.get('kind') == 'capture' and (oid, event.get('provider')) in proof_pairs:
                # The accepted audit stays intact; this complete provider
                # proof already covers the same economic capture fees once.
                continue
            if key != event.get("event_key") or frozen_by_key.get(key) != [event]:
                failures[oid] = "provider_statement_fee_evidence_changed"
                continue
            event_date = event.get("event_date")
            if event_date:
                if len(str(event_date)) > 10:
                    future = _instant(event_date) > acceptance_limit
                else:
                    future = date.fromisoformat(event_date) > acceptance_limit.astimezone(RIYADH).date()
                if future:
                    failures[oid] = "provider_statement_fee_source_future"
                    continue
            events[oid].append(event)
        # Every frozen event needs its original accepted or statement authority.
        for key, copies in frozen_by_key.items():
            for event in copies:
                if (_instant(event.get("accepted_at")) <= acceptance_limit
                        and canonical.get(key) != event and proved.get(key) != event):
                    failures[str(event["order_id"])] = "provider_statement_fee_evidence_changed"
        result = {}
        for number, identities in sorted(by_number.items()):
            if not any(identity in events or identity in failures for identity in identities):
                continue
            if len(identities) != 1:
                result[number] = _unavailable("provider_statement_fee_order_ambiguous")
                continue
            oid = identities[0]
            statement_backed = any((oid, event.get('provider')) in proof_pairs for event in events[oid])
            projection = _project_statement_order if statement_backed else _project_order
            result[number] = (_unavailable(failures[oid]) if oid in failures else
                              projection(state, oid, orders[oid], events[oid], context))
        return result
    except _IssueCheckpointFailure as failure:
        raise failure.error from None
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return rejected("provider_statement_fee_source_invalid")
