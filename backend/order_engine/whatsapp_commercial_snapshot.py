"""Compact internal sales context projected from a completed executive report.

No order scan, provider call, scheduler, ledger mutation or customer-facing
serialization. A trusted refresh producer must supply an all-source revision
and explicit coverage; this module does not infer completeness from zeroes.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import re

from shipping_companies import normalize_shipping_company

SCHEMA = "whatsapp_commercial_snapshot_v1"
RIYADH = timezone(timedelta(hours=3))
MAX_AGE = timedelta(minutes=30)  # proposed freshness bound; no refresh job here
CENT = Decimal("0.01")
MONEY = ("total_sales", "total_product_cost", "total_shipping_cost",
         "total_payment_fees", "total_ads_cost", "operating_expenses_total",
         "net_profit")
COUNTS = ("total_orders", "missing_product_cost_count",
          "incomplete_profit_orders_count", "no_products_orders_count")
PAYMENT_KEYS = frozenset(("salla", "tamara", "tabby", "emkan",
                          "bank_transfer", "cash_on_delivery", "paypal"))
REVISION = re.compile(r"[A-Za-z0-9_-]{1,80}\Z")


class SnapshotError(ValueError):
    pass


def _money(value, *, signed=False):
    if type(value) not in (str, int, float, Decimal):
        raise SnapshotError("missing_or_invalid_amount")
    try:
        amount = Decimal(str(value))
        if (not amount.is_finite() or abs(amount) > Decimal("1000000000")
                or (not signed and amount < 0)):
            raise SnapshotError("invalid_amount")
        return amount.quantize(CENT, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise SnapshotError("invalid_amount") from None


def _count(value):
    if type(value) is not int or not 0 <= value <= 10000000:
        raise SnapshotError("missing_or_invalid_count")
    return value


def _day(value):
    if type(value) is not str:
        raise SnapshotError("invalid_day")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise SnapshotError("invalid_day") from None
    if parsed.isoformat() != value:
        raise SnapshotError("invalid_day")
    return value


def _stamp(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise SnapshotError("invalid_source_time")
    return value.astimezone(timezone.utc)


def _revision(value):
    if type(value) is not str or REVISION.fullmatch(value) is None:
        raise SnapshotError("invalid_revision")
    return value


def _rows(report, field, kind, total):
    rows = report.get(field)
    if type(rows) is not list or len(rows) > 100:
        return [], False
    grouped = {}
    for row in rows:
        if type(row) is not dict:
            raise SnapshotError("invalid_breakdown")
        if kind == "shipping":
            raw = row.get("name")
            if type(raw) is not str or len(raw) > 160:
                raise SnapshotError("invalid_carrier")
            key, _ = normalize_shipping_company(raw)
            if key.startswith("other:"):
                key = "other"
            amount = _money(row.get("total_cost"))
        else:
            raw = row.get("key")
            key = raw if type(raw) is str and raw in PAYMENT_KEYS else "other"
            amount = _money(row.get("fee_amount"))
        count = _count(row.get("orders_count"))
        old_count, old_amount = grouped.get(key, (0, Decimal("0")))
        grouped[key] = (old_count + count, old_amount + amount)
    result = [{"key": key, "orders_count": count, "reported_cost_sar": str(amount),
               "observed_cost_per_order_sar": str((amount / count).quantize(CENT, rounding=ROUND_HALF_UP))
               if count else None}
              for key, (count, amount) in sorted(grouped.items())]
    # Historical observed cost, not a provider tariff or a future-order quote.
    reconciled = abs(sum((a for _, a in grouped.values()), Decimal("0")) - total) <= CENT
    return result, reconciled


def build_snapshot(report, *, day, source_revision, source_as_of, coverage_verified):
    """Project only allowlisted aggregates from an already-computed report."""
    day = _day(day)
    revision = _revision(source_revision)
    stamp = _stamp(source_as_of)
    if stamp.astimezone(RIYADH).date().isoformat() != day:
        raise SnapshotError("source_day_mismatch")
    if type(report) is not dict or report.get("range") != {"from_date": day, "to_date": day}:
        raise SnapshotError("report_range_mismatch")
    base = {"schema": SCHEMA, "day": day, "source_revision": revision,
            "source_as_of": stamp.isoformat(), "currency": "SAR",
            "basis": "executive_report_included_orders", "internal_only": True}
    if coverage_verified is not True:
        return dict(base, status="incomplete", reason="source_coverage_unverified")
    t = report.get("totals")
    if type(t) is not dict:
        raise SnapshotError("missing_report_totals")
    counts = {key: _count(t.get(key)) for key in COUNTS}
    if any(counts[key] for key in COUNTS[1:]):
        return dict(base, status="incomplete", reason="product_costs_incomplete", counts=counts)
    money = {key: _money(t.get(key), signed=key in ("net_profit", "total_sales")) for key in MONEY}
    # Same P&L definition as executive dashboard; retain the dashboard basis.
    # Do not call this settled cash or profit from paid/fulfilled-only orders.
    before_operating = money["net_profit"] + money["operating_expenses_total"]
    direct = money["total_sales"] - money["total_product_cost"] - money["total_shipping_cost"] - money["total_payment_fees"]
    if abs(direct - money["total_ads_cost"] - before_operating) > Decimal("0.05"):
        return dict(base, status="incomplete", reason="profit_reconciliation_failed", counts=counts)
    shipping, ship_ok = _rows(report, "shipping_breakdown", "shipping", money["total_shipping_cost"])
    payments, pay_ok = _rows(report, "payment_breakdown", "payment", money["total_payment_fees"])
    return dict(base, status="ready", counts=counts,
                totals_sar={key: str(value) for key, value in money.items()},
                profit_before_operating_sar=str(before_operating),
                profit_before_ads_and_operating_sar=str(direct),
                shipping=shipping, payments=payments,
                shipping_breakdown_reconciled=ship_ok, payment_breakdown_reconciled=pay_ok)


def snapshot_key(owner_id, day, source_revision):
    """One immutable cache slot per tenant, Riyadh day and source revision."""
    if type(owner_id) is not str or not 1 <= len(owner_id) <= 200:
        raise SnapshotError("invalid_owner")
    digest = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
    return f"{SCHEMA}:{digest}:{_day(day)}:{_revision(source_revision)}"


async def save_completed_snapshot(collection, report, *, owner_id, day,
                                  source_revision, source_as_of, coverage_verified, now):
    """Refresh-producer adapter for a dedicated derived cache collection.

    The producer must supply a unique all-source refresh revision and ensure
    a TTL index on expires_at. No accounting collections are used here.
    Incomplete revisions are stored as unavailable, never replaced by old data.
    """
    current, stamp = _stamp(now), _stamp(source_as_of)
    if not timedelta(0) <= current - stamp <= MAX_AGE:
        raise SnapshotError("stale_or_future_source")
    if current.astimezone(RIYADH).date().isoformat() != _day(day):
        raise SnapshotError("not_current_business_day")
    value = build_snapshot(report, day=day, source_revision=source_revision,
                           source_as_of=stamp, coverage_verified=coverage_verified)
    key = snapshot_key(owner_id, day, source_revision)
    await collection.update_one({"_id": key}, {"$setOnInsert": {
        "snapshot": value, "expires_at": stamp + timedelta(days=1)
    }}, upsert=True)
    return value["status"]


async def read_ready_snapshot(collection, *, owner_id, day, source_revision, now):
    """One indexed cache lookup only. No automatic refresh/fallback computation."""
    current = _stamp(now)
    if current.astimezone(RIYADH).date().isoformat() != _day(day):
        return None
    row = await collection.find_one({"_id": snapshot_key(owner_id, day, source_revision)},
                                    {"_id": 0, "snapshot": 1})
    value = row.get("snapshot") if type(row) is dict else None
    if (type(value) is not dict or value.get("schema") != SCHEMA
            or value.get("status") != "ready" or value.get("day") != day
            or value.get("source_revision") != source_revision
            or value.get("internal_only") is not True):
        return None
    try:
        stamp = _stamp(datetime.fromisoformat(value["source_as_of"]))
    except (KeyError, TypeError, ValueError):
        return None
    if not timedelta(0) <= current - stamp <= MAX_AGE:
        return None
    return value
