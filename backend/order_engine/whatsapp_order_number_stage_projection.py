"""Owner-authorized minimal status by exact order number, without buyer data.

This projection is only for the separate signed by-number service route.
It does not authorize private order details, discovery, or order changes.
The existing buyer-verified projection remains unchanged.
"""
from datetime import datetime, timezone

from .whatsapp_stage_projection import (
    FINAL, MAX_FRESHNESS, ORDER_REF, SKEW, STAGES, StageNotVerified,
)

SCHEMA = "amasi_order_stage_by_number_v1"


def number_stage_fact(dto, *, order_number, source_checked_at, now):
    """Read only exact reference, canonical status and projection timestamp.

    Caller authenticates the dedicated service, fixes the merchant and checks
    source freshness. Customer properties are deliberately never accessed.
    """
    if (type(order_number) is not str or ORDER_REF.fullmatch(order_number) is None
            or type(now) is not int or type(source_checked_at) is not int
            or source_checked_at > now + SKEW
            or now - source_checked_at > MAX_FRESHNESS
            or dto is None or getattr(dto, "order_number", None) != order_number):
        raise StageNotVerified("status_unavailable")
    native = getattr(dto, "status_native", None)
    if type(native) is not str or native not in STAGES:
        raise StageNotVerified("status_unavailable")
    stage, description = STAGES[native]
    updated = getattr(dto, "engine_updated_at", None)
    if not isinstance(updated, datetime) or updated.tzinfo is None:
        raise StageNotVerified("status_unavailable")
    stamp = int(updated.astimezone(timezone.utc).timestamp())
    if stamp > now + SKEW or (stage not in FINAL and now - stamp > MAX_FRESHNESS):
        raise StageNotVerified("status_unavailable")
    return {
        "schema": SCHEMA,
        "stage": stage,
        "stage_description_ar": description,
        "last_mezan_update_utc": updated.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "has_verified_tracking": False,
        "eta_verified": False,
        "order_changes_allowed": False,
    }
