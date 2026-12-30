"""Pure operational calculations. No database, posting, or integration side effects.

The source adapter supplies owner-scoped MZ2 evidence. Persist the returned state
atomically with movements; never derive actual bank money from these estimates.
All amounts are decimal strings in the source currency. Confirmed evidence is
immutable and corrections require a new, explicitly approved evidence identity.
"""
from calendar import monthrange
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
import json
from zoneinfo import ZoneInfo

from operational_delivery_evidence import STATUS_BASIS, delivery_time_matches, status_delivery
from operational_delivery_confirmation import BASIS as OWNER_DELIVERY_BASIS, EVENT_SCHEMA as OWNER_DELIVERY_SCHEMA, validate_event as validate_owner_delivery
from operational_report_copy import copy_report_value


RIYADH = timezone(timedelta(hours=3))
CENT = Decimal("0.01")
ZERO = Decimal("0")
DELIVERED = {"delivered", "تم التوصيل"}
CANCELLED = {"cancelled", "canceled", "ملغي", "ملغى"}


def money(value):
    if value is None or isinstance(value, bool):
        raise ValueError("amount_missing")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError):
        raise ValueError("amount_invalid") from None
    if not result.is_finite() or result < 0:
        raise ValueError("amount_invalid")
    return result


def amount(value):
    return format(value.quantize(CENT, rounding=ROUND_HALF_UP), ".2f")


def set_obligation(obligations, key, kind, party, party_type, currency, *, expected=ZERO,
                   confirmed=ZERO, direction, business_date, **metadata):
    existing_name = obligations.get(key, {}).get("name")
    obligations[key] = {"id": key, "kind": kind, "party_id": party, "party_type": party_type,
                        "currency": currency, "expected": amount(expected), "confirmed": amount(confirmed),
                        "direction": direction, "business_date": str(business_date), **metadata}
    if existing_name:
        obligations[key]["name"] = existing_name


def advertising_projection(snapshot, state):
    """Exact confirmed parts for one native day, shared with its review.

    Validate every amount and funding field before the reducer changes a day or
    records a correction fact. Native precision is retained in source metadata;
    financial comparisons use every rounded part, not just the rounded total.
    """
    value = money(snapshot["amount"])
    funding = snapshot["funding_type"]
    if funding not in {"prepaid", "postpaid", "hybrid"}:
        raise ValueError("advertising_funding_incomplete")
    wallet_first = snapshot.get("funding_policy") == "wallet_first"
    if wallet_first:
        policy = state.get("ad_funding", {}).get(snapshot["account_id"], {})
        if funding != "hybrid" or policy.get("mode") != "wallet_first" or policy.get("currency") != snapshot["currency"]:
            raise ValueError("advertising_wallet_policy_incomplete")
    fraction = ZERO if wallet_first else (money(snapshot.get("wallet_fraction")) if funding == "hybrid" else (Decimal(1) if funding == "prepaid" else ZERO))
    if fraction > 1:
        raise ValueError("advertising_hybrid_policy_incomplete")
    key = "advertising:" + str(snapshot["account_id"]) + ":" + str(snapshot["date"])
    zone = str(ZoneInfo(snapshot.get("timezone") or state.get("timezone") or "Asia/Riyadh"))
    metadata = {field: snapshot.get(field) for field in ("fx_rate", "fx_source", "fx_at", "fx_date", "fx_snapshot_id", "fx_evidence", "sar_amount",
        "source_cumulative_amount", "baseline_amount", "hybrid_policy_id", "hybrid_policy_version", "hybrid_policy_evidence",
        "hybrid_confirmed_at", "hybrid_confirmed_by")}
    parts = [(key, value, "wallet_first" if wallet_first else funding)]
    if funding == "hybrid" and not wallet_first:
        wallet = Decimal(amount(value * fraction))
        parts = [(key + ":wallet", wallet, "prepaid"), (key + ":credit", value - wallet, "postpaid")]
    projected = {}
    for identity, part_value, part_funding in parts:
        part_metadata = dict(metadata)
        if funding == "hybrid" and not wallet_first and metadata.get("sar_amount") is not None:
            sar = money(metadata["sar_amount"])
            wallet_sar = Decimal(amount(sar * fraction))
            part_metadata["sar_amount"] = amount(wallet_sar if part_funding == "prepaid" else sar - wallet_sar)
        projected[identity] = {"id": identity, "kind": "advertising", "party_id": snapshot["account_id"],
            "party_type": "ad_account", "currency": snapshot["currency"], "expected": "0.00",
            "confirmed": amount(part_value), "direction": "payable", "business_date": str(day(snapshot["date"])),
            "funding_type": part_funding, "funding_mode": funding, "wallet_fraction": str(fraction),
            "ad_day_id": key, "ad_total_amount": amount(value), "original_currency": snapshot["currency"],
            "timezone": zone, **({"funding_policy": "wallet_first"} if wallet_first else {}), **part_metadata}
    return projected


def advertising_sar_amount(row):
    value = row.get("sar_amount")
    if value is None and row.get("currency") == "SAR":
        value = row.get("confirmed")
    return None if value is None else amount(money(value))


def advertising_fx_basis(row):
    if row.get("currency") == "SAR":
        return None  # SAR_identity's observation timestamp is not a conversion.
    return {field: row.get(field) for field in ("fx_rate", "fx_source", "fx_at", "fx_date", "fx_snapshot_id", "fx_evidence")}


def advertising_financial_vector(parts):
    """No source observation timestamp can manufacture a financial difference."""
    fields = ("id", "party_id", "party_type", "currency", "direction", "business_date",
              "expected", "confirmed", "funding_type", "funding_mode", "wallet_fraction", "funding_policy")
    return [{**{field: row.get(field) for field in fields}, "sar_amount": advertising_sar_amount(row),
             "fx_basis": advertising_fx_basis(row)} for _, row in sorted(parts.items())]


def instant(value):
    result = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("timezone_required")
    return result


def day(value):
    return date.fromisoformat(str(value)[:10])


def shipping_day(frozen, previous=None):
    # A recovery may add a newly proved fee, but it cannot silently redate a
    # previously recorded financial row. New rows use the source event's local
    # business day, including UTC events after Riyadh midnight.
    if previous and money(previous.get("confirmed", "0")) > ZERO:
        return day(previous["business_date"])
    if frozen.get("recognition_basis") in {STATUS_BASIS, OWNER_DELIVERY_BASIS}:
        return instant(frozen["recorded_at"]).astimezone(RIYADH).date()
    return instant(frozen["delivered_at"]).astimezone(RIYADH).date()


def shipping_recording(frozen):
    if frozen.get("recognition_basis") not in {STATUS_BASIS, OWNER_DELIVERY_BASIS}:
        return {}
    return {"recognition_basis": frozen["recognition_basis"], "recorded_at": frozen["recorded_at"],
            "business_date_basis": "recognition_recorded_at", "delivered_at": None}


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def allocation_totals(state):
    used = {}
    for movement in state.get("movements", []):
        for allocation in movement.get("allocations", []):
            key = allocation["obligation_id"]
            used[key] = used.get(key, ZERO) + money(allocation["amount"])
    return used


def reconcile_credits(state, *, used=None):
    """Derive return/refund credits from paid excess; no second cash movement.

    A credit uses its own allocation identity, retaining the original invoice or
    capture and its payments. Re-reading source evidence cannot recreate debt.
    """
    obligations = state.setdefault("engine", {}).setdefault("obligations", {})
    if used is None:
        used = allocation_totals(state)
    for key, obligation in list(obligations.items()):
        if obligation.get("derived_credit") or obligation.get("kind") not in {"supplier", "provider"}:
            continue
        credit_id = "credit:" + key
        credit = max(used.get(key, ZERO) - money(obligation.get("confirmed", "0")), ZERO)
        if credit or credit_id in obligations:
            obligations[credit_id] = {
                "id": credit_id, "kind": obligation["kind"], "party_id": obligation["party_id"],
                "party_type": obligation["party_type"], "currency": obligation["currency"],
                "expected": "0.00", "confirmed": amount(credit),
                "direction": "receivable" if obligation["direction"] == "payable" else "payable",
                "business_date": obligation["business_date"], "derived_credit": True,
                "original_obligation_id": key, "evidence_ids": obligation.get("evidence_ids", []),
                **({"name": obligation["name"]} if obligation.get("name") else {}),
            }
    return state


