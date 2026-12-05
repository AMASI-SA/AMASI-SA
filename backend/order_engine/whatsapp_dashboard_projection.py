"""Read an existing completed executive card into the private WhatsApp cache.

The trusted host supplies the exact completed job key and generation. This
adapter never requests a dashboard job, recomputes a report, scans orders,
changes dashboard settings, or reads customer-level records into the result.
"""
from datetime import datetime, timezone
import asyncio
import hashlib
import json
import re

if __package__:
    from .whatsapp_commercial_snapshot import RIYADH, SnapshotError, publish_latest_snapshot
else:
    from whatsapp_commercial_snapshot import RIYADH, SnapshotError, publish_latest_snapshot

KEY = re.compile(r"[a-f0-9]{64}\Z", re.ASCII)
GENERATION = re.compile(r"[a-f0-9]{32}\Z", re.ASCII)
JOBS = "mezan_demand_read_jobs_v1"
CACHE = "wa_commercial_summary_v1"
EXECUTIVE_PATH = "/api/dashboard-v2/cards/executive"
TOTAL_FIELDS = (
    "accounting_currency", "total_sales", "total_product_cost",
    "total_shipping_cost", "total_payment_fees", "total_ads_cost",
    "operating_expenses_total", "net_profit", "total_orders",
    "missing_product_cost_count", "incomplete_profit_orders_count",
    "no_products_orders_count", "sales_currency_conversion_complete",
    "financial_cohort_complete", "payment_fees_complete",
    "total_payment_fees_complete", "ads_spend_data_complete",
)


def _utc(value):
    if not isinstance(value, datetime):
        raise SnapshotError("invalid_saved_dashboard_time")
    # BSON UTC datetimes can be decoded naive by the existing Mongo client.
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _project(row, *, owner_id, day, key, generation):
    if (type(row) is not dict or row.get("_id") != key
            or row.get("generation") != generation or row.get("status") != "ready"
            or row.get("owner_id") != owner_id or row.get("actor_id") != owner_id
            or row.get("family") != "dashboard_card"
            or row.get("code_version") != "demand-read-v1" or row.get("paged") is not False):
        raise SnapshotError("saved_dashboard_scope_unverified")
    spec = row.get("spec")
    expected = {"from_date": day, "to_date": day}
    if (type(spec) is not dict or spec.get("family") != "dashboard_card"
            or spec.get("owner_id") != owner_id or spec.get("actor_id") != owner_id
            or spec.get("projection_version") != "dashboard-card-v1"
            or spec.get("resource") != "executive" or spec.get("currency") != "SAR"
            or spec.get("period") != [day, day] or spec.get("filters") != expected
            or spec.get("request") != {"path": EXECUTIVE_PATH, "method": "GET", "query": expected}):
        raise SnapshotError("saved_dashboard_scope_unverified")
    expected_key = hashlib.sha256(json.dumps(
        ["demand-read-v1", spec], sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")).hexdigest()
    if expected_key != key:
        raise SnapshotError("saved_dashboard_identity_unverified")
    report = row.get("header")
    if (type(report) is not dict or report.get("dashboard_source") != "mezan_v2"
            or report.get("source_only") is not True
            or report.get("accounting_write_reached") is not False
            or report.get("qoyod_write_reached") is not False
            or report.get("range") != expected
            or type(report.get("totals")) is not dict
            or report["totals"].get("accounting_currency") != "SAR"):
        raise SnapshotError("saved_dashboard_authority_unverified")
    return report


async def publish_saved_executive(db, *, owner_id, key, generation, now):
    """Import one exact completed owner-scoped card. No automatic refresh.

    This is a host-side adapter, not a public HTTP action. A caller must obtain
    the job identity from the existing trusted read-projection lifecycle.
    The stored generation is the snapshot revision, not an all-ledger revision.
    Missing, filtered, foreign or superseded jobs never overwrite the cache.
    """
    if (type(owner_id) is not str or not 1 <= len(owner_id) <= 200
            or type(key) is not str or KEY.fullmatch(key) is None
            or type(generation) is not str or GENERATION.fullmatch(generation) is None
            or not isinstance(now, datetime) or now.tzinfo is None):
        raise SnapshotError("invalid_saved_dashboard_request")
    current = _utc(now)
    day = current.astimezone(RIYADH).date().isoformat()
    projection = {k: 1 for k in (
        "_id", "owner_id", "actor_id", "family", "status", "spec",
        "generation", "generated_at", "paged", "code_version",
        "header.range", "header.dashboard_source", "header.source_only",
        "header.accounting_write_reached", "header.qoyod_write_reached",
    )}
    projection.update({"header.totals." + key: 1 for key in TOTAL_FIELDS})
    for field, columns in (
        ("shipping_breakdown", ("name", "total_cost", "orders_count")),
        ("payment_breakdown", ("key", "fee_amount", "orders_count")),
    ):
        projection.update({"header." + field + "." + name: 1 for name in columns})
    projection["header.ads_v2.spend_quality.known_subtotal_sar"] = 1
    row = await db[JOBS].find_one(
        {"_id": key, "owner_id": owner_id, "actor_id": owner_id,
         "family": "dashboard_card", "status": "ready", "generation": generation,
         "spec.resource": "executive"}, projection)
    if row is None:
        return "unavailable"
    report = _project(row, owner_id=owner_id, day=day, key=key, generation=generation)
    stamp = _utc(row.get("generated_at"))
    if stamp > current or stamp.astimezone(RIYADH).date().isoformat() != day:
        return "unavailable"
    # Existing source freshness is not guessed from the report generation time.
    return await publish_latest_snapshot(
        db[CACHE], report, owner_id=owner_id, day=day,
        source_revision=generation, source_as_of=stamp,
        coverage_verified=True, now=current, ads_source_as_of=None,
    )


async def publish_completed_executive(db, claim, *, enabled, owner_id, now):
    """Bounded optional consumer of a successfully published read generation.

    The demand supervisor supplies a previously authorized claim only after
    observing its ready result. Recheck the saved generation and exact scope.
    Failure is advisory: it cannot fail or requeue the original dashboard job.
    No scheduler, dashboard recalculation or refresh request is added.
    """
    if enabled is not True or type(owner_id) is not str or not owner_id:
        return "skipped"
    if type(claim) is not dict or not isinstance(now, datetime) or now.tzinfo is None:
        return "skipped"
    spec = claim.get("spec")
    day = now.astimezone(RIYADH).date().isoformat()
    if (type(spec) is not dict or claim.get("family") != "dashboard_card"
            or claim.get("owner_id") != owner_id or claim.get("actor_id") != owner_id
            or spec.get("owner_id") != owner_id or spec.get("actor_id") != owner_id
            or spec.get("resource") != "executive"
            or spec.get("filters") != {"from_date": day, "to_date": day}
            or spec.get("period") != [day, day]):
        return "skipped"
    try:
        return await asyncio.wait_for(publish_saved_executive(
            db, owner_id=owner_id, key=claim["_id"], generation=claim["generation"],
            now=now), timeout=1.5)
    except Exception:
        return "unavailable"
