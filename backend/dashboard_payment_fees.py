"""Read-only dashboard fee authority for an already selected order cohort.

Actual imported fee totals supersede estimates. Dated policies are evaluated by
the existing operational calculator; untouched legacy cohorts keep their exact
aggregate rounding. No sales/status selection or financial posting occurs here.
"""
from copy import deepcopy
from datetime import date, datetime, time, timezone, timedelta
from decimal import Decimal, InvalidOperation
import asyncio
import json

from excel_parser import match_settings, normalize_name, resolve_payment_setting
from dashboard_cpu_budget import CPUWorkBudget, COST_PROFIT_BUDGET_MS
from operational_configured_provider_fees import configured_projection, has_capture_policies, _policy_day, _average_gap, RIYADH
from operational_fee_methods import fee_rail, order_fee_rail
from operational_payment_evidence import provider_for, _method_rows, _instant, normalize_payment
from order_currency import order_total_sar, order_amount_to_sar, currency_code, money_decimal, _stored_original_total
from orders_db import orders_to_parsed_cooperative
from payment_methods import (
    is_unselected_payment_method, normalize_payment_method, KNOWN_PAYMENT_SUB_KEYS,
    SALLA, SALLA_WALLET, TABBY, TAMARA, EMKAN,
)
from provider_fee_sources import bind_statement_plan, load_statement_plans
from operational_provider_statement_fees import statement_average_projection
from provider_fee_weekly_sources import load_weekly_statement_averages, load_weekly_fee_source_state
from provider_fee_statement_actual_sources import load_operational_statement_fee_index
from dashboard_split_payment_fees import (
    estimate_split_fees, external_wallet_tenders, split_reference_conflicts,
    internal_wallet_paid_sar, statement_payment_basis,
    native_order_created, _cutoff,
)
from operational_statement_payment import BASIS as STATEMENT_PAYMENT_BASIS
from dashboard_edited_payment_fees import retained_edited_payment_fee, SOURCE as EDITED_PAYMENT_SOURCE

BASIS = "actual_statement_then_dated_provider_policy_then_legacy_settings"
AVERAGE_BASIS = "actual_statement_then_dated_provider_policy_then_weekly_statement_average_then_operational_balance_average_then_legacy_settings"
PAID_DIFFERENCE_SOURCE = "order_total_with_reconciled_paid_difference"
SALLA_SMALL_EXCESS_SOURCE = "salla_order_total_with_small_paid_excess"
# Dashboard-only: restrict closed shortfalls to fractional riyal differences.
CLOSED_SHORTFALL_EXCLUSIVE_LIMIT = Decimal("1.00")
SALLA_SMALL_PAID_EXCESS_LIMIT = Decimal("0.02")
FEE_SOURCE_PROJECTION = {
    "_id": 0, "order_number": 1,
    **{f"raw_by_source.salla_direct.{key}": 1 for key in (
        "id", "reference_id", "order_number", "amounts.total", "amounts.currency", "total", "total_amount",
        "payment", "payment_method", "payment_methods", "created_at", "date", "updated_at", "date_updated", "currency",
        "payment_status", "payment_collection_status", "paid_amount", "remaining_amount", "has_remaining_amount",
        "refunds", "cancellations", "refunded_transactions", "pending_refund_amount", "cancelled", "refunded",
        "refunded_amount", "status", "is_pending_payment", "payment_actions.refund_action", "payment_actions.remaining_action")},
}


def attach_fee_source_evidence(orders, projected_rows):
    """Attach only the projected fee proof in memory, never customer fields."""
    index = {str(row.get("order_number")): row for row in projected_rows}
    for order in orders:
        raw = (index.get(str(order.get("order_number")), {}).get("raw_by_source") or {}).get("salla_direct")
        if isinstance(raw, dict):
            order["_dashboard_fee_source"] = {key: deepcopy(raw[key]) for key in (
                "id", "reference_id", "order_number", "total", "total_amount",
                "payment", "payment_method", "payment_methods", "created_at", "date", "updated_at", "date_updated", "currency",
                "payment_status", "payment_collection_status", "paid_amount", "remaining_amount", "has_remaining_amount",
                "refunds", "cancellations", "refunded_transactions", "pending_refund_amount", "cancelled", "refunded",
                "refunded_amount", "status", "is_pending_payment") if key in raw}
            if "amounts" in raw:
                amounts = raw["amounts"]
                order["_dashboard_fee_source"]["amounts"] = (
                    {key: deepcopy(amounts[key]) for key in ("total", "currency") if key in amounts}
                    if isinstance(amounts, dict) else deepcopy(amounts))
            if "payment_actions" in raw:
                actions = raw["payment_actions"]
                order["_dashboard_fee_source"]["payment_actions"] = (
                    {key: deepcopy(actions[key]) for key in ("refund_action", "remaining_action") if key in actions} if isinstance(actions, dict)
                    else deepcopy(actions))


def dashboard_payment_method(order):
    value = (order.get("actual_payment_method") if order.get("payment_fee_status") == "actual" else None) or order.get("payment_method")
    return str(value or "غير محدد").strip() or "غير محدد"


_method = dashboard_payment_method


def _provider(method):
    return provider_for(method) or ("salla" if fee_rail(method) else None)


