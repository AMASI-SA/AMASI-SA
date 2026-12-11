"""Pure bridge for owner-scoped observations from Salla's authenticated /transactions.

Legacy display rows flattened timestamps/statuses and defaulted missing currency to
SAR. They are not financial evidence. No network call or data mutation here.
"""
from collections import defaultdict
from decimal import Decimal

from operational_payment_evidence import (
    PaymentEvidenceError, _amount, _identity, _instant, _method_rows, _single,
    normalize_payment, provider_for,
)
from operational_provider_capture_batches import FIELD as BATCH_FIELD, PENDING_CODE, PENDING_FIELD, expand_batches

COLLECTION = "order_payment_transactions_v2"
VERSION = "salla_transaction_evidence_v1"
CANONICAL_WITH_UNBOUND_ACTIVITY = "canonical_order_with_unbound_activity"
ORDER_PAGE_PAID_BASIS = "order_page_paid_v1"


def fully_paid_order_page_payment(raw, currency, total, created_at, as_of, *, owner,
                                  order_number, provider_order_id, source, previously_paid=False):
    """Accept exactly the order detail's paid balance, without a gateway lookup.

    A missing reference, capture timestamp or old capture-retry marker cannot
    veto a fully paid page. Existing native payment time is optional metadata;
    the owner's explicit fallback is the order creation date, never a fabricated
    gateway capture. Bank/COD and split/partial payments retain their own paths.
    """
    from salla_payment_collection import order_page_display_source_current, provider_order_page_display_payment
    try:
        if (source.get("user_id") != owner or str(raw.get("id")) != provider_order_id
                or str(source.get("order_id", provider_order_id)) != provider_order_id
                or str(raw.get("reference_id") or raw.get("order_number")) != order_number
                or not order_page_display_source_current(source, raw)):
            return None
        displayed = str(source.get("order_status") or "").strip().replace("إ", "ا").replace("أ", "ا")
        if displayed == "بانتظار الدفع":
            return None
        canonical = raw.get("payment") or {}
        actions = raw.get("payment_actions") or {}
        if not isinstance(canonical, dict) or not isinstance(actions, dict):
            return None
        refund_action = actions.get("refund_action") or {}
        if not isinstance(refund_action, dict):
            return None
        if (any(canonical.get(key) for key in ("refunds", "cancellations"))
                or _amount(canonical.get("cancelled", 0), currency)
                or any(_amount(item["pending_refund_amount"], currency) > 0
                       for item in (raw, canonical, refund_action) if item.get("pending_refund_amount") is not None)):
            return None  # A known refund uses its existing refund path.
        display = provider_order_page_display_payment(raw, currency, total)
        if (not display or _amount(display["balance"]["paid"], currency) <= 0
                or display["balance"]["remaining"] != "0.00" and not previously_paid):
            return None
        provider = display["provider"]
        page = {**display["balance"], "source": "canonical_salla_order_page",
            "recognition_basis": ORDER_PAGE_PAID_BASIS, "owner_id": owner,
            "order_id": provider_order_id, "order_number": order_number,
            "provider": provider, "currency": currency, "gross": format(_amount(total, currency), ".2f"),
            "source_updated_at": None, "order_created_at": _instant(created_at).isoformat(),
            "business_date_basis": "order_creation_date"}
        if display["balance"]["remaining"] != "0.00":
            page["recognition_basis"] = "order_page_increment_v1"
        if display.get("provider_paid_totals"):
            page["provider_paid_totals"] = display["provider_paid_totals"]
        version = raw.get("updated_at") or raw.get("date_updated")
        if version is not None:
            try:
                effective = _instant(version)
                if _instant(created_at) <= effective <= _instant(as_of):
                    page["source_updated_at"] = effective.isoformat()
            except ValueError:
                pass
        if len(display["tender"]) == 1 and _amount(display["tender"][0][1], currency) == _amount(page["paid"], currency):
            reference = display["tender"][0][0]
            if reference is not None:
                try:
                    page["transaction_reference"] = _identity(reference, "provider_payment_reference_invalid")
                except ValueError:
                    pass  # Optional metadata never gates admission.
        # Read a date already present in this order; no transaction endpoint or
        # extra evidence is required, and an unusable optional date never vetoes payment.
        stamp = (raw.get("payment") or {}).get("paid_at") or raw.get("paid_at")
        if stamp is not None:
            try:
                effective = _instant(stamp)
                if _instant(created_at) <= effective <= _instant(as_of):
                    page.update(payment_at=effective.isoformat(), business_date_basis="native_payment_date")
            except ValueError:
                pass
        payment = {"provider": provider, "gross": page["gross"], "currency": currency,
                   "cancelled": "0", "refunds": [], "order_page_balance": page}
        from operational_fee_methods import order_fee_rail
        rail = order_fee_rail(raw) if provider == "salla" else None
        if rail:
            payment["payment_method"] = rail
        plans = []
        if len(display["tender"]) == 1 and display["tender"][0][2] is not None:
            try:
                plans.append(_identity(display["tender"][0][2], "provider_payment_plan_invalid"))
            except ValueError:
                payment["fee_basis_unavailable"] = True
        if (raw.get("payment") or {}).get("plan_id") is not None:
            try:
                plans.append(_identity(raw["payment"]["plan_id"], "provider_payment_plan_invalid"))
            except ValueError:
                payment["fee_basis_unavailable"] = True
        if len(set(plans)) > 1:
            payment["fee_basis_unavailable"] = True
        elif plans and not payment.get("fee_basis_unavailable"):
            payment["plan_id"] = plans[0]
        return payment
    except (ValueError, TypeError, KeyError):
        return None


