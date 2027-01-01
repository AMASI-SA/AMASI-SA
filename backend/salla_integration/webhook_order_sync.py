"""Persist verified Salla order/shipment webhooks without calling Salla API.

The webhook payload is the source of truth for order.created/order.updated. Shipment
webhooks only enrich shipment fields already present in the verified payload. This
module never calls Qoyod and never performs outbound Salla API requests.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Optional

from salla_binding_authority import verified_merchant_owner
from orders_db import upsert_order
from salla_shipping import (
    CURRENT_SHIPPING, accept_shipping, extract_shipping, outbound_shipment, shipping_root_fields,
)

from .sync import _salla_order_to_doc
from .store_scope import is_attribution_pilot_store


_EXPECTED_WEBHOOK_OWNER: ContextVar[Optional[str]] = ContextVar(
    "salla_expected_webhook_owner", default=None,
)


class WebhookOwnerChanged(RuntimeError):
    """A deferred event must not move to a newly bound merchant owner."""


@contextmanager
def verified_webhook_owner(user_id: Optional[str]):
    token = _EXPECTED_WEBHOOK_OWNER.set(user_id)
    try:
        yield
    finally:
        _EXPECTED_WEBHOOK_OWNER.reset(token)


def enforce_verified_webhook_owner(user_id: Optional[str]) -> Optional[str]:
    """Apply the worker's pinned tenant to every downstream owner resolver."""
    expected = _EXPECTED_WEBHOOK_OWNER.get()
    if expected is not None and user_id != expected:
        raise WebhookOwnerChanged("salla_webhook_owner_changed")
    return user_id


def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _first_text(*values: Any) -> Optional[str]:
    for value in values:
        text = _text(value)
        if text:
            return text
    return None


def _named_text(*values: Any) -> Optional[str]:
    """Return a human-readable name and never stringify an object or numeric ID."""
    for value in values:
        if isinstance(value, dict):
            candidate = _first_text(
                value.get("name"),
                value.get("name_ar"),
                value.get("title"),
                value.get("label"),
                value.get("display_name"),
            )
        else:
            candidate = _text(value)

        if not candidate:
            continue

        # A numeric-only value is an ID, not a city/district/street name.
        if candidate.replace(".", "", 1).isdigit():
            continue

        return candidate

    return None


def _merchant_values(merchant_id: Optional[str]) -> list[Any]:
    values: list[Any] = []
    text = _text(merchant_id)
    if not text:
        return values
    values.append(text)
    if text.isascii() and text.isdecimal() and len(text) <= 19:
        number = int(text)
        if str(number) == text and number <= 2**63 - 1:
            values.append(number)
    return values


async def _resolve_user_id(db: Any, merchant_id: Optional[str]) -> Optional[str]:
    owner = await verified_merchant_owner(db, _merchant_values(merchant_id))
    return enforce_verified_webhook_owner(owner)


def _event_data(event_body: dict[str, Any]) -> dict[str, Any]:
    return _dict(event_body.get("data"))


def _order_payload(event_body: dict[str, Any]) -> dict[str, Any]:
    data = _event_data(event_body)
    order = _dict(data.get("order"))
    if order:
        merged = dict(order)
        for key, value in data.items():
            if key != "order" and key not in merged:
                merged[key] = value
        return merged
    return data


def _order_reference(payload: dict[str, Any]) -> Optional[str]:
    order = _dict(payload.get("order"))
    return _first_text(
        payload.get("reference_id"),
        payload.get("order_number"),
        order.get("reference_id"),
        order.get("order_number"),
    )


def _first_shipment(payload: dict[str, Any]) -> dict[str, Any]:
    return outbound_shipment(payload, extract_shipping(payload))


def _address_score(address: dict[str, Any]) -> int:
    """Prefer the richest real shipping-address object, not a city-only object."""
    if not isinstance(address, dict) or not address:
        return 0

    score = 0
    weighted_keys = {
        "street": 8,
        "street_name": 8,
        "address_line": 8,
        "address_line1": 8,
        "description": 7,
        "short_address": 7,
        "district": 6,
        "neighborhood": 6,
        "block": 5,
        "building_number": 5,
        "building_no": 5,
        "postal_code": 4,
        "zip_code": 4,
        "additional_number": 3,
        "additional_no": 3,
        "city": 2,
        "country": 1,
        "latitude": 1,
        "longitude": 1,
    }

    for key, weight in weighted_keys.items():
        value = address.get(key)
        if value not in (None, "", [], {}):
            score += weight

    return score