async def load_dashboard_fee_context(db, owner, orders, *, as_of=None, fee_context=None,
                                     resolve_statement_actuals=False):
    from payment_method_fee_status import load_fee_setup_context
    supplied = fee_context if fee_context is not None else await load_fee_setup_context(db, owner)
    request_reads = supplied.get("_request_fee_reads")
    # Canonical pricing opts in; its executive collector reuses the same
    # request lookup. Hydrating orders alone must not add a financial read.
    resolve_statement_actuals = resolve_statement_actuals or request_reads is not None
    # The optional memo is owned by one compute request. Tasks never enter the
    # copied fee context, collector, API response, or persistent card cache.
    context = deepcopy({key: value for key, value in supplied.items() if key != "_request_fee_reads"})
    context.update(owner_id=owner, as_of=as_of or context.get("evidence_as_of") or datetime.now(timezone.utc),
                   statement_plans={}, split_fee_reference_conflicts=await split_reference_conflicts(orders, owner))

    async def read_once(key, reader):
        if request_reads is None:
            return await reader()
        if key not in request_reads:
            request_reads[key] = asyncio.create_task(reader())
        return deepcopy(await request_reads[key])
    providers = {p.get("provider") for p in context["policies"] if p.get("status") == "active"
                 and p.get("event_type", "capture") == "capture" and p.get("plan_id")}
    if context["complete"] and providers:
        numbers = [order.get("order_number") for order in orders
                   if order.get("payment_fee_status") != "actual" and _provider(_method(order)) in providers]
        if len(numbers) > 20000:
            context["complete"] = False
            return context
        try:
            context["statement_plans"] = await load_statement_plans(db, owner, providers=providers, order_numbers=numbers)
        except Exception as error:
            # A plan read failure must never fall through to an unrelated rate.
            from fastapi import HTTPException
            from pymongo.errors import PyMongoError
            if not isinstance(error, (PyMongoError, TimeoutError, HTTPException, ValueError)):
                raise
            context["complete"] = False
    tabby_governed = any(row.get("provider") == "tabby" and row.get("status") == "active"
                        and row.get("event_type", "capture") == "capture" for row in context.get("policies", []))
    if context.get("complete") and tabby_governed:
        candidates = [order for order in orders if _provider(_method(order)) == "tabby"]
        currencies = sorted({currency_code(order.get("original_currency") or order.get("currency"), default="SAR")
                             for order in candidates if order.get("payment_fee_status") != "actual"})
        if candidates:
            resolve_statement_actuals = True
            evidence_as_of = context.setdefault("evidence_as_of", datetime.now(timezone.utc))
            if "weekly_fee_source_state" not in context and not context.get("weekly_fee_source_error"):
                try:
                    context["weekly_fee_source_state"] = await load_weekly_fee_source_state(db, owner)
                except ValueError:
                    context["weekly_fee_source_error"] = True
            source_state = None if context.get("weekly_fee_source_error") else context.get("weekly_fee_source_state")
            scope = (owner, str(context["as_of"]), str(evidence_as_of), (source_state or {}).get("revision"))
            context["weekly_statement_averages"] = (
                {} if context.get("weekly_fee_source_error") or not currencies else await read_once(
                    ("weekly", *scope, tuple(currencies)), lambda: load_weekly_statement_averages(
                        db, owner, as_of=context["as_of"], currencies=currencies,
                        source_state=source_state, evidence_as_of=evidence_as_of)))
    # Canonical pricing resolves every selected platform, including an
    # unresolved native method whose principal is proved by a saved statement.
    # BNPL actual fees also retain their independent lookup when configured
    # tariff terms are incomplete. Hydration alone adds no Salla financial read.
    # All paths share the same owner-bound snapshot and request memo.
    statement_orders = [order for order in orders
                        if order.get("user_id") == owner
                        and order.get("payment_fee_status") != "actual"
                        and (resolve_statement_actuals
                             or _provider(_method(order)) in {"tabby", "tamara", "emkan"})]
    # Verified actual provider fees are independent of tariff-policy coverage.
    # Even when configured terms are incomplete, the immutable owner-scoped
    # statement index may establish an actual fee. Unknown proofs still fail
    # closed in _override; no estimated/legacy fee becomes authoritative.
    if statement_orders:
        numbers = tuple(sorted({str(order["order_number"]) for order in statement_orders
                                if order.get("order_number") is not None}))
        if len(numbers) > 20000:
            context["complete"] = False
            return context
        prior = context.get("operational_statement_fees") or {}
        if not isinstance(prior, dict):
            context["complete"] = False
            return context
        missing = tuple(number for number in numbers if number not in prior)
        if missing:
            evidence_as_of = context.setdefault("evidence_as_of", datetime.now(timezone.utc))
            source_state = None if context.get("weekly_fee_source_error") else context.get("weekly_fee_source_state")
            scope = (owner, str(context["as_of"]), str(evidence_as_of),
                     (source_state or {}).get("revision"))
            accepted = await read_once(
                ("actual", *scope, missing), lambda: load_operational_statement_fee_index(
                    db, owner, missing, source_state=source_state, accepted_as_of=evidence_as_of))
            context["operational_statement_fees"] = {**prior, **accepted}
    # WIP-04: bounded, read-only historical re-evaluation. Most orders do
    # not need an extra transaction query. A policy change or a page updated
    # after the report cutoff requires independently dated external tenders.
    # The existing canonical transaction reader enforces tenant bindings,
    # reference collisions and a total-row limit. No backfill or GL write.
    if context.get("complete") and context.get("policies"):
        candidates, starts = [], []
        budget = CPUWorkBudget(COST_PROFIT_BUDGET_MS)
        for order in orders:
            await budget.checkpoint()
            if (order.get("user_id") != owner or order.get("payment_fee_status") == "actual"
                    or _provider(_method(order)) not in {"salla", "tabby", "tamara", "emkan"}):
                continue
            # Dashboard paths may provide a projected Salla fee source, while
            # direct/legacy test cohorts carry the same native source under
            # raw_by_source. Both must follow the identical owner-bound path.
            raw = order.get("_dashboard_fee_source")
            if raw is None:
                raw = (order.get("raw_by_source") or {}).get("salla_direct")
            if not isinstance(raw, dict):
                continue
            methods = raw.get("payment_methods")
            if not isinstance(methods, list) or not 2 <= len(methods) <= 100:
                continue
            try:
                created = _instant(native_order_created(raw))
                updated = _instant(raw.get("updated_at") or raw.get("date_updated"))
                beginning, ending = created.astimezone(RIYADH).date(), updated.astimezone(RIYADH).date()
                if beginning >= ending:
                    continue
                provider = _provider(_method(order))
                changes = any(
                    row.get("status") == "active" and row.get("provider") == provider
                    and row.get("currency") == "SAR"
                    and (beginning < _policy_day(row["effective_from"]) <= ending
                         or row.get("effective_to") and beginning <= _policy_day(row["effective_to"]) < ending)
                    for row in context["policies"] if isinstance(row, dict))
                # A later shipping/status update alone cannot date a payment.
                # Even an unchanged tariff needs proof for a historical report.
                if not changes and updated <= _cutoff(context["as_of"]):
                    continue
            except (ValueError, TypeError, KeyError, AttributeError):
                continue
            candidates.append(raw)
            starts.append(created)
            if len(candidates) > 80:
                break
        if candidates and len(candidates) <= 80:
            from operational_provider_transaction_evidence import load_transaction_rows
            from fastapi import HTTPException
            from pymongo.errors import PyMongoError
            try:
                # The report day may be historical while the immutable Salla
                # transaction record was observed later. This source cutoff
                # is NOT the fee recognition date; _split_basis separately
                # requires every external capture to precede the report day.
                # A date-only evidence watermark means "through this day"
                # and may include hours that have not yet happened. Clamp it
                # to the actual request instant, never admit future evidence.
                now_utc = datetime.now(timezone.utc)
                source_cutoff = min(_cutoff(
                    context.get("evidence_as_of") or now_utc), now_utc)
                raw_rows = await load_transaction_rows(db, owner, candidates,
                    min(starts) - timedelta(microseconds=1), source_cutoff,
                    to_instant=_instant, max_rows=800)
                if isinstance(raw_rows, dict):
                    context["split_fee_transaction_rows"] = raw_rows
                    context["split_fee_source_as_of"] = source_cutoff
            except (ValueError, TypeError, KeyError, AttributeError, TimeoutError,
                    PyMongoError, HTTPException):
                # Missing evidence leaves the original full-period tariff gate
                # unchanged. Never fall back to a guessed current tariff.
                pass
    return context


def merge_statement_estimate_metadata(target, source):
    """Accumulate only affected orders; never label every child of a mixed row."""
    if not source.get("fees_estimated"):
        return
    target["fees_estimated"] = True
    target["estimated_orders_count"] = target.get("estimated_orders_count", 0) + source["estimated_orders_count"]
    sources = {json.dumps(row, sort_keys=True, separators=(",", ":")): row
               for row in [*target.get("fee_estimate_sources", []), *source.get("fee_estimate_sources", [])]}
    target["fee_estimate_sources"] = [deepcopy(sources[key]) for key in sorted(sources)]


def _estimate_calculation_basis(metadata):
    averages = {"weekly_statement_average", "operational_balance_average"}
    return AVERAGE_BASIS if any(row.get("basis") in averages for row in metadata.get("fee_estimate_sources", [])) else BASIS