def native_transaction_evidence(row, provider_order_id):
    """Preserve only financial source attributes, never card or customer fields."""
    try:
        refs = row.get("references")
        if refs is None:
            refs = {}
        if not isinstance(refs, dict):
            return None
        bound = refs.get("order_id") is not None
        if bound and _identity(refs["order_id"], "order") != provider_order_id:
            return None
        method, status, total = row.get("payment_method"), row.get("status"), row.get("total")
        provider = provider_for(method.get("slug")) if isinstance(method, dict) else None
        slug = status.get("slug") if isinstance(status, dict) else None
        if not provider or not isinstance(slug, str) or not slug or not isinstance(total, dict):
            return None
        ccy = total.get("currency")
        if not isinstance(ccy, str) or len(ccy) != 3 or not ccy.isascii() or not ccy.isalpha() or ccy.upper() != ccy:
            return None
        if any(row.get(f) not in (None, "", "capture", "sale", "payment", "purchase") for f in ("type", "operation", "transaction_type")):
            slug = "unverified_transaction_operation"
        stamps = [_instant(row[k]).isoformat() for k in ("paid_at", "captured_at") if row.get(k) is not None]
        stamp = _single(stamps, "provider_capture_timestamp_conflict")
        amount = _amount(total, ccy)
        if row.get("currency") not in (None, ccy) or (row.get("amount") is not None and _amount(row["amount"], ccy) != amount):
            return None
        # Do not fill the absent order binding from the request URL. An unbound
        # observation can never supply a capture, its amount, reference or date.
        binding = {"provider_order_id": provider_order_id} if bound else {"unbound_order": True}
        reference = (_identity(refs.get("transaction"), "transaction_reference")
                     if bound or refs.get("transaction") is not None else None)
        return {"schema": VERSION, **binding, "provider": provider,
                "transaction_id": _identity(row.get("id"), "transaction_id"),
                "reference": reference,
                "status": slug, "paid_at": stamp, "currency": ccy, "amount": format(amount, ".2f")}
    except (ValueError, TypeError):
        return None


