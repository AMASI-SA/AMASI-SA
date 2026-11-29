"""Independent private dashboard cohort and sales arithmetic, with no IO.

This models the dashboard's deferred unpaid-order policy, not payment
certification. Inputs come from a separately validated complete owner/week
read. Native FX contradictions and ambiguous identities stay unsupported.
"""
from collections import Counter
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
import unicodedata
from zoneinfo import ZoneInfo


RIYADH = ZoneInfo("Asia/Riyadh")
CENT = Decimal(".01")
FOREIGN = {"AED", "QAR", "KWD", "BHD", "OMR"}
STATUS_TERMS = {
    "pending_review": ("بإنتظار المراجعة", "بانتظار المراجعة", "انتظار المراجعة", "under review", "waiting review", "pending review"),
    "reviewed": ("تم المراجعة", "تمت المراجعة", "reviewed"),
    "in_progress": ("قيد التنفيذ", "جاري التنفيذ", "processing", "in progress"),
}
DEFAULT_STATUSES = (*sum((list(v) for v in STATUS_TERMS.values()), []),
    "تم التنفيذ", "completed", "تم التجهيز", "prepared", "جاري التوصيل", "out for delivery", "delivering",
    "تم الشحن", "shipped", "تم التوصيل", "delivered", "مسند إلى مندوب التوصيل", "مسند الى مندوب التوصيل", "assigned")


class CohortGap(ValueError):
    pass


def normalized(value, *, explicit=False):
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    if explicit:
        text = text.replace("_", " ")
        text = "".join(c for c in text if not unicodedata.combining(c))
        table = {"أ": "ا", "إ": "ا", "آ": "ا"}
    else:
        text = re.sub(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed]", "", text).replace("ـ", "")
        table = {"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا"}
    return " ".join(text.translate(str.maketrans(table)).split())


def partial_match(value, allowed):
    if not allowed:
        return True
    current = normalized(value)
    return any(term and (term == current or term in current or current in term)
               for term in (normalized(item) for item in allowed))


def money(value):
    for _ in range(8):
        if not isinstance(value, dict):
            break
        if "amount" in value:
            value = value["amount"]
        elif "value" in value:
            value = value["value"]
        else:
            return None
    else:
        return None
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (TypeError, ValueError, InvalidOperation):
        return None


def code(value):
    for _ in range(8):
        if not isinstance(value, dict):
            break
        found = next((value[k] for k in ("code", "currency", "currency_code") if value.get(k) not in (None, "")), None)
        if found is not None:
            value = found
        elif "amount" in value:
            value = value["amount"]
        else:
            return ""
    text = " ".join(str(value or "").strip().upper().replace(".", "").split())
    return "SAR" if text in {"ر س", "رس", "ريال سعودي", "SAUDI RIYAL"} else text


def envelope_currency(value):
    for _ in range(8):
        if not isinstance(value, dict):
            return ""
        result = code(value.get("currency") or value.get("currency_code"))
        if result:
            return result
        value = value.get("amount") if "amount" in value else value.get("value")
    return ""


def first_money(values):
    return next((amount for amount in map(money, values) if amount is not None), None)


def native(order):
    sources = order.get("raw_by_source")
    if sources is not None and not isinstance(sources, dict):
        raise CohortGap("raw_source_container_unproved")
    raw = (sources or {}).get("salla_direct")
    if raw is not None and not isinstance(raw, dict):
        raise CohortGap("native_order_container_unproved")
    return raw or {}


def independent_sale(order):
    """Return SAR gross and a private, independently normalized order copy."""
    row = deepcopy(order)
    raw = native(row)
    stored_total = first_money(row.get(k) for k in ("original_total_amount", "total_amount", "total"))
    source = raw if raw else row
    amounts = source.get("amounts") if isinstance(source.get("amounts"), dict) else {}
    total_object = amounts.get("total")
    if total_object in (None, ""):
        total_object = source.get("total_amount")
    if total_object in (None, ""):
        total_object = source.get("total")
    amount = money(total_object)
    if amount is None:
        # Native hydration receives the stored original-total fallback. The
        # no-native branch receives only total_amount; a durable original
        # field alone does not make that different branch complete.
        amount = stored_total if raw else money(row.get("total_amount"))
    denomination = (envelope_currency(total_object) or code(amounts.get("currency"))
                    or code(source.get("currency")) or code(row.get("currency")))
    if not denomination:
        # Runtime has a legacy SAR default. The independent financial proof
        # does not turn absent currency evidence into a proved denomination.
        raise CohortGap("sales_currency_not_explicit")
    if amount is None:
        raise CohortGap("sales_amount_unproved")
    row.update(original_currency=denomination, original_total_amount=format(amount, "f"))
    if denomination == "SAR":
        result = amount.quantize(CENT, rounding=ROUND_HALF_UP)
        row.update(total_amount_sar=format(result, ".2f"), accounting_currency="SAR",
                   exchange_rate_to_sar="1", currency_conversion_status="native_sar")
        return result, row
    if denomination not in FOREIGN:
        raise CohortGap("sales_foreign_currency_unsupported")
    exchange = source.get("exchange_rate")
    if not isinstance(exchange, dict):
        raise CohortGap("sales_native_fx_unproved")
    rate = money(exchange.get("rate"))
    if (rate is None or rate <= 0 or code(exchange.get("base_currency")) != "SAR"
            or code(exchange.get("exchange_currency")) != denomination):
        raise CohortGap("sales_native_fx_unproved")
    result = (amount * rate).quantize(CENT, rounding=ROUND_HALF_UP)
    promoted = money(row.get("total_amount_sar"))
    if (promoted is not None and row.get("currency_conversion_status") == "verified"
            and code(row.get("accounting_currency")) == "SAR" and promoted.quantize(CENT, rounding=ROUND_HALF_UP) != result):
        raise CohortGap("sales_promoted_native_fx_conflict")
    row.update(total_amount_sar=format(result, ".2f"), accounting_currency="SAR",
               exchange_rate_to_sar=format(rate, "f"), currency_conversion_status="verified")
    return result, row