def _statement_average_estimate(order, context, raw, payment, native_currency, created, refunds, refunded,
                                *, verified_split=None, verified_difference=None):
    """Price a proved Tabby principal whose sole missing qualifier is its plan.

    A split is admitted only through the existing owner-bound native split
    validator. Its internal wallet is sale revenue, not a Tabby fee principal.
    """
    average = context.get("weekly_statement_averages", {}).get(native_currency) or {}
    basis = "weekly_statement_average"
    if not average.get("available"):
        average = average.get("operational_fallback") or {}
        basis = "operational_balance_average"
    if not average.get("available") or not isinstance(average.get("profile"), dict):
        raise ValueError("provider_weekly_statement_average_unavailable")
    profile = average["profile"]
    if (profile.get("provider") != "tabby" or profile.get("native_currency") != native_currency
            or payment.get("plan_id") or payment.get("fee_plan_issue") or refunds or refunded
            or raw.get("is_pending_payment") is True):
        raise ValueError("provider_weekly_average_evidence_incomplete")
    account = payment.get("merchant_account")
    if account and profile.get("merchant_account") != account:
        raise ValueError("provider_weekly_average_account_conflict")
    native_gross = _stored_original_total(order)
    if native_gross is None or native_gross <= 0:
        raise ValueError("provider_weekly_average_paid_evidence_required")
    observed_at = raw.get("updated_at")
    if verified_difference is not None:
        # The single tender and both paid observations were checked against
        # the exact unexecuted difference before entering the plan fallback.
        if (verified_split is not None or native_currency != "SAR"
                or native_gross != Decimal(verified_difference["current_order_amount"])):
            raise ValueError("provider_payment_amount_conflict")
        operations_basis = "one_provider_order_estimate"
    elif verified_split is None:
        as_of = context["as_of"]
        if isinstance(as_of, date) and not isinstance(as_of, datetime) or isinstance(as_of, str) and len(as_of) == 10:
            as_of = datetime.combine(_policy_day(as_of), time.max, tzinfo=RIYADH)
        normalized, diagnostics = normalize_payment(raw, native_currency, native_gross, created, as_of, page_balance=True)
        # Salla's paid observation proves the order-page amount but need not supply
        # a capture timestamp. This authorizes a fee estimate, never a ledger fact.
        if not normalized or any(item["code"] != "provider_capture_evidence_incomplete" for item in diagnostics):
            raise ValueError("provider_weekly_average_paid_evidence_required")
        observed = (normalized.get("paid_observation") or {}).get("amount")
        captures = payment.get("captures") or []  # Already identity/date/amount checked by _override.
        if observed is not None and _decimal(observed) != native_gross:
            raise ValueError("provider_weekly_average_paid_evidence_required")
        if not captures and (observed is None or _decimal(observed) != native_gross):
            raise ValueError("provider_weekly_average_paid_evidence_required")
        operations_basis = "capture_facts" if captures else "one_provider_order_estimate"
    else:
        tenders, start, end, cutoff, dated = verified_split
        external = [leg for leg in tenders if leg["method"] != "customer_wallet"]
        wallet = [leg for leg in tenders if leg["method"] == "customer_wallet"]
        if (native_currency != "SAR" or len(external) != 1 or not wallet
                or external[0]["provider"] != "tabby" or external[0].get("plan_id")
                or external[0].get("fee_plan_issue")):
            raise ValueError("provider_payment_plan_required")
        leg = external[0]
        principal = _decimal(leg["amount"])
        if (principal <= 0 or principal >= native_gross
                or principal + sum((_decimal(row["amount"]) for row in wallet), Decimal(0)) != native_gross):
            raise ValueError("provider_payment_amount_conflict")
        if dated and set(dated) != {leg["reference"]}:
            raise ValueError("provider_transaction_binding_conflict")
        if not start <= end or end > cutoff and not dated:
            raise ValueError("provider_fee_transaction_date_required")
        # Dated captures are already independently bound by _split_basis.
        # An undated tender retains the full observed tariff interval.
        captures = ([{"id": leg["reference"], "amount": leg["amount"],
                      "captured_at": dated[leg["reference"]].isoformat()}] if dated else [])
        payment = {**payment, "captures": captures}
        native_gross = principal
        created, observed_at = start.isoformat(), end.isoformat()
        operations_basis = "capture_facts" if captures else "verified_split_tender"
    arguments = {"policies": context["policies"], "currency": native_currency, "method": _method(order),
        "payment": payment, "refunds": refunds, "refunded": refunded, "created_at": created,
        "observed_at": observed_at, "as_of": context["as_of"], "source_mode": context["source_mode"]}
    allowed, vat, fixed, vat_conflict = _average_gap({}, "tabby", native_gross, arguments)
    if not allowed:
        raise ValueError("provider_weekly_average_policy_conflict")
    projection = statement_average_projection(profile, native_gross, operations=1,
        configured_vat_rate=vat, configured_fixed_fee=fixed, vat_conflict=vat_conflict,
        operations_basis=operations_basis)
    if projection.get("fee") is None or not projection.get("complete"):
        raise ValueError("provider_weekly_average_tax_incomplete")
    native_net = projection["variable"] + projection["fixed"]
    net_sar = order_amount_to_sar(native_net, order)
    total_sar = order_amount_to_sar(projection["fee"], order)
    if net_sar is None or total_sar is None:
        raise ValueError("payment_sales_currency_unverified")
    metadata = {"provider": "tabby", "native_currency": native_currency, "profile_id": profile["profile_id"], "basis": basis,
        "rate_percent": profile["rate_percent"], "fixed_amount_per_sale": format(projection["fixed"], "f"),
        "vat_rate_percent": format(Decimal(projection["vat_rate"]) * 100, "f"),
        "eligible_sale_rows": profile["eligible_sale_rows"],
        "fixed_basis": projection["fixed_basis"], "vat_basis": projection["vat_basis"]}
    if basis == "weekly_statement_average":
        metadata.update(window_start=average["window_start"], window_end=average["window_end"],
            stale_source=average["stale_source"], source_statement_count=len(average["source_statement_ids"]))
    else:
        metadata.update({key: profile.get(key) for key in ("source_as_of", "accepted_at", "source_date_basis")})
        metadata.update({key: average.get(key) for key in ("period_start", "period_end")})
    if verified_difference is not None:
        metadata.update({key: verified_difference[key] for key in
                         ("current_order_amount", "paid_shortfall_amount", "paid_excess_amount")
                         if key in verified_difference})
    return Decimal(str(net_sar)), Decimal(str(total_sar)) - Decimal(str(net_sar)), basis, metadata


def _decimal(value):
    if value is None or isinstance(value, bool) or value == "":
        raise ValueError("payment_fee_amount_missing")
    try:
        value = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("payment_fee_amount_invalid") from None
    if not value.is_finite() or abs(value) > Decimal("999999999999.99"):
        raise ValueError("payment_fee_amount_invalid")
    return value


def _full_timestamp(value):
    if isinstance(value, dict):
        value = value.get("date")
    return isinstance(value, datetime) or isinstance(value, str) and len(value) > 10


def _check_event_date(stamp, created, as_of, reason):
    day = _policy_day(stamp)
    if day > _policy_day(as_of) or created and day < _policy_day(created):
        raise ValueError(reason)
    if _full_timestamp(stamp):
        instant = _instant(stamp)
        if _full_timestamp(as_of) and instant > _instant(as_of):
            raise ValueError(reason)
        if _full_timestamp(created) and instant < _instant(created):
            raise ValueError(reason)


def _check_accepted_wallet_split_basis(order, accepted, native_currency, context):
    """Match an imported actual fee only to the fully verified external share.

    This proof cannot come from the order-page fee estimate: the accepted
    statement itself must be frozen in the operational owner snapshot and
    marked as a validated single-provider wallet split by its own reader.
    """
    if accepted.get("provider") not in {"tabby", "tamara", "salla"}:
        raise ValueError("provider_statement_fee_source_unsupported")
    if (accepted.get("tender_scope") != "single_provider_wallet_split"
            or native_currency != "SAR"
            or not accepted.get("capture_references")):
        raise ValueError("provider_statement_fee_order_conflict")
    from dashboard_split_payment_fees import _split_basis, _raw
    raw = _raw(order)
    payment = raw.get("payment") or {}
    if (not isinstance(payment, dict) or payment.get("split")
            or payment.get("merchant_account") and
            payment["merchant_account"] != accepted.get("merchant_account")):
        raise ValueError("provider_statement_fee_order_conflict")
    now = datetime.now(timezone.utc)
    basis = _split_basis(order, raw, {"owner_id": order.get("user_id"),
        "as_of": now, "evidence_as_of": now,
        "split_fee_reference_conflicts": (context or {}).get(
            "split_fee_reference_conflicts") or ()})
    if basis is None:
        raise ValueError("provider_split_payment_review_required")
    legs = basis[0]
    provider = accepted["provider"]
    external = [leg for leg in legs if leg["method"] != "customer_wallet"]
    wallet = [leg for leg in legs if leg["method"] == "customer_wallet"]
    if (not external or not wallet or
            any(leg["provider"] != provider for leg in external) or
            sorted(leg["reference"] for leg in external) != sorted(accepted["capture_references"])):
        raise ValueError("provider_statement_fee_capture_basis_changed")
    principal = sum((Decimal(leg["amount"]) for leg in external), Decimal(0))
    wallet_total = sum((Decimal(leg["amount"]) for leg in wallet), Decimal(0))
    if (principal != _decimal(accepted["principal_amount"])
            or wallet_total != _decimal(accepted["wallet_principal_amount"])
            or principal + wallet_total != _stored_original_total(order)):
        raise ValueError("provider_statement_fee_amount_conflict")
    if _decimal(accepted["refunded_amount"]) != 0:
        raise ValueError("provider_statement_fee_refund_basis_changed")
    return wallet_total


