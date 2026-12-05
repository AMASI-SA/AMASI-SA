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
MAX_AGE = timedelta(minutes=30)  # soft snapshot freshness indicator, not a read cutoff
ADS_EXPECTED_DELAY = timedelta(minutes=15)  # advisory only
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
            raw_amount = row.get("total_cost")
        else:
            raw = row.get("key")
            key = raw if type(raw) is str and raw in PAYMENT_KEYS else "other"
            raw_amount = row.get("fee_amount")
        # Current executive fee rows can deliberately contain null, while
        # unrelated providers remain useful. Preserve unknown, never zero.
        amount = None if raw_amount is None else _money(raw_amount)
        count = _count(row.get("orders_count"))
        old_count, old_amount = grouped.get(key, (0, Decimal("0")))
        grouped[key] = (old_count + count, old_amount + amount
                        if old_amount is not None and amount is not None else None)
    result = [{"key": key, "orders_count": count,
               "reported_cost_sar": None if amount is None else str(amount),
               "observed_cost_per_order_sar": str((amount / count).quantize(CENT, rounding=ROUND_HALF_UP))
               if count and amount is not None else None}
              for key, (count, amount) in sorted(grouped.items())]
    # Historical observed cost, not a provider tariff or a future-order quote.
    reconciled = (total is not None and all(a is not None for _, a in grouped.values())
                  and abs(sum((a for _, a in grouped.values()), Decimal("0")) - total) <= CENT)
    return result, reconciled


def _with_freshness(value, now):
    """Annotate age; never hide a same-day report solely because it is delayed."""
    stamp = _stamp(datetime.fromisoformat(value["source_as_of"]))
    age = now - stamp
    ads_stamp = value.get("ads_source_as_of")
    ads_age = None if ads_stamp is None else now - _stamp(datetime.fromisoformat(ads_stamp))
    if age < timedelta(0) or (ads_age is not None and ads_age < timedelta(0)):
        raise SnapshotError("future_source_time")
    ads_state = ("unknown" if ads_age is None else
                 "delayed" if ads_age > ADS_EXPECTED_DELAY else "recent")
    snapshot_state = "delayed" if age > MAX_AGE else "recent"
    caveats = list(value.get("source_caveats", ()))
    if not value["product_costs_complete"]:
        caveats.append("product_costs_incomplete")
    if ads_state != "recent":
        caveats.append("advertising_freshness_" + ads_state)
    if snapshot_state == "delayed":
        caveats.append("snapshot_delayed")
    if not value["shipping_breakdown_reconciled"]:
        caveats.append("shipping_breakdown_unreconciled")
    if not value["payment_breakdown_reconciled"]:
        caveats.append("payment_breakdown_unreconciled")
    return dict(value, status="partial" if caveats else "ready",
                snapshot_age_seconds=int(age.total_seconds()),
                snapshot_freshness=snapshot_state,
                ads_age_seconds=None if ads_age is None else int(ads_age.total_seconds()),
                ads_freshness=ads_state, caveats=caveats,
                profit_quality="provisional" if caveats else "reported",
                profit_before_ads_quality="provisional" if
                (not value["product_costs_complete"] or snapshot_state == "delayed"
                 or not value["shipping_breakdown_reconciled"]
                 or not value["payment_breakdown_reconciled"]
                 or value.get("profit_before_ads_and_operating_sar") is None
                 or any(x in caveats for x in ("sales_currency_incomplete", "financial_cohort_incomplete",
                                               "payment_fees_incomplete", "recorded_components_incomplete")))
                else "reported")


