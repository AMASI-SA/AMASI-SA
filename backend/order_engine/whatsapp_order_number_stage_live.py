"""Bounded current Salla status corroboration for a canonical Mezan order.

No order mutation, status guessing, customer disclosure, or artificial
fetched_at/updated_at values. The existing signed routes remain the authority
for authentication and sender scope. A stale cached status can be served only
when the fresh tenant-scoped provider observation agrees with that exact order.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timezone

from salla_integration.service import call_salla
from .customer_history import normalize_saudi_mobile
from .mapper import _parse_datetime
from .service import _provider_status_native
from .whatsapp_order_number_stage_projection import SCHEMA
from .whatsapp_stage_projection import ORDER_REF, SKEW, STAGES, StageNotVerified

LOG = logging.getLogger(__name__)
MAX_PROVIDER_SECONDS = 4.0
_PROVIDER_ID = re.compile(r"[1-9][0-9]{0,19}\Z", re.ASCII)


def _identifier(value):
    if type(value) is int and value > 0:
        value = str(value)
    if type(value) is not str or not _PROVIDER_ID.fullmatch(value):
        return None
    return value


def _reject(reason):
    # Fixed, non-PII reason codes only. Never log the order, phone, or payload.
    LOG.warning("whatsapp_stage_live_rejected reason=%s", reason)
    raise StageNotVerified("status_unavailable")


def make_live_stage_reader(db, fixed_owner_id, *, read_source=None, now_fn=None):
    if not isinstance(fixed_owner_id, str) or not fixed_owner_id:
        raise ValueError("live_stage_owner_required")
    read_source = read_source or call_salla
    now_fn = now_fn or (lambda: int(time.time()))

    async def read(dto, *, order_number, verified_sender=None):
        if (type(order_number) is not str or ORDER_REF.fullmatch(order_number) is None
                or getattr(dto, "order_number", None) != order_number):
            _reject("reference_mismatch")
        native = getattr(dto, "status_native", None)
        if type(native) is not str or native not in STAGES:
            _reject("unmapped_mezan_status")
        local_stage = STAGES[native]
        if verified_sender is not None:
            if (type(verified_sender) is not str
                    or normalize_saudi_mobile(verified_sender) != verified_sender
                    or normalize_saudi_mobile(getattr(getattr(dto, "customer", None), "mobile", None))
                    != verified_sender):
                _reject("local_buyer_mismatch")
        order_id = _identifier(getattr(dto, "order_id", None))
        # The canonical mapper may use the order reference when the provider's
        # internal ID is missing. Do not confuse those two identifiers.
        by_id = order_id is not None and order_id != order_number
        started = now_fn()
        try:
            if by_id:
                response = await asyncio.wait_for(
                    read_source(db, fixed_owner_id, "GET", "/orders/" + order_id,
                                params={"format": "light"}),
                    timeout=MAX_PROVIDER_SECONDS,
                )
            else:
                response = await asyncio.wait_for(
                    read_source(db, fixed_owner_id, "GET", "/orders",
                                params={"reference_id": order_number, "format": "light", "per_page": 10}),
                    timeout=MAX_PROVIDER_SECONDS,
                )
        except Exception:
            _reject("provider_unavailable")
        checked = now_fn()
        if (type(started) is not int or type(checked) is not int
                or not 0 <= checked - started <= MAX_PROVIDER_SECONDS + 1):
            _reject("invalid_observation_clock")
        if (type(response) is not dict or response.get("success") is not True
                or type(response.get("status")) is not int or response["status"] != 200):
            _reject("invalid_provider_response")
        data = response.get("data")
        if by_id:
            row = data
        else:
            # Reject fuzzy, duplicate or paged results rather than selecting
            # an arbitrary order from an incomplete reference query.
            pagination = response.get("pagination")
            if (type(data) is not list or len(data) != 1
                    or type(pagination) is not dict
                    or type(pagination.get("total")) is not int
                    or pagination["total"] != 1):
                _reject("reference_not_unique")
            row = data[0]
        if (type(row) is not dict
                or _identifier(row.get("reference_id")) != order_number
                or _identifier(row.get("id")) is None
                or (by_id and _identifier(row.get("id")) != order_id)):
            _reject("provider_identity_mismatch")
        status = _provider_status_native(row)
        if type(status) is not str or STAGES.get(status) != local_stage:
            _reject("source_status_conflict")
        if verified_sender is not None:
            customer = row.get("customer")
            if (type(customer) is not dict
                    or normalize_saudi_mobile(customer.get("mobile")) != verified_sender):
                _reject("provider_buyer_mismatch")

        # The timestamp is an actual source update, not the time of the query.
        # An unchanged older order is still current if the fresh provider read
        # corroborates its stage. Do not rewrite its historical update date.
        updated = _parse_datetime(row.get("updated_at"))
        if updated is None:
            updated = getattr(dto, "engine_updated_at", None)
        if (not isinstance(updated, datetime) or updated.tzinfo is None
                or updated.utcoffset() is None
                or updated.timestamp() > checked + SKEW):
            _reject("missing_or_future_update_time")
        stage, description = local_stage
        return {
            "schema": SCHEMA,
            "stage": stage,
            "stage_description_ar": description,
            "last_mezan_update_utc": updated.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "has_verified_tracking": False,
            "eta_verified": False,
            "order_changes_allowed": False,
        }

    return read