def _check_accepted_current_basis(order, accepted, native_currency):
    """An accepted fee cannot cover a newer capture/refund merely by amount."""
    raw = order.get("_dashboard_fee_source")
    if raw is None:
        raw = (order.get("raw_by_source") or {}).get("salla_direct", {})
    if not isinstance(raw, dict):
        raise ValueError("provider_statement_fee_order_conflict")
    payment, actions = raw.get("payment") or {}, raw.get("payment_actions") or {}
    if not isinstance(payment, dict) or not isinstance(actions, dict):
        raise ValueError("provider_statement_fee_order_conflict")
    provider = accepted["provider"]
    principal, refunded = _decimal(accepted["principal_amount"]), _decimal(accepted["refunded_amount"])
    if (payment.get("split") or any(_provider(value) != provider for value in (
            payment.get("method"), raw.get("payment_method")) if value)):
        raise ValueError("provider_statement_fee_order_conflict")
    if payment.get("merchant_account") and payment["merchant_account"] != accepted.get("merchant_account"):
        raise ValueError("provider_statement_fee_account_conflict")
    if any(currency_code(value) != native_currency for value in (raw.get("currency"), payment.get("currency")) if value is not None):
        raise ValueError("provider_statement_fee_currency_conflict")

    def amount(value):
        if isinstance(value, dict) and currency_code(value.get("currency"), default=native_currency) != native_currency:
            raise ValueError("provider_statement_fee_currency_conflict")
        result = money_decimal(value)
        if result is None or result < 0:
            raise ValueError("provider_statement_fee_amount_conflict")
        return result

    methods = raw.get("payment_methods") or []
    if not isinstance(methods, list) or any(not isinstance(row, dict) for row in methods):
        raise ValueError("provider_statement_fee_order_conflict")
    if any(_provider(row.get("payment_method")) != provider for row in methods):
        raise ValueError("provider_split_payment_review_required")
    monetary = any(any(key in row for key in ("amount", "transaction_reference")) for row in methods)
    references = {str(payment[key]) for key in ("reference", "transaction_reference") if payment.get(key)}
    if monetary:
        native_rows = _method_rows(raw, provider, native_currency, page_balance=True)
        if sum((row[1] for row in native_rows), Decimal(0)) != principal:
            raise ValueError("provider_statement_fee_amount_conflict")
        references.update(row[0] for row in native_rows if row[0])
    captures = payment.get("captures") or []
    if not isinstance(captures, list) or any(not isinstance(row, dict) or not row.get("id") for row in captures):
        raise ValueError("provider_statement_fee_order_conflict")
    if captures:
        unique = {}
        for capture in captures:
            identity, value = str(capture["id"]), amount(capture.get("amount"))
            if capture.get("currency") is not None and currency_code(capture["currency"]) != native_currency:
                raise ValueError("provider_statement_fee_currency_conflict")
            if identity in unique and unique[identity] != value:
                raise ValueError("provider_statement_fee_order_conflict")
            unique[identity] = value
        if sum(unique.values()) != principal:
            raise ValueError("provider_statement_fee_amount_conflict")
        references.update(unique)
    if references and accepted.get("capture_references") and references != set(accepted["capture_references"]):
        raise ValueError("provider_statement_fee_capture_basis_changed")
    refund_action, remaining_action = actions.get("refund_action") or {}, actions.get("remaining_action") or {}
    if not isinstance(refund_action, dict) or not isinstance(remaining_action, dict):
        raise ValueError("provider_statement_fee_order_conflict")
    for container in (payment, refund_action, remaining_action):
        if container.get("paid_amount") is not None and amount(container["paid_amount"]) != principal:
            raise ValueError("provider_statement_fee_amount_conflict")
    observations = [_decimal(order.get("actual_refund_amount", 0)) + _decimal(order.get("actual_partial_refund_amount", 0))]
    observations.extend(amount(value) for value in (
        payment.get("refunded"), payment.get("refunded_amount"), raw.get("refunded_amount"), refund_action.get("refund_amount"))
        if value is not None)
    refunds = payment.get("refunds") or []
    native_refunds = refund_action.get("refunded_transactions") or []
    if (not isinstance(refunds, list) or len(refunds) > 100
            or not isinstance(native_refunds, list) or len(native_refunds) > 100
            or any(not isinstance(row, dict) for row in [*refunds, *native_refunds])):
        raise ValueError("provider_statement_fee_refund_basis_changed")
    if native_refunds and (not accepted.get("refund_references") or any(
            row.get("status") not in {"executed", "settled", "Refund Executed", "Settled"} for row in native_refunds)):
        raise ValueError("provider_statement_fee_refund_basis_changed")
    executed = {}
    for refund in [*refunds, *native_refunds]:
        if refund.get("status") not in {"executed", "settled", "Refund Executed", "Settled"}:
            continue
        if not refund.get("id"):
            raise ValueError("provider_statement_fee_refund_basis_changed")
        identity, value = str(refund["id"]), amount(refund.get("amount"))
        if refund.get("currency") is not None and currency_code(refund["currency"]) != native_currency:
            raise ValueError("provider_statement_fee_currency_conflict")
        if identity in executed and executed[identity] != value:
            raise ValueError("provider_statement_fee_refund_basis_changed")
        executed[identity] = value
    if executed:
        observations.append(sum(executed.values()))
        if accepted.get("refund_references") and set(executed) != set(accepted["refund_references"]):
            raise ValueError("provider_statement_fee_refund_basis_changed")
    if any(value < 0 or value > 0 and value != refunded for value in observations):
        raise ValueError("provider_statement_fee_refund_basis_changed")
    if refund_action.get("refunded_transactions") and not any(value > 0 for value in observations):
        raise ValueError("provider_statement_fee_refund_basis_changed")
    status = raw.get("status") or order.get("order_status")
    status = status.get("slug") or status.get("name") if isinstance(status, dict) else status
    cancelled = (_decimal(order.get("actual_canceled_amount", 0)) or _decimal(payment.get("cancelled", 0))
                 or payment.get("cancellations") or status in {"cancelled", "canceled", "ملغي", "ملغى"})
    if (cancelled or status in {"refunded", "restored", "مسترجع"}) and refunded != principal:
        raise ValueError("provider_statement_fee_refund_basis_changed")
    if raw.get("is_pending_payment") is True:
        raise ValueError("provider_statement_fee_order_conflict")


def _paid_difference_estimate(order, context, raw, payment, methods, rail, total, paid):
    """Dashboard only. A refundable excess is not an executed refund."""
    difference = paid - total
    provider = payment["provider"]
    if not (total > 0 and paid > 0 and difference != 0 and len(methods) == 1
            and difference == difference.quantize(Decimal("0.01"))
            and context.get("owner_id") and order.get("user_id") == context["owner_id"]):
        return None
    if provider == "salla" and (not rail or fee_rail(methods[0].get("payment_method")) != rail):
        return None
    native_id = raw.get("id")
    if (isinstance(native_id, bool) or not isinstance(native_id, (str, int)) or not str(native_id).strip()
            or order.get("salla_order_id") is not None and str(order["salla_order_id"]) != str(native_id)
            or str(raw.get("reference_id") or raw.get("order_number")) != str(order.get("order_number"))
            or raw.get("order_number") is not None and str(raw["order_number"]) != str(order.get("order_number"))):
        return None
    amounts, actions = raw.get("amounts"), raw.get("payment_actions")
    if not isinstance(amounts, dict) or not isinstance(actions, dict):
        return None
    total_field, refund, remaining = amounts.get("total"), actions.get("refund_action"), actions.get("remaining_action")
    if not all(isinstance(field, dict) for field in (total_field, refund, remaining)):
        return None
    if total_field.get("currency") != "SAR" or money_decimal(total_field) != total:
        return None
    summary = refund.get("refund_amount")
    # A closed collection is evidence for an estimate only. Neither mark the
    # order paid nor infer a write-off from the disabled collection actions.
    shortfall = (-CLOSED_SHORTFALL_EXCLUSIVE_LIMIT < difference < 0
                 and remaining.get("can_send_payment_link") is False
                 and remaining.get("can_mark_as_paid") is False
                 and refund.get("has_refund_amount") is False
                 and not payment.get("pending_refunds")
                 and not methods[0].get("refunds")
                 and not methods[0].get("cancellations")
                 and isinstance(summary, dict) and money_decimal(summary) == 0)
    reconciled = (provider in {"salla", "tabby", "tamara", "emkan"}
                  and refund.get("refunded_transactions") == []
                  and isinstance(summary, dict) and summary.get("currency") == "SAR"
                  and (shortfall or (difference > 0 and refund.get("has_refund_amount") is True
                                     and money_decimal(summary) == difference))
                  and bool(methods[0].get("transaction_reference"))
                  and raw.get("currency") == "SAR" and _stored_original_total(order) == total)
    if reconciled:
        if (not order.get("order_number") or not raw.get("payment_method") or _provider(raw["payment_method"]) != provider
                or not raw.get("updated_at") or not native_order_created(raw)
                or payment.get("refunded_transactions")
                or payment.get("has_remaining_amount") is True
                or any(money_decimal(container["remaining_amount"]) != 0 for container in (payment, refund)
                       if container.get("remaining_amount") is not None)
                or _instant(raw["updated_at"]) < _instant(native_order_created(raw))
                or _instant(raw["updated_at"]) > _cutoff(context.get("evidence_as_of") or context["as_of"])):
            return None
    elif (difference < 0 or provider != "salla" or rail not in {"credit_card", "mada"}
          or difference > SALLA_SMALL_PAID_EXCESS_LIMIT):
        return None
    if (remaining.get("has_remaining_amount") is not False or raw.get("has_remaining_amount") is True
            or raw.get("is_pending_payment") is True):
        return None
    status = raw.get("status")
    if isinstance(status, dict):
        status = status.get("slug")
    blocked = {"pending", "pending_payment", "awaiting_payment", "waiting_payment", "unpaid",
               "authorized", "authorised", "failed", "declined", "refunded", "restored",
               "reversed", "voided", "cancelled", "canceled", "بانتظار الدفع", "بإنتظار الدفع"}
    if any(str(value or "").strip().lower() in blocked for value in (
        status, payment.get("status"), raw.get("payment_status"), raw.get("payment_collection_status"),
    )):
        return None
    if any(payment.get(key) for key in ("captures", "refunds", "cancellations", "split")) or any(
        raw.get(key) for key in ("refunds", "cancellations", "refunded_transactions")
    ) or refund.get("refunded_transactions") or (not reconciled and refund.get("has_refund_amount") is True):
        return None
    if (payment.get("paid_at") is not None or payment.get("paid_amount") is not None
            or payment.get("status") in ("paid", "captured")):
        return None  # An explicit capture claim still requires the canonical evidence path.
    if any(money_decimal(container[key]) != 0 for container, keys in (
        (order, ("actual_refund_amount", "actual_partial_refund_amount", "actual_canceled_amount")),
        (raw, ("remaining_amount", "refunded", "refunded_amount", "pending_refund_amount", "cancelled")),
        (payment, ("refunded", "refunded_amount", "pending_refund_amount", "cancelled")),
        (refund, ("pending_refund_amount",) if reconciled else ("refund_amount", "pending_refund_amount")), (remaining, ("remaining_amount",)),
    ) for key in keys if container.get(key) is not None):
        return None
    paid_fields = (refund.get("paid_amount"), remaining.get("paid_amount"))
    if not all(isinstance(field, dict) and field.get("currency") == "SAR"
               and money_decimal(field) == paid for field in paid_fields):
        return None
    if raw.get("paid_amount") is not None and money_decimal(raw["paid_amount"]) != paid:
        return None
    if any(money_decimal(raw[key]) != total for key in ("total", "total_amount") if raw.get(key) is not None):
        return None
    key = "paid_shortfall_amount" if shortfall else "paid_excess_amount"
    return {"provider": provider, "basis": PAID_DIFFERENCE_SOURCE if reconciled else SALLA_SMALL_EXCESS_SOURCE,
            "native_currency": "SAR", "current_order_amount": format(total, ".2f"), key: format(abs(difference), ".2f")}