def _walk_address_candidates(
    value: Any,
    *,
    path: str = "payload",
    depth: int = 0,
) -> list[tuple[int, str, dict[str, Any]]]:
    if depth > 10:
        return []

    results: list[tuple[int, str, dict[str, Any]]] = []

    if isinstance(value, dict):
        score = _address_score(value)
        if score:
            results.append((score, path, dict(value)))

        for key, child in value.items():
            child_path = f"{path}.{key}"
            results.extend(
                _walk_address_candidates(
                    child,
                    path=child_path,
                    depth=depth + 1,
                )
            )

    elif isinstance(value, list):
        for index, child in enumerate(value[:30]):
            results.extend(
                _walk_address_candidates(
                    child,
                    path=f"{path}[{index}]",
                    depth=depth + 1,
                )
            )

    return results


def _address_candidate_with_path(
    payload: dict[str, Any],
) -> tuple[dict[str, Any], Optional[str]]:
    """Use Salla's documented shipping-address precedence."""
    shipping = _dict(payload.get("shipping"))
    receiver = _dict(payload.get("receiver"))
    customer = _dict(payload.get("customer"))
    shipment = _first_shipment(payload)

    # Explicit deterministic precedence from Salla webhook models.
    preferred = [
        ("payload.shipments[0].ship_to", _dict(shipment.get("ship_to")), 1000),
        ("payload.shipping.address", _dict(shipping.get("address")), 900),
        ("payload.shipment.address", _dict(shipment.get("address")), 800),
        ("payload.shipping_address", _dict(payload.get("shipping_address")), 700),
        ("payload.address", _dict(payload.get("address")), 600),
        ("payload.receiver.address", _dict(receiver.get("address")), 500),
        ("payload.customer.address", _dict(customer.get("address")), 400),
    ]

    for source_path, candidate, _priority in preferred:
        if candidate and _address_score(candidate):
            return candidate, source_path

    # Unknown payload variants: choose the richest nested address.
    candidates = _walk_address_candidates(payload)
    if not candidates:
        return {}, None

    candidates.sort(key=lambda row: row[0], reverse=True)
    _, source_path, address = candidates[0]
    return address, source_path


def _address_candidate(payload: dict[str, Any]) -> dict[str, Any]:
    address, _ = _address_candidate_with_path(payload)
    return address


def _company_name(payload: dict[str, Any]) -> Optional[str]:
    return (extract_shipping(payload) or {}).get("company_name")


def _address_fields(payload: dict[str, Any]) -> dict[str, Any]:
    address, source_path = _address_candidate_with_path(payload)
    if not address:
        return {"shipping_address_found": False}

    city = _named_text(
        address.get("city"),
        address.get("city_name"),
        address.get("city_data"),
    )

    district = _named_text(
        address.get("district"),
        address.get("district_name"),
        address.get("neighborhood"),
        address.get("neighbourhood"),
        address.get("block"),
    )

    street = _named_text(
        address.get("street"),
        address.get("street_name"),
        address.get("street_number"),
    )

    national_address = _first_text(
        address.get("short_address"),
        address.get("national_address"),
        address.get("national_address_code"),
    )

    full_address = _first_text(
        address.get("shipping_address"),
        address.get("address_line"),
        address.get("address_line1"),
        address.get("formatted"),
        address.get("description"),
    )

    postal_code = _first_text(
        address.get("postal_code"),
        address.get("postcode"),
        address.get("zip_code"),
        address.get("zip"),
    )

    building_number = _first_text(
        address.get("building_number"),
        address.get("building_no"),
        address.get("building"),
        address.get("house_number"),
    )

    additional_number = _first_text(
        address.get("additional_number"),
        address.get("additional_no"),
        address.get("secondary_number"),
    )

    country = _named_text(
        address.get("country"),
        address.get("country_name"),
        address.get("country_data"),
    )

    geo = _dict(address.get("geo_coordinates"))
    coordinates = _dict(address.get("coordinates"))

    result = {
        "shipping_address": full_address,
        "shipping_address_raw": address,
        "shipping_address_source_path": source_path,
        "shipping_address_found": True,
        "shipping_address_keys": sorted(str(key) for key in address.keys()),
        "shipping_city": city,
        "customer_city": city,
        "shipping_district": district,
        "shipping_street": street,
        "shipping_national_address": national_address,
        "shipping_short_address": national_address,
        "shipping_postal_code": postal_code,
        "shipping_building_number": building_number,
        "shipping_additional_number": additional_number,
        "shipping_country": country,
        "shipping_latitude": (
            address.get("latitude")
            or address.get("lat")
            or geo.get("lat")
            or coordinates.get("lat")
        ),
        "shipping_longitude": (
            address.get("longitude")
            or address.get("lng")
            or geo.get("lng")
            or coordinates.get("lng")
        ),
    }

    return {
        key: value
        for key, value in result.items()
        if value not in (None, "", {})
    }