from operational_provider_fees import provider_projection, independent_capture_without_fee_policy
from operational_provider_history import late_payment_blocks, proof_hash
from operational_split_payment import apply_split_payment, split_reference_owners
from operational_provider_transaction_evidence import VERSION as NATIVE_TRANSACTION_EVIDENCE_VERSION, CANONICAL_WITH_UNBOUND_ACTIVITY
from operational_product_cost_policy import unreceived_eligible
from operational_order_page_payment import corroborated_refund_basis, observed_balance
from operational_provider_dates import DATE_ISSUES as PROVIDER_DATE_ISSUES, recognition_day as provider_recognition_day
from operational_reconciliation_state import ReconciliationMap


def _receipt_return_source_index(rows, checkpoint):
    """Select ordinary source rows once; keep validation and ordering lazy."""
    if type(rows) not in (list, tuple):
        return None
    indexed = {}
    for position, row in enumerate(rows):
        if position % 256 == 0:
            checkpoint()
        if type(row) is not dict or any(type(key) is not str for key in row):
            return None
        identity = row.get("receipt_id")
        if type(identity) not in (str, int, float, bool, type(None)):
            return None
        try:
            identity = str(identity)
        except ValueError:
            # Very large integer conversion and unusual source shapes must
            # fail, if reached, at the original per-receipt boundary.
            return None
        indexed.setdefault(identity, []).append(row)
    return indexed


def _receipt_return_fact_index(facts, checkpoint):
    """Group only ordinary saved return identities, without reading amounts."""
    if type(facts) is not dict:
        return None
    indexed = {}
    for position, (key, row) in enumerate(facts.items()):
        if position % 256 == 0:
            checkpoint()
        if type(key) is not str:
            return None
        if not key.startswith("return:"):
            continue
        if (type(row) is not dict or any(type(field) is not str for field in row)
                or type(row.get("receipt_id")) is not str):
            # Preserve the original scan/error order for malformed history,
            # custom equality, and identities which cannot be ordinary keys.
            return None
        indexed.setdefault(row["receipt_id"], {})[key] = row
    return indexed