def placeholder(value):
    if isinstance(value, dict):
        return any(placeholder(value[k]) for k in ("code", "slug") if k in value)
    return isinstance(value, str) and value.strip().casefold() in {"waiting", "wating"}


def explicit_status_match(order, selected, configured):
    status, slug = (normalized(order.get(key), explicit=True) for key in ("order_status", "order_status_slug"))
    if selected == ["default"] and configured:
        return any(status and term and (term in status or status in term)
                   for term in (normalized(v, explicit=True) for v in configured))
    allowed = DEFAULT_STATUSES if selected == ["default"] else [term for key in selected for term in STATUS_TERMS[key]]
    values = {normalized(value, explicit=True) for value in allowed}
    return status in values or slug in values


def compute_cohort(owner, start, end, settings, orders, read=None, filters=None):
    """No candidate values are inputs; private order rows never go to stdout."""
    reasons, warnings = Counter(), Counter()
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first.isoformat() != start or last.isoformat() != end or first > last:
        raise CohortGap("cohort_period_invalid")
    if not isinstance(settings, dict) or settings.get("user_id") != owner or not isinstance(orders, list):
        raise CohortGap("cohort_owner_or_input_unproved")
    configured = settings.get("report_included_statuses") or []
    if not isinstance(configured, list) or any(not isinstance(v, str) for v in configured):
        raise CohortGap("saved_status_filter_unproved")
    filters = filters or {}
    if any(value is not None and not isinstance(value, str) for value in filters.values()):
        raise CohortGap("request_filter_shape_unproved")
    payment = [part.strip() for part in (filters.get("payment_methods") or "").split(",") if part.strip()]
    shipping = [part.strip() for part in (filters.get("shipping_companies") or "").split(",") if part.strip()]
    selected_statuses = None
    if filters.get("report_statuses") is not None:
        selected_statuses = [part.strip() for part in filters["report_statuses"].split(",") if part.strip()]
        if not selected_statuses or set(selected_statuses) - set(STATUS_TERMS) - {"default"} or (
                "default" in selected_statuses and selected_statuses != ["default"]):
            raise CohortGap("explicit_status_filter_invalid")
    selected, identities = [], set()
    known_sales, reviews, priced = Decimal(0), 0, 0
    for original in orders:
        try:
            if not isinstance(original, dict) or original.get("user_id") != owner:
                raise CohortGap("order_owner_mismatch")
            value = original.get("order_date")
            day = date.fromisoformat(value)
            if day.isoformat() != value:
                raise CohortGap("order_day_not_canonical")
            if not first <= day <= last:
                continue
            if settings.get("hide_inferred_date_orders") and original.get("order_date_inferred") is True:
                continue
            if not partial_match(original.get("payment_method"), payment) or not partial_match(original.get("shipping_company"), shipping):
                continue
            if (not explicit_status_match(original, selected_statuses, configured) if selected_statuses is not None
                    else not partial_match(original.get("order_status"), configured)):
                continue
            identity = original.get("order_number")
            if (isinstance(identity, bool) or not isinstance(identity, (str, int)) or not identity
                    or not str(identity).strip() or str(identity) != str(identity).strip()):
                raise CohortGap("order_identity_unproved")
            key = str(identity)
            if key in identities:
                raise CohortGap("order_identity_duplicate")
            identities.add(key)
            raw = native(original)
            methods = [original.get("payment_method"), original.get("actual_payment_method"), raw.get("payment_method")]
            methods.append((raw.get("payment") or {}).get("method") if isinstance(raw.get("payment"), dict) else None)
            review = any(placeholder(method) for method in methods)
            reviews += int(review)
            for field, allowed in (("payment_method", payment), ("shipping_company", shipping), ("order_status", configured)):
                if allowed and not normalized(original.get(field)):
                    warnings["empty_field_preserved_by_source_substring_filter"] += 1
            try:
                amount, normalized_order = independent_sale(original)
                known_sales += amount
                priced += 1
            except CohortGap as error:
                reasons[str(error)] += 1
                normalized_order = deepcopy(original)
            selected.append(normalized_order)
        except CohortGap as error:
            reasons[str(error)] += 1
        except (TypeError, ValueError):
            reasons["order_day_not_canonical"] += 1
    return {
        "selected_orders": selected, "eligible_orders": deepcopy(selected),
        "selected_order_count": len(selected), "financial_eligible_orders": len(selected),
        "excluded_unpaid_orders": 0, "review_orders": reviews,
        "cohort_complete": reviews == 0 and not reasons,
        "sales": known_sales.quantize(CENT) if priced == len(selected) and not reasons else None,
        "known_sales": known_sales.quantize(CENT), "sales_complete": priced == len(selected) and not reasons,
        "evidence_complete": not reasons, "reason_counts": dict(reasons), "warning_counts": dict(warnings),
        "utc_start": datetime.combine(first, time.min, RIYADH).astimezone(timezone.utc).isoformat(),
        "utc_end_exclusive": datetime.combine(last + timedelta(days=1), time.min, RIYADH).astimezone(timezone.utc).isoformat(),
        "cohort_basis": "dashboard_deferred_unpaid_exclusion", "candidate_used_as_oracle": False,
    }
