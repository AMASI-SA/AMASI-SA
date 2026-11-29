"""Bounded independent cost arithmetic for a PRIVATE financial evidence bundle.

This module has no candidate imports, database, network, file I/O, or stdout.
``read(collection, query)`` is supplied by the reviewed bundle reader. It MUST
return complete matching full financial documents (physical ``_id`` may be
omitted), or raise EvidenceGap. A missing scope is never an empty collection.
The caller also proves the selected order cohort, settings, period, and capture
consistency. This module does not assert snapshot isolation or release readiness.

Supported product scope is deliberately small: direct unambiguous product IDs,
explicit Mezan base/variant cost, and unconditional product resources. Historical
costs, supplier proofs, composites, and option bindings are not reconstructed.
Their presence or an unproved absence leaves the product amount unknown.
Amounts are Decimal SAR; monetary boundaries use half-up decimal rounding. Any
disagreement with the runtime remains a comparison finding, never a substituted
runtime value. Final operating costs are salaries plus recurring obligations.
"""
from __future__ import annotations

import calendar
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


ZERO = Decimal(0)
CENT = Decimal(".01")
FOUR = Decimal(".0001")
MAX_AMOUNT = Decimal("999999999999.99")
FIXED_TYPES = {"rent", "iqama_visa", "employee_insurance", "vehicle_insurance",
               "commercial_registration", "government_license", "subscription", "other"}
UTILITY_TYPES = {"electricity", "water"}
CYCLES = {"monthly": 1, "semiannual": 6, "annual": 12, "biennial": 24}
REASONS = frozenset({
    "source_read_unverified", "source_shape_invalid", "source_owner_mismatch",
    "source_identity_ambiguous", "source_identity_missing", "input_scope_invalid",
    "money_unproved", "business_day_unproved", "calculation_unsupported",
    "product_identity_unsupported", "product_catalog_missing", "product_cost_missing",
    "product_currency_unsupported", "product_quantity_invalid", "product_options_unsupported",
    "product_historical_unsupported", "product_supplier_unsupported", "product_bundle_unsupported",
    "product_component_unsupported", "product_refund_basis_unproved", "product_policy_invalid",
    "shipping_configuration_invalid", "shipping_amount_unproved",
    "salary_identity_unproved", "salary_history_invalid", "salary_boundary_unproved",
    "salary_state_unsupported", "recurring_configuration_invalid",
    "recurring_invoice_ambiguous", "recurring_invoice_invalid", "recurring_estimate_unproved",
})


class EvidenceGap(ValueError):
    """Fixed codes only; exception payloads never expose source records."""

    def __init__(self, code="source_read_unverified"):
        self.code = code if isinstance(code, str) and code in REASONS else "source_read_unverified"
        super().__init__(self.code)


def _number(value, *, positive=False):
    if value is None or isinstance(value, (bool, dict, list)):
        raise EvidenceGap("money_unproved")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise EvidenceGap("money_unproved") from None
    if not result.is_finite() or result < 0 or result > MAX_AMOUNT or positive and result <= 0:
        raise EvidenceGap("money_unproved")
    return result


def _rounded(value, unit=CENT):
    return value.quantize(unit, rounding=ROUND_HALF_UP)


def _day(value, *, optional=False, timestamp=False):
    if optional and value in (None, ""):
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str):
        raise EvidenceGap("business_day_unproved")
    raw = value[:10] if timestamp else value
    try:
        result = date.fromisoformat(raw)
    except ValueError:
        raise EvidenceGap("business_day_unproved") from None
    if result.isoformat() != raw:
        raise EvidenceGap("business_day_unproved")
    return result


def _days(start, end):
    return (date.fromordinal(value) for value in range(start.toordinal(), end.toordinal() + 1))