def normalize_transaction_payment(raw, currency, total, created_at, as_of, *, owner,
                                  order_number, provider_order_id, rows, page_balance=None):
    rows = expand_batches(rows)
    payment, issues = normalize_payment(raw, currency, total, created_at, as_of, page_balance=page_balance is not None)
    if not rows or payment is None:
        return payment, issues
    if not owner or str(raw.get("id", "")) != provider_order_id or str(raw.get("reference_id") or raw.get("order_number") or "") != order_number:
        return None, [{"code": "provider_transaction_order_conflict"}]
    provider = payment["provider"]
    scope = [r for r in rows if r.get("user_id") == owner and r.get("source") == "salla_transactions"
             and r.get("order_number") == order_number and r.get("provider_order_id") == provider_order_id]
    if not scope:
        return payment, issues

    def withheld(code, **details):
        return None, [{"code": code, "provider": provider, **details}]

    proofs, legacy, unbound = [], [], []
    for row in scope:
        group = row.get("native_transaction_evidence")
        if group is None:
            legacy.append(row)
            continue
        if not isinstance(group, list) or not group or len(group) > 16:
            return withheld("provider_transaction_history_conflict")
        for ev in group:
            if (not isinstance(ev, dict) or ev.get("schema") != VERSION
                    or ev.get("transaction_id") != row.get("transaction_id")
                    or ev.get("provider") != provider or ev.get("currency") != currency):
                return withheld("provider_transaction_binding_conflict")
            if ev.get("unbound_order") is True and "provider_order_id" not in ev:
                if ev not in unbound:
                    unbound.append(ev)
            elif ev.get("provider_order_id") != provider_order_id or "unbound_order" in ev:
                return withheld("provider_transaction_binding_conflict")
            elif ev not in proofs:
                proofs.append(ev)
    if unbound:
        captures = payment.get("captures", [])
        if len(unbound) != 1 or proofs or legacy:
            return withheld("provider_transaction_history_conflict")
        observed = unbound[0]
        if page_balance is not None and not captures:
            native = _method_rows(raw, provider, currency, page_balance=True)
            refs = [n[0] for n in native if n[0] is not None]
            refs.extend((raw.get("payment") or {})[k] for k in ("reference", "transaction_reference")
                        if (raw.get("payment") or {}).get(k) is not None)
            try:
                stamp = _instant(observed["paid_at"]) if observed.get("paid_at") is not None else None
            except ValueError:
                return withheld("provider_capture_timestamp_conflict")
            if (observed.get("status") not in {"paid", "captured"} or observed.get("amount") != page_balance["paid"]
                    or (observed.get("reference") is not None and any(r != observed["reference"] for r in refs))
                    or (stamp and not _instant(created_at) <= stamp <= _instant(as_of))):
                return withheld("provider_transaction_binding_conflict")
            return payment, issues
        if issues or len(captures) != 1:
            return withheld("provider_transaction_history_conflict")
        canonical = captures[0]
        if (observed.get("status") not in {"paid", "captured"}
                or observed.get("amount") != format(_amount(canonical["amount"], currency), ".2f")
                or observed.get("paid_at") not in (None, canonical["captured_at"])
                or observed.get("reference") not in (None, canonical["id"])):
            return withheld("provider_transaction_binding_conflict")
        return {**payment, "capture_source": CANONICAL_WITH_UNBOUND_ACTIVITY}, []
    if not proofs:
        return payment, issues  # display-only legacy records have no native timestamp provenance
    if legacy:
        return withheld("provider_transaction_history_conflict")
    # A later observation can supply the missing effective time for the exact
    # same paid transaction. Disagreeing dates, identity, status or amounts are
    # competing evidence, not two payments.
    ev = proofs[0]
    for other in proofs[1:]:
        if dict(ev, paid_at=None) != dict(other, paid_at=None) or (
                ev.get("paid_at") and other.get("paid_at") and ev["paid_at"] != other["paid_at"]):
            return withheld("provider_transaction_history_conflict")
        if other.get("paid_at"):
            ev = other
    if ev.get("status") not in {"paid", "captured"}:
        return withheld("provider_transaction_not_captured")
    if not ev.get("paid_at"):
        # The endpoint's created_at dates the transaction, not its capture. A
        # separately complete canonical capture is sufficient if identities agree.
        no_paid_at = True
    else:
        no_paid_at = False
    try:
        ref = _identity(ev.get("reference"), "provider_payment_reference_missing")
        paid = _amount(ev.get("amount"), currency)
        if paid <= 0 or paid > _amount(total, currency):
            return withheld("provider_transaction_amount_conflict")
        observed = payment.get("paid_observation")
        native = _method_rows(raw, provider, currency, page_balance=page_balance is not None)
        canonical = raw.get("payment") or {}
        if canonical.get("status") not in (None, "", "paid", "captured") or raw.get("is_pending_payment") is True:
            return withheld("provider_capture_status_conflict")
        refs = [_identity(canonical[k], "provider_payment_reference_missing")
                for k in ("reference", "transaction_reference") if canonical.get(k) is not None]
        refs += [n[0] for n in native if n[0] is not None]
        if any(r != ref for r in refs):
            return withheld("provider_payment_reference_conflict")
        if (native and native[0][1] != paid) or (observed and _amount(observed["amount"], currency) != paid):
            return withheld("provider_transaction_amount_conflict")
        if no_paid_at:
            if payment.get("captures"):
                return payment, issues
            return payment, [{"code":"provider_capture_evidence_incomplete", "provider":provider,
                              "missing_fields":["capture_timestamp"], "paid_transaction_observed":True}]
        at = _instant(ev["paid_at"])
        if not _instant(created_at) <= at <= _instant(as_of):
            return withheld("provider_capture_timestamp_conflict")
        capture = {"id":ref, "amount":format(paid, ".2f"), "captured_at":at.isoformat()}
        if payment.get("captures"):
            if payment["captures"] != [capture]:
                return withheld("provider_payment_reference_conflict")
            return payment, issues
        if any(i.get("code") != "provider_capture_evidence_incomplete" for i in issues):
            return payment, issues
        return {**payment, "captures":[capture], "capture_source":VERSION}, []
    except (PaymentEvidenceError, KeyError):
        return withheld("provider_transaction_binding_conflict")


