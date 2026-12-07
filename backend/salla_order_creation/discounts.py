"""Preflight a merchant coupon. Only Salla can certify the applied savings."""
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from .privacy_http_logs import private_http_request_logs
from .readers import _scope, _resolve_salla_readers

BOUND = "bound_pending_provider_verification"


class DiscountUnavailable(ValueError):
    pass


def _require(condition):
    if not condition:
        raise DiscountUnavailable("discount_eligibility_unverified")


def money(value):
    """Accept finite nonnegative SAR values to halala precision."""
    if type(value) not in (str, int, float, Decimal):
        return None
    try:
        n = Decimal(str(value))
        if n.is_finite() and 0 <= n < 10**15 and n == n.quantize(Decimal("0.01")):
            return n
    except (InvalidOperation, ValueError):
        pass
    return None


def _sar(value):
    return money(value.get("amount")) if isinstance(value, dict) and value.get("currency") == "SAR" else None


async def read_coupon(db, owner, code, *, request=None, integration_reader=None):
    """The merchant keyword filter is a search. Resolve the exact code and ID."""
    try:
        request, integration_reader = _resolve_salla_readers(request, integration_reader)
        await _scope(db, owner, "marketing.read", integration_reader)
        with private_http_request_logs():
            page, cid = 1, None
            while page <= 5:
                params = {"keyword": code, **({"page": page} if page > 1 else {})}
                listing = await request(db, owner, "GET", "/coupons", params=params)
                _require(listing.get("success") is True and isinstance(listing.get("data"), list))
                matches = [r for r in listing["data"] if isinstance(r, dict) and r.get("code") == code]
                if matches:
                    _require(len(matches) == 1 and type(matches[0].get("id")) is int and matches[0]["id"] > 0)
                    cid = matches[0]["id"]
                    break
                pages = listing.get("pagination") or {}
                if pages.get("currentPage") != page or type(pages.get("totalPages")) is not int or page >= pages["totalPages"]:
                    break
                page += 1
            _require(cid is not None)
            detail = await request(db, owner, "GET", f"/coupons/{cid}")
        row = detail.get("data")
        _require(detail.get("success") is True and isinstance(row, dict)
                 and row.get("id") == cid and row.get("code") == code)
        if row.get("usage_limit") is not None or row.get("usage_limit_per_user") is not None:
            with private_http_request_logs():
                stats = await request(db, owner, "GET", f"/coupons/statistics/{cid}")
            _require(stats.get("success") is True and isinstance(stats.get("data"), dict))
            row = {**row, "statistics": stats["data"]}
        return row
    except Exception:
        raise DiscountUnavailable("discount_lookup_unavailable_or_code_invalid") from None


def _date(value, *, end=False):
    if value is None:
        return None
    _require(isinstance(value, str))
    try:
        date = datetime.fromisoformat(value)
        if not date.tzinfo:
            date = date.replace(tzinfo=ZoneInfo("Asia/Riyadh"))
        return date + timedelta(days=1) if end and len(value) == 10 else date
    except (ValueError, OverflowError):
        raise DiscountUnavailable("discount_eligibility_unverified") from None


def _ids(row, key, *, optional=False):
    values = row.get(key, [] if optional else None)
    _require(isinstance(values, list) and all(type(v) in (int, str)
             and str(v).isascii() and str(v).isdigit() and 0 < len(str(v)) <= 19 and int(v) > 0 for v in values))
    return {int(v) for v in values}


