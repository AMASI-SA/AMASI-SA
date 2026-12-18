"""Initial native Salla capture -> canonical operational provider claim.

The one-step posting gate is deliberately narrow. It admits ONLY a first,
FULL (or independently verified opt-in partial), SAR provider capture newer than the last successful operational
source snapshot, after the operational start boundary, with no existing
provider/order effects. Missing or uncertain commissions remain a separate
review and never veto independently proved principal. Additions, refunds,
COD, cross-currency, pre-existing/historical captures and source conflicts
remain under their existing reviewed workflows.

This file does NOT create a second ledger, bank movement, or GL/Qoyod entry.
The caller must use operational_balance_store.mutate() (owner-scoped CAS)
and revalidate the signed order/merchant origin before write admission.
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation

from operational_provider_fees import provider_projection, independent_capture_without_fee_policy
from operational_statement_payment import statement_records

RIYADH = timezone(timedelta(hours=3))
PROVIDERS = frozenset({"salla", "tabby", "tamara", "emkan", "paypal"})


class InitialCaptureHold(ValueError):
    """A deterministic admission refusal: never convert it to an empty receipt."""


def _instant(raw):
    if not isinstance(raw, str):
        raise InitialCaptureHold("capture_clock_invalid")
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise InitialCaptureHold("capture_clock_invalid") from None
    if value.tzinfo is None or value.utcoffset() is None:
        raise InitialCaptureHold("capture_clock_invalid")
    return value.astimezone(timezone.utc)


def _cash(raw):
    if isinstance(raw, bool):
        raise InitialCaptureHold("capture_amount_invalid")
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError):
        raise InitialCaptureHold("capture_amount_invalid") from None
    if not value.is_finite() or value <= 0 or value > Decimal("999999999999.99"):
        raise InitialCaptureHold("capture_amount_invalid")
    if value != value.quantize(Decimal("0.01")):
        raise InitialCaptureHold("capture_amount_invalid")
    return value


def _zero_forecast(state, *, order_id, provider, currency, gross, captured_at, last_source):
    """Permit only the canonical, wholly unpaid forecast of this same order.

    A forecast is not money. Any prior native/statement/manual/split or allocated
    effect stays in review. This does not authorize additional paid installments.
    """
    engine = state["engine"]
    key = "provider:" + order_id
    row = engine["obligations"].get(key)
    report = engine["provider_reports"].get(key)
    try:
        version = _instant(engine["order_versions"][order_id])
        unknown_forecast = (report is None and isinstance(row, dict)
                            and row.get("fee_estimate_complete") is False
                            and row.get("projection") is None)
        if not isinstance(row, dict) or (not isinstance(report, dict) and not unknown_forecast):
            return False
        if (not version <= last_source < captured_at
                or row.get("id") != key or row.get("kind") != "provider"
                or row.get("party_type") != "provider" or row.get("party_id") != provider
                or row.get("currency") != currency or row.get("direction") != "receivable"
                or row.get("incomplete") or row.get("derived_credit") or row.get("superseded")
                or row.get("projection") != report):
            return False
        from operational_provider_fees import money
        if money(row["confirmed"]) != 0:
            return False
        if unknown_forecast:
            # A wholly unpaid canonical forecast has no money to allocate.
            # Missing fee forecasts cannot veto the independently proved new
            # capture. Every native/statement/manual/settlement overlap fence
            # below remains in force.
            if money(row["expected"]) != 0:
                return False
        elif (money(report["confirmed_receivable"]) != 0
                or money(report["gross"]) != gross or money(report["cancelled"]) != 0
                or money(report["refunded"]) != 0
                or money(row["expected"]) != money(report["expected_receivable"])):
            return False
        if any(name.startswith(key + ":") or name == "credit:" + key
               for name in engine["obligations"]):
            return False
        if ("provider_split:" + order_id in engine["facts"]
                or any(isinstance(fact, dict) and str(fact.get("order_id")) == order_id
                       and name.startswith(("capture:", "refund:", "provider_order_balance:"))
                       for name, fact in engine["facts"].items())):
            return False
        if any(isinstance(record, dict) and str(record.get("order_id")) == order_id
               and record.get("status") == "confirmed"
               for record in state.get("customer_collections", [])):
            return False
        if any(isinstance(record, dict) and str(record.get("order_id")) == order_id
               for record in state.get("movements", [])):
            return False
        return True
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return False


def apply_first_provider_capture(state, *, order_id, order_number, normalized, as_of,
                                 allow_zero_forecast=False, allow_native_partial=False):
    """Apply exactly one new canonical capture & provider claim to a CAS COPY.

    Provider projection and principal-only obligations use the same shapes as
    canonical refresh. Unknown fees never become estimated zero commission.
    Calling it without authenticated Salla evidence and CAS is unsafe.
    """
    if state.get("status") != "active" or not state.get("started_at"):
        raise InitialCaptureHold("operational_start_unavailable")
    if not isinstance(order_id, str) or not order_id.strip() or not isinstance(order_number, str) or not order_number.strip():
        raise InitialCaptureHold("order_identity_incomplete")
    if not isinstance(normalized, dict):
        raise InitialCaptureHold("capture_source_missing")
    provider, currency = normalized.get("provider"), normalized.get("currency")
    if provider not in PROVIDERS or currency != "SAR":
        raise InitialCaptureHold("provider_currency_unverified")
    captures = normalized.get("captures")
    if not isinstance(captures, list) or len(captures) != 1:
        raise InitialCaptureHold("initial_capture_requires_one_transaction")
    if normalized.get("refunds") or normalized.get("cancelled") not in (None, "0", "0.00"):
        raise InitialCaptureHold("initial_capture_refund_requires_review")
    payment = captures[0]
    if not isinstance(payment, dict) or not isinstance(payment.get("id"), str) or not payment["id"].strip():
        raise InitialCaptureHold("capture_reference_missing")
    native_ref = payment["id"]
    gross, captured = _cash(normalized.get("gross")), _cash(payment.get("amount"))
    if gross != captured and (allow_native_partial is not True or captured >= gross):
        raise InitialCaptureHold("initial_capture_partial_requires_review")
    # A partial capture is only admitted after the internal writer validates
    # the independent complete native transaction batch. A cumulative paid
    # page or a split/refund observation must not reach this path.
    if captured < gross:
        if (normalized.get("split") or normalized.get("split_captures")
                or normalized.get("cancellations") or normalized.get("order_page_balance")
                or normalized.get("refund_allocation_unresolved")):
            raise InitialCaptureHold("initial_capture_partial_requires_review")
        observed = normalized.get("paid_observation")
        if (not isinstance(observed, dict)
                or _cash(observed.get("amount")) != captured):
            raise InitialCaptureHold("partial_native_transaction_proof_required")
    captured_at, at = _instant(payment.get("captured_at")), _instant(as_of)
    started_at = _instant(state["started_at"])
    created_at = _instant(normalized.get("order_created_at"))
    # Exactly the canonical reconciliation engine's effective order-date
    # constraint. A capture cannot predate the original order, and a pre-
    # cutover order is NOT a new eligible initial receipt.
    if not started_at < created_at <= captured_at <= at:
        raise InitialCaptureHold("initial_capture_outside_operational_period")
    engine = state.get("engine")
    if not isinstance(engine, dict) or not engine.get("as_of"):
        raise InitialCaptureHold("prior_source_snapshot_required")
    last_source = _instant(engine["as_of"])

    facts = engine.get("facts")
    obligations = engine.get("obligations")
    reports = engine.get("provider_reports")
    fee_inputs = engine.get("provider_fee_inputs")
    if not all(isinstance(unit, dict) for unit in (facts, obligations, reports, fee_inputs)):
        raise InitialCaptureHold("canonical_ledger_source_incomplete")
    obligation_key, capture_key = "provider:" + order_id, "capture:" + native_ref
    statements = tuple(statement_records(state))
    # A native transaction identity may already belong to a different Salla
    # order's cumulative paid-page evidence, even if its dated capture fact
    # has not been written yet. The reverse path is checked by the page
    # adapter; apply the same global owner-level guard to dated captures.
    for fact_key, fact_value in facts.items():
        if (isinstance(fact_key, str)
                and fact_key.startswith("provider_order_balance:")
                and isinstance(fact_value, dict)
                and fact_value.get("transaction_reference") == native_ref
                and (str(fact_value.get("order_id")) != order_id
                     or fact_value.get("provider") != provider)):
            raise InitialCaptureHold("capture_reference_reused")
    if any(record["order_id"] != order_id and any(
            isinstance(source, dict) and source.get("event_reference") == native_ref
            for source in record.get("sources", []))
            for record in statements):
        raise InitialCaptureHold("capture_reference_reused")
    # A manual provider collection may already have registered the same
    # external transaction. It is not enough to inspect capture:* facts:
    # a confirmed collection is a distinct operational financial workflow.
    # Deny even same-order references until an explicit reviewed reconciliation
    # establishes this is merely a mirrored source observation.
    collections = state.get("customer_collections", [])
    if not isinstance(collections, list):
        raise InitialCaptureHold("capture_collection_scope_invalid")
    for collection in collections:
        if not isinstance(collection, dict):
            raise InitialCaptureHold("capture_collection_scope_invalid")
        if (collection.get("status") == "confirmed"
                and collection.get("destination_type") == "provider"
                and collection.get("destination_id") == provider
                and collection.get("reference") == native_ref):
            raise InitialCaptureHold("capture_manual_collection_overlap")
    old = facts.get(capture_key)
    if old is not None:
        if (isinstance(old, dict) and str(old.get("order_id")) == order_id
                and old.get("provider") == provider and _cash(old.get("amount")) == captured
                and isinstance(obligations.get(obligation_key), dict)
                and obligations[obligation_key].get("party_id") == provider
                and _cash(obligations[obligation_key].get("confirmed")) >= captured):
            return {"status": "already_posted", "provider": provider, "reference": native_ref}
        raise InitialCaptureHold("capture_identity_conflict")
    if any(record["order_id"] == order_id for record in statements):
        # A statement can use a retained parent or a provider-suffixed claim.
        # A new native reference corroborates that money through refresh; it
        # cannot create another unsuffixed first-capture claim here.
        raise InitialCaptureHold("preexisting_order_financial_effect")
    # An exact replay remains idempotent even if the normal scheduled
    # refresh has advanced beyond the original capture timestamp.
    if captured_at <= last_source:
        raise InitialCaptureHold("historical_capture_requires_reconciliation")
    scanned_forecast = (allow_zero_forecast is True and _zero_forecast(
        state, order_id=order_id, provider=provider, currency=currency,
        gross=gross, captured_at=captured_at, last_source=last_source))
    if (any(isinstance(fact, dict) and str(fact.get("order_id")) == order_id
                and str(key).startswith(("capture:", "provider_order_balance:", "refund:"))
                for key, fact in facts.items())
            or not scanned_forecast and (obligation_key in obligations or obligation_key in reports)):
        raise InitialCaptureHold("preexisting_order_financial_effect")
    if engine.get("order_versions", {}).get(order_id) and not scanned_forecast:
        raise InitialCaptureHold("already_scanned_order_requires_refresh")
    if captured < gross:
        if (any(name.startswith(obligation_key + ":") or name == "credit:" + obligation_key
                for name in obligations)
                or "provider_split:" + order_id in facts
                or any(isinstance(row, dict) and row.get("status") == "confirmed"
                       and (str(row.get("order_id")) == order_id or row.get("order_number") == order_number)
                       for row in collections)):
            raise InitialCaptureHold("preexisting_order_financial_effect")
    if any(isinstance(m, dict) and any(isinstance(a, dict)
            and a.get("obligation_id") in (obligation_key, "credit:" + obligation_key)
            for a in m.get("allocations", [])) for m in state.get("movements", [])):
        raise InitialCaptureHold("settled_provider_requires_review")
    provider_opening_in_scope = any(
        isinstance(row, dict) and row.get("party_type") == "provider"
        and row.get("party_id") in (None, "", provider)
        and row.get("currency") in (None, "", currency)
        for row in state.get("openings", {}).values()
    )
    if captured < gross or state.get("movements") or provider_opening_in_scope:
        # Use the EXACT canonical provider history/pooled payout gate used by
        # operational_balance_engine.reconcile. An incoming aggregate payout
        # with incomplete allocation can already contain this order's funds.
        # The saved provider opening may also have allocations that must be
        # proven to belong solely to pre-cutover sales. Never infer exclusions.
        from operational_provider_history import late_payment_blocks
        source_order = {
            "id": order_id, "order_number": order_number,
            "created_at": normalized["order_created_at"], "currency": currency,
        }
        source_payment = {
            **normalized, "provider": provider, "currency": currency,
            "gross": format(gross, ".2f"),
        }
        if late_payment_blocks(state, source_order, source_payment,
                               obligation_key=obligation_key, through=at):
            raise InitialCaptureHold("provider_pooled_settlement_review_required")

    policies = fee_inputs.get("policies")
    policy_day = captured_at.astimezone(RIYADH).date()
    terms = {key: normalized[key] for key in
             ("provider", "currency", "gross", "plan_id", "payment_method")
             if key in normalized}
    terms["refunds"] = []
    try:
        if (normalized.get("fee_basis_unavailable") or not isinstance(policies, list)
                or not policies):
            raise ValueError("provider_fee_policy_incomplete_or_ambiguous")
        projection = provider_projection(terms, policies, policy_day,
                                         earliest_date=policy_day,
                                         as_of_date=at.astimezone(RIYADH).date())
        expected = Decimal(projection["expected_receivable"])
        if not expected.is_finite():
            raise ValueError("provider_fee_projection_invalid")
    except (ValueError, TypeError, KeyError, InvalidOperation) as exc:
        if (not isinstance(exc, ValueError) or not independent_capture_without_fee_policy(
                normalized, policies, policy_day, exc, created=created_at, as_of=at)):
            raise InitialCaptureHold("provider_fee_policy_ambiguous") from None
        # Same principal-only representation as canonical reconciliation.
        # No net/fee projection or estimated zero commission is manufactured.
        issues = engine.setdefault("issues", [])
        if not isinstance(issues, list):
            raise InitialCaptureHold("canonical_ledger_source_incomplete")
        issue = {"code": "provider_fee_estimate_unavailable", "source_id": obligation_key}
        from operational_balance_engine import set_obligation
        facts[capture_key] = {"order_id": order_id, "provider": provider,
                              "amount": format(captured, ".2f")}
        reports.pop(obligation_key, None)
        set_obligation(obligations, obligation_key, "provider", provider, "provider", currency,
                       confirmed=captured, direction="receivable", business_date=policy_day,
                       fee_estimate_complete=False)
        if issue not in issues:
            issues.append(issue)
        return {"status": "posted", "provider": provider, "reference": native_ref,
                "order_number": order_number, "amount": format(captured, ".2f")}

    # FINANCIAL WRITE: same canonical capture key and provider obligation as
    # operational_balance_engine.reconcile. A later refresh recognizes the
    # identical fact; no separate addition is ever made to the provider total.
    previous_name = (obligations.get(obligation_key) or {}).get("name")
    facts[capture_key] = {"order_id": order_id, "provider": provider,
                          "amount": format(captured, ".2f")}
    projection["confirmed_receivable"] = format(captured, ".2f")
    reports[obligation_key] = projection
    obligations[obligation_key] = {
        "id": obligation_key, "kind": "provider", "party_id": provider,
        "party_type": "provider", "currency": currency,
        "expected": format(max(expected - captured, Decimal(0))
                           if expected >= 0 else abs(expected), ".2f"),
        "confirmed": format(captured, ".2f"),
        "direction": "receivable" if expected >= 0 or captured else "payable",
        "business_date": str(policy_day), "projection": projection,
    }
    if previous_name:
        obligations[obligation_key]["name"] = previous_name
    return {"status": "posted", "provider": provider, "reference": native_ref,
            "order_number": order_number, "amount": format(captured, ".2f")}