def _identity(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise EvidenceGap("source_identity_missing")
    result = str(value).strip()
    if not result or str(value) != result:
        raise EvidenceGap("source_identity_missing")
    return result


def _identity_values(values):
    """Mongo string and integer aliases only; no guessed physical ObjectIds."""
    output = []
    for value in sorted(set(values)):
        output.append(value)
        if value.isascii() and value.isdigit() and str(int(value)) == value:
            output.append(int(value))
    return output


class _Result:
    def __init__(self):
        self.known = ZERO
        self.reasons = Counter()
        self.supported = 0
        self.unsupported = 0

    def add(self, value):
        self.known += value
        self.supported += 1

    def gap(self, error):
        code = error.code if isinstance(error, EvidenceGap) else "calculation_unsupported"
        self.reasons[code] += 1
        self.unsupported += 1

    def export(self):
        known = _rounded(self.known)
        return {"amount": known if not self.reasons else None,
                "known_subtotal": known, "complete": not bool(self.reasons),
                "reason_counts": dict(sorted(self.reasons.items())),
                "supported_records": self.supported, "unsupported_records": self.unsupported}


def _read(read, owner, collection, query):
    try:
        rows = read(collection, deepcopy(query))
    except EvidenceGap:
        raise
    except Exception:
        raise EvidenceGap("source_read_unverified") from None
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise EvidenceGap("source_shape_invalid")
    if any(row.get("user_id") != owner for row in rows):
        raise EvidenceGap("source_owner_mismatch")
    return deepcopy(rows)


def _groups(rows, key):
    result = defaultdict(list)
    for row in rows:
        result[_identity(row.get(key))].append(row)
    return result


def _single(rows, *, required=False):
    if len(rows) > 1:
        raise EvidenceGap("source_identity_ambiguous")
    if not rows and required:
        raise EvidenceGap("source_identity_missing")
    return rows[0] if rows else {}


def _orders(orders, owner):
    if not isinstance(orders, list) or any(not isinstance(row, dict) for row in orders):
        raise EvidenceGap("input_scope_invalid")
    if any(row.get("user_id") != owner for row in orders):
        raise EvidenceGap("source_owner_mismatch")
    keys = [_identity(row.get("order_number")) for row in orders]
    if len(set(keys)) != len(keys):
        raise EvidenceGap("source_identity_ambiguous")
    return orders


def _shipping(orders, settings):
    result = _Result()
    configs = settings.get("shipping_companies")
    configs = [] if configs is None else configs
    if not isinstance(configs, list):
        raise EvidenceGap("shipping_configuration_invalid")
    by_name = {}
    for row in configs:
        if not isinstance(row, dict) or not isinstance(row.get("name", ""), str):
            raise EvidenceGap("shipping_configuration_invalid")
        name = row.get("name", "").strip()
        if not name:
            continue
        for key in {name, name.lower(), name.strip("'\""), name.strip("'\"").lower()}:
            if key in by_name and by_name[key] != row:
                raise EvidenceGap("shipping_configuration_invalid")
            by_name[key] = row
    for order in orders:
        try:
            company = order.get("shipping_company") or ""
            if not isinstance(company, str):
                raise EvidenceGap("shipping_configuration_invalid")
            company = company.strip()
            cfg = (by_name.get(company) or by_name.get(company.lower())
                   or by_name.get(company.strip("'\"")) or by_name.get(company.strip("'\"").lower()) or {})
            value = cfg.get("cost_per_order")
            if value is None:
                value = cfg.get("cost")
            configured = _number(value) if value not in (None, "") else ZERO
            if configured > 0:
                base = configured
            elif order.get("shipping_cost") not in (None, ""):
                base = _number(order["shipping_cost"])
                if base and str(order.get("original_currency") or order.get("currency") or "").upper() != "SAR":
                    raise EvidenceGap("shipping_amount_unproved")
            else:
                raise EvidenceGap("shipping_amount_unproved")
            if cfg.get("vat_rate") not in (None, ""):
                rate = _number(cfg["vat_rate"])
            elif cfg.get("vat_percent") not in (None, ""):
                rate = _number(cfg["vat_percent"]) / 100
            else:
                rate = ZERO  # Full configuration or proved absence; documented default.
            if rate > 1:
                raise EvidenceGap("shipping_configuration_invalid")
            result.add(_rounded(base + _rounded(base * rate)))
        except Exception as error:
            result.gap(error)
    return result


def _product_ids(item):
    values = [_identity(item[key]) for key in ("salla_product_id", "parent_product_id", "product_id")
              if item.get(key) not in (None, "")]
    if not values:
        raise EvidenceGap("product_identity_unsupported")
    return values


def _sar_cost(value, evidence):
    if str(evidence.get("cost_currency") or "SAR").upper() != "SAR":
        raise EvidenceGap("product_currency_unsupported")
    return _number(value)


def _base_cost(item, profile):
    variant = _identity(item["variant_id"]) if item.get("variant_id") not in (None, "") else None
    variants = profile.get("variant_costs")
    variants = {} if variants is None else variants
    if not isinstance(variants, dict):
        raise EvidenceGap("product_cost_missing")
    if variant is not None and variant in variants:
        return _sar_cost(variants[variant], profile)
    if profile.get("base_cost") not in (None, ""):
        return _sar_cost(profile["base_cost"], profile)
    raise EvidenceGap("product_cost_missing")


def _category(status, policies):
    key = str(status or "").strip() or "__none__"
    if key in policies:
        return policies[key]
    lower = key.lower()
    if "ملغ" in key or "cancel" in lower:
        return "cancelled"
    if "مسترج" in key or "refund" in lower:
        return "refunded"
    return "other"  # Confirmed and pending have identical product-cost treatment.


def _adjust_product(raw, order, policies):
    if _category(order.get("order_status"), policies) in {"cancelled", "refunded"}:
        return ZERO
    if order.get("actual_refund_amount") not in (None, "") and _number(order["actual_refund_amount"]) > 0:
        return ZERO
    partial = (_number(order["actual_partial_refund_amount"])
               if order.get("actual_partial_refund_amount") not in (None, "") else ZERO)
    if partial:
        if str(order.get("original_currency") or order.get("currency") or "").upper() != "SAR":
            raise EvidenceGap("product_refund_basis_unproved")
        # Original total precedes the compatibility total, which may be netted.
        # Only an explicit SAR source is supported; no unproved raw/FX fallback.
        gross_value = next((order[key] for key in ("original_total_amount", "total_amount", "total")
                            if order.get(key) not in (None, "")), None)
        gross = _rounded(_number(gross_value, positive=True))
        if gross <= 0:
            raise EvidenceGap("product_refund_basis_unproved")
        raw *= 1 - min(Decimal(1), partial / gross)
    return _rounded(raw)


def _product(orders, owner, read):
    result = _Result()
    if not orders:
        return result
    order_numbers = [_identity(row["order_number"]) for row in orders]
    query = {"user_id": owner, "order_number": {"$in": _identity_values(order_numbers)}}
    historical = set()
    for collection, extra in (("mezan_order_item_cost_snapshots_v2", {}),
                              ("mezan_component_order_lifecycle_v1", {}),
                              ("mezan_order_cost_corrections_v1", {"state": "applied"})):
        for row in _read(read, owner, collection, {**query, **extra}):
            historical.add(_identity(row.get("order_number")))
    for row in _read(read, owner, "mezan_component_consumption_plans_v1",
                     {"user_id": owner, "order_id": {"$in": _identity_values(order_numbers)},
                      "bundle_snapshots": {"$exists": True}}):
        historical.add(_identity(row.get("order_id")))
    suppliers = set()
    for collection, extra in (("mezan_preparation_pieces_v1", {}),
                              ("mezan_supplier_receiving_events_v1", {"event_type": "supplier_piece_service_recorded"})):
        for row in _read(read, owner, collection, {**query, **extra}):
            suppliers.add(_identity(row.get("order_number")))
    composites = {_identity(row.get("product_id")) for row in _read(
        read, owner, "mezan_bundle_definitions_v2", {"user_id": owner, "product_type": "composite"})}
    policies = {}
    for row in _read(read, owner, "order_status_policy", {"user_id": owner}):
        key = str(row.get("status") or "").strip()
        category = row.get("category")
        if not key or category not in {"confirmed", "pending", "refunded", "cancelled"}:
            raise EvidenceGap("product_policy_invalid")
        if key in policies and policies[key] != category:
            raise EvidenceGap("product_policy_invalid")
        policies[key] = category
    # Per-order scopes preserve verified subtotals if another order is unsupported.
    for order in orders:
        try:
            number = _identity(order["order_number"])
            if number in historical:
                raise EvidenceGap("product_historical_unsupported")
            if number in suppliers:
                raise EvidenceGap("product_supplier_unsupported")
            items = order.get("products") or order.get("items")
            if not isinstance(items, list) or not items or any(not isinstance(item, dict) for item in items):
                raise EvidenceGap("product_identity_unsupported")
            subtotal = ZERO
            for item in items:
                identifiers = _product_ids(item)
                candidates = _read(read, owner, "mezan_products_v2", {"user_id": owner, "$or": [
                    {key: {"$in": _identity_values(identifiers)}}
                    for key in ("salla_product_id", "mezan_product_id", "id")]})
                if not candidates:
                    raise EvidenceGap("product_catalog_missing")
                product = _single(candidates, required=True)
                aliases = {_identity(product[key]) for key in ("salla_product_id", "mezan_product_id", "id")
                           if product.get(key) not in (None, "")}
                if any(identifier not in aliases for identifier in identifiers):
                    raise EvidenceGap("product_identity_unsupported")
                if aliases & composites:
                    raise EvidenceGap("product_bundle_unsupported")
                product_id = _identity(product.get("salla_product_id"))
                scope = {"user_id": owner, "salla_product_id": {"$in": _identity_values([product_id])}}
                profile = _single(_read(read, owner, "mezan_product_cost_profiles_v2", scope), required=True)
                if _read(read, owner, "mezan_product_option_cost_bindings_v2", scope):
                    raise EvidenceGap("product_options_unsupported")
                bindings = _read(read, owner, "mezan_product_resource_bindings_v2", scope)
                quantity = _number(item.get("quantity", 1), positive=True)
                unit = _base_cost(item, profile)
                composition = profile.get("composition_components")
                composition = {} if composition is None else composition
                if not isinstance(composition, dict):
                    raise EvidenceGap("product_component_unsupported")
                seen = set()
                for binding in bindings:
                    binding_id = _identity(binding.get("id"))
                    if binding_id in seen:
                        raise EvidenceGap("source_identity_ambiguous")
                    seen.add(binding_id)
                    policy = composition.get("product_resource:" + binding_id) or {}
                    if not isinstance(policy, dict):
                        raise EvidenceGap("product_component_unsupported")
                    if policy.get("cost_treatment") == "included_in_base" or binding.get("cost_treatment") == "included_in_base":
                        continue
                    resource_id = _identity(binding.get("resource_id"))
                    resource = _single(_read(read, owner, "mezan_cost_resources_v2", {
                        "user_id": owner, "id": {"$in": _identity_values([resource_id])}}), required=True)
                    unit += _sar_cost(resource.get("unit_cost"), resource) * _number(binding.get("quantity", 1), positive=True)
                subtotal += _rounded(unit * quantity, FOUR)
            result.add(_adjust_product(subtotal, order, policies))
        except Exception as error:
            result.gap(error)
    return result


def _salary_revisions(contract):
    history = contract.get("salary_revisions")
    if history is not None and not isinstance(history, list):
        raise EvidenceGap("salary_history_invalid")
    source = history or [{"effective_from": contract.get("effective_from") or contract.get("start_date"),
                          "monthly_amount": contract.get("monthly_amount")}]
    revisions = []
    seen = set()
    for row in source:
        if not isinstance(row, dict):
            raise EvidenceGap("salary_history_invalid")
        start = _day(row.get("effective_from"), timestamp=True)
        end = _day(row.get("effective_to"), optional=True, timestamp=True)
        amount = _rounded(_number(row.get("monthly_amount"), positive=True))
        if start in seen or end is not None and end < start or amount <= 0:
            raise EvidenceGap("salary_history_invalid")
        seen.add(start)
        revisions.append([start, end, amount])
    revisions.sort(key=lambda row: row[0])
    for index, row in enumerate(revisions[:-1]):
        derived_end = revisions[index + 1][0] - timedelta(days=1)
        if row[1] is not None and row[1] != derived_end:
            raise EvidenceGap("salary_history_invalid")
        row[1] = derived_end
    return revisions


def _employee_amount(contract, employee, start, end):
    if any(employee.get(flag) for flag in ("archived", "is_archived", "deleted", "is_deleted")):
        return ZERO
    revisions = _salary_revisions(contract)
    started = [value for value in (_day(contract.get("effective_from"), optional=True, timestamp=True),
                                   _day(employee.get("hire_date"), optional=True, timestamp=True)) if value]
    first = (max(started) if started else revisions[0][0]) + timedelta(days=1)
    explicit = _day(contract.get("accrual_start_date"), optional=True, timestamp=True)
    if explicit:
        first = max(first, explicit)
    last = _day(contract.get("effective_to"), optional=True, timestamp=True)
    state = employee.get("status") or contract.get("payroll_state") or "active"
    history_state = contract.get("payroll_state") or employee.get("status") or "active"
    if state not in {"active", "inactive", "unpaid_leave"} or history_state not in {"active", "inactive", "unpaid_leave"}:
        raise EvidenceGap("salary_state_unsupported")
    periods = contract.get("suspension_periods")
    periods = [] if periods is None else periods
    if not isinstance(periods, list):
        raise EvidenceGap("salary_history_invalid")
    suspensions = []
    for row in periods:
        if not isinstance(row, dict):
            raise EvidenceGap("salary_history_invalid")
        left = _day(row.get("started_on"), timestamp=True)
        right = _day(row.get("returned_on"), optional=True, timestamp=True)
        if right is not None and right < left:
            raise EvidenceGap("salary_history_invalid")
        suspensions.append((left, right))
    if not suspensions and history_state != "active":
        cutoff = last + timedelta(days=1) if last else _day(employee.get("updated_at"), optional=True, timestamp=True)
        if cutoff is None:
            raise EvidenceGap("salary_boundary_unproved")
        suspensions.append((cutoff, None))
    total = ZERO
    for current in _days(start, end):
        if current < first or last is not None and current > last:
            continue
        if suspensions:
            if any(left <= current and (right is None or current < right) for left, right in suspensions):
                continue
        elif state != "active" and not (last and current <= last):
            continue
        active = [amount for left, right, amount in revisions if left <= current and (right is None or current <= right)]
        monthly = active[0] if active else ZERO
        total += _rounded(monthly / calendar.monthrange(current.year, current.month)[1], FOUR)
    return total


def _salaries(owner, start, end, read):
    result = _Result()
    # Separate groups keep known household/charity cost if an employee scope fails.
    try:
        rows = _read(read, owner, "operating_salaries", {
            "user_id": owner, "category": {"$in": ["household", "charity"]}})
        seen = set()
        for row in rows:
            try:
                key = _identity(row.get("id"))
                if key in seen:
                    raise EvidenceGap("source_identity_ambiguous")
                seen.add(key)
                if row.get("category") not in {"household", "charity"}:
                    raise EvidenceGap("source_shape_invalid")
                if (row.get("status") or "active") != "active":
                    result.add(ZERO)
                    continue
                first = _day(row.get("start_date"), optional=True)
                monthly = _number(row.get("monthly_amount"))
                result.add(sum((_rounded(monthly / calendar.monthrange(current.year, current.month)[1], FOUR)
                                for current in _days(start, end) if first is None or current >= first), ZERO))
            except Exception as error:
                result.gap(error)
    except Exception as error:
        result.gap(error)
    try:
        contracts = _read(read, owner, "mezan_employee_salary_contracts_v2", {"user_id": owner})
        by_employee = _groups(contracts, "employee_id")
        employee_rows = _read(read, owner, "mezan_employees_v2", {"user_id": owner, "id": {
            "$in": _identity_values(list(by_employee))}}) if by_employee else []
        employees = _groups(employee_rows, "id")
        for employee_id, rows in by_employee.items():
            try:
                employee = _single(employees.get(employee_id, []), required=True)
                contract = _single(rows, required=True)
                if not isinstance(employee.get("id"), str) or contract.get("employee_id") != employee["id"]:
                    raise EvidenceGap("salary_identity_unproved")
                result.add(_employee_amount(contract, employee, start, end))
            except Exception as error:
                result.gap(error)
    except Exception as error:
        result.gap(error)
    return result


def _add_months(start, months):
    year, zero_month = divmod(start.year * 12 + start.month - 1 + months, 12)
    month = zero_month + 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def _cycle(start, cycle, current, custom_end):
    if current < start:
        return None
    if cycle == "custom":
        finish = custom_end or start
        return (start, finish) if current <= finish else None
    months = CYCLES.get(cycle)
    if months is None:
        raise EvidenceGap("recurring_configuration_invalid")
    elapsed = (current.year - start.year) * 12 + current.month - start.month
    index = max(0, elapsed // months)
    if _add_months(start, index * months) > current:
        index -= 1
    return _add_months(start, index * months), _add_months(start, (index + 1) * months) - timedelta(days=1)


def _recurring_row(row, invoices, start, end):
    state = row.get("status") or "active"
    kind = row.get("expense_type")
    cycle = row.get("cycle")
    if state not in {"active", "stopped"} or kind not in FIXED_TYPES | UTILITY_TYPES or cycle not in {*CYCLES, "custom"}:
        raise EvidenceGap("recurring_configuration_invalid")
    first = _day(row.get("start_date"))
    stop = _day(row.get("stopped_at"), optional=True)
    custom_end = _day(row.get("custom_end_date"), optional=True)
    if custom_end is not None and custom_end < first:
        raise EvidenceGap("recurring_configuration_invalid")
    auto = row.get("auto_renew", True)
    if auto is not None and not isinstance(auto, bool):
        raise EvidenceGap("recurring_configuration_invalid")
    history = []
    seen = set()
    for invoice in invoices:
        key = _identity(invoice.get("id"))
        if key in seen:
            raise EvidenceGap("recurring_invoice_ambiguous")
        seen.add(key)
        left, right = _day(invoice.get("period_start")), _day(invoice.get("period_end"))
        if right < left:
            raise EvidenceGap("recurring_invoice_invalid")
        amount = _number(invoice.get("amount"))
        history.append((left, right, amount))
    history.sort(key=lambda item: item[0])
    if any(history[index][1] >= history[index + 1][0] for index in range(len(history) - 1)):
        raise EvidenceGap("recurring_invoice_ambiguous")
    total = ZERO
    for current in _days(start, end):
        bounds = _cycle(first, cycle, current, custom_end)
        if bounds is None or stop is not None and current >= stop:
            continue
        if auto is False and current > _cycle(first, cycle, first, custom_end)[1]:
            continue
        denominator = (bounds[1] - bounds[0]).days + 1
        if kind not in UTILITY_TYPES:
            daily = _number(row.get("period_amount")) / denominator
        else:
            actual = [invoice for invoice in history if invoice[0] <= current <= invoice[1]]
            if actual:
                left, right, amount = actual[0]
                daily = amount / ((right - left).days + 1)
            else:
                basis = row.get("estimation_basis") or "last_3_invoices"
                if basis not in {"last_invoice", "last_3_invoices", "manual"}:
                    raise EvidenceGap("recurring_configuration_invalid")
                prior = sorted((invoice for invoice in history if invoice[1] < current and invoice[2] > 0),
                               key=lambda item: item[1], reverse=True)
                selected = prior[:1 if basis == "last_invoice" else 3] if basis != "manual" else []
                if selected:
                    daily = sum((item[2] for item in selected), ZERO) / sum((item[1] - item[0]).days + 1 for item in selected)
                elif row.get("period_amount") not in (None, ""):
                    daily = _number(row["period_amount"]) / denominator
                else:
                    raise EvidenceGap("recurring_estimate_unproved")
        total += daily
    return total


def _recurring(owner, start, end, read):
    result = _Result()
    rows = _read(read, owner, "operating_recurring_obligations_v2", {"user_id": owner})
    grouped = _groups(rows, "id")
    for identity, group in grouped.items():
        try:
            row = _single(group, required=True)
            invoices = (_read(read, owner, "operating_recurring_invoices_v2", {
                "user_id": owner, "obligation_id": {"$in": _identity_values([identity])}})
                if row.get("expense_type") in UTILITY_TYPES else [])
            result.add(_recurring_row(row, invoices, start, end))
        except Exception as error:
            result.gap(error)
    return result


def compute_cost_components(owner, start, end, orders, settings, read):
    """Compute independently known costs; never turn evidence gaps into zero.

    ``start``/``end`` are inclusive Riyadh business dates, not UTC instants.
    ``orders`` is the complete independently selected financial cohort. ``settings``
    is the complete successful owner settings read ({} for proved absence).
    The result has aggregate amounts/reason codes only. ``complete`` describes
    supported cost inputs; it does not approve fee/spend/cohort proof or release.
    """
    owner = _identity(owner)
    start, end = _day(start), _day(end)
    if end < start or (end - start).days > 3660 or not callable(read):
        raise EvidenceGap("input_scope_invalid")
    outputs = {}
    for key, calculate in (
        ("product_cost", lambda: _product(_orders(orders, owner), owner, read)),
        ("shipping_cost", lambda: _shipping(_orders(orders, owner), _settings(settings, owner))),
        ("salary_cost", lambda: _salaries(owner, start, end, read)),
        ("recurring_cost", lambda: _recurring(owner, start, end, read)),
    ):
        try:
            result = calculate()
        except Exception as error:
            result = _Result()
            result.gap(error)
        outputs[key] = result.export()
    salary, recurring = outputs["salary_cost"], outputs["recurring_cost"]
    operating = _Result()
    operating.known = salary["known_subtotal"] + recurring["known_subtotal"]
    operating.reasons = Counter(salary["reason_counts"]) + Counter(recurring["reason_counts"])
    operating.supported = salary["supported_records"] + recurring["supported_records"]
    operating.unsupported = salary["unsupported_records"] + recurring["unsupported_records"]
    outputs["operating_cost"] = operating.export()
    outputs["complete"] = all(outputs[key]["complete"] for key in ("product_cost", "shipping_cost", "operating_cost"))
    return outputs


def _settings(settings, owner):
    if not isinstance(settings, dict) or settings.get("user_id", owner) != owner:
        raise EvidenceGap("input_scope_invalid")
    return settings