def build_snapshot(report, *, day, source_revision, source_as_of, coverage_verified,
                   ads_source_as_of=None):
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
    # Missing individual costs affect confidence, not availability. The
    # reported aggregate remains an estimate from recorded costs, not proof
    # that the missing products cost zero or that the impact is immaterial.
    costs_complete = not any(counts[key] for key in COUNTS[1:])
    ads_stamp = None if ads_source_as_of is None else _stamp(ads_source_as_of)
    if ads_stamp is not None and ads_stamp > stamp:
        raise SnapshotError("future_ads_source_time")
    money = {key: None if t.get(key) is None else
             _money(t[key], signed=key in ("net_profit", "total_sales")) for key in MONEY}
    source_caveats = []
    if t.get("sales_currency_conversion_complete") is False:
        source_caveats.append("sales_currency_incomplete")
    if t.get("financial_cohort_complete") is False:
        source_caveats.append("financial_cohort_incomplete")
    if t.get("payment_fees_complete") is False or t.get("total_payment_fees_complete") is False:
        source_caveats.append("payment_fees_incomplete")
    if t.get("ads_spend_data_complete") is False:
        source_caveats.append("advertising_amount_incomplete")
    if any(money[key] is None for key in MONEY if key != "net_profit"):
        source_caveats.append("recorded_components_incomplete")
    # The current dashboard intentionally hides net_profit when even one
    # source is incomplete. Keep its official null; derive a separate,
    # provisional contribution from recorded components only when available.
    direct_keys = ("total_sales", "total_product_cost", "total_shipping_cost", "total_payment_fees")
    direct = None
    if all(money[k] is not None for k in direct_keys):
        direct = money["total_sales"] - money["total_product_cost"] - money["total_shipping_cost"] - money["total_payment_fees"]
    if money["net_profit"] is not None and money["operating_expenses_total"] is not None:
        before_operating = money["net_profit"] + money["operating_expenses_total"]
        if direct is not None and money["total_ads_cost"] is not None and abs(
                direct - money["total_ads_cost"] - before_operating) > Decimal("0.05"):
            return dict(base, status="incomplete", reason="profit_reconciliation_failed", counts=counts)
        profit_basis = "reported_dashboard_profit"
    else:
        source_caveats.append("dashboard_net_profit_unavailable")
        before_operating = (direct - money["total_ads_cost"]
                            if direct is not None and money["total_ads_cost"] is not None else None)
        profit_basis = "provisional_recorded_components" if before_operating is not None else "unavailable"
    # An explicit native subtotal is useful evidence but not total spend.
    ads = report.get("ads_v2")
    quality = ads.get("spend_quality") if type(ads) is dict else None
    known_ads = None
    if type(quality) is dict and quality.get("known_subtotal_sar") is not None:
        known_ads = _money(quality["known_subtotal_sar"])
    # Do not substitute an incomplete ad subtotal for the full expense.
    # The pre-ad contribution remains independently available.
    shipping, ship_ok = _rows(report, "shipping_breakdown", "shipping", money["total_shipping_cost"])
    payments, pay_ok = _rows(report, "payment_breakdown", "payment", money["total_payment_fees"])
    value = dict(base, counts=counts, product_costs_complete=costs_complete,
                 ads_source_as_of=None if ads_stamp is None else ads_stamp.isoformat(),
                 totals_sar={key: None if value is None else str(value) for key, value in money.items()},
                 source_caveats=source_caveats, profit_basis=profit_basis,
                 known_ads_subtotal_sar=None if known_ads is None else str(known_ads),
                 profit_before_operating_sar=None if before_operating is None else str(before_operating),
                 profit_before_ads_and_operating_sar=None if direct is None else str(direct),
                 shipping=shipping, payments=payments,
                 shipping_breakdown_reconciled=ship_ok, payment_breakdown_reconciled=pay_ok)
    return _with_freshness(value, stamp)


def snapshot_key(owner_id, day, source_revision):
    """One immutable cache slot per tenant, Riyadh day and source revision."""
    if type(owner_id) is not str or not 1 <= len(owner_id) <= 200:
        raise SnapshotError("invalid_owner")
    digest = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
    return f"{SCHEMA}:{digest}:{_day(day)}:{_revision(source_revision)}"


async def save_completed_snapshot(collection, report, *, owner_id, day,
                                  source_revision, source_as_of, coverage_verified, now,
                                  ads_source_as_of=None):
    """Refresh-producer adapter for a dedicated derived cache collection.

    The producer must supply a unique all-source refresh revision and ensure
    a TTL index on expires_at. No accounting collections are used here.
    Partial reports remain usable with explicit caveats; unverified source
    coverage is unavailable, never silently replaced by old data.
    """
    current, stamp = _stamp(now), _stamp(source_as_of)
    if current < stamp:
        raise SnapshotError("future_source")
    if current.astimezone(RIYADH).date().isoformat() != _day(day):
        raise SnapshotError("not_current_business_day")
    value = build_snapshot(report, day=day, source_revision=source_revision,
                           source_as_of=stamp, coverage_verified=coverage_verified,
                           ads_source_as_of=ads_source_as_of)
    if value["status"] in ("ready", "partial"):
        value = _with_freshness(value, current)
    key = snapshot_key(owner_id, day, source_revision)
    await collection.update_one({"_id": key}, {"$setOnInsert": {
        "snapshot": value, "expires_at": stamp + timedelta(days=1)
    }}, upsert=True)
    return value["status"]


