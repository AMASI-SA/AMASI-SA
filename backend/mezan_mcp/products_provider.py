"""Bounded native Salla option, variant and offer operations for the MCP bridge.

The proposal coordinator owns persistence, idempotency and execution fences.
``execute`` performs one requested mutation; it never retries uncertain writes.
Its returned provider ID must be persisted before calling ``readback``. Missing
IDs after create remain unknown and cannot be rediscovered by matching a name.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any

from fastapi import HTTPException

from salla_integration.service import SallaError, call_salla
from .products_provider_contract import validate_operation

PRODUCTS = "mezan_products_v2"
MAX_VARIANT_PAGES = 20
MAX_RESPONSE_ITEMS = 2000


def fail(code: str, status: int = 409):
    raise HTTPException(status, {"code": "products_mcp_" + code})


def _owner(user):
    if (not isinstance(user, dict) or user.get("role") != "owner"
            or not isinstance(user.get("id"), str) or not user["id"]
            or user.get("disabled") is True or user.get("is_active") is False
            or user.get("deleted_at")):
        fail("owner_required", 403)
    return user["id"]


async def _scope(db, owner_id, *, offers=False, write=True):
    resource = "specialoffers" if offers else "products"
    scope = resource + (".read_write" if write else ".read")
    row = await db.salla_integrations.find_one({"user_id": owner_id}, {"_id": 0, "status": 1, "scope": 1})
    value = (row or {}).get("scope")
    scopes = set(value.split()) if isinstance(value, str) else set(value) if isinstance(value, list) and all(isinstance(v, str) for v in value) else set()
    accepted = {scope} if write else {scope, resource + ".read_write"}
    if not row or row.get("status") != "connected" or not scopes.intersection(accepted):
        raise HTTPException(403, {"code": "products_mcp_provider_scope_required", "required_scope": scope})


def _id(value):
    text = str(value) if type(value) in (str, int) else ""
    return text if re.fullmatch(r"[1-9][0-9]{0,29}", text) else None


def _number(value):
    if isinstance(value, dict):
        value = value.get("amount", value.get("value"))
    if type(value) not in (str, int, float):
        return None
    try:
        result = float(value)
    except (ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _data(response):
    if not isinstance(response, dict) or response.get("success") is False:
        fail("provider_response_invalid", 502)
    row = response.get("data", response)
    if not isinstance(row, dict):
        fail("provider_response_invalid", 502)
    return row


def _bounded(rows):
    if not isinstance(rows, list) or len(rows) > MAX_RESPONSE_ITEMS:
        fail("provider_response_limit", 422)
    return rows


def _option(row):
    result = {key: row[key] for key in ("name", "type", "required", "display_type", "visibility", "visibility_condition_type") if key in row}
    result["id"] = _id(row.get("id"))
    for key in ("visibility_condition_option", "visibility_condition_value"):
        if row.get(key) is not None:
            result[key] = _id(row.get(key))
    if "values" in row:
        result["values"] = []
        for item in _bounded(row["values"]):
            if not isinstance(item, dict):
                fail("provider_response_invalid", 502)
            value = {key: item[key] for key in ("name", "display_value", "is_default") if key in item}
            if item.get("id") is not None:
                value["id"] = _id(item["id"])
            if "price" in item:
                value["price"] = _number(item["price"])
            result["values"].append(value)
    return result


def _variant(row):
    result = {key: row[key] for key in ("sku", "barcode", "mpn", "gtin", "weight_type") if key in row}
    result["id"] = _id(row.get("id"))
    for key in ("price", "regular_price", "sale_price", "weight"):
        if key in row:
            result[key] = _number(row[key])
    if "related_option_values" in row:
        result["related_option_values"] = [_id(value) for value in _bounded(row["related_option_values"])]
    return result


def _offer(row):
    result = {key: row[key] for key in ("name", "message", "offer_type", "status", "applied_channel", "applied_to") if key in row}
    result["id"] = _id(row.get("id"))
    for key in ("start_date", "expiry_date"):
        if key in row and isinstance(row[key], str):
            result[key] = row[key][:10]
    if "min_purchase_amount" in row:
        result["min_purchase_amount"] = _number(row["min_purchase_amount"])
    for side in ("buy", "get"):
        value = row.get(side)
        if not isinstance(value, dict):
            continue
        clean = {key: value[key] for key in ("type", "discount_type") if key in value}
        for key in ("quantity", "discount_amount"):
            if key in value:
                clean[key] = _number(value[key])
        if "products" in value:
            clean["products"] = [_id(product.get("id") if isinstance(product, dict) else product) for product in _bounded(value["products"])]
        if side == "buy" and "min_amount" in value and "min_purchase_amount" not in result:
            result["min_purchase_amount"] = _number(value["min_amount"])
        result[side] = clean
    return result


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


async def _read(db, owner_id, path, *, missing_ok=False):
    try:
        response = await call_salla(db, owner_id, "GET", path)
    except SallaError as exc:
        if missing_ok and exc.status_code == 404:
            return None
        fail("provider_read_failed", 503)
    return _data(response)


async def _parent(db, owner_id, product_id):
    row = await db[PRODUCTS].find_one({"user_id": owner_id, "archived": {"$ne": True},
                                     "$or": [{"id": product_id}, {"mezan_product_id": product_id}, {"salla_product_id": product_id}]},
                                    {"_id": 0, "salla_product_id": 1})
    salla_id = _id((row or {}).get("salla_product_id"))
    if not salla_id:
        fail("product_not_found", 404)
    remote = await _read(db, owner_id, "/products/" + salla_id)
    if _id(remote.get("id")) != salla_id:
        fail("provider_product_mismatch", 403)
    return salla_id, remote


async def _variant_member(db, owner_id, parent_id, parent, variant_id):
    for key in ("skus", "variants"):
        if key in parent:
            if any(isinstance(row, dict) and _id(row.get("id")) == variant_id for row in _bounded(parent[key])):
                return
    # Some product-detail responses omit variant pages. Prove parent membership
    # with the provider's product-scoped list, never a global variant ID alone.
    for page in range(1, MAX_VARIANT_PAGES + 1):
        try:
            response = await call_salla(db, owner_id, "GET", f"/products/{parent_id}/variants", params={"page": page, "per_page": 60})
        except SallaError:
            fail("provider_read_failed", 503)
        if not isinstance(response, dict) or response.get("success") is False:
            fail("provider_response_invalid", 502)
        rows = _bounded(response.get("data"))
        if any(isinstance(row, dict) and _id(row.get("id")) == variant_id for row in rows):
            return
        pagination = response.get("pagination") or {}
        total = pagination.get("totalPages", pagination.get("total_pages"))
        if type(total) is int and total <= page:
            break
        if not rows:
            break
    fail("provider_variant_not_in_product", 403)


def _option_member(parent, option_id):
    rows = _bounded(parent.get("options", []))
    for row in rows:
        if isinstance(row, dict) and _id(row.get("id")) == option_id:
            return row
    fail("provider_option_not_in_product", 403)


def _condition_member(parent, changes, option_id=None):
    condition = changes.get("visibility_condition_option")
    if condition is None:
        return
    if condition == option_id:
        fail("provider_option_condition_invalid", 422)
    option = _option_member(parent, condition)
    if not any(isinstance(row, dict) and _id(row.get("id")) == changes["visibility_condition_value"] for row in _bounded(option.get("values", []))):
        fail("provider_option_value_not_in_product", 403)


def _display_members(parent, changes, existing=None):
    display_type = changes.get("display_type", (existing or {}).get("display_type", "text"))
    if "values" not in changes:
        if "display_type" in changes and display_type in {"image", "color"}:
            fail("provider_option_display_values_required", 422)
        return
    images = {_id(image.get("id")) for image in _bounded(parent.get("images", [])) if isinstance(image, dict)}
    for value in changes["values"]:
        display = value.get("display_value")
        if display_type == "image" and (_id(display) is None or _id(display) not in images):
            fail("provider_option_image_not_in_product", 403)
        if display_type == "color" and (not isinstance(display, str) or not re.fullmatch(r"#(?:[A-Fa-f0-9]{3}|[A-Fa-f0-9]{6})", display)):
            fail("provider_option_color_required", 422)


async def prepare(db, owner_user, body):
    """Validate a typed operation and read its exact current resource state."""
    owner_id = _owner(owner_user)
    operation = validate_operation(body)
    kind = operation["kind"]
    offers = kind.startswith("offer_")
    await _scope(db, owner_id, offers=offers)
    before: dict[str, Any] = {}
    parent_id = None
    if not offers:
        parent_id, parent = await _parent(db, owner_id, operation["product_id"])
        operation["product_id"] = parent_id
        if kind == "variant_update":
            await _variant_member(db, owner_id, parent_id, parent, operation["variant_id"])
            remote = await _read(db, owner_id, "/products/variants/" + operation["variant_id"])
            if _id(remote.get("id")) != operation["variant_id"]:
                fail("provider_variant_mismatch", 403)
            before = _variant(remote)
            changes = operation["changes"]
            price = changes.get("price", before.get("regular_price") or before.get("price"))
            sale = changes.get("sale_price", before.get("sale_price"))
            if sale not in (None, 0) and (price is None or sale >= price):
                fail("provider_variant_sale_price_invalid", 422)
            if "weight" in changes and before.get("weight_type") not in (None, "kg"):
                fail("provider_variant_weight_unit_unsupported", 422)
        else:
            existing = None
            if kind != "option_create":
                existing = _option_member(parent, operation["option_id"])
            changes = operation.get("option", operation.get("changes", {}))
            _condition_member(parent, changes, operation.get("option_id"))
            _display_members(parent, changes, existing)
            if parent.get("type", parent.get("product_type")) == "product" and any("price" in value for value in changes.get("values", [])):
                fail("provider_physical_option_price_requires_variant", 422)
            before = {"product_id": parent_id, "product_type": parent.get("type", parent.get("product_type")),
                      "options": [_option(row) for row in _bounded(parent.get("options", [])) if isinstance(row, dict)]}
    else:
        if kind != "offer_create":
            row = await _read(db, owner_id, "/specialoffers/" + operation["offer_id"])
            if _id(row.get("id")) != operation["offer_id"]:
                fail("provider_offer_mismatch", 403)
            before = _offer(row)
        if "offer" in operation:
            offer = operation["offer"]
            products = sorted(set(offer["buy"]["products"] + offer["get"]["products"]))
            product_states = []
            for product_id in products:
                resolved, remote = await _parent(db, owner_id, str(product_id))
                product_states.append({"id": resolved, "status": remote.get("status"),
                                       "price": _number(remote.get("regular_price", remote.get("price")))})
            before = {"offer": before, "products": product_states}
    resource_key = f"product:{parent_id}" if parent_id else "offer:" + operation.get("offer_id", "create")
    return {"schema_version": 1, "resource_key": resource_key, "parent_product_id": parent_id,
            "operation": operation, "planned": operation, "before": before,
            "before_fingerprint": _fingerprint(before),
            "effects": {"replaces_option_values": kind == "option_update" and "values" in operation["changes"],
                        "removes_option_and_variants": kind == "option_delete", "inventory_write": False}}


def _mutation(operation):
    kind = operation["kind"]
    if kind == "option_create":
        return "POST", f"/products/{operation['product_id']}/options", operation["option"], None
    if kind == "option_update":
        return "PUT", "/products/options/" + operation["option_id"], operation["changes"], operation["option_id"]
    if kind == "option_delete":
        return "DELETE", "/products/options/" + operation["option_id"], None, operation["option_id"]
    if kind == "variant_update":
        return "PUT", "/products/variants/" + operation["variant_id"], operation["changes"], operation["variant_id"]
    if kind == "offer_create":
        return "POST", "/specialoffers", operation["offer"], None
    if kind == "offer_update":
        return "PUT", "/specialoffers/" + operation["offer_id"], operation["offer"], operation["offer_id"]
    if kind == "offer_status":
        return "PUT", "/specialoffers/" + operation["offer_id"] + "/status", {"status": operation["status"]}, operation["offer_id"]
    fail("provider_operation_invalid", 422)


async def execute(db, owner_user, plan):
    """One mutation after scope, parent ownership and stale-state validation."""
    owner_id = _owner(owner_user)
    if not isinstance(plan, dict) or plan.get("schema_version") != 1:
        fail("provider_plan_invalid", 422)
    fresh = await prepare(db, owner_user, plan["operation"])
    if (fresh["before_fingerprint"] != plan.get("before_fingerprint")
            or fresh["operation"] != plan["operation"]
            or fresh["resource_key"] != plan.get("resource_key")):
        fail("provider_state_changed")
    method, path, payload, provider_id = _mutation(fresh["operation"])
    # call_salla may refresh credentials after an explicit 401. This adapter
    # never retries timeouts, 429s, 5xx responses or ambiguous provider outcomes.
    response = await call_salla(db, owner_id, method, path, **({"json": payload} if payload is not None else {}))
    if not isinstance(response, dict) or response.get("success") is False:
        fail("provider_mutation_outcome_unknown", 503)
    row = response.get("data")
    returned_id = _id(row.get("id")) if isinstance(row, dict) else None
    if provider_id is None:
        provider_id = returned_id
        if provider_id is None:
            fail("provider_create_outcome_unknown", 503)
    elif returned_id is not None and returned_id != provider_id:
        fail("provider_mutation_outcome_unknown", 503)
    return {"provider_id": provider_id, "mutation_acknowledged": True}


def _matches(expected, actual):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(key in actual and _matches(value, actual[key]) for key, value in expected.items())
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(expected) != len(actual):
            return False
        return all(_matches(left, right) for left, right in zip(expected, actual))
    if type(expected) in (int, float):
        parsed = _number(actual)
        return parsed is not None and abs(float(expected) - parsed) <= 0.0001
    return expected == actual


async def readback(db, owner_user, plan, execution_result=None):
    """Read only the known target. Never recreate or find a create by name."""
    owner_id = _owner(owner_user)
    operation = validate_operation(plan["operation"])
    kind = operation["kind"]
    provider_id = _id((execution_result or {}).get("provider_id"))
    if not provider_id:
        provider_id = operation.get("option_id", operation.get("variant_id", operation.get("offer_id")))
    if not provider_id:
        return {"verified": False, "mismatches": [], "status": "unknown", "provider_id": None}
    await _scope(db, owner_id, offers=kind.startswith("offer_"), write=False)
    if kind.startswith("option_"):
        parent_id, parent = await _parent(db, owner_id, operation["product_id"])
        if kind == "option_delete":
            # The standalone Salla detail can still return a removed option.
            # For an acknowledged delete, the verified parent is authoritative
            # about membership. For an uncertain write, also require a 404.
            option_ids = [_id(item.get("id")) if isinstance(item, dict) else None
                          for item in _bounded(parent.get("options"))]
            if None in option_ids:
                fail("provider_response_invalid", 502)
            acknowledged = (execution_result or {}).get("mutation_acknowledged") is True
            done = provider_id not in option_ids and (
                acknowledged or await _read(db, owner_id, "/products/options/" + provider_id, missing_ok=True) is None
            )
            return {"verified": done, "mismatches": [] if done else ["option_still_present"],
                    "provider_id": provider_id, "resource": {"id": provider_id, "deleted": done}}
        row = await _read(db, owner_id, "/products/options/" + provider_id, missing_ok=True)
        if row is None or _id(row.get("id")) != provider_id:
            return {"verified": False, "mismatches": ["option_missing"], "provider_id": provider_id}
        _option_member(parent, provider_id)
        result = _option(row)
        expected = operation.get("option", operation.get("changes"))
        # Newly assigned value IDs are provider output, not requested state.
        expected = json.loads(json.dumps(expected))
        for value in expected.get("values", []):
            if value.get("is_default") is False and not any("is_default" in item for item in result.get("values", [])):
                value.pop("is_default", None)
    elif kind == "variant_update":
        parent_id, parent = await _parent(db, owner_id, operation["product_id"])
        await _variant_member(db, owner_id, parent_id, parent, provider_id)
        row = await _read(db, owner_id, "/products/variants/" + provider_id)
        if _id(row.get("id")) != provider_id:
            fail("provider_variant_mismatch", 403)
        result = _variant(row)
        expected = operation["changes"]
    else:
        row = await _read(db, owner_id, "/specialoffers/" + provider_id)
        if _id(row.get("id")) != provider_id:
            fail("provider_offer_mismatch", 403)
        result = _offer(row)
        expected = {"status": operation["status"]} if kind == "offer_status" else operation["offer"]
        expected = json.loads(json.dumps(expected))
        for side in ("buy", "get"):
            if side in expected:
                expected[side]["products"] = [str(value) for value in expected[side]["products"]]
    mismatches = [key for key, value in expected.items() if key not in result or not _matches(value, result[key])]
    return {"verified": not mismatches, "mismatches": mismatches, "provider_id": provider_id, "resource": result}