def is_closed_tender_balance(page, currency):
    """Recognize the native closed-tender proof while keeping customer due unknown."""
    if (not isinstance(page, dict) or page.get("source") != "canonical_salla_closed_tender"
            or currency == "SAR" or page.get("currency") != currency
            or "remaining" not in page or page["remaining"] is not None):
        return False
    try:
        paid = _amount(page["paid"], currency)
        gross = _amount(page["gross"], currency)
        _identity(page.get("transaction_reference"), "provider_payment_reference_missing")
        return paid > 0 and 0 < gross - paid <= Decimal(".02")
    except (ValueError, KeyError, TypeError):
        return False


def is_partial_tender_balance(page, currency):
    """An independently paid partial tender does not establish customer due."""
    if (not isinstance(page, dict) or page.get("source") != "canonical_salla_partial_tender"
            or page.get("currency") != currency or "remaining" not in page or page["remaining"] is not None):
        return False
    try:
        return 0 < _amount(page["paid"], currency) < _amount(page["gross"], currency)
    except (ValueError, KeyError, TypeError):
        return False


def _closed_foreign_tender(raw, payment, *, owner, order_number, provider_order_id, source, created_at, as_of):
    """Keep independently paid money visible when Salla closes an FX order with a small gross difference."""
    from salla_payment_collection import provider_order_page_current

    ccy = payment["currency"]
    methods = raw.get("payment_methods")
    if (ccy == "SAR" or not isinstance(methods, list) or len(methods) != 1
            or not provider_order_page_current(source, raw, owner=owner, order_number=order_number,
                                               provider_order_id=provider_order_id)):
        return None
    actions = raw.get("payment_actions") or {}
    closed, refund = actions.get("remaining_action") or {}, actions.get("refund_action") or {}
    status = raw.get("status")
    order_status = status.get("slug") if isinstance(status, dict) else status
    if (closed.get("has_remaining_amount") is not False or raw.get("is_pending_payment")
            or order_status not in {"under_review", "reviewed", "in_progress", "processing", "completed",
                                    "delivering", "delivered", "shipped"}
            or any(v not in (None, "", "paid", "captured", "مدفوع", "تم الدفع") for v in
                   (raw.get("payment_status"), raw.get("payment_collection_status"),
                    (raw.get("payment") or {}).get("status"), (raw.get("payment") or {}).get("collection_status")))):
        return None
    try:
        paid = _amount(closed.get("paid_amount"), ccy)
        gross = _amount(payment["gross"], ccy)
        if (not 0 < gross - paid <= Decimal(".02") or paid <= 0
                or not all(isinstance(a.get("paid_amount"), dict) for a in (closed, refund))
                or _amount(refund.get("paid_amount"), ccy) != paid or _amount(refund.get("refund_amount"), ccy) != 0
                or _amount(payment.get("cancelled", 0), ccy) != 0 or payment.get("refunds") or payment.get("cancellations")
                or _amount(methods[0]["amount"], ccy) != paid
                or any(_amount(v, ccy) != 0 for v in
                       (closed.get("remaining_amount"), refund.get("pending_refund_amount"))
                       if v is not None)
                or not _instant(created_at) <= _instant(raw.get("updated_at") or raw.get("date_updated")) <= _instant(as_of)):
            return None
        reference = _identity(methods[0].get("transaction_reference"), "provider_payment_reference_missing")
    except (ValueError, KeyError, TypeError):
        return None
    return {"order_id":provider_order_id, "provider":payment["provider"], "currency":ccy, "reference":reference,
            "paid":format(paid, ".2f"), "gross":format(gross, ".2f")}


