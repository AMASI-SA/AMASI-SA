"""Offline projection of existing native product reports for WhatsApp.

No database, network, order mutation, or pricing authorization. Call only on
completed, owner-scoped reports; never compute 90 days of sales in a reply.
The existing sold-products report is a selected-status quantity/cost report,
not evidence of paid net sales, returns-adjusted volume or net profit.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import re

WINDOWS = (7, 30, 90)
RIYADH = timezone(timedelta(hours=3))
MAX_ROWS = 20000
MAX_PRODUCTS = 1000
ID = re.compile(r"[1-9][0-9]{0,15}\Z", re.ASCII)


def _number(value):
    if type(value) not in (str, int, float, Decimal):
        return None
    try:
        text = str(value)
        if len(text) > 48:
            return None
        result = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    return result if (result.is_finite() and 0 <= result <= Decimal("1000000000000")
                      and result.as_tuple().exponent >= -8) else None


def _stamp(value):
    try:
        result = datetime.fromisoformat(value) if type(value) is str else value
        if not isinstance(result, datetime) or result.utcoffset() is None:
            return None
        return result.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def _text(value):
    return None if value is None else format(value, "f")


def _window(report, days, end, identities):
    unknown = {pid: None for pid in identities}
    start = end - timedelta(days=days-1)
    if (type(report) is not dict or report.get("coverage_verified") is not True
            or report.get("basis") != "native_selected_status_sold_products"
            or report.get("range") != {"from_date": start.isoformat(), "to_date": end.isoformat()}
            or type(report.get("items")) is not list or len(report["items"]) > MAX_ROWS):
        return unknown
    seen = set()
    for row in report["items"]:
        if type(row) is not dict:
            return {pid: None for pid in identities}
        pid = row.get("product_id")
        if type(pid) is not str or pid not in identities:
            continue
        if pid in seen:
            unknown[pid] = None
            continue
        seen.add(pid)
        if (row.get("catalog_product_found") is not True
                or row.get("mezan_product_id") != identities[pid]
                or row.get("report_key") != "product:" + pid):
            continue
        units = _number(row.get("units_sold"))
        if units is None or units <= 0:
            continue
        cost = _number(row.get("total_cost"))
        if row.get("cost_status") != "complete":
            cost = None
        unknown[pid] = {"reported_units": _text(units),
                        "reported_cost_sar": _text(cost),
                        "cost_quality": ("unavailable" if cost is None else
                                         "reported_with_fallback" if row.get("uses_salla_fallback") is True else
                                         "reported" if row.get("uses_salla_fallback") is False else "unverified")}
    return unknown


def _stock(source, now, identities):
    unavailable = {pid: None for pid in identities}
    if (type(source) is not dict or source.get("schema_version") != 1
            or source.get("source") != "warehouse_locations" or source.get("read_only") is not True
            or type(source.get("warnings")) is not list or source["warnings"]
            or type(source.get("items")) is not list or len(source["items"]) > MAX_ROWS):
        return unavailable
    stamp = _stamp(source.get("observed_at"))
    if stamp is None or not timedelta(0) <= now-stamp <= timedelta(minutes=15):
        return unavailable
    reverse = {mid: pid for pid, mid in identities.items()}
    seen, invalid = {}, set()
    totals = {}
    for row in source["items"]:
        if type(row) is not dict:
            return unavailable
        mid = row.get("product_id")
        if row.get("kind") != "product" or type(mid) is not str or mid not in reverse:
            continue
        pid = reverse[mid]
        identity = row.get("id")
        if type(identity) is not str or not identity:
            invalid.add(pid)
            continue
        if identity in seen:
            invalid.update((pid, seen[identity]))
            continue
        seen[identity] = pid
        q, physical = _number(row.get("available")), _number(row.get("physical"))
        reserved, held = _number(row.get("reserved")), _number(row.get("held"))
        if (any(x is None for x in (q, physical, reserved, held))
                or q + reserved + held != physical or row.get("unit") != "piece"
                or type(row.get("availability_issues")) is not list or row["availability_issues"]):
            invalid.add(pid)
            continue
        totals[pid] = totals.get(pid, Decimal(0)) + q
    for pid, total in totals.items():
        if pid not in invalid and total <= Decimal("1000000000000"):
            unavailable[pid] = {"available_pieces_observed": _text(total),
                                "source_as_of": stamp.isoformat(),
                                "basis": "all_observed_variants_not_saleability_proof"}
    return unavailable


def build_product_facts(*, identities, reports, inventory, now):
    """Project bounded snapshots using a trusted Salla->Mezan identity mapping.

    Missing rows are unknown, not zero. Windows end on the last closed Riyadh
    business day. Stock is a physical observation, not a checkout promise.
    No current prices, discounts, revenue, contribution or stock-age inference.
    """
    current = _stamp(now)
    if (current is None or type(identities) is not dict or not 1 <= len(identities) <= MAX_PRODUCTS
            or any(type(pid) is not str or ID.fullmatch(pid) is None or
                   type(mid) is not str or not 1 <= len(mid) <= 200 for pid, mid in identities.items())
            or len(set(identities.values())) != len(identities)
            or type(reports) is not dict):
        raise ValueError("invalid_product_facts_input")
    end = current.astimezone(RIYADH).date() - timedelta(days=1)
    sales = {days: _window(reports.get(days), days, end, identities) for days in WINDOWS}
    stock = _stock(inventory, current, identities)
    result = {}
    for pid in identities:
        windows = {str(days): sales[days][pid] for days in WINDOWS}
        # Nested windows must not report fewer units in a wider cohort.
        known = [Decimal(x["reported_units"]) for x in windows.values() if x is not None]
        if any(a > b for a, b in zip(known, known[1:])):
            windows = {str(days): None for days in WINDOWS}
        result[pid] = {"schema": "whatsapp_product_commercial_facts_v1",
                       "internal_only": True, "product_id": pid,
                       "window_end_riyadh": end.isoformat(),
                       "sales_basis": "native_selected_status_not_net_paid_sales",
                       "sales_windows": windows, "inventory": stock[pid],
                       "net_revenue_sar": None, "net_profit_sar": None,
                       "inventory_age_days": None, "can_commit_offer": False}
    return result