def _override(order, context):
    """Return net/tax/source, or None for an unchanged legacy cohort."""
    method = _method(order)
    provider = _provider(method)
    if order_total_sar(order) is None:
        raise ValueError("payment_sales_currency_unverified")
    conflicts = frozenset((context or {}).get('split_fee_reference_conflicts') or [])
    if conflicts:
        raw = order.get('_dashboard_fee_source')
        if raw is None:
            raw = (order.get('raw_by_source') or {}).get('salla_direct') or {}
        if isinstance(raw, dict) and isinstance(raw.get('payment_methods'), list) and any(
                isinstance(row, dict) and str(row.get('transaction_reference') or '').strip() in conflicts
                for row in raw['payment_methods']):
            raise ValueError('provider_payment_reference_conflict')
    accepted = (context or {}).get("operational_statement_fees", {}).get(str(order.get("order_number")))
    if accepted and accepted.get("available"):
        native_currency = currency_code(order.get("original_currency") or order.get("currency"), default="SAR")
        if accepted.get('recognition_basis') == STATEMENT_PAYMENT_BASIS:
            statement_payment_basis(order, accepted, context or {}, require_complete=False)
        else:
            if accepted.get("provider") != provider or accepted.get("native_currency") != native_currency:
                raise ValueError("provider_statement_fee_order_conflict")
            principal = _decimal(accepted.get("principal_amount"))
            if accepted.get("tender_scope") == "single_provider_wallet_split":
                _check_accepted_wallet_split_basis(order, accepted, native_currency, context)
            else:
                if principal != _stored_original_total(order):
                    raise ValueError("provider_statement_fee_amount_conflict")
                _check_accepted_current_basis(order, accepted, native_currency)
        native_net, native_vat = _decimal(accepted.get("fee_net")), _decimal(accepted.get("fee_vat"))
        if native_net + native_vat != _decimal(accepted.get("fee_total")):
            raise ValueError("provider_statement_fee_amount_conflict")
        net, total = order_amount_to_sar(native_net, order), order_amount_to_sar(native_net + native_vat, order)
        if net is None or total is None:
            raise ValueError("payment_sales_currency_unverified")
        return Decimal(str(net)), Decimal(str(total)) - Decimal(str(net)), "actual_statement"
    if order.get("payment_fee_status") == "actual":
        # Imported actual_* values are SAR and already include signed rebates.
        # Missing VAT is not proof of zero VAT.
        return (_decimal(order.get("actual_payment_fee")), _decimal(order.get("actual_payment_vat")), "actual_statement")
    if accepted and not (accepted.get("reason_code") == "provider_statement_fee_coverage_incomplete"
                         and accepted.get("plan_id") and not accepted.get("plan_issue")):
        raise ValueError(accepted.get("reason_code") or "provider_statement_fee_review_required")
    if is_unselected_payment_method(method):
        # An order waiting for payment has no chargeable method yet. Do not
        # ask the merchant to configure a commission or make profit complete.
        raise ValueError("payment_awaiting_collection")
    if context is None:
        return None
    if not context.get("complete") and provider:
        raise ValueError("provider_fee_source_unavailable")
    governed = provider and (context.get("source_mode") == "mz2_policies" and provider != "paypal"
                             or has_capture_policies(context.get("policies", []), provider))
    if not governed:
        return None
    gross = order_total_sar(order)
    if gross is None:
        raise ValueError("payment_sales_currency_unverified")
    raw = order.get("_dashboard_fee_source")
    if raw is None:
        raw = (order.get("raw_by_source") or {}).get("salla_direct", {})
    if not isinstance(raw, dict):
        raise ValueError("provider_fee_source_incomplete")
    payment = raw.get("payment") or {}
    if not isinstance(payment, dict):
        raise ValueError("provider_fee_source_incomplete")
    payment = bind_statement_plan({**payment, "provider": provider}, context.get("statement_plans", {}), order.get("order_number"))
    if accepted and accepted.get("plan_id"):
        payment = bind_statement_plan(payment, {(provider, str(order.get("order_number"))): {
            "plan_id": accepted["plan_id"], "plan_evidence": {"source": "operational_accepted_statement",
                "source_event_keys": accepted.get("source_event_keys", [])}}}, order.get("order_number"))
    identities = [value for value in (payment.get("method"), raw.get("payment_method")) if value]
    if any(_provider(value) != provider for value in identities):
        raise ValueError("provider_payment_method_conflict")
    # Do not price the entire order as a single processor when its tenders differ.
    methods = raw.get("payment_methods", [])
    if methods is None:
        methods = []
    if not isinstance(methods, list) or len(methods) > 100 or any(not isinstance(item, dict) for item in methods):
        raise ValueError("provider_payment_shape_invalid")
    if provider in {"salla", "tabby", "tamara", "emkan"}:
        # First prove every tender and its provider-specific policy; a customer
        # wallet leg has no new gateway fee. Actual statements won above.
        try:
            split_fees = estimate_split_fees(order, raw, context)
        except ValueError as error:
            # The split tariff runs before the ordinary single-payment average.
            # Restore the same estimate only for an otherwise verified Tabby
            # tender whose plan is genuinely unknown; do not price the wallet.
            if (provider != "tabby" or str(error) != "provider_payment_plan_required"
                    or payment.get("plan_id") or payment.get("fee_plan_issue")):
                raise
            native_currency = currency_code(order.get("original_currency") or order.get("currency"), default="SAR")
            average = context.get("weekly_statement_averages", {}).get(native_currency) or {}
            if not average.get("available") and not (average.get("operational_fallback") or {}).get("available"):
                raise
            from dashboard_split_payment_fees import _split_basis
            verified_split = _split_basis(order, raw, context)
            if verified_split is None:
                raise
            refunded = _decimal(order.get("actual_refund_amount", 0)) + _decimal(order.get("actual_partial_refund_amount", 0))
            return _statement_average_estimate(
                order, context, raw, payment, native_currency, None,
                payment.get("refunds") or [], refunded, verified_split=verified_split,
            )
        if split_fees is not None:
            return split_fees
    if payment.get("split"):
        raise ValueError("provider_split_payment_review_required")
    routes = {_provider(item.get("payment_method")) for item in methods}
    if routes and routes != {provider}:
        raise ValueError("provider_split_payment_review_required")
    raw_has_method = payment.get("method") or raw.get("payment_method") or methods
    rail = order_fee_rail(raw) if raw_has_method else fee_rail(method)
    if provider == "salla" and rail is None:
        # A normalized top-level label cannot resolve conflicting native rails.
        raise ValueError("provider_payment_method_required_for_fee")
    if provider == "salla":
        retained_fee = retained_edited_payment_fee(order, context, raw, payment, rail)
        if retained_fee is not None:
            return retained_fee
    native_currency = currency_code(order.get("original_currency") or order.get("currency"), default="SAR")
    if any(currency_code(value) != native_currency for value in (raw.get("currency"), payment.get("currency")) if value is not None):
        raise ValueError("provider_payment_currency_conflict")
    monetary_methods = any(any(key in item for key in ("amount", "transaction_reference", "plan_id")) for item in methods)
    paid_difference = None
    if monetary_methods:
        native_rows = _method_rows(raw, provider, native_currency, page_balance=True)
        if native_rows:
            _reference, native_amount, native_plan = native_rows[0]
            native_sar = order_amount_to_sar(native_amount, order)
            if native_sar is None or Decimal(str(native_sar)) != Decimal(str(gross)):
                if native_currency == "SAR" and native_sar is not None:
                    paid_difference = _paid_difference_estimate(
                        order, context, raw, payment, methods, rail, Decimal(str(gross)), native_amount)
                if paid_difference is None:
                    raise ValueError("provider_payment_amount_conflict")
            if native_plan is not None:
                if payment.get("plan_id") is not None and payment["plan_id"] != native_plan:
                    raise ValueError("provider_payment_plan_conflict")
                payment = {**payment, "plan_id": native_plan}
    elif methods:
        # Wrapper + card-network descriptors may describe one funding source,
        # but they are not permission to combine multiple monetary tenders.
        if provider != "salla" and len(methods) > 1:
            raise ValueError("provider_split_payment_review_required")
        if any(currency_code(item["currency"]) != native_currency for item in methods if item.get("currency") is not None):
            raise ValueError("provider_payment_currency_conflict")
    # configured_projection deliberately has no cancellation contract. Keep
    # these orders incomplete until a statement gives authoritative actual fees.
    if (payment.get("cancellations") or _decimal(payment.get("cancelled", 0)) != 0
            or _decimal(order.get("actual_canceled_amount", 0)) != 0):
        raise ValueError("provider_cancellation_execution_evidence_required")
    created = native_order_created(raw)
    if created is None or created == "":
        created = order.get("order_date_raw") or order.get("order_date")
    incomplete_capture = False
    if not payment.get("captures") and (
            payment.get("paid_at") is not None or payment.get("paid_amount") is not None
            or payment.get("status") in {"paid", "captured"}):
        # Reuse canonical evidence normalization rather than selecting a tariff
        # by creation date when an authoritative native capture date exists.
        as_of = context["as_of"]
        if ((isinstance(as_of, date) and not isinstance(as_of, datetime))
                or (isinstance(as_of, str) and len(as_of) == 10)):
            as_of = datetime.combine(_policy_day(as_of), time.max, tzinfo=RIYADH)
        normalized, diagnostics = normalize_payment(
            raw, native_currency, _stored_original_total(order), created, as_of, page_balance=True)
        if diagnostics or not normalized or not normalized.get("captures"):
            # Native paid observations still support a clearly marked average
            # when Tabby's plan is missing. Keep the dated/capture authority
            # incomplete; the fallback independently checks full payment below.
            incomplete_capture = bool(provider == "tabby" and not payment.get("plan_id") and normalized
                and diagnostics and all(item["code"] == "provider_capture_evidence_incomplete" for item in diagnostics)
                and money_decimal((normalized.get("paid_observation") or {}).get("amount")) == _stored_original_total(order))
            if not incomplete_capture:
                raise ValueError(diagnostics[0]["code"] if diagnostics else "provider_capture_evidence_incomplete")
            if payment.get("paid_at") is not None:
                _check_event_date(payment["paid_at"], created, context["as_of"], "provider_capture_timestamp_conflict")
        else:
            payment = {**payment, "captures": normalized["captures"]}
    refunds = payment.get("refunds") or []
    if not isinstance(refunds, list):
        raise ValueError("provider_refund_fee_source_incomplete")
    refunded = _decimal(order.get("actual_refund_amount", 0)) + _decimal(order.get("actual_partial_refund_amount", 0))
    executed = {}
    for refund in refunds:
        if not isinstance(refund, dict):
            raise ValueError("provider_refund_fee_source_incomplete")
        if refund.get("status") not in {"executed", "settled", "Refund Executed", "Settled"}:
            continue
        if currency_code(refund.get("currency"), default=native_currency) != native_currency:
            raise ValueError("provider_refund_currency_conversion_required")
        stamp = refund.get("refunded_at") or refund.get("executed_at")
        if stamp is None:
            raise ValueError("provider_refund_timestamp_required")
        _check_event_date(stamp, created, context["as_of"], "provider_refund_timestamp_conflict")
        identity = refund.get("id")
        if not identity:
            raise ValueError("refund_identity_missing")
        value = _decimal(refund.get("amount"))
        if identity in executed and executed[identity] != value:
            raise ValueError("refund_identity_conflict")
        executed[identity] = value
    if executed:
        if native_currency != "SAR":
            raise ValueError("provider_refund_currency_conversion_required")
        if refunded and refunded != sum(executed.values()):
            raise ValueError("provider_refund_fee_source_incomplete")
        refunded = sum(executed.values())
    actions = raw.get("payment_actions") or {}
    if not isinstance(actions, dict):
        raise ValueError("provider_refund_fee_source_incomplete")
    refund_action = actions.get("refund_action") or {}
    if not isinstance(refund_action, dict):
        raise ValueError("provider_refund_fee_source_incomplete")
    if refund_action.get("refunded_transactions"):
        # Native action records need their own execution/identity mapping. They
        # cannot silently disappear when canonical payment.refunds is absent.
        raise ValueError("provider_refund_execution_evidence_required")
    difference = paid_difference if paid_difference and paid_difference["basis"] == PAID_DIFFERENCE_SOURCE else None
    refund_summary = None if difference else refund_action.get("refund_amount")
    for observed in (payment.get("refunded"), payment.get("refunded_amount"), raw.get("refunded_amount"), refund_summary):
        if observed is None:
            continue
        if isinstance(observed, dict) and currency_code(observed.get("currency"), default=native_currency) != native_currency:
            raise ValueError("provider_refund_currency_conversion_required")
        value = money_decimal(observed)
        if value is None or value < 0:
            raise ValueError("provider_refund_fee_source_incomplete")
        if value > 0 and (native_currency != "SAR" or not executed or value != refunded):
            raise ValueError("provider_refund_execution_evidence_required")
    captures = payment.get("captures") or []
    if order.get("order_date_inferred") and not captures and not (raw.get("created_at") or raw.get("date")):
        raise ValueError("provider_fee_transaction_date_required")
    if captures:
        if not isinstance(captures, list):
            raise ValueError("provider_capture_evidence_incomplete")
        captured = {}
        for capture in captures:
            if not isinstance(capture, dict) or not capture.get("id"):
                raise ValueError("provider_capture_evidence_incomplete")
            amount = money_decimal(capture.get("amount"))
            currency = currency_code(capture.get("currency") or payment.get("currency") or raw.get("currency"), default=native_currency)
            if amount is None or amount < 0 or currency != native_currency:
                raise ValueError("provider_capture_evidence_incomplete")
            key = str(capture["id"])
            value = (amount, capture.get("captured_at"))
            if key in captured and captured[key] != value:
                raise ValueError("provider_capture_conflict")
            captured[key] = value
        if len(captured) > 1:
            raise ValueError("provider_split_payment_review_required")
        captured_sar = order_amount_to_sar(sum(value[0] for value in captured.values()), order)
        if captured_sar is None or Decimal(str(captured_sar)) != Decimal(str(gross)):
            raise ValueError("provider_capture_original_basis_required")
    try:
        dates = [_policy_day(row["captured_at"]) for row in captures] if captures else [_policy_day(created)]
    except (ValueError, TypeError, KeyError):
        raise ValueError("provider_fee_transaction_date_required") from None
    if any(day > _policy_day(context["as_of"]) for day in dates):
        raise ValueError("provider_fee_transaction_date_invalid")
    authoritative_created = created if (raw.get("created_at") or raw.get("date") or not order.get("order_date_inferred")) else None
    for capture in captures:
        _check_event_date(capture["captured_at"], authoritative_created, context["as_of"], "provider_capture_timestamp_conflict")
    try:
        projection = configured_projection(context["policies"], provider, gross, method=rail if provider == "salla" else method,
            payment=payment, refunds=refunds, refunded=refunded, source_mode=context["source_mode"],
            created_at=created, observed_at=raw.get("updated_at"), as_of=context["as_of"])
    except ValueError as error:
        if provider != "tabby" or str(error) != "provider_payment_plan_required":
            raise
        return _statement_average_estimate(order, context, raw, payment, native_currency, created, refunds, refunded,
                                           verified_difference=difference)
    if incomplete_capture:
        raise ValueError("provider_capture_evidence_incomplete")
    if projection is None:
        raise ValueError("provider_fee_policy_incomplete_or_ambiguous")
    fee, tax = _decimal(projection.get("estimated_fee_net")), _decimal(projection.get("estimated_fee_tax"))
    if paid_difference is not None:
        return fee, tax, paid_difference["basis"], paid_difference
    return fee, tax, "dated_provider_policy"