def latest_snapshot_key(owner_id, day):
    """Stable tenant/day slot, separate from immutable revision evidence."""
    return "latest:" + snapshot_key(owner_id, day, "pointer")


async def publish_latest_snapshot(collection, report, *, owner_id, day,
                                  source_revision, source_as_of, coverage_verified,
                                  now, ads_source_as_of=None):
    """Publish a compact current-day view from an existing completed refresh.

    Atomic time-ordered replacement of one tenant/day document. No reads from
    order, finance or advertising collections. An older refresh cannot replace
    a newer one; an unavailable refresh preserves the last usable snapshot.
    The trusted producer must ensure the TTL index and own revision provenance.
    """
    current, stamp = _stamp(now), _stamp(source_as_of)
    if current < stamp or current.astimezone(RIYADH).date().isoformat() != _day(day):
        raise SnapshotError("invalid_publication_time")
    value = build_snapshot(report, day=day, source_revision=source_revision,
                           source_as_of=stamp, coverage_verified=coverage_verified,
                           ads_source_as_of=ads_source_as_of)
    if value["status"] not in ("ready", "partial"):
        return "unavailable"
    value = _with_freshness(value, current)
    # One atomic pipeline update, keyed by the unique _id. Use literal values
    # so even trusted input cannot be interpreted as a MongoDB expression.
    newer = {"$lt": [{"$ifNull": ["$published_source_time", datetime(1970, 1, 1, tzinfo=timezone.utc)]}, stamp]}
    await collection.update_one({"_id": latest_snapshot_key(owner_id, day)}, [
        {"$set": {
            "snapshot": {"$cond": [newer, {"$literal": value}, "$snapshot"]},
            "published_source_time": {"$cond": [newer, stamp, "$published_source_time"]},
            "expires_at": {"$cond": [newer, stamp + timedelta(days=1), "$expires_at"]},
        }}
    ], upsert=True)
    return value["status"]


async def read_latest_snapshot(collection, *, owner_id, now):
    """Read last useful same-day aggregate with one indexed query."""
    current = _stamp(now)
    day = current.astimezone(RIYADH).date().isoformat()
    row = await collection.find_one({"_id": latest_snapshot_key(owner_id, day)},
                                    {"_id": 0, "snapshot": 1})
    value = row.get("snapshot") if type(row) is dict else None
    if (type(value) is not dict or value.get("schema") != SCHEMA
            or value.get("day") != day or value.get("internal_only") is not True
            or value.get("status") not in ("ready", "partial")):
        return None
    try:
        _revision(value["source_revision"])
        stamp = _stamp(datetime.fromisoformat(value["source_as_of"]))
        if stamp.astimezone(RIYADH).date().isoformat() != day:
            return None
        return _with_freshness(value, current)
    except (KeyError, TypeError, ValueError):
        return None


async def read_ready_snapshot(collection, *, owner_id, day, source_revision, now):
    """One indexed cache lookup only. No automatic refresh/fallback computation."""
    current = _stamp(now)
    if current.astimezone(RIYADH).date().isoformat() != _day(day):
        return None
    row = await collection.find_one({"_id": snapshot_key(owner_id, day, source_revision)},
                                    {"_id": 0, "snapshot": 1})
    value = row.get("snapshot") if type(row) is dict else None
    if (type(value) is not dict or value.get("schema") != SCHEMA
            or value.get("status") not in ("ready", "partial") or value.get("day") != day
            or value.get("source_revision") != source_revision
            or value.get("internal_only") is not True):
        return None
    try:
        stamp = _stamp(datetime.fromisoformat(value["source_as_of"]))
        if stamp.astimezone(RIYADH).date().isoformat() != day:
            return None
        return _with_freshness(value, current)
    except (KeyError, TypeError, ValueError):
        return None