def normalize_operational_payment(raw, currency, total, created_at, as_of, *, owner, order_number,
                                  provider_order_id, rows, source, read_only=False, previously_paid=False):
    """Fully paid Order Details is authoritative; other payment flows stay separate."""
    from salla_payment_collection import provider_order_page_current, provider_order_page_balance, settled_payment_snapshot
    paid_page = fully_paid_order_page_payment(raw, currency, total, created_at, as_of, owner=owner,
        order_number=order_number, provider_order_id=provider_order_id, source=source, previously_paid=previously_paid)
    if paid_page is not None:
        return paid_page, []
    rows = expand_batches(rows)

    payment_raw = raw.get("payment") or {}
    provider = provider_for(raw.get("payment_method") or (payment_raw.get("method") if isinstance(payment_raw, dict) else None))
    if source.get(PENDING_FIELD) is not None:
        parties = {provider} if provider else set()
        methods = raw.get("payment_methods")
        if isinstance(methods, list) and len(methods) <= 100:
            parties.update(party for method in methods if isinstance(method, dict)
                if (party := provider_for(method.get("payment_method"))))
        return None, [{"code": PENDING_CODE, "provider": party, "currency": currency,
                       "missing_fields": ["capture_timestamp"]} for party in sorted(parties)] or [{"code": PENDING_CODE}]
    if not provider:
        methods = raw.get("payment_methods")
        if isinstance(methods, list) and any(isinstance(m, dict) and provider_for(m.get("payment_method")) for m in methods):
            return None, [{"code": "provider_split_payment_review_required"}]
        return normalize_transaction_payment(raw, currency, total, created_at, as_of, owner=owner,
            order_number=order_number, provider_order_id=provider_order_id, rows=rows)
    try:
        amounts = provider_order_page_balance(raw, currency, total, allow_paid_only=True)
    except ValueError as exc:
        if str(exc) in {"provider_refund_execution_evidence_required", "provider_payment_amount_conflict",
                        "provider_capture_status_conflict", "provider_capture_original_basis_required"}:
            from operational_customer_payment_basis import confirmed_paid_basis
            basis = confirmed_paid_basis(raw, currency, total, created_at, as_of, owner=owner,
                order_number=order_number, provider_order_id=provider_order_id, rows=rows, source=source)
            if basis is not None:
                return basis["payment"], []
        return None, [{"code": str(exc), "provider": provider}]
    from operational_split_payment import split_payment_evidence
    split = split_payment_evidence(raw, currency, total, amounts, owner=owner, order_number=order_number,
        provider_order_id=provider_order_id, rows=rows, source=source, created_at=created_at, as_of=as_of)
    if split is not None:
        return split
    if amounts and read_only is True:
        from operational_payment_read_view import settled_payment_read_view
        canonical = settled_payment_read_view(raw)
    else:
        canonical = settled_payment_snapshot(raw) if amounts else raw
    if amounts and (canonical.get("payment") or {}).get("paid_amount") is None:
        # Bind a root-only paid amount to any available transaction for this order.
        canonical = {**canonical, "payment": {**(canonical.get("payment") or {}), "paid_amount": amounts["paid"]}}
    payment, issues = normalize_transaction_payment(canonical, currency, total, created_at, as_of, owner=owner,
        order_number=order_number, provider_order_id=provider_order_id, rows=rows, page_balance=amounts)
    if not amounts and payment is not None and all(
            i["code"] == "provider_capture_evidence_incomplete" for i in issues):
        observation = _closed_foreign_tender(raw, payment, owner=owner, order_number=order_number,
            provider_order_id=provider_order_id, source=source, created_at=created_at, as_of=as_of)
        if observation is not None:
            # The tender is the provider's proved principal and fee basis. Keep
            # the different order total and unknown customer due in its source proof.
            payment["gross"] = observation["paid"]
            payment["order_page_balance"] = {
                "source": "canonical_salla_closed_tender", "owner_id": owner,
                "order_id": provider_order_id, "order_number": order_number,
                "provider": provider, "currency": currency, "gross": observation["gross"],
                "paid": observation["paid"], "remaining": None,
                "transaction_reference": observation["reference"],
                "source_updated_at": _instant(raw.get("updated_at") or raw.get("date_updated")).isoformat(),
            }
            return payment, []
    if not amounts or payment is None or any(i["code"] != "provider_capture_evidence_incomplete" for i in issues):
        return payment, issues
    if not provider_order_page_current(source, raw, owner=owner, order_number=order_number, provider_order_id=provider_order_id):
        return None, [{"code": "provider_order_page_identity_conflict", "provider": provider}]
    source_stamp = raw.get("updated_at") or raw.get("date_updated")
    try:
        if source_stamp is not None:
            source_stamp = _instant(source_stamp).isoformat()
    except ValueError:
        return None, [{"code": "provider_order_page_version_conflict", "provider": provider}]
    paid = _amount(amounts["paid"], currency)
    if (payment.get("paid_observation") and _amount(payment["paid_observation"]["amount"], currency) != paid
            or any(_amount(c["amount"], currency) != paid for c in payment.get("captures", []))):
        return None, [{"code": "provider_payment_amount_conflict", "provider": provider}]
    page_source = "canonical_salla_partial_tender" if amounts["remaining"] is None else "canonical_salla_order_page"
    payment["order_page_balance"] = {**amounts, "source": page_source, "owner_id": owner,
        "order_id": provider_order_id, "order_number": order_number, "provider": provider, "currency": currency,
        "gross": format(_amount(total, currency), ".2f"), "source_updated_at": source_stamp}
    if "order_page_reference" in payment:
        payment["order_page_balance"]["transaction_reference"] = payment.pop("order_page_reference")
    difference = _amount(total, currency) - paid
    if paid > 0 and difference:
        payment["customer_adjustment"] = {
            "order_total": format(_amount(total, currency), ".2f"), "paid_amount": format(paid, ".2f"),
            "refund_hint_amount": "0.00", "suggested_refund_amount": format(max(-difference, Decimal(0)), ".2f"),
            "suggested_collection_amount": format(max(difference, Decimal(0)), ".2f"),
            "evidence_source": page_source,
        }
    return payment, []


