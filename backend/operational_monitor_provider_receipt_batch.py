"""Owner-scoped, bounded and dormant intake for receipt monitoring candidates.

An explicit caller may inspect a *slice* of recorded provider receipts using the
existing independently verified one-receipt readback. No route, scheduler,
publisher, refresh or journal writer is connected to this module. A slice may
never replace an existing full-category monitoring generation by itself.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os

from operational_monitor_provider_receipt_findings import (
    _id, project_one_provider_receipt,
)

FLAG = "MEZAN_MONITOR_PROVIDER_RECEIPT_BATCH_ENABLED"
RECEIPT_FLAG = "MEZAN_MONITOR_PROVIDER_RECEIPT_READ_ENABLED"
MAX_RECEIPTS = 25


def _unknown(reason, *, enabled):
    return {
        "enabled": enabled, "category": "settlements", "coverage": "unavailable",
        "status": "source_unavailable", "reason_code": reason,
        "count": None, "observed_count": None, "inspected_receipts": None,
        "findings": [], "source_reads_performed": False,
        "source_full_inventory_verified": False,
        "financial_posting_performed": False,
        "eligible_for_independent_category_publication": False,
    }


def project_receipt_sample(*, owner_id, readings):
    """Combine independently authenticated one-receipt observations.

    Never report a merchant-wide total or replace unrelated settlement,
    returned-payment or advertising monitoring findings. Duplicate or malformed
    IDs are errors, not rows that can be quietly discarded.
    """
    if (not _id(owner_id) or not isinstance(readings, (list, tuple))
            or len(readings) > MAX_RECEIPTS):
        raise ValueError("provider receipt sample owner/bounds invalid")
    seen, findings = set(), []
    for item in readings:
        if (not isinstance(item, dict) or not _id(item.get("receipt_id"))
                or item["receipt_id"] in seen
                or not isinstance(item.get("readback"), dict)):
            raise ValueError("provider receipt sample identity invalid")
        seen.add(item["receipt_id"])
        result = item["readback"]
        if (result.get("enabled") is not True
                or result.get("financial_posting_performed") is not False
                or result.get("count") is not None
                or result.get("coverage") != "partial"):
            raise ValueError("unverified provider receipt readback")
        converted = project_one_provider_receipt(
            owner_id=owner_id, receipt_id=item["receipt_id"], readback=result,
        )
        if converted["coverage"] != "partial":
            raise ValueError("unavailable provider receipt within checked sample")
        findings.extend(converted["findings"])
    if len(findings) > MAX_RECEIPTS:
        raise ValueError("provider receipt sample output over bound")
    return {
        "enabled": True, "category": "settlements", "coverage": "partial",
        "count": None, "observed_count": len(findings),
        "inspected_receipts": len(readings), "findings": findings,
        "status": "sampled", "source_reads_performed": False,
        "source_full_inventory_verified": False,
        "financial_posting_performed": False,
        "eligible_for_independent_category_publication": False,
    }


async def _inspect_owner_receipt_readbacks(
    db, *, owner_id, bound_owner_id, authorize_owner,
):
    """One explicit, authenticated, read-only and default-off sample.

    Authorization and the sorted receipt ID set must still match on the second
    pass; a changing inventory is unavailable, never a certified empty source.
    This probe does not publish, even when the sample contains fewer than 25.
    """
    if os.environ.get(FLAG) != "1" or os.environ.get(RECEIPT_FLAG) != "1":
        return _unknown("receipt_sample_disabled", enabled=False)
    if (not _id(owner_id) or bound_owner_id != owner_id
            or not callable(authorize_owner)):
        raise ValueError("provider receipt sample owner scope invalid")

    from operational_monitor_provider_receipt_common import _authorized
    from operational_monitor_provider_receipt import read_one_provider_receipt
    from pymongo.errors import PyMongoError

    if await authorize_owner() != owner_id:
        raise PermissionError("provider receipt sample authorization invalid")
    await _authorized(db, owner_id, journal=True)

    async def ids():
        records = await db.mz2_bank_receipts.find(
            {"user_id": owner_id}, {"_id": 0, "id": 1}, max_time_ms=1500,
        ).sort("id", 1).limit(MAX_RECEIPTS + 1).to_list(MAX_RECEIPTS + 1)
        values = [row.get("id") for row in records]
        if (len(values) > MAX_RECEIPTS or any(not _id(value) for value in values)
                or len(set(values)) != len(values)):
            return None
        return values

    try:
        first = await ids()
        if first is None:
            return _unknown("receipt_sample_inventory_unverified", enabled=True)
        readings = []
        for ident in first:
            result = await read_one_provider_receipt(
                db, owner_id=owner_id, bound_owner_id=bound_owner_id,
                authorize_owner=authorize_owner, receipt_id=ident,
            )
            readings.append({"receipt_id": ident, "readback": result})
        second = await ids()
        if first != second:
            return _unknown("receipt_sample_inventory_changed", enabled=True)
        if await authorize_owner() != owner_id:
            raise PermissionError("provider receipt sample owner changed")
        await _authorized(db, owner_id, journal=True)
        sample = project_receipt_sample(owner_id=owner_id, readings=readings)
    except (PyMongoError, ValueError, KeyError, TypeError):
        return _unknown("receipt_sample_evidence_unavailable", enabled=True)
    return {
        **sample, "source_reads_performed": True,
        "sample_identity_digest": sha256(json.dumps(
            [owner_id, first], ensure_ascii=False, separators=(",", ":"),
        ).encode()).hexdigest(),
        # Internal-only input to candidate merge, never returned by the
        # public one-batch reader or mounted on a route.
        "_verified_readings": readings,
    }



async def inspect_provider_receipt_sample(
    db, *, owner_id, bound_owner_id, authorize_owner,
):
    """Public read-only summary omits private per-voucher evidence details."""
    result = await _inspect_owner_receipt_readbacks(
        db, owner_id=owner_id, bound_owner_id=bound_owner_id,
        authorize_owner=authorize_owner,
    )
    return {key: value for key, value in result.items()
            if key != "_verified_readings"}