def check_eligibility(row, order, lines, catalog, now):
    """Evaluate available basket rules. Never estimate the final discount."""
    _require(row.get("code") == order.discount_code and row.get("status") == "active"
             and row.get("is_group") is False and row.get("applied_in") == "all")
    kind = row.get("type")
    _require(type(kind) is str and kind.lower() in ("fixed", "f", "percentage", "p"))
    amount = _sar(row.get("amount"))
    _require(amount is not None and (amount > 0 or row.get("free_shipping") is True)
             and (kind.lower() not in ("percentage", "p") or amount <= 100))
    # Unknown restriction data is not equivalent to an unrestricted coupon.
    _require(all(k in row for k in ("start_date", "expiry_date", "usage_limit",
                                    "usage_limit_per_user", "minimum_amount")))
    start, end = _date(row["start_date"]), _date(row["expiry_date"], end=True)
    _require((start is None or start <= now) and (end is None or now < end))
    # An aggregate below the per-buyer limit also bounds this buyer's usage.
    # Above that threshold we have no independent customer-level history.
    for limit in (row["usage_limit"], row["usage_limit_per_user"]):
        if limit is not None:
            stats = row.get("statistics")
            used = stats.get("num_of_usage") if isinstance(stats, dict) else None
            _require(type(limit) is int and type(used) is int and 0 <= used < limit)
    _require(not _ids(row, "include_customer_group_ids") and not _ids(row, "exclude_customer_group_ids"))
    buyers = _ids(row, "include_customer_ids", optional=True)
    _require(not buyers or order.customer.id in buyers)
    domain = row.get("beneficiary_domain")
    if domain:
        email = order.customer.email or ""
        _require(type(domain) is str and "@" in email and email.rsplit("@", 1)[1].casefold() == domain.casefold())
    _require(int(order.courier_id) not in _ids(row, "exclude_shipping_ids"))
    methods = row.get("include_payment_methods")
    _require(isinstance(methods, list) and all(type(v) is str for v in methods)
             and (not methods or "all" in methods or set(order.accepted_methods).issubset(methods)))
    included, excluded = _ids(row, "include_product_ids"), _ids(row, "exclude_product_ids")
    inc_cat, exc_cat = _ids(row, "include_category_ids"), _ids(row, "exclude_category_ids")
    brands = _ids(row, "exclude_brands_ids")
    exclude_sale = row.get("is_sale_products_exclude")
    _require(type(exclude_sale) is bool)
    subtotal = Decimal(0)
    eligible = False
    for line in lines:
        pid = line["product_id"]
        p = catalog[pid]
        if (included and pid not in included) or pid in excluded:
            continue
        if inc_cat or exc_cat:
            categories = p.get("category_ids")
            if categories is None or (inc_cat and inc_cat.isdisjoint(categories)) or exc_cat.intersection(categories):
                continue
        if brands and (p.get("brand_id") is None or p["brand_id"] in brands):
            continue
        if exclude_sale:
            if _sar(p.get("sale_price")) != 0:
                continue
            if line.get("variant_id") is not None and not any(
                v["variant_id"] == line["variant_id"] and v.get("on_sale") is False for v in p["variants"]
            ):
                continue
        eligible = True
        subtotal += Decimal(line["provider_list_price_sar"]) * line["quantity"]
    minimum = row["minimum_amount"]
    floor = (_sar(minimum) if isinstance(minimum, dict) else money(minimum)) if minimum is not None else Decimal(0)
    _require(eligible and floor is not None and subtotal >= floor)
    return end


def applied_discount(data, code):
    """Read only official Order.amounts fields. A generic discount is insufficient."""
    amounts = data.get("amounts")
    if not isinstance(amounts, dict) or not isinstance(amounts.get("discounts"), list):
        return None
    matches = [r for r in amounts["discounts"] if isinstance(r, dict) and r.get("code") == code]
    total = _sar(amounts.get("total"))
    if len(matches) != 1 or matches[0].get("currency") != "SAR" or total is None or total <= 0:
        return None
    amount = money(matches[0].get("discount"))
    shipping = money(matches[0].get("discounted_shipping", 0))
    if amount is None or shipping is None or max(amount, shipping) <= 0:
        return None
    return {"discount_state": "provider_verified", "discount_code": code,
            "discount_amount_sar": f"{amount:.2f}", "discounted_shipping_sar": f"{shipping:.2f}",
            "total_sar": f"{total:.2f}"}


async def verify_created_discount(db, owner, order_id, reference, code, synced_total, *, request=None, online=True, checkout_url=None):
    """Read by the stored provider ID and cross-check the canonical Mezan total."""
    try:
        if request is None:
            from salla_integration.service import call_salla as request
        response = await request(db, owner, "GET", f"/orders/{order_id}")
        data = response.get("data")
        if (response.get("success") is not True or not isinstance(data, dict)
                or str(data.get("id")) != str(order_id) or str(data.get("reference_id")) != str(reference)):
            return None
        if online:
            if (data.get("status") or {}).get("slug") not in (
                    "pending_payment", "waiting_payment", "awaiting_payment", "payment_pending", "waiting"):
                return None
            remaining = (data.get("payment_actions") or {}).get("remaining_action") or {}
            if remaining.get("checkout_url") and remaining["checkout_url"] != checkout_url:
                return None
            if "paid_amount" in remaining and _sar(remaining["paid_amount"]) != 0:
                return None
            if (data.get("actions") or {}).get("payable") is False:
                return None
        verified = applied_discount(data, code)
        if verified and money(verified["total_sar"]) == money(synced_total):
            return verified
    except Exception:
        pass
    return None