async def load_transaction_rows(db, owner, orders, start, now, *, to_instant, max_rows):
    """Bounded legacy/envelope order-index reads. No foreign or per-order read."""
    from operational_balance_bank_orders import is_bank_split
    from operational_provider_capture_cursor import read_capture_rows
    from operational_read_runtime import read_source_cursor
    from salla_payment_collection import provider_order_page_display_payment

    if not isinstance(owner, str) or not owner.strip() or owner != owner.strip():
        raise ValueError("operational_source_owner_mismatch")
    keys = set()
    bank_tender_keys = set()
    bank_only_keys = set()
    provider_keys = set()
    by_ref = defaultdict(set)
    for raw in orders:
        try:
            if not start < to_instant(raw.get("date") or raw.get("created_at") or raw.get("order_date")) <= now:
                continue
            amounts = raw.get("amounts") if isinstance(raw.get("amounts"), dict) else {}
            total = amounts.get("total", raw.get("total"))
            currency = (total.get("currency") if isinstance(total, dict) else None) or amounts.get("currency") or raw.get("currency")
            try:
                displayed = provider_order_page_display_payment(raw, currency, total) if currency else None
            except ValueError:
                displayed = None
            if displayed and displayed["balance"]["remaining"] == "0.00" and Decimal(displayed["balance"]["paid"]) > 0:
                number = raw.get("reference_id") or raw.get("order_number")
                if number and raw.get("id"):
                    identity = str(number), str(raw["id"])
                    method = raw.get("payment") if isinstance(raw.get("payment"), dict) else {}
                    references = [method.get("reference"), method.get("transaction_reference")]
                    methods = raw.get("payment_methods")
                    if isinstance(methods, list) and len(methods) <= 100:
                        references.extend(row.get("transaction_reference") for row in methods if isinstance(row, dict))
                    for value in references:
                        if value is not None:
                            try:
                                by_ref[_identity(value, "provider_payment_reference_missing")].add(identity)
                            except PaymentEvidenceError:
                                pass
                # Retain optional reference topology only to protect OTHER bank
                # tenders. No query or reference verification gates this payment.
                continue  # The same fully paid page needs no transaction-history verification.
            method = raw.get("payment") or {}
            if not isinstance(method, dict):
                continue
            provider = provider_for(method.get("method") or raw.get("payment_method"))
            bank_tender = is_bank_split(raw)
            number = raw.get("reference_id") or raw.get("order_number")
            if not number or not raw.get("id"):
                continue
            identity = (str(number), str(raw["id"]))
            methods = raw.get("payment_methods")
            if not provider and not bank_tender:
                # A referenced bank receipt on another order may already claim this
                # money. It requires no transaction lookup and keeps its own policy.
                if (raw.get("payment_method") != "bank" or not isinstance(methods, list) or len(methods) != 1
                        or not isinstance(methods[0], dict) or methods[0].get("payment_method") != "bank"):
                    continue
                references = [methods[0].get("transaction_reference")]
                bank_only_keys.add(identity[0])
            else:
                keys.add(identity[0])
                if bank_tender:
                    bank_tender_keys.add(identity[0])
                if provider:
                    provider_keys.add(identity[0])
                references = [method.get("reference"), method.get("transaction_reference")]
                if isinstance(methods, list) and len(methods) <= 100:
                    references.extend(row.get("transaction_reference") for row in methods if isinstance(row, dict))
            for value in references:
                if value is not None:
                    try:
                        ref = _identity(value, "provider_payment_reference_missing")
                    except PaymentEvidenceError:
                        continue
                    by_ref[ref].add(identity)
        except (ValueError, TypeError, KeyError):
            continue  # main reader reports malformed canonical orders
    numbers, groups, count = sorted(keys), defaultdict(list), 0
    projection = {"_id":0, **{k:1 for k in ("user_id","source","order_number","provider_order_id",
                                               "transaction_id","native_transaction_evidence", "fingerprint", BATCH_FIELD)}}
    legacy_projection = {key: value for key, value in projection.items() if key != BATCH_FIELD}
    for offset in range(0, len(numbers), 250):
        batch = numbers[offset:offset+250]
        query = {"user_id":owner, "order_number":{"$in":batch}, "source":"salla_transactions"}
        remaining = max_rows - count
        # Ordinary observations retain normal driver batches. Only the new
        # potentially large atomic envelopes need the small streaming batch.
        legacy = await read_source_cursor(db[COLLECTION].find(
            {**query, BATCH_FIELD: {"$exists": False}}, legacy_projection), remaining + 1)
        if type(legacy) is not list:
            raise ValueError("operational_source_read_invalid")
        if len(legacy) > remaining:
            raise ValueError("operational_source_scope_too_large")
        envelopes = await read_capture_rows(db[COLLECTION].find(
            {**query, BATCH_FIELD: {"$exists": True}}, projection), max_rows=remaining-len(legacy))
        matches = legacy + envelopes
        count += len(matches)
        if count > max_rows:
            raise ValueError("operational_source_scope_too_large")
        for r in matches:
            if r.get("user_id") != owner or r.get("order_number") not in batch or r.get("source") != "salla_transactions":
                raise ValueError("operational_source_owner_mismatch")
            groups[r["order_number"]].append(r)
    # Before reducing any orders, quarantine all colliding source references.
    # Otherwise the first order in an unsorted DB cursor could claim the money.
    for number, records in groups.items():
        for record in records:
            observations = record.get("native_transaction_evidence")
            for ev in observations if isinstance(observations, list) and len(observations) <= 16 else ():
                if isinstance(ev, dict) and isinstance(ev.get("reference"), str):
                    by_ref[ev["reference"]].add((number, record.get("provider_order_id")))
    for identities in by_ref.values():
        if len(identities) > 1:
            # A newly inspected bank-primary leg may be held but cannot change an
            # otherwise uncontested existing provider's recognition.
            provider_collision = sum(number in provider_keys for number, _ in identities) > 1
            mixed_collision = any(number in bank_tender_keys for number, _ in identities)
            for number, order_id in identities:
                conflicted_bank = mixed_collision and number in bank_only_keys
                if number not in bank_tender_keys and not provider_collision and not conflicted_bank:
                    continue
                groups[number].append({"user_id":owner, "source":"salla_transactions",
                    "order_number":number, "provider_order_id":order_id, "native_transaction_evidence":[],
                    **({"bank_tender_reference_conflict": True} if conflicted_bank else {})})
    return groups