def _order_shipping_fields(payload: dict[str, Any]) -> dict[str, Any]:
    shipment = _first_shipment(payload)
    tracking = _dict(shipment.get("tracking"))
    fields: dict[str, Any] = {
        "shipping_company": _company_name(payload),
        "tracking_number": _first_text(
            shipment.get("tracking_number"),
            shipment.get("shipping_number"),
            shipment.get("awb"),
            tracking.get("number"),
        ),
        "tracking_url": _first_text(
            shipment.get("tracking_link"),
            shipment.get("tracking_url"),
            tracking.get("url"),
        ),
        "shipping_status": _first_text(shipment.get("status")),
        "shipment_status": _first_text(shipment.get("status")),
        "salla_shipment_id": _first_text(shipment.get("id"), shipment.get("shipment_id")),
    }
    fields.update(_address_fields(payload))
    observation = extract_shipping(payload)
    if observation:
        fields.update(shipping_root_fields(observation))
    return {key: value for key, value in fields.items() if value not in (None, "", {})}


async def sync_order_from_verified_webhook(
    db: Any,
    event_body: dict[str, Any],
) -> dict[str, Any]:
    event_name = _text(event_body.get("event")) or ""
    if event_name not in {
        "order.created",
        "order.updated",
        "order.payment.updated",
        "order.status.updated",
        "order.cancelled",
    }:
        return {"attempted": False, "reason": "not_order_snapshot_event"}

    merchant_id = _text(event_body.get("merchant"))
    if is_attribution_pilot_store(merchant_id):
        return {
            "attempted": True,
            "synced": False,
            "merchant_id": merchant_id,
            "reason": "attribution_pilot_store_orders_blocked",
        }
    user_id = await _resolve_user_id(db, merchant_id)
    if not user_id:
        return {
            "attempted": True,
            "synced": False,
            "reason": "connected_salla_owner_not_found",
        }

    payload = _order_payload(event_body)
    if not payload:
        return {"attempted": True, "synced": False, "reason": "missing_order_payload"}

    if event_name == "order.cancelled":
        payload = {**payload, "status": {"slug": "canceled", "name": "ملغي"}}
    try:
        doc = _salla_order_to_doc(payload)
        order_number = _text(doc.get("order_number")) or _order_reference(payload)
        if not order_number:
            return {
                "attempted": True,
                "synced": False,
                "reason": "missing_order_reference",
            }

        shipping_fields = _order_shipping_fields(payload)
        doc.update(shipping_fields)
        doc["order_number"] = order_number
        doc["salla_webhook_event"] = event_name
        doc["salla_webhook_received_at"] = datetime.now(timezone.utc)

        from fulfillment_v2_routes import persist_component_source_snapshot
        shipping_snapshot = extract_shipping(payload, event_name=event_name, event_time=event_body.get("created_at")) or {}
        if event_name == "order.status.updated":
            from operational_courier_transitions import WEBHOOK_PROOF, verified_webhook_transition
            proof = verified_webhook_transition(event_body, payload, shipping_snapshot, user_id)
            if proof:
                shipping_snapshot[WEBHOOK_PROOF] = proof
            from operational_courier_transitions import COMPLETED_PROOF
            from operational_order_completed_evidence import verified_completed_webhook
            completed = verified_completed_webhook(event_body, payload, shipping_snapshot, user_id)
            if completed:
                shipping_snapshot[COMPLETED_PROOF] = completed

        async def persist_snapshot(scoped):
            return await upsert_order(scoped, user_id, order_number, doc, source="salla_direct", raw=payload,
                                      shipping_snapshot=shipping_snapshot)
        from inventory_order_intake import current_webhook_receipt
        result = await persist_component_source_snapshot(
            db, user_id=user_id, order_number=order_number, payload=payload,
            persist=persist_snapshot, created_event=event_name == "order.created",
            allow_inventory_intake=True,
            inventory_received_at=current_webhook_receipt(),
        )
        if result.get("blocked"):
            return {"attempted": True, "synced": False, "order_number": order_number, **result}
        if event_name in {"order.created", "order.updated", "order.status.updated"} and not result.get("stale"):
            from operational_balance_automation import notify_courier_delivery
            await notify_courier_delivery(db, user_id, shipping_snapshot, payload.get("status"))
        if event_name == "order.updated":
            # Admit only a signed paid order within the fixed activation period.
            # This also runs on a redelivery after canonical persistence to recover
            # a failed enqueue; the inbox event digest makes that retry idempotent.
            from .payment_update_inbox import _prospective_enabled
            if _prospective_enabled():
                from operational_payment_prospective_capture_writer import eligible_order_update_notice
                if eligible_order_update_notice(payload, datetime.now(timezone.utc)):
                    from .payment_update_inbox import enqueue_verified_payment
                    with verified_webhook_owner(user_id):
                        if not await enqueue_verified_payment(db, event_body):
                            raise ValueError("operational_updated_payment_evidence_enqueue_failed")
        if event_name == "order.created":
            # Initial electronically paid orders can arrive already awaiting
            # review. The signed order.created event is a payment-evidence
            # discovery trigger; its fulfillment status is NEVER payment proof.
            # This queue is disabled by default and cannot post money.
            from operational_payment_salla_event_capture import enabled as payment_evidence_enabled
            if payment_evidence_enabled():
                from .payment_update_inbox import enqueue_verified_payment
                # Durable, idempotent enqueue for the source inbox. A failed
                # write must retry the verified event rather than silently
                # pretend the original payment proof was staged.
                with verified_webhook_owner(user_id):
                    payment_key = await enqueue_verified_payment(db, event_body)
                if not payment_key:
                    raise ValueError("operational_initial_payment_evidence_enqueue_failed")
        if result.get("stale"):
            # A later cancellation can arrive before its earlier delivery webhook.
            # Retain the observed transition without rolling back canonical status.
            if event_name == "order.status.updated":
                from operational_delivery_register import MARKER, first_observation
                target = _event_data(event_body)
                status = target.get("to_status") or target.get("new_status") or payload.get("status")
                marker = first_observation({**payload, "status": status}, shipping_snapshot)
                if marker:
                    await db.unified_orders.update_one(
                        {"user_id": user_id, "order_number": order_number,
                         "raw_by_source.salla_direct.id": payload["id"], MARKER: {"$exists": False}},
                        {"$set": {MARKER: marker}},
                    )
            stale = {"attempted": True, "synced": False, "reason": "stale_salla_snapshot",
                     "order_number": order_number, "no_salla_api_calls": True, "no_qoyod_calls": True}
            if event_name == "order.created":
                from .stale_creation_options import enrich_stale_creation_options
                stale["customer_options_enrichment"] = await enrich_stale_creation_options(
                    db, user_id=user_id, order_number=order_number, payload=payload,
                )
            return stale
        attribution_ledger = {
            "synced": False,
            "reason": "not_attempted",
        }
        try:
            from mezan_attribution_ledger_sync import (
                safe_sync_order_to_attribution_ledger,
            )

            attribution_ledger = await safe_sync_order_to_attribution_ledger(
                db,
                user_id=user_id,
                order=result.get("doc") or doc,
            )
        except Exception as exc:
            # Ledger attribution is analytics enrichment only. It must never
            # block authoritative Salla ingestion or fulfilment.
            attribution_ledger = {
                "synced": False,
                "reason": "ledger_bridge_unavailable",
                "error_type": type(exc).__name__,
            }
        first_party_attribution = {
            "linked": False,
            "reason": "linking_failed",
        }
        try:
            from first_party_attribution import link_order_attribution

            first_party_attribution = await link_order_attribution(
                db,
                user_id=user_id,
                order_number=order_number,
                order_payload=payload,
                order_doc=result.get("doc") or doc,
                store_id=merchant_id,
            )
        except Exception as exc:
            # Attribution is enrichment only. An analytics failure must never
            # block Salla's authoritative order ingestion or fulfilment.
            first_party_attribution["error_type"] = type(exc).__name__
        auto_fulfillment = {
            "attempted": True,
            "promoted": False,
            "reason": "evaluation_failed",
        }
        try:
            from fulfillment_v2_routes import auto_route_instant_order, component_provider_version
            from order_engine.repository import MongoOrderRepository
            from order_engine.service import get_order

            canonical_order = await get_order(
                MongoOrderRepository(db),
                user_id=user_id,
                order_number=order_number,
            )
            auto_fulfillment = await auto_route_instant_order(
                db,
                user_id=user_id,
                order=canonical_order,
                source_updated_at=component_provider_version(payload, created_event=event_name == "order.created"),
                source_revision=result.get("snapshot_revision"),
            )
            auto_fulfillment["attempted"] = True
        except Exception as exc:
            from fulfillment_v2_routes import record_component_intake_failure, component_provider_version
            await record_component_intake_failure(
                db, user_id=user_id, order_number=order_number,
                source_updated_at=component_provider_version(payload, created_event=event_name == "order.created"),
                source_revision=result.get("snapshot_revision"),
            )
            auto_fulfillment.update({"accepted": False, "retry_required": True,
                                     "error_code": "component_intake_retry_required"})
        return {
            "attempted": True,
            "synced": True,
            "order_number": order_number,
            "created": bool(result.get("created")),
            "updated": not bool(result.get("created")),
            "address_from_order_webhook": bool(_address_candidate(payload)),
            "shipping_company_from_order_webhook": bool(shipping_fields.get("shipping_company")),
            "tracking_from_order_webhook": bool(shipping_fields.get("tracking_number")),
            "auto_fulfillment": auto_fulfillment,
            "first_party_attribution": first_party_attribution,
            "attribution_ledger": attribution_ledger,
            "no_salla_api_calls": True,
            "no_qoyod_calls": True,
        }
    except Exception as exc:
        return {
            "attempted": True,
            "synced": False,
            "reason": "order_webhook_persist_failed",
            "error_type": type(exc).__name__,
            "no_salla_api_calls": True,
            "no_qoyod_calls": True,
        }