def _legacy_terms_valid(method, settings):
    exact, canonical = {}, {}
    for row in settings:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            continue
        exact[normalize_name(row["name"])] = row
        key, _display, _parent = normalize_payment_method(row["name"])
        if key in KNOWN_PAYMENT_SUB_KEYS:
            canonical.setdefault(key, row)
    selected = resolve_payment_setting(method, exact, canonical)
    if selected is None:
        return False
    try:
        rate, fixed, vat = [_decimal(selected.get(key)) for key in ("commission_percent", "fixed_fee", "vat_percent")]
    except ValueError:
        return False
    return 0 <= rate <= 100 and 0 <= vat <= 100 and fixed >= 0 and fixed == fixed.quantize(Decimal(".01"))


def _saved_wallet_fees(order, context, settings):
    legs = external_wallet_tenders(order, context)
    if legs is None:
        return None
    net = vat = Decimal(0)
    for leg in legs:
        method = leg["method"]
        if not _legacy_terms_valid(method, settings):
            raise ValueError("payment_method_unconfigured")
        amount = float(leg["amount"])
        parsed = {
            "payment_methods": [{"name": method, "orders_count": 1, "total_sales": amount}],
            "orders_individual": [{"payment_method": method, "total_amount": amount}],
            "shipping_companies": [],
        }
        row, = match_settings(parsed, settings, [])["payment_breakdown"]
        net += Decimal(str(row["base_commission"]))
        vat += Decimal(str(row["vat_amount"]))
    return net, vat, "legacy_settings_split_tenders"