def reconcile(state, sources, as_of):
    """Return updated independent state; deterministic replay never duplicates money.

    See source adapter for normalized shapes. Missing evidence becomes an issue,
    never a zero. Previously confirmed facts survive cancellation and stale input.
    """
    from operational_demand_refresh import calculation_checkpoint
    calculation_checkpoint()
    result = copy_report_value(state)
    calculation_checkpoint()
    if state.get("status") not in {"active", "ACTIVE"} or not state.get("started_at"):
        return result
    now, start = instant(as_of), instant(state["started_at"])
    if now < start:
        raise ValueError("as_of_before_start")
    from operational_statement_payment import with_statement_payments
    sources = with_statement_payments(result, sources, as_of)
    engine = result.setdefault("engine", {})
    if sources.get("supplier_invoice_actors"):
        engine.setdefault("supplier_invoice_actors", {}).update(sources["supplier_invoice_actors"])
    # Save the activation boundary only as part of the aggregate reconciliation.
    # Read-only previews can never admit earlier newly eligible completion fees.
    from operational_completed_shipping_admission import initialize_admission
    initialize_admission(result, as_of)
    obligations = engine.setdefault("obligations", {})
    facts = engine.setdefault("facts", {})
    from operational_cancelled_delivery_review import apply_events as apply_cancelled_non_deliveries
    apply_cancelled_non_deliveries(result, sources.get('cancelled_non_delivery_events', []), as_of=as_of)
    from operational_delivery_executor_confirmation import apply_events as apply_executor_confirmations
    apply_executor_confirmations(result, sources.get('executor_confirmation_events', []), as_of=as_of)
    from operational_delivery_register import POLICY, PREFIX
    if "delivery_register" in sources:
        register = engine.setdefault("delivery_register", {})
        register[POLICY] = {"started_at": start.isoformat(), "history_candidates": sources.get("delivery_history_candidates", [])}
        for oid, record in sources["delivery_register"].items():
            calculation_checkpoint()
            previous = register.get(PREFIX + oid, {})
            if previous.get("party_id"):
                record = {**previous, "current_status": record.get("current_status"),
                          "current_status_name": record.get("current_status_name")}
            register[PREFIX + oid] = deepcopy(record)
    versions = engine.setdefault("order_versions", {})
    engine.setdefault("salary_days", {})
    engine.setdefault("ad_days", {})
    engine.setdefault("provider_reports", {})
    engine.setdefault("cod_reports", {})
    engine.setdefault("audit", [])
    if "customer_tender_coverage" in sources:
        engine["customer_tender_coverage"] = deepcopy(sources["customer_tender_coverage"])
    if "ad_balance_sar_basis" in sources:
        engine["ad_balance_sar_basis"] = deepcopy(sources["ad_balance_sar_basis"])
    from operational_configured_provider_fees import refresh_provider_fee_inputs
    refresh_provider_fee_inputs(result, sources)
    issues = deepcopy(sources.get("issues", []))
    from operational_issue_index import append_unique_issue, enable_issue_index
    # Only this attempt owns the lookup. The persisted diagnostics remain an
    # ordinary list with the same ordering and full-row equality semantics.
    issue_scope = {"issues": issues}
    enable_issue_index(issue_scope)

    def issue(code, identity, **details):
        entry = {"code": str(code), "source_id": str(identity), **details}
        issue_scope["issues"] = issues
        append_unique_issue(issue_scope, entry)

    from operational_driver_settlement_bridge import apply as apply_driver_settlements
    apply_driver_settlements(result, sources.get("native_driver_settlements", []), start, now, issue)

    shipping_keys = {}
    supplier_keys = {}

    def index_supplier_key(key):
        if key.startswith('supplier:'):
            supplier_keys.setdefault(key.split(':', 2)[1], set()).add(key)

    for key in obligations:
        calculation_checkpoint()
        index_supplier_key(key)

    def index_shipping_key(key):
        if key.startswith("shipping:"):
            root = ":".join(key.split(":", 2)[:2])
            shipping_keys.setdefault(root, set()).add(key)

    for mapping in (obligations, facts):
        for key in mapping:
            calculation_checkpoint()
            index_shipping_key(key)

    def fact(key, payload):
        previous = facts.get(key)
        if previous is not None and previous != payload:
            raise ValueError("confirmed_evidence_changed")
        facts[key] = payload
        index_shipping_key(key)
        return payload

    correction_cod_effects = {}
    for corrected in result.get('driver_payment_review_facts', {}).values():
        if corrected.get('approval_policy') == 'operational_driver_payment_correction_v1' and corrected.get('payment_method') == 'cash':
            correction_cod_effects.setdefault(corrected.get('obligation_id'), []).append(corrected)

    def put(key, kind, party, party_type, currency, expected=ZERO, confirmed=ZERO,
            direction="payable", business_date=None, **metadata):
        if kind == 'cod' and key in correction_cod_effects:
            from operational_driver_payment_correction_effects import valid_correction_fact
            corrections = correction_cod_effects[key]
            if (len(corrections) != 1 or not valid_correction_fact(result, corrections[0]['id'], corrections[0])
                    or party_type != 'store_driver' or party != corrections[0]['driver_id'] or currency != 'SAR'
                    or direction != 'receivable' or amount(confirmed) != corrections[0]['amount']):
                raise ValueError('operational_driver_corrected_cash_source_conflict')
            # Keep the approval-time financial date and immutable effect tag.
            # The ordinary delivery refresh cannot redate or recreate this COD.
            return
        # A post-opening Salla delivered STATUS may have earned its fee at
        # first observation, without proof of the original delivery time.
        # If a dated native delivery arrives later, keep the exact original
        # payable (amount, payee, business date and basis) immutable.
        # The newly validated delivery can still record its separate COD and
        # shipment evidence; it must not silently redate a settled base fee.
        if kind == "shipping" and key.startswith("shipping:") and key.endswith(":base_shipping"):
            observed_oid = key[len("shipping:"):-len(":base_shipping")]
            observed = facts.get("observed_courier_base:" + observed_oid)
            old_fee = obligations.get(key)
            if observed is not None and old_fee and money(old_fee.get("confirmed", "0")) > ZERO:
                if (old_fee.get("kind") != "shipping" or old_fee.get("party_id") != party
                        or old_fee.get("party_type") != party_type
                        or old_fee.get("currency") != currency
                        or old_fee.get("direction") != direction
                        or money(old_fee["confirmed"]) != money(confirmed)):
                    raise ValueError("operational_courier_observed_fee_saved_conflict")
                return
        set_obligation(obligations, key, kind, party, party_type, currency, expected=expected,
                       confirmed=confirmed, direction=direction,
                       business_date=business_date or now.astimezone(RIYADH).date(), **metadata)
        if kind == "shipping":
            index_shipping_key(key)
        elif kind == "supplier":
            index_supplier_key(key)

    shipping_allocations = {}
    for movement in result.get("movements", []):
        calculation_checkpoint()
        for allocation in movement.get("allocations", []):
            key = allocation.get("obligation_id", "")
            if key.startswith("shipping:"):
                shipping_allocations.setdefault(key, set()).add(movement.get("currency"))
                index_shipping_key(key)

    def shipping_currency(oid, carrier, frozen, order_currency):
        """Reproject estimates, but never reinterpret a frozen or allocated fee."""
        key = "shipping:" + oid
        keys = shipping_keys.get(key, ())
        related = {k: obligations[k] for k in keys if k in obligations}
        recorded = {row.get("currency") for k, row in related.items()
                    if money(row.get("confirmed", "0")) > ZERO}
        for allocated in keys:
            if allocated in shipping_allocations:
                if allocated not in related:
                    raise ValueError("shipping_settled_evidence_incomplete")
                recorded.add(related[allocated].get("currency"))
                recorded.update(value for value in shipping_allocations[allocated] if value)
        saved_fees = [(k, facts[k], "currency") for k in keys
                      if k != key and facts.get(k, {}).get("cost") is not None]
        if frozen and frozen.get("cost") is not None:
            saved_fees.append((key, frozen, "fee_currency"))
        if facts.get("shipping_fee:" + oid):
            saved_fees.append(("shipping_fee:" + oid, facts["shipping_fee:" + oid], "currency"))
        for saved_key, saved, field in saved_fees:
            value = saved.get(field) or related.get(saved_key, {}).get("currency")
            if value:
                recorded.add(value)
        # Legacy facts did not carry a currency. Their existing payable is the
        # evidence; a current quote cannot silently assign them a new currency.
        if saved_fees and not recorded:
            raise ValueError("shipping_confirmed_currency_missing")
        if None in recorded or "" in recorded:
            raise ValueError("shipping_confirmed_currency_missing")
        proposed = (carrier or {}).get("currency") if not frozen or (carrier or {}).get("id") == frozen["id"] else None
        if len(recorded) > 1 or (recorded and proposed and proposed not in recorded):
            raise ValueError("shipping_confirmed_currency_conflict")
        if recorded:
            return next(iter(recorded))
        # Native quotes always carry the contract currency. The fallback keeps
        # older normalized callers compatible without changing their evidence.
        return proposed or order_currency

    def shipping_components(oid, carrier):
        """A later whole commission includes any already frozen fixed part."""
        components = [dict(component) for component in carrier["fee_components"]]
        fixed_key, whole_key = "shipping:" + oid + ":cod_fixed_commission", "shipping:" + oid + ":cod_commission"
        fixed = facts.get(fixed_key)
        whole = facts.get(whole_key)
        if not fixed and (whole or money(obligations.get(whole_key, {}).get("confirmed", "0")) > ZERO):
            components = [row for row in components if row["id"] != "cod_fixed_commission"]
        for component in components:
            if component["id"] != "cod_commission" or not component.get("complete"):
                continue
            if fixed:
                remainder = money(component["amount"]) - money(fixed["cost"])
                if remainder < ZERO:
                    raise ValueError("shipping_confirmed_component_conflict")
                component["amount"] = amount(remainder)
            elif (fixed_key in shipping_allocations
                  or money(obligations.get(fixed_key, {}).get("confirmed", "0")) > ZERO):
                raise ValueError("shipping_settled_component_review_required")
        return components

    # Supplier invoice approval is independent from the customer's order
    # lifecycle. In particular, an old order (or unavailable current estimate)
    # must not suppress a newly issued, validated invoice.
    order_currencies = {str(order.get("id")): order.get("currency") for order in sources.get("orders", [])}
    receipt_metadata = {}
    for receipt in sources.get("supplier_receipts", []):
        calculation_checkpoint()
        rid = "receipt:" + str(receipt.get("id") or "")
        try:
            oid, iid = str(receipt.get("order_id") or ""), str(receipt.get("item_id") or "")
            if not receipt.get("id") or not oid or not iid or not receipt.get("supplier_id"):
                raise ValueError("supplier_receipt_identity_incomplete")
            accepted = instant(receipt["accepted_at"])
            if not start <= accepted <= now:
                continue
            key = "supplier:" + oid + ":" + iid + ":" + rid
            previous = obligations.get(key, {})
            # Older normalized callers supplied currency on the order. The
            # native adapter now always supplies the supplier invoice currency.
            currency = receipt.get("currency") or order_currencies.get(oid)
            if not currency:
                raise ValueError("supplier_invoice_currency_missing")
            if previous.get("currency") and previous["currency"] != currency:
                raise ValueError("supplier_invoice_currency_conflict")
            if (previous.get("source_invoice_id") and receipt.get("invoice_id")
                    and previous["source_invoice_id"] != receipt["invoice_id"]):
                raise ValueError("confirmed_evidence_changed")
            gross = money(receipt.get("gross_amount", receipt["amount"]))
            net = money(receipt.get("net_amount", receipt["amount"]))
            tax = money(receipt.get("tax_amount", "0"))
            if gross != net + tax or gross != money(receipt["amount"]):
                raise ValueError("supplier_invoice_gross_conflict")
            # Preserve the exact frozen payload used before this change. New
            # display provenance belongs on obligations, never on old facts.
            fact(rid, {"order_id": oid, "item_id": iid,
                 "supplier_id": receipt["supplier_id"], "amount": amount(gross),
                 "net_amount": amount(net), "tax_amount": amount(tax), "gross_amount": amount(gross),
                 "tax_evidence": deepcopy(receipt.get("tax_evidence")),
                 "accepted_at": accepted.isoformat()})
            receipt_metadata[rid] = {"currency": currency,
                "source_invoice_id": receipt.get("invoice_id"),
                "source_invoice_number": receipt.get("invoice_number"),
                "source_component_fully_invoiced": (receipt.get("component_fully_invoiced") is True
                                                    and bool(receipt.get("invoice_id")))}
        except (ValueError, KeyError, TypeError, InvalidOperation) as error:
            issue(str(error), rid)

    # These lookups belong only to this reconciliation attempt. The source
    # rows retain their original order and duplicates; saved amounts remain
    # lazy. Successful inserts and rollback below advance the same lookup.
    return_sources = (_receipt_return_source_index(sources.get("supplier_returns", []), calculation_checkpoint)
                      if type(sources) is dict and all(type(key) is str for key in sources) else None)
    return_facts = _receipt_return_fact_index(facts, calculation_checkpoint)
    for rid, receipt in list(facts.items()):
        calculation_checkpoint()
        if not rid.startswith("receipt:"):
            continue
        key = "supplier:" + receipt["order_id"] + ":" + receipt["item_id"] + ":" + rid
        previous, metadata = obligations.get(key, {}), receipt_metadata.get(rid, {})
        currency = metadata.get("currency") or previous.get("currency") or order_currencies.get(receipt["order_id"])
        if not currency:
            issue("supplier_invoice_currency_missing", rid)
            continue
        new_returns = []
        try:
            for ret in (sources.get("supplier_returns", []) if return_sources is None or type(rid) is not str
                        else return_sources.get(rid.removeprefix("receipt:"), ())):
                if str(ret.get("receipt_id")) != rid.removeprefix("receipt:") or ret.get("accepted") is not True:
                    continue
                if instant(ret["accepted_at"]) > now:
                    continue
                return_key = "return:" + str(ret["id"])
                if return_key not in facts:
                    new_returns.append(return_key)
                fact(return_key, {"receipt_id": rid, "amount": amount(money(ret["amount"]))})
                if return_facts is not None:
                    return_facts.setdefault(rid, {})[return_key] = facts[return_key]
            returned = sum((money(v["amount"]) for k, v in (facts.items() if return_facts is None
                            else return_facts.get(rid, {}).items())
                            if k.startswith("return:") and v["receipt_id"] == rid), ZERO)
            if returned > money(receipt["amount"]):
                raise ValueError("supplier_return_exceeds_receipt")
        except (ValueError, KeyError, TypeError, InvalidOperation) as error:
            for return_key in new_returns:
                facts.pop(return_key, None)
                if return_facts is not None:
                    return_facts.get(rid, {}).pop(return_key, None)
            issue(str(error), rid)
            returned = sum((money(v["amount"]) for k, v in (facts.items() if return_facts is None
                            else return_facts.get(rid, {}).items())
                            if k.startswith("return:") and v["receipt_id"] == rid), ZERO)
        provenance = {name: metadata.get(name) or previous.get(name)
                      for name in ("source_invoice_id", "source_invoice_number", "source_component_fully_invoiced")
                      if metadata.get(name) or previous.get(name)}
        put(key, "supplier", receipt["supplier_id"], "supplier", currency,
            confirmed=money(receipt["amount"]) - returned,
            business_date=instant(receipt["accepted_at"]).astimezone(RIYADH).date(), evidence_ids=[rid],
            net_amount=receipt.get("net_amount", receipt["amount"]), tax_amount=receipt.get("tax_amount", "0.00"),
            gross_amount=receipt.get("gross_amount", receipt["amount"]), returned_amount=amount(returned),
            tax_evidence=deepcopy(receipt.get("tax_evidence")),
            **provenance, source_invoice_approved_at=receipt["accepted_at"])

    # Receipt facts are fixed before order projection. Index them once instead
    # of scanning the complete financial history for each physical item.
    receipts_by_item = {}
    for key, value in facts.items():
        calculation_checkpoint()
        if key.startswith('receipt:'):
            receipts_by_item.setdefault((value['order_id'], value['item_id']), {})[key] = value
    reference_owners = split_reference_owners(facts)
    from operational_statement_payment_engine import apply_statement_payment, context as statement_payment_context
    statement_context = statement_payment_context(result) if any(
        (order.get('payment') or {}).get('statement_basis') for order in sources.get('orders', [])) else None
    # Recognize the base before projecting a later delivery. That delivery owns
    # COD and its commission; it must not create a second base-shipping fact.
    from operational_completed_shipping import apply_deferred_events
    from operational_courier_dispatch import apply_events as apply_dispatch_events
    apply_dispatch_events(result, sources.get('dispatch_shipping_events', []), start, now, issue)
    apply_deferred_events(result, sources.get('completed_shipping_events', []), start, now, issue)
    # Only this loop needs order-local rollback. Save touched entries, including
    # writes made by split-payment helpers, instead of copying the whole ledger
    # for every order. These request-local maps become ordinary dicts below.
    order_maps = {}
    for name in ("obligations", "facts", "provider_reports", "cod_reports"):
        order_maps[name] = engine[name] = ReconciliationMap(
            engine[name], calculation_checkpoint, index_facts=name == "facts")
    obligations, facts = order_maps["obligations"], order_maps["facts"]
    order_inputs = [(order, False) for order in sources.get("orders", [])]
    order_inputs.extend((order, True) for order in sources.get("delivery_events", []))
    for order, delivery_only in order_inputs:
        calculation_checkpoint()
        oid = str(order.get("id", ""))
        checkpoint = {name: mapping.checkpoint() for name, mapping in order_maps.items()}
        try:
            created = instant(order["created_at"])
            original_delivery_date = False
            registered_service = bool(delivery_only and order.get("registered_service_only")
                                      and PREFIX + oid in engine.get("delivery_register", {}) and start < created <= now)
            if delivery_only or order.get("delivery_event"):
                event = order.get("delivery_event") or {}
                carrier = order.get("carrier") or {}
                undated = status_delivery(event)
                delivered = None if undated else instant(event.get("delivered_at"))
                recorded = instant(event.get("recorded_at")) if undated else None
                manual = event.get('schema') == OWNER_DELIVERY_SCHEMA
                if manual:
                    validate_owner_delivery(result, event)
                valid_time = ((event.get('recognition_basis') == OWNER_DELIVERY_BASIS
                               and event.get('delivered_at') is None and order.get('delivered_at') is None
                               and max(start, created) <= recorded <= now
                               and delivery_only == (created <= start)) if manual else
                              ((not delivery_only or registered_service) and event.get("recognition_basis") == STATUS_BASIS
                               and event.get("delivered_at") is None and order.get("delivered_at") is None
                               and start < created <= recorded <= now) if undated else
                              (start <= delivered <= now and created <= delivered
                               and (registered_service or not (created > start if delivery_only else created < start))
                               and instant(order.get("delivered_at")) == delivered))
                if (not oid or (not undated and event.get("schema") != "operational_delivery_event_v1")
                        or not event.get("id") or str(event.get("order_id")) != oid
                        or event.get("order_number") != order.get("order_number")
                        or instant(event.get("order_created_at")) != created
                        or not valid_time
                        or order.get("status") not in DELIVERED
                        or not isinstance(order.get("currency"), str) or not order["currency"]
                        or event.get("currency") != order["currency"]
                        or (event.get("party_type") == "store_driver" and "delivery_register" not in sources and order["currency"] != "SAR")
                        or event.get("party_type") not in {"courier", "store_driver"}
                        or not event.get("party_id") or event.get("party_id") != carrier.get("id")
                        or event.get("party_type") != carrier.get("party_type", carrier.get("kind"))):
                    raise ValueError("operational_delivery_event_contract_invalid")
                frozen_delivery = facts.get("shipping:" + oid)
                if frozen_delivery and (frozen_delivery.get("id") != event["party_id"]
                        or frozen_delivery.get("party_type") != event["party_type"]
                        or (not (frozen_delivery.get("recognition_basis") == event.get('recognition_basis')
                                 and frozen_delivery.get("delivered_at") is None
                                 and instant(frozen_delivery.get("recorded_at")) == recorded) if undated else
                            not delivery_time_matches(frozen_delivery, delivered, order_id=oid,
                                                      native_driver_earning=order.get("native_driver_earning")))):
                    raise ValueError("operational_delivery_confirmed_evidence_changed")
                # Separate provenance preserves the payload of existing shipping
                # facts and the obligation IDs used by recorded settlements.
                original_delivery_date = not undated
                if original_delivery_date:
                    fact("delivery_event:" + oid, deepcopy(event))
            elif not start <= created <= now:
                continue
            updated = instant(order.get("updated_at", order["created_at"]))
            if not registered_service and oid in versions and updated < instant(versions[oid]):
                continue
            currency = order["currency"]
            cancelled = order.get("status") in CANCELLED
            if not delivery_only:
                current_item_keys = {"supplier:" + oid + ":" + str(item["id"]) for item in order.get("items", [])}
                # Preserve legacy keys containing colons without guessing their
                # component boundaries. Normal order IDs use the bounded index.
                old_keys = obligations.keys() if ':' in oid else supplier_keys.get(oid, ())
                for old_key in old_keys:
                    old_row = obligations.get(old_key)
                    if old_row is None:
                        continue  # A prior failed order may have rolled this key back.
                    if (old_key.startswith("supplier:" + oid + ":") and ":receipt:" not in old_key
                            and old_key not in current_item_keys and order.get("items_complete") is not False):
                        obligations[old_key] = {**old_row, "expected": "0.00"}
                for item in order.get("items", []):
                    iid = str(item["id"])
                    key = "supplier:" + oid + ":" + iid
                    total = money(item["cost"]) * money(item.get("quantity", 1))
                    relevant = receipts_by_item.get((oid, iid), {})
                    received = sum((money(v.get("net_amount", v["amount"])) for v in relevant.values()), ZERO)
                    # A validated native invoice covers the whole physical component.
                    # Its actual price replaces the old estimate, even if the price is
                    # lower. Partial legacy receipts retain the previous remainder rule.
                    fully_invoiced = any(obligations.get(key + ":" + rid, {}).get(
                        "source_component_fully_invoiced") is True for rid in relevant)
                    if received > total and not fully_invoiced:
                        issue("supplier_receipt_exceeds_estimate", key)
                    # Expected moves with the current assignment; confirmed is by actual receiver.
                    expected_party = item.get("supplier_id") if item.get("supplier_receipt_proven") is True else None
                    cost_currency = item.get("cost_currency") or currency
                    # Source currency belongs to this component, not the sale.
                    physically_received = item.get("supplier_receipt_proven") is True
                    eligible = physically_received or unreceived_eligible(order.get("status"))
                    put(key, "supplier", expected_party, "supplier", cost_currency,
                        expected=ZERO if not eligible or fully_invoiced else max(total - received, ZERO),
                        business_date=created.date(),
                        **({"source_cost_stage": item["source_cost_stage"]} if item.get("source_cost_stage") else {}))
            carrier = order.get("carrier")
            service_key = "shipping:" + oid
            frozen = facts.get(service_key)
            original_date_held = bool((frozen or carrier and order.get("status") in DELIVERED)
                                      and not original_delivery_date)
            if original_date_held:
                issue("operational_shipping_original_date_unproven", oid,
                      party_type=(frozen or {}).get("party_type") or (carrier or {}).get("party_type", (carrier or {}).get("kind", "courier")),
                      party_id=(frozen or {}).get("id") or (carrier or {}).get("id"),
                      missing_fields=["delivery_timestamp"])
                # A newly CREATED post-opening order with a verified Salla
                # delivered status may earn one courier base fee at the *first
                # observed status* time, never at a fabricated delivery time.
                # Keep the delivery/COD/bank hold below unchanged. Legacy
                # orders and non-courier statuses remain excluded here.
                from operational_delivery_register import uses_retained_deliveries
                if uses_retained_deliveries(now):
                    from operational_courier_observed_fees import apply_observed_courier_base
                    apply_observed_courier_base(
                        result, order, start, now, put, fact, issue, shipping_allocations)
                from operational_driver_original_dates import apply_undated_fee
                apply_undated_fee(result, order, start, now, put, fact, issue, shipping_allocations)
                # Hold only this source family. Do not freeze an observation as
                # delivery, create new COD/fee evidence, promote a forecast, or
                # touch an already recorded row. Supplier/provider processing
                # continues below and a later native event can use the same IDs.
                carrier, frozen = None, None
            completed_fee = facts.get('completed_shipping:' + oid) or facts.get('dispatch_shipping:' + oid)
            base_managed = bool(completed_fee or order.get('completed_shipping_base_managed'))
            if base_managed and carrier:
                if completed_fee and (carrier.get('id') != completed_fee.get('party_id')
                        or carrier.get('party_type', carrier.get('kind')) != completed_fee.get('party_type')):
                    raise ValueError('operational_shipping_completion_delivery_party_changed')
                # Keep independent COD components exactly as quoted. An opaque
                # aggregate cannot be separated safely and is never charged.
                parts = [deepcopy(part) for part in carrier.get('fee_components', [])
                         if part.get('id') != 'base_shipping']
                carrier = {**carrier, 'fee_components': parts, 'cost': None}
                for key in (service_key, service_key + ':base_shipping'):
                    row = obligations.get(key)
                    if (row and money(row.get('confirmed', '0')) == ZERO and key not in shipping_allocations
                            and not (key != service_key and key in facts)):
                        obligations[key] = {**row, 'expected': '0.00'}
            try:
                fee_currency = shipping_currency(oid, carrier, frozen, currency)
                if carrier and carrier.get("fee_components"):
                    carrier = {**carrier, "fee_components": shipping_components(oid, carrier)}
                    fixed_key = service_key + ":cod_fixed_commission"
                    if (fixed_key in obligations and not facts.get(fixed_key)
                            and fixed_key not in shipping_allocations
                            and money(obligations[fixed_key].get("confirmed", "0")) == ZERO
                            and not any(row["id"] == "cod_fixed_commission" for row in carrier["fee_components"])):
                        obligations[fixed_key] = {**obligations[fixed_key], "expected": "0.00"}
            except ValueError as error:
                fee_currency = None
                issue(str(error), service_key)
            if frozen is None and carrier and order.get("status") in DELIVERED:
                event = order.get("delivery_event") or {}
                recording = ({"recognition_basis": event['recognition_basis'], "recorded_at": event["recorded_at"],
                              "business_date_basis": "recognition_recorded_at"} if status_delivery(event) else {})
                frozen = fact(service_key, {"id": carrier["id"], "cost": amount(money(carrier["cost"])) if carrier.get("cost") is not None and fee_currency else None,
                                           "party_type": carrier.get("party_type", carrier.get("kind", "courier")),
                                           "delivered_at": order.get("delivered_at", updated.isoformat()),
                                           **recording,
                                           "cod_amount": amount(money(order.get("cod_amount", "0"))),
                                           "cod_evidence": deepcopy(order.get("cod") or ({"evidence_complete": False} if order.get("cod_required") else {})),
                                           "component_mode": bool(carrier.get("fee_components")),
                                           **({"fee_currency": fee_currency} if fee_currency and
                                              (carrier.get("cost") is not None or recording and carrier.get("currency")) else {})})
            cod_fact = facts.get("cod_collection:" + oid)
            cod_evidence = deepcopy(order.get("cod") or {})
            delivery_held = order.get('shipping_evidence_held') is True or original_date_held
            if frozen:
                original_evidence = frozen.get("cod_evidence", {})
                # Delivery freezes the executor, not an absent cash collection.
                candidate = original_evidence if original_evidence.get("evidence_complete", True) else cod_evidence
                candidate_amount = frozen["cod_amount"] if candidate is original_evidence else order.get("cod_amount", "0")
                executor_matches = carrier and carrier["id"] == frozen["id"]
                if (not delivery_held and cod_fact is None and (candidate or not order.get("cod_required"))
                        and candidate.get("evidence_complete", True) and (candidate is original_evidence or executor_matches)):
                    cod_fact = fact("cod_collection:" + oid, {"amount": amount(money(candidate_amount)),
                        "evidence": deepcopy(candidate), "party_id": frozen["id"]})
                if cod_fact:
                    original = cod_fact["evidence"]
                    proof_key = "cod_customer_confirmation:" + oid
                    proof = facts.get(proof_key)
                    # Customer payment proof can complete later while custody remains
                    # the same immutable zero for bank/card collections.
                    if (proof is None and executor_matches and cod_evidence.get("evidence_complete") is True
                            and cod_evidence.get("collection_confirmed") is True
                            and original.get("collection_confirmed") is False
                            and original.get("payment_method") in {"bank_transfer", "card_terminal"}
                            and cod_evidence.get("payment_method") == original.get("payment_method")
                            and cod_evidence.get("evidence_ids") == original.get("evidence_ids")
                            and money(cod_evidence.get("custody_amount", "0")) == money(cod_fact["amount"])):
                        proof = fact(proof_key, {"evidence": deepcopy(cod_evidence)})
                    cod_evidence = deepcopy(proof["evidence"] if proof else original)
            confirmed_cod = money(cod_fact["amount"]) if cod_fact else ZERO
            cod_metadata = {"gross": cod_evidence.get("gross"), "collected": cod_evidence.get("collected"),
                            "customer_outstanding": cod_evidence.get("outstanding"),
                            "custody_amount": cod_evidence.get("custody_amount"),
                            "collection_amount": cod_evidence.get("collection_amount"),
                            "payment_method": cod_evidence.get("payment_method"), "evidence_ids": cod_evidence.get("evidence_ids", [])}
            if cod_evidence and not delivery_held:
                engine["cod_reports"]["cod:" + oid] = {**cod_metadata, "order_id": oid, "currency": currency,
                    "party_id": frozen["id"] if frozen else (carrier or {}).get("id"),
                    "confirmed_custody": amount(confirmed_cod)}
            # A verified current delivery ends the open shipping forecast. If
            # prior payouts or a native fee hold recognition, retire only its
            # mutable estimates. Leaving a zero foreign row would still block
            # a later review of the contract-currency payable under that ID.
            held_courier = ((not delivery_only or (order.get('delivery_event') or {}).get('schema') == OWNER_DELIVERY_SCHEMA)
                            and (carrier or {}).get("fee_recognition_held") is True
                            and (order.get("delivery_event") or {}).get("party_type") == "courier")
            if frozen and held_courier:
                aggregate_priced = frozen.get("cost") is not None or "shipping_fee:" + oid in facts
                for key in shipping_keys.get(service_key, ()):
                    row = obligations.get(key)
                    if (row and row.get("kind") == "shipping" and not aggregate_priced
                            and not (key != service_key and key in facts) and key not in shipping_allocations
                            and money(row.get("confirmed", "0")) == ZERO):
                        del obligations[key]
            elif frozen and fee_currency and not order.get('prepaid_shipping'):
                if order.get("native_driver_earning"):
                    earning = order["native_driver_earning"]
                    if (earning["party_id"] != frozen["id"] or frozen["party_type"] != "store_driver"
                            or (not (earning.get("recognition_basis") == frozen.get("recognition_basis") == order['delivery_event']['recognition_basis']
                                     and earning.get("delivered_at") is frozen.get("delivered_at") is None
                                     and earning.get("recorded_at") == frozen.get("recorded_at"))
                                if status_delivery(order.get("delivery_event")) else
                                not delivery_time_matches(frozen, earning["delivered_at"], order_id=oid,
                                                          native_driver_earning=earning))):
                        raise ValueError("driver_fee_saved_conflict")
                    fact("native_driver_earning:" + oid, {k: v for k, v in earning.items() if k != "party_name"})
                # Identity/COD can be proven while the fee contract is incomplete.
                # A later verified fee attaches to the already frozen actual executor.
                fee = facts.get("shipping_fee:" + oid)
                if fee is None and frozen.get("cost") is not None:
                    fee = {"cost": frozen["cost"]}
                if not base_managed and fee is None and carrier and carrier["id"] == frozen["id"] and carrier.get("cost") is not None:
                    fee = fact("shipping_fee:" + oid, {"cost": amount(money(carrier["cost"])), "currency": fee_currency})
                components = carrier.get("fee_components", []) if carrier and carrier["id"] == frozen["id"] else []
                # Preserve an already confirmed aggregate from older snapshots;
                # introducing component rows must not duplicate that liability.
                if not frozen.get("component_mode") and money(obligations.get(service_key, {}).get("confirmed", "0")):
                    components = []
                if components and not facts.get("shipping_components:" + oid):
                    fact("shipping_components:" + oid, {"enabled": True})
                component_mode = base_managed or frozen.get("component_mode") or bool(facts.get("shipping_components:" + oid))
                if component_mode:
                    if service_key in obligations:
                        obligations[service_key] = {**obligations[service_key], "expected": "0.00"}
                    for component in components:
                        component_key = service_key + ":" + component["id"]
                        component_fact = facts.get(component_key)
                        if component_fact is None and component.get("complete") and component.get("amount") is not None:
                            component_fact = fact(component_key, {"cost": amount(money(component["amount"])), "currency": fee_currency})
                        if component_fact is not None:
                            put(component_key, "shipping", frozen["id"], frozen["party_type"], fee_currency,
                                confirmed=money(component_fact["cost"]), business_date=shipping_day(frozen, obligations.get(component_key)),
                                fee_component=component["id"], **shipping_recording(frozen))
                        elif component_key in obligations:
                            obligations[component_key] = {**obligations[component_key], "expected": "0.00"}
                elif fee is not None:
                    put(service_key, "shipping", frozen["id"], frozen["party_type"], fee_currency,
                        confirmed=money(fee["cost"]), business_date=shipping_day(frozen, obligations.get(service_key)), **shipping_recording(frozen))
                elif service_key in obligations:
                    obligations[service_key] = {**obligations[service_key], "expected": "0.00"}
            if frozen:
                if not delivery_held and (confirmed_cod or cod_evidence or "cod:" + oid in obligations):
                    put("cod:" + oid, "cod", frozen["id"], frozen["party_type"], currency,
                        confirmed=confirmed_cod, direction="receivable", business_date=shipping_day(frozen, obligations.get("cod:" + oid)),
                        **cod_metadata, **shipping_recording(frozen))
            elif carrier:
                if fee_currency and carrier.get("fee_components"):
                    if service_key in obligations:
                        obligations[service_key] = {**obligations[service_key], "expected": "0.00"}
                    for component in carrier["fee_components"]:
                        component_key = service_key + ":" + component["id"]
                        put(component_key, "shipping", carrier["id"], carrier.get("party_type", carrier.get("kind", "courier")), fee_currency,
                            expected=ZERO if cancelled or not component.get("complete") else money(component["amount"]),
                            business_date=created.date(), fee_component=component["id"])
                elif fee_currency and not base_managed and carrier.get("cost") is not None:
                    put(service_key, "shipping", carrier["id"], carrier.get("party_type", carrier.get("kind", "courier")), fee_currency,
                        expected=ZERO if cancelled else money(carrier["cost"]), business_date=created.date())
                elif fee_currency and service_key in obligations:
                    obligations[service_key] = {**obligations[service_key], "expected": "0.00"}
                put("cod:" + oid, "cod", carrier["id"], carrier.get("party_type", carrier.get("kind", "courier")), currency,
                    expected=ZERO if cancelled else money(order.get("cod_amount", "0")), direction="receivable", business_date=created.date(), **cod_metadata)
            elif not original_date_held:
                prior_shipping = (obligations.items() if ':' in oid else obligations.ordered_items(
                    {*shipping_keys.get(service_key, ()), "cod:" + oid}))
                for key, obligation in prior_shipping:
                    if (fee_currency and not order.get('prepaid_shipping') and not order.get('shipping_evidence_held')
                            and (key == service_key or key.startswith(service_key + ":"))) or key == "cod:" + oid:
                        obligations[key] = {**obligation, "expected": "0.00"}
            provider_date_held = False
            from operational_order_payment_events import apply_paid_page, apply_retained_payment
            if (not delivery_only and (apply_paid_page(result, order, now, put,
                    fact_items=facts.facts_for(("capture:", "refund:"), oid))
                    or apply_retained_payment(result, order, now, put,
                        fact_items=facts.facts_for(("capture:", "refund:"), oid)))):
                if statement_context is not None:
                    apply_statement_payment(result, order, now, put, issue, statement_context, fee_only=True)
                versions[oid] = updated.isoformat()
                continue
            if (not delivery_only and statement_context is not None
                    and apply_statement_payment(result, order, now, put, issue, statement_context)):
                versions[oid] = updated.isoformat()
                continue
            if (not delivery_only and order.get("payment") and
                    apply_split_payment(result, order, now, put, issue, sources.get("fee_policies", []), reference_owners)):
                versions[oid] = updated.isoformat()
                continue
            if not delivery_only and order.get("payment"):
                payment = dict(order["payment"], currency=currency)
                provider_key = "provider:" + oid
                provider_facts = facts.checkpoint()
                page = payment.get("order_page_balance")
                page_key = "provider_order_balance:" + oid
                page_mode = (page is not None and not payment.get("captures")) or page_key in facts
                try:
                    refs = {str(c["id"]) for c in payment.get("captures", [])}
                    if page and page.get("transaction_reference"):
                        refs.add(page["transaction_reference"])
                    if any(reference_owners.get(ref, set()) - {oid} for ref in refs):
                        raise ValueError("provider_capture_identity_conflict")
                    current_refunds = [r for r in payment.get("refunds", [])
                                       if r.get("status") in {"executed", "settled", "Refund Executed", "Settled"}]
                    # The original scan validates this prefix on its first fact,
                    # even when none of those facts belongs to a refund. Keep
                    # that error boundary for malformed legacy payment shapes.
                    refund_prefix = "refund:" + payment["provider"] + ":" if facts else None
                    for fk, fv in facts.facts_for("refund:", oid):
                        if fk.startswith(refund_prefix) and fv["order_id"] == oid:
                            rid = fk[len(refund_prefix):]
                            if not any(str(r["id"]) == rid for r in current_refunds):
                                current_refunds.append({"id": rid, "amount": fv["amount"], "status": "executed"})
                    payment["refunds"] = current_refunds
                    if page_mode and current_refunds and corroborated_refund_basis(facts.get(page_key), payment, facts, oid):
                        page_mode = False
                    page_fact = observed_balance(page, payment, order, result, now=now, start=start,
                        fact_items=facts.facts_for(("capture:", "refund:"), oid)) if page_mode else None
                    policy_day = created.astimezone(RIYADH).date()
                    try:
                        earliest_date = None
                        capture_days = [instant(c["captured_at"]).astimezone(RIYADH).date()
                                        for c in payment.get("captures", []) if created <= instant(c["captured_at"]) <= now]
                        if capture_days:
                            earliest_date, policy_day = min(capture_days), max(capture_days)
                        elif page_mode and money(page_fact["paid"]) > ZERO:
                            earliest_date = policy_day
                            policy_day = instant(page_fact["observed_at"]).astimezone(RIYADH).date()
                        if payment.get("fee_basis_unavailable"):
                            raise ValueError("provider_fee_plan_unavailable")
                        projection = provider_projection(payment, sources.get("fee_policies", []), policy_day,
                                                         earliest_date=earliest_date, as_of_date=now.astimezone(RIYADH).date())
                    except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError) as exc:
                        if not page_mode and (not isinstance(exc, ValueError) or not independent_capture_without_fee_policy(
                                payment, sources.get("fee_policies", []), policy_day, exc, created=created, as_of=now)):
                            if not page or current_refunds:
                                raise
                            # A corroborating transaction cannot invalidate the independently
                            # proved page balance just because the fee schedule is damaged.
                            observed_balance(page, payment, order, result, now=now, start=start,
                                fact_items=facts.facts_for(("capture:", "refund:"), oid))
                        if not page_mode and any(a.get("obligation_id") in {provider_key, "credit:" + provider_key}
                               for m in result.get("movements", []) for a in m.get("allocations", [])):
                            raise ValueError("provider_settled_capture_review_required") from exc
                        projection = None
                    # A late capture may already be covered by an opening or payout.
                    # A previous successful refresh alone does not establish overlap.
                    recovered = payment.get("capture_source") in {
                        CANONICAL_WITH_UNBOUND_ACTIVITY, NATIVE_TRANSACTION_EVIDENCE_VERSION}
                    require_history_check = projection is None or recovered
                    captures = payment.get("captures", [])
                    paid_total = (payment.get("paid_observation") or {}).get("amount")
                    if not page_mode and (require_history_check or (captures and paid_total is not None)):
                        previous = obligations.get(provider_key, {})
                        if (previous.get("party_id", payment["provider"]) != payment["provider"]
                                or previous.get("currency", currency) != currency
                                or any(v.get("provider") != payment["provider"] for k, v in facts.facts_for("capture:", oid)
                                       if k.startswith("capture:") and v.get("order_id") == oid)):
                            raise ValueError("provider_capture_identity_conflict")
                        prior_as_of = (state.get("engine") or {}).get("as_of")
                        if any("capture:" + str(c["id"]) not in facts for c in captures):
                            if (money(previous.get("confirmed", "0")) > ZERO or
                                    any(k.startswith("capture:") and v.get("order_id") == oid for k, v in facts.facts_for("capture:", oid))):
                                raise ValueError("provider_capture_identity_conflict")
                            late = require_history_check and prior_as_of and any(
                                instant(c["captured_at"]) <= instant(prior_as_of) for c in captures)
                            if (late or result.get("movements")) and late_payment_blocks(result, order, payment, through=now):
                                raise ValueError("provider_historical_capture_review_required" if late else "provider_settled_capture_review_required")
                    # A paid gross obligation already includes settlement fee deductions.
                    # A component refund needs the statement's actual fee-credit allocation;
                    # do not flip that settled obligation or invent a second fee charge.
                    if projection is not None and projection.get("fee_model_version") == 2 and current_refunds and any(
                            a.get("obligation_id") == provider_key and money(a.get("amount", "0")) > ZERO
                            for movement in result.get("movements", [])
                            for a in movement.get("allocations", [])):
                        raise ValueError("provider_postsettlement_refund_review_required")
                    for capture in payment.get("captures", []):
                        if instant(capture["captured_at"]) > now:
                            continue
                        fact("capture:" + str(capture["id"]), {"order_id": oid, "provider": payment["provider"],
                             "amount": amount(money(capture["amount"]))})
                    captured = sum((money(v["amount"]) for k, v in facts.facts_for("capture:", oid)
                                    if k.startswith("capture:") and v["order_id"] == oid), ZERO)
                    if page_mode:
                        facts[page_key] = page_fact
                        captured = money(page_fact["paid"])
                    for refund in payment.get("refunds", []):
                        if refund.get("status") in {"executed", "settled", "Refund Executed", "Settled"}:
                            fact("refund:" + payment["provider"] + ":" + str(refund["id"]),
                                 {"order_id": oid, "amount": amount(money(refund["amount"]))})
                    refunded = sum((money(v["amount"]) for k, v in facts.facts_for("refund:", oid)
                                    if k.startswith("refund:") and v["order_id"] == oid), ZERO)
                    if (captured > money(payment["gross"]) or (captured and refunded > captured)
                            or (captures and paid_total is not None and captured != money(paid_total))):
                        raise ValueError("provider_capture_amount_conflict")
                    confirmed = max(captured - refunded, ZERO)
                    page_booking = (page_fact if page_mode and page_fact.get("recognition_basis") == "order_page_paid_v1" else None)
                    recognition_day = provider_recognition_day(obligations.get(provider_key), captures,
                        currency=currency, confirmed=confirmed, captured=captured, created_at=created, as_of=now,
                        paid_page=page_booking)
                    page_metadata = ({key: page_booking[key] for key in
                        ("recognition_basis", "order_created_at", "business_date_basis", "payment_at")
                        if key in page_booking} if page_booking else {})
                    if projection is None:
                        # Store only the proved gross claim. The absence of a fee
                        # projection keeps fee/net forecasts explicitly unavailable.
                        engine["provider_reports"].pop(provider_key, None)
                        put(provider_key, "provider", payment["provider"], "provider", currency,
                            confirmed=confirmed, direction="receivable", business_date=recognition_day,
                            fee_estimate_complete=False, **page_metadata)
                        issue("provider_fee_estimate_unavailable", provider_key)
                    else:
                        projected = Decimal(projection["expected_receivable"])
                        projection["confirmed_receivable"] = amount(confirmed)
                        engine["provider_reports"][provider_key] = projection
                        if not captured and not page_mode:
                            issue("provider_capture_evidence_missing", provider_key)
                        put(provider_key, "provider", payment["provider"], "provider", currency,
                            expected=max(projected - confirmed, ZERO) if projected >= 0 else abs(projected),
                            confirmed=confirmed, direction="receivable" if projected >= 0 or confirmed else "payable",
                            business_date=recognition_day, projection=projection, **page_metadata)
                    for ref in refs:
                        if "capture:" + ref in facts or (page_mode and page_fact.get("transaction_reference") == ref):
                            reference_owners.setdefault(ref, set()).add(oid)
                except (ValueError, KeyError) as error:
                    facts.rollback(provider_facts)
                    if str(error) in PROVIDER_DATE_ISSUES:
                        provider_date_held = True
                        # A newly observed paid balance cannot change any prior
                        # financial claim until its original date is proved.
                        issue(str(error), provider_key, provider=payment["provider"], party_type="provider",
                              party_id=payment["provider"], missing_fields=["capture_timestamp"])
                    else:
                        if provider_key in obligations:
                            obligations[provider_key] = {**obligations[provider_key], "expected": "0.00", "incomplete": True}
                        if page and str(error) in {"provider_historical_capture_review_required", "provider_settled_capture_review_required"}:
                            balance_review = {k: page[k] for k in
                                              ("order_id", "order_number", "provider", "currency", "gross", "paid", "remaining")}
                            if page.get("source") in {"canonical_salla_closed_tender", "canonical_salla_partial_tender",
                                                       "canonical_salla_adjusted_payment"}:
                                balance_review["source"] = page["source"]
                                if page.get("transaction_reference"):
                                    balance_review["transaction_reference"] = page["transaction_reference"]
                            issues.append({"code": str(error), "source_id": provider_key, "provider": payment["provider"],
                                           "history_proof_hash": proof_hash(order, payment), "history_created_at": order["created_at"],
                                           "order_page_balance_review": balance_review})
                        else:
                            issue(str(error), provider_key)
            if not registered_service and not provider_date_held:
                versions[oid] = updated.isoformat()
        except (ValueError, KeyError, TypeError, InvalidOperation) as error:
            for name, mapping in order_maps.items():
                mapping.rollback(checkpoint[name])
            issue(str(error), oid)
        finally:
            for mapping in order_maps.values():
                mapping.forget()

    for name, mapping in order_maps.items():
        engine[name] = dict(mapping)
    obligations, facts = engine["obligations"], engine["facts"]

    from operational_driver_pending_receipts import apply as apply_pending_receipts
    apply_pending_receipts(result, (order["driver_pending_receipt"] for order, _ in order_inputs
                                  if "driver_pending_receipt" in order), as_of, issue)

    if engine.get('provider_fee_inputs', {}).get('statement_payment_events'):
        from operational_provider_statement_fees import freeze_statement_fee_events
        freeze_statement_fee_events(result)

    from operational_salary_projection import candidates as salary_candidates, legacy_salary_day_matches
    from operational_salary_start import select_first_day
    try:
        first_salary_day = select_first_day(state, now)
    except (ValueError, KeyError, TypeError):
        issue("operational_salary_start_policy_invalid", "salary_start")
        first_salary_day = None
    today = now.astimezone(RIYADH).date()
    # An invalid policy never rewrites recorded days or silently accrues using
    # another cutoff. Other operational sources can still reconcile.
    current_salary = {}
    for employee in (sources.get("employees", []) if first_salary_day is not None else []):
        calculation_checkpoint()
        eid = str(employee.get("id", ""))
        try:
            projected, missing = salary_candidates(employee, first_salary_day, today)
            current_salary.update(projected)
            for key in missing:
                issue("salary_contract_missing", key)
        except (ValueError, KeyError, TypeError, InvalidOperation) as error:
            issue(str(error), eid)
    conflicts = {} if first_salary_day is not None else deepcopy(engine.get("salary_conflicts", {}))
    for key, previous in (engine["salary_days"].items() if first_salary_day is not None else []):
        calculation_checkpoint()
        proposed = current_salary.get(key)
        previous_currency = previous.get("currency", obligations.get(key, {}).get("currency"))
        if (proposed is None or previous.get("amount") != proposed["amount"]
                or previous_currency != proposed["currency"]) and not legacy_salary_day_matches(
                    key, previous, proposed, previous_currency):
            conflicts[key] = {"recorded": deepcopy(previous), "proposed": deepcopy(proposed),
                              "action_required": "review_documented_salary_adjustment"}
            issue("salary_source_changed", key)
    previous_conflicts = engine.get("salary_conflicts", {})
    for key, conflict in conflicts.items():
        calculation_checkpoint()
        if previous_conflicts.get(key) != conflict:
            event = {"action": "salary_source_changed", "obligation_id": key,
                     "before": previous_conflicts.get(key), "after": deepcopy(conflict),
                     "actor_id": "operational_worker", "source": "mz2", "at": now.isoformat()}
            event["id"] = fingerprint({**event, "sequence": len(engine["audit"])})
            engine["audit"].append(event)
    if conflicts or "salary_conflicts" in engine:
        engine["salary_conflicts"] = conflicts
    for key, candidate in current_salary.items():
        calculation_checkpoint()
        if key not in engine["salary_days"]:
            engine["salary_days"][key] = candidate
            eid, business_day = key[len("salary:"):].rsplit(":", 1)
            put(key, "salary", eid, "employee", candidate["currency"],
                confirmed=Decimal(candidate["amount"]), business_date=business_day)

    for snapshot in sorted(sources.get("ad_snapshots", sources.get("advertising", [])), key=lambda r: str(r.get("observed_at", ""))):
        calculation_checkpoint()
        key = "advertising:" + str(snapshot.get("account_id")) + ":" + str(snapshot.get("date"))
        try:
            observed = instant(snapshot["observed_at"])
            ad_date = day(snapshot["date"])
            zone = ZoneInfo(snapshot.get("timezone") or state.get("timezone") or "Asia/Riyadh")
            day_start = datetime.combine(ad_date, datetime.min.time(), zone)
            day_end = datetime.combine(ad_date + timedelta(days=1), datetime.min.time(), zone)
            if observed > now or day_end <= start:
                continue
            # The partial first day cannot be separated from the baseline without explicit coverage evidence.
            if day_start < start < day_end and not snapshot.get("covers_since_start"):
                issue("advertising_start_day_coverage_required", key)
                continue
            value = money(snapshot["amount"])
            prior = engine["ad_days"].get(key)
            if prior and observed < instant(prior["observed_at"]):
                continue
            closed = snapshot.get("closed") is True and snapshot.get("complete") is True
            if closed and (not snapshot.get("day_ended") or observed < day_end or now < day_end + timedelta(hours=2)):
                issue("advertising_close_not_due_or_evidence_incomplete", key)
                closed = False
            projected = advertising_projection(snapshot, state)
            first_part = next(iter(projected.values()))
            funding = first_part["funding_mode"]
            wallet_first = snapshot.get("funding_policy") == "wallet_first"
            fraction = Decimal(first_part["wallet_fraction"])
            if prior and prior["closed"] and (prior.get("funding_type", funding) != funding
                                             or Decimal(prior.get("wallet_fraction", str(fraction))) != fraction
                                             or prior.get("timezone", str(zone)) != str(zone)
                                             or prior.get("funding_policy") != snapshot.get("funding_policy")):
                raise ValueError("advertising_closed_funding_changed")
            active_parts = set(projected)
            previous_parts = {identity: obligations[identity] for identity in active_parts if identity in obligations}
            if prior and prior["closed"] and any(row.get("currency") != snapshot["currency"] for row in previous_parts.values()):
                raise ValueError("advertising_closed_currency_changed")
            if prior and prior["closed"] and any(advertising_fx_basis(row) != advertising_fx_basis(projected[identity])
                                                   for identity, row in previous_parts.items()):
                raise ValueError("advertising_closed_fx_changed")
            # Validate retiring rows before writing either the day or its fact.
            retired = [identity for identity in (key, key + ":wallet", key + ":credit")
                       if identity in obligations and identity not in active_parts and money(obligations[identity]["confirmed"]) == ZERO]
            correction = None
            if prior and prior["closed"]:
                changed = (amount(value) != prior["amount"]
                    or advertising_financial_vector(previous_parts) != advertising_financial_vector(projected))
                if changed:
                    correction_id = snapshot.get("correction_id")
                    if snapshot.get("correction_approved") is not True or not isinstance(correction_id, str) or not correction_id.strip():
                        raise ValueError("advertising_closed_day_correction_required")
                    if not closed:
                        raise ValueError("advertising_correction_close_evidence_required")
                    correction = ("ad_correction:" + correction_id, {"day": key, "amount": amount(value),
                        "parts": advertising_financial_vector(projected)})
                closed = True
            # No fallible amount/funding preparation remains after this fact.
            if correction is not None:
                fact(*correction)
            engine["ad_days"][key] = {"amount": amount(value), "closed": closed, "observed_at": observed.isoformat(),
                                      "funding_type": funding, "wallet_fraction": str(fraction), "timezone": str(zone),
                                      **({"funding_policy": "wallet_first"} if wallet_first else {})}
            for old_key in retired:
                obligations[old_key].update(expected="0.00", superseded=True)
            for part_key, part in projected.items():
                if not closed:
                    part["expected"], part["confirmed"] = part["confirmed"], "0.00"
                if obligations.get(part_key, {}).get("name"):
                    part["name"] = obligations[part_key]["name"]
                obligations[part_key] = part
        except (ValueError, KeyError, TypeError, InvalidOperation) as error:
            issue(str(error), key)

    for recurring in sources.get("recurring", sources.get("recurring_obligations", [])):
        calculation_checkpoint()
        key = "recurring:" + str(recurring.get("id"))
        try:
            raw_due = recurring["due_at"]
            due = datetime.combine(day(raw_due), datetime.min.time(), RIYADH) if len(str(raw_due)) == 10 else instant(raw_due)
            if due > now or due.astimezone(RIYADH).date() < start.astimezone(RIYADH).date():
                continue
            value = money(recurring["amount"])
            paid_confirmed = sum((money(fact["amount"]) for fact_key, fact in facts.items()
                                  if fact_key.startswith("recurring_payment:") and fact["obligation_id"] == key), ZERO)
            put(key, "recurring", recurring["party_id"], recurring.get("party_type", "external_person"), recurring["currency"],
                expected=max(value-paid_confirmed, ZERO), confirmed=paid_confirmed,
                business_date=due.date(), source_context=deepcopy(recurring.get("source_context", {})),
                source_invoice_id=recurring.get("source_invoice_id", recurring.get("invoice_id")), period_start=recurring.get("period_start"), period_end=recurring.get("period_end"))
        except (ValueError, KeyError, TypeError, InvalidOperation) as error:
            issue(str(error), key)

    from operational_historical_shipping_fee import apply_reviewed_fees
    resolved_fees = apply_reviewed_fees(result, sources, put, fact, issue)
    from operational_driver_delivery_adoption import apply_fees as apply_adopted_driver_fees
    apply_adopted_driver_fees(result, sources.get('driver_delivery_adoption_events', []), put, fact, issue, as_of=now)
    from operational_driver_cash_adoption import apply_cash as apply_adopted_driver_cash
    apply_adopted_driver_cash(result, sources.get('driver_cash_adoption_events', []), put, fact, issue, as_of=now)
    from operational_prepaid_shipping import apply_events
    apply_events(result, sources.get('prepaid_shipping_events', []), start, now, issue)
    if resolved_fees:
        issues = [i for i in issues if (i.get("code"), i.get("source_id")) not in resolved_fees]
    from operational_customer_returns import shipping_obligations
    shipping_obligations(result)
    if sources.get('return_waybills'):
        from operational_return_waybills import project as project_return_waybills
        project_return_waybills(obligations, sources['return_waybills'], now.isoformat(), issue)
    from operational_balance_exchanges import project_exchanges
    project_exchanges(result)
    from operational_balance_inventory import project_inventory
    project_inventory(result)
    coverage = sources.get("delivery_event_coverage") or {}
    if (coverage.get("version") == 1 and instant(coverage.get("started_at")) == start
            and instant(coverage.get("as_of")) == now):
        engine["delivery_event_coverage"] = deepcopy(coverage)
    from operational_provider_balance_sar import refresh_basis
    refresh_basis(result, sources.get("orders", []), issues)
    engine["issues"] = issues
    reconcile_credits(result)
    before = state.get("engine", {}).get("obligations", {})
    for key, row in obligations.items():
        calculation_checkpoint()
        if before.get(key) != row:
            event = {"action": "operational_reconciled", "obligation_id": key,
                     "actor_id": "operational_worker", "source": "mz2",
                     "reason": "مطابقة الدليل التشغيلي المعتمد",
                     "before": before.get(key), "after": deepcopy(row), "at": now.isoformat()}
            event["id"] = fingerprint({**event, "sequence": len(engine["audit"])})
            engine["audit"].append(event)
    calculation_checkpoint()
    return result