def _shipment_payload(event_body: dict[str, Any]) -> dict[str, Any]:
    data = _event_data(event_body)
    shipment = _dict(data.get("shipment"))
    if shipment:
        merged = dict(shipment)
        for key, value in data.items():
            if key != "shipment" and key not in merged:
                merged[key] = value
        return merged
    return data


async def sync_shipment_payload_from_verified_webhook(
    db: Any,
    event_body: dict[str, Any],
) -> dict[str, Any]:
    event_name = _text(event_body.get("event")) or ""
    if "shipment" not in event_name:
        return {"attempted": False, "reason": "not_shipment_event"}

    merchant_id = _text(event_body.get("merchant"))
    if is_attribution_pilot_store(merchant_id):
        return {
            "attempted": True,
            "synced": False,
            "merchant_id": merchant_id,
            "reason": "attribution_pilot_store_shipments_blocked",
            "no_salla_api_calls": True,
            "no_qoyod_calls": True,
        }
    user_id = await _resolve_user_id(db, merchant_id)
    if not user_id:
        return {
            "attempted": True,
            "synced": False,
            "reason": "connected_salla_owner_not_found",
            "no_salla_api_calls": True,
        }

    payload = _shipment_payload(event_body)
    order = _dict(payload.get("order"))
    order_number = _first_text(
        payload.get("order_reference_id"),
        payload.get("reference_id"),
        order.get("reference_id"),
        order.get("order_number"),
    )
    order_id = _first_text(payload.get("order_id"), order.get("id"))
    shipment_id = _first_text(
        payload.get("shipment_id"),
        payload.get("id"),
        event_body.get("shipment_id"),
    )

    is_return = "return" in event_name.casefold() or str(payload.get("type") or "").casefold() in {"return", "return_shipment", "reverse"}
    if is_return:
        return {"attempted": True, "synced": False, "order_modified": False,
                "reason": "return_shipment_kept_separate", "shipment_id": shipment_id,
                "no_salla_api_calls": True, "no_qoyod_calls": True}
    if not order_number and not order_id:
        return {"attempted": True, "synced": False, "reason": "missing_order_reference_in_webhook",
                "no_salla_api_calls": True, "no_qoyod_calls": True}

    observation = extract_shipping(payload, event_name=event_name, event_time=event_body.get("created_at"))
    from operational_atomic import operational_owner

    async def persist(scoped):
        current = None
        if order_number:
            current = await scoped.unified_orders.find_one({"user_id": user_id, "order_number": order_number})
        if current is None and order_id:
            values = [order_id]
            if order_id.isdigit():
                values.append(int(order_id))
            matches = await scoped.unified_orders.find({"user_id": user_id, "$or": [
                {field: {"$in": values}} for field in ("order_id", "salla_order_id", "raw_by_source.salla_direct.id")
            ]}).limit(2).to_list(length=2)
            if len(matches) > 1:
                return {"attempted": True, "synced": False, "order_modified": False,
                        "reason": "shipment_order_identity_ambiguous", "shipment_id": shipment_id,
                        "no_salla_api_calls": True, "no_qoyod_calls": True}
            current = matches[0] if matches else None
        base = {"attempted": True, "shipment_id": shipment_id,
                "order_reference_id": order_number, "order_id": order_id,
                "no_salla_api_calls": True, "no_qoyod_calls": True}
        if not current:
            return {**base, "synced": False, "reason": "order_not_found", "order_modified": False}
        raw_order = _dict(_dict(current.get("raw_by_source")).get("salla_direct"))
        current_id = _first_text(current.get("order_id"), current.get("salla_order_id"), raw_order.get("id"))
        if (order_number and str(current.get("order_number")) != order_number
                or order_id and current_id and current_id != order_id):
            return {**base, "synced": False, "reason": "shipment_order_identity_conflict", "order_modified": False}
        accepted = accept_shipping(current, observation)
        if not accepted:
            return {**base, "synced": False, "order_matched": True, "order_modified": False,
                    "reason": "shipping_snapshot_not_current"}
        fields = shipping_root_fields(accepted)
        if current.get(CURRENT_SHIPPING) == accepted and all(current.get(key) == value for key, value in fields.items()):
            return {**base, "synced": True, "order_matched": True, "order_modified": False,
                    "reason": "shipping_snapshot_already_current"}
        now = datetime.now(timezone.utc)
        fields.update({CURRENT_SHIPPING: accepted, "salla_shipment_webhook_snapshot": payload,
                       "salla_shipment_webhook_event": event_name, "salla_shipment_updated_at": now,
                       "updated_at": now})
        fields.update({f"field_sources.{key}": "salla_direct" for key in shipping_root_fields(accepted)})
        if observation and observation.get("company_name"):
            fields.update(_address_fields(payload))
        selector = {"user_id": user_id, "order_number": current["order_number"],
                    CURRENT_SHIPPING: current[CURRENT_SHIPPING] if CURRENT_SHIPPING in current else {"$exists": False}}
        result = await scoped.unified_orders.update_one(selector, {"$set": fields})
        if not result.matched_count:
            raise RuntimeError("salla_shipping_concurrent_update_retry_required")
        return {**base, "synced": True, "order_matched": True, "order_modified": bool(result.modified_count),
                "reason": "synced_from_webhook", "shipping_company_from_webhook": bool(accepted.get("company_name")),
                "address_from_webhook": bool(_address_candidate(payload))}

    receipt = await operational_owner(db, user_id, persist)
    if receipt.get("order_modified") and observation:
        from operational_balance_automation import notify_courier_delivery
        await notify_courier_delivery(db, user_id, observation, observation.get("status"))
    return receipt