def _fee_observation(item, reason, result=None):
    """Project only SAR amounts from matching native observations, never a ledger event."""
    data = {"reason": reason, "order_sar": None, "paid_sar": None, "difference_sar": None,
            "estimated_fee_sar": None, "actual_fee_sar": None}
    try:
        if result:
            key = "actual_fee_sar" if result[2] == "actual_statement" else "estimated_fee_sar"
            data[key] = float(_decimal(result[0]) + _decimal(result[1]))
        if currency_code(item.get("original_currency") or item.get("currency")) != "SAR":
            return data
        total = _decimal(order_total_sar(item))
        data["order_sar"] = float(total)
        raw = item.get("_dashboard_fee_source")
        if raw is None:
            raw = (item.get("raw_by_source") or {}).get("salla_direct", {})
        if (raw.get("currency") != "SAR"
                or str(raw.get("reference_id") or raw.get("order_number")) != str(item["order_number"])
                or item.get("salla_order_id") is not None and str(item["salla_order_id"]) != str(raw.get("id"))):
            return data
        actions = raw["payment_actions"]
        values = [actions[k]["paid_amount"] for k in ("refund_action", "remaining_action")]
        if not all(isinstance(v, dict) and v.get("currency") == "SAR" for v in values):
            return data
        paid = _decimal(money_decimal(values[0]))
        if paid >= 0 and paid == money_decimal(values[1]):
            data.update(paid_sar=float(paid), difference_sar=float(paid - total))
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        pass
    return data


def _partial_profit(response, authority, totals):
    """Keep the operational estimate separate from canonical profit and transfers."""
    totals.pop("known_gateway_fees_sar", None)
    totals.pop("profit_before_missing_fees_sar", None)
    if (authority.get("complete") is not False or authority.get("legacy_analysis_fees_included")
            or totals.get("sales_currency_conversion_complete") is not True
            or not authority.get("has_priced_orders")):
        return
    try:
        known = _decimal(authority["known_payment_fees_sar"])
        totals["known_gateway_fees_sar"] = float(known)
        if (response.get("dashboard_source") != "mezan_v2"
                or (response.get("financial_cohort") or {}).get("complete") is not True
                or totals.get("product_cost_complete") is not True
                or totals.get("ads_spend_amount_available") is not True):
            return
        expenses = sum(_decimal(totals[k]) for k in (
            "total_shipping_cost", "total_product_cost", "total_ads_cost",
            "operating_expenses_total", "ad_bank_commission_fees"))
        profit = _decimal(totals["total_sales"]) - expenses - known
        totals["profit_before_missing_fees_sar"] = float(profit.quantize(Decimal(".01")))
    except (KeyError, ValueError, TypeError, ArithmeticError):
        return


async def dashboard_fee_breakdown(orders, settings, context=None):
    """Numeric known amounts plus explicit completeness; consumers mask unknowns."""
    priced = [{**order, "payment_method": _method(order)} for order in orders]
    if context is not None:
        # Keep full-cohort conflicts when pricing a subset, but construct their
        # immutable membership lookup only once for this breakdown.
        context = {**context, "split_fee_reference_conflicts": frozenset(
            context.get("split_fee_reference_conflicts") or []) | frozenset(
            await split_reference_conflicts(priced, context.get("owner_id")))}
    parsed = await orders_to_parsed_cooperative(priced)
    legacy, overrides, errors, term_validity, wallet_principal = [], {}, {}, {}, {}
    statement_orders = []
    # Bounded read-only diagnostics. The input cohort is already selected for
    # the authenticated owner; reject other owners and unsafe order references.
    # No transaction references, customers, payment evidence or fee rates leave
    # the fee authority through this diagnostic channel.
    review_rows, review_keys, review_order_numbers = [], set(), set()

    observations, observed_keys = [], set()

    def note_review(item, reason, result=None):
        owner = (context or {}).get("owner_id")
        if not owner or item.get("user_id") != owner:
            return
        number = item.get("order_number")
        if isinstance(number, bool) or not isinstance(number, (str, int)):
            return
        number = str(number).strip()
        if not (number and len(number) <= 64 and number.isascii()
                and all(char.isalnum() or char in "-_" for char in number)):
            return
        identity = (number, reason)
        if identity not in observed_keys:
            observed_keys.add(identity)
            if len(observations) < 100:
                observations.append({"order_number": number, "method": str(item["payment_method"])[:64],
                                     **_fee_observation(item, reason, result)})
        if result is not None or identity in review_keys:
            return
        review_keys.add(identity)
        review_order_numbers.add(number)
        if len(review_rows) < 40:
            review_rows.append({"order_number": number,
                "payment_method": str(item["payment_method"])[:64],
                "reason_code": reason, "evidence_state": "review_required"})

    budget = CPUWorkBudget(COST_PROFIT_BUDGET_MS)
    # Invalid unused legacy rows cannot poison a complete actual/dated scope.
    safe_settings = [row for row in settings if isinstance(row, dict) and isinstance(row.get("name"), str)
                     and _legacy_terms_valid(row["name"], [row])]
    for order in priced:
        await budget.checkpoint()
        name = order["payment_method"]
        wallet = internal_wallet_paid_sar(order, context)
        prior_wallet = wallet_principal.get(name, 0.0)
        wallet_principal[name] = (
            round(prior_wallet + wallet, 2) if prior_wallet is not None and wallet is not None else None)
        try:
            result = _override(order, context)
            if result is None:
                result = _saved_wallet_fees(order, context, safe_settings)
        except (ValueError, TypeError, KeyError, ArithmeticError) as error:
            reason = str(error)
            reason = reason if isinstance(error, ValueError) and reason.replace("_", "").isalnum() and reason.isascii() else "provider_fee_source_incomplete"
            errors.setdefault(name, set()).add(reason)
            note_review(order, reason)
            continue
        if result is None:
            if name not in term_validity:
                term_validity[name] = _legacy_terms_valid(name, settings)
            if term_validity[name]:
                legacy.append(order)
            else:
                errors.setdefault(name, set()).add("payment_method_unconfigured")
                note_review(order, "payment_method_unconfigured")
        else:
            accepted = (context or {}).get('operational_statement_fees', {}).get(str(order.get('order_number'))) or {}
            if accepted.get('recognition_basis') == STATEMENT_PAYMENT_BASIS and accepted.get('available'):
                statement_orders.append((order, accepted, wallet))
            else:
                overrides.setdefault(name, []).append(result)
                metadata = result[3] if len(result) > 3 and isinstance(result[3], dict) else {}
                if "paid_excess_amount" in metadata or "paid_shortfall_amount" in metadata:
                    note_review(order, "paid_difference", result)
                elif result[2] == EDITED_PAYMENT_SOURCE:
                    note_review(order, "edited_payment", result)
                elif result[2] == "actual_statement":
                    observed = _fee_observation(order, "actual_difference", result)
                    if observed["difference_sar"] not in (None, 0):
                        note_review(order, "actual_difference", result)
    groups = {group['name']: dict(group) for group in parsed['payment_methods']}
    labels = {'salla': SALLA, 'tabby': TABBY, 'tamara': TAMARA, 'emkan': EMKAN, 'paypal': 'PayPal'}
    for order, accepted, wallet in statement_orders:
        await budget.checkpoint()
        name = order['payment_method']
        original = groups[name]
        original['total_sales'] = round(original['total_sales'] - order_total_sar(order), 2)
        original['orders_count'] -= 1
        if wallet_principal.get(name) is not None and wallet is not None:
            wallet_principal[name] = round(wallet_principal[name] - wallet, 2)
        wallet_name = None
        for part in accepted['components']:
            provider = part['provider']
            destination = name if _provider(name) == provider else labels[provider]
            group = groups.setdefault(destination, {'name': destination, 'orders_count': 0, 'total_sales': 0.0})
            group['orders_count'] += 1
            group['total_sales'] = round(group['total_sales'] + order_amount_to_sar(_decimal(part['principal_amount']), order), 2)
            group['statement_payment_component'] = True
            net = Decimal(str(order_amount_to_sar(_decimal(part['fee_net']), order)))
            fee = Decimal(str(order_amount_to_sar(_decimal(part['fee_total']), order)))
            overrides.setdefault(destination, []).append((net, fee - net, 'actual_statement'))
            if provider == 'salla':
                wallet_name = destination
        if wallet:
            # Keep internal wallet revenue visible without assigning it to a
            # provider receivable or charging a second payment commission.
            if wallet_name is None:
                wallet_name = SALLA_WALLET
                groups.setdefault(wallet_name, {'name': wallet_name, 'orders_count': 0, 'total_sales': 0.0})['orders_count'] += 1
                overrides.setdefault(wallet_name, []).append((Decimal(0), Decimal(0), 'actual_statement'))
            groups[wallet_name]['total_sales'] = round(groups[wallet_name]['total_sales'] + wallet, 2)
            groups[wallet_name]['statement_payment_component'] = True
            prior = wallet_principal.get(wallet_name, 0.0)
            wallet_principal[wallet_name] = round(prior + wallet, 2) if prior is not None else None
        if not accepted.get('payment_coverage_complete'):
            known = sum((_decimal(part['principal_amount']) for part in accepted['components']), Decimal(0))
            remaining = _decimal(accepted['order_total']) - known - _decimal(accepted['wallet_amount'])
            review_name = 'دفعة غير مثبتة'
            group = groups.setdefault(review_name, {'name': review_name, 'orders_count': 0, 'total_sales': 0.0})
            group['orders_count'] += 1
            group['total_sales'] = round(group['total_sales'] + order_amount_to_sar(remaining, order), 2)
            errors.setdefault(review_name, set()).add('provider_statement_fee_coverage_incomplete')
            note_review(order, 'provider_statement_fee_coverage_incomplete')
            wallet_principal[review_name] = None
    legacy_by_method = {}
    for item in legacy:
        legacy_by_method.setdefault(item["payment_method"], []).append(item)
    legacy_parsed = await orders_to_parsed_cooperative(legacy)
    legacy_rows = {row["name"]: row for row in match_settings(legacy_parsed, safe_settings, [])["payment_breakdown"]}
    output = []
    for group in sorted(groups.values(), key=lambda row: -row['total_sales']):
        await budget.checkpoint()
        name = group["name"]
        if not group['orders_count'] and not group['total_sales']:
            continue
        row = deepcopy(legacy_rows.get(name) or {})
        net = Decimal(str(row.get("base_commission", 0)))
        vat = Decimal(str(row.get("vat_amount", 0)))
        sources = set()
        if row:
            sources.add("legacy_settings")
            if row.get("matched") is not True:
                errors.setdefault(name, set()).add("payment_method_unconfigured")
                for item in legacy_by_method.get(name, []):
                    await budget.checkpoint()
                    note_review(item, "payment_method_unconfigured")
        for override in overrides.get(name, []):
            fee, tax, source = override[:3]
            net += fee
            vat += tax
            sources.add(source)
            if source in {"weekly_statement_average", "operational_balance_average", EDITED_PAYMENT_SOURCE,
                          SALLA_SMALL_EXCESS_SOURCE, PAID_DIFFERENCE_SOURCE}:
                merge_statement_estimate_metadata(row, {"fees_estimated": True, "estimated_orders_count": 1,
                                                "fee_estimate_sources": [override[3]]})
        complete = not errors.get(name)
        fee = round(float(net + vat), 2)
        output.append({**row, **group, "base_commission": round(float(net), 2), "vat_amount": round(float(vat), 2),
            "fee_amount": fee, "net_amount": round(group["total_sales"] - fee, 2), "matched": complete,
            "internal_wallet_paid_sar": wallet_principal.get(name, 0.0),
            "has_priced_orders": bool(overrides.get(name) or row.get("matched") is True),
            "fees_complete": complete, "fee_review_reasons": sorted(errors.get(name, [])),
            "fee_sources": sorted(sources),
            "fee_calculation_basis": _estimate_calculation_basis(row) if row.get("fees_estimated") else BASIS if overrides.get(name) or errors.get(name) else row.get("fee_calculation_basis")})
    estimates = {}
    for row in output:
        merge_statement_estimate_metadata(estimates, row)
    wallet_total = (round(sum(wallet_principal.values()), 2)
                    if all(value is not None for value in wallet_principal.values()) else None)
    return {"payment_breakdown": output, "total_payment_fees": round(sum(row["fee_amount"] for row in output), 2),
            "internal_wallet_paid_sar": wallet_total,
            "payment_fees_complete": all(row["fees_complete"] for row in output),
            "fee_review_reasons": sorted({reason for reasons in errors.values() for reason in reasons}),
            "has_priced_orders": any(row["has_priced_orders"] for row in output),
            "fee_observations": observations, "fee_observation_count": len(observed_keys),
            "fee_review_orders": review_rows,
            "fee_review_order_count": len(review_order_numbers),
            "fee_review_rows_truncated": max(0, len(review_keys) - len(review_rows)),
            "basis": _estimate_calculation_basis(estimates),
            **({"payment_fees_estimated": True, "payment_fee_estimate_sources": estimates["fee_estimate_sources"],
                "estimated_orders_count": estimates["estimated_orders_count"]} if estimates else {})}


def enforce_dashboard_fee_completeness(response):
    """Keep partial known fees out of totals and profit, including after ad fees."""
    authority = response.get("payment_fee_authority")
    if not authority:
        return response
    totals = response["totals"]
    _partial_profit(response, authority, totals)
    totals["payment_fees_complete"] = authority["complete"]
    totals["payment_fee_review_reasons"] = authority["reason_codes"]
    if authority.get("payment_fees_estimated"):
        totals["payment_fees_estimated"] = True
        totals["payment_fee_estimate_sources"] = deepcopy(authority["payment_fee_estimate_sources"])
    unknown = set(authority["incomplete_buckets"])
    fields = set()
    if not authority["complete"]:
        fields.update(("total_payment_fees", "net_profit", "expected_salla_transfer", "total_vat"))
        config = response.get("net_sales_config") or {}
        if config.get("deduct_payment_fees", True) or config.get("deduct_vat", False):
            fields.add("net_sales")
    for provider in ("tabby", "tamara", "emkan"):
        if provider in unknown:
            fields.update((provider + "_fees", "bnpl_fees", "bnpl_net"))
    if "bank_transfer" in unknown:
        fields.update(("bank_fees", "bank_net"))
    detail = totals.get("electronic_net_breakdown") or {}
    if not authority.get("electronic_before_filter_complete", authority.get("electronic_complete", True)):
        detail["fees_before_filter"] = None
    if not authority.get("electronic_complete", True):
        fields.update(("other_payment_fees", "electronic_net", "electronic_net_before_settlements"))
        detail["fees_after_filter"] = None
    for field in fields:
        totals[field] = None
    for row in response.get("payment_breakdown", []):
        if row.get("key") in unknown:
            row["fees_complete"] = False
            for field in ("fee_amount", "vat_amount"):
                if row.get(field) is not None:
                    row["known_" + field + "_sar"] = row[field]
                row[field] = None
            for sub in row.get("sub_methods", []):
                if sub.get("fees_complete") is True:
                    continue
                if sub.get("has_priced_orders") and sub.get("fee_amount") is not None:
                    sub["known_fee_amount_sar"] = sub["fee_amount"]
                sub["fee_amount"] = None
    return response
