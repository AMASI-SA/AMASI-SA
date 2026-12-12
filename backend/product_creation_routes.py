"""Governed product creation from Mezan OS to Salla.

This workflow is deliberately one-way and creation-only:

Mezan draft -> preview -> human approval -> explicit publish -> verification.

It never imports or edits catalog products. Option references are finalized
only for the product created by this workflow; Salla bulk import is not used.
"""
from __future__ import annotations

import re
import math
import hashlib
import hmac
import json
import uuid
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
from typing import Any, Callable, Literal
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pymongo import ASCENDING, DESCENDING, ReturnDocument

from ai_store_access_control import effective_permissions
from ai_store_access_contract import find_role_assignment
from product_fulfillment_rules import (
    DEFAULT_LOW_STOCK_THRESHOLD,
    FROZEN_FULFILLMENT_TYPE,
    FROZEN_INVENTORY_POLICY,
    FULFILLMENT_TYPES,
    INVENTORY_POLICIES,
    PRODUCT_OPERATION_CHOICES_FROZEN,
    PRODUCT_OPERATION_PROFILES,
    STOCKOUT_POLICY_CLOSE,
    inventory_policy_details,
    inventory_policy_for_fulfillment,
    normalize_low_stock_threshold,
    normalize_inventory_policy,
    normalize_stockout_policy,
    normalize_fulfillment_type,
)
from product_fulfillment_routes import ensure_product_fulfillment_indexes
from product_v2_routes import (
    PRODUCTS,
    _text,
    ensure_product_v2_indexes,
    normalize_salla_product,
)
from salla_integration.service import SallaError, call_salla
from product_sale_schedule import normalize_product_prices


DRAFTS = "mezan_product_creation_drafts_v2"
EVENTS = "mezan_product_creation_events_v2"
PUBLISH_CONFIRMATION = "إنشاء المنتج في سلة"
REQUIRED_SALLA_SCOPE = "products.read_write"
EDITABLE_STATUSES = {"draft", "approved"}
ALLOWED_PRODUCT_TYPES = {"product", "service"}
CREATION_METADATA_FIELDS = {
    "short_description", "barcode", "sale_price", "sale_starts_at",
    "sale_ends_at", "seo", "visibility",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _serialize(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not row:
        return row
    result = dict(row)
    result.pop("_id", None)
    for key, value in list(result.items()):
        if hasattr(value, "isoformat"):
            result[key] = value.isoformat()
    return result


def _normalized_sku(value: Any) -> str:
    return _text(value).upper()


def _safe_sku(value: Any) -> str:
    sku = _normalized_sku(value)
    if not sku:
        raise ValueError("sku_required")
    if len(sku) > 100:
        raise ValueError("sku_too_long")
    if not re.fullmatch(r"[A-Z0-9._\-/]+", sku):
        raise ValueError("sku_invalid_characters")
    return sku


class ProductCreationCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    option_index: int = Field(ge=0, le=19)
    operator: Literal["=", "!="] = "="
    value: str = Field(min_length=1, max_length=100)


class ProductCreationOption(BaseModel):
    """Provider-independent customer fields supported by this release."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    type: Literal["text", "choice"]
    required: bool = False
    description: str = Field(default="", max_length=1000)
    condition: ProductCreationCondition | None = None
    values: list[str] = Field(default_factory=list, max_length=100)
    value_prices: list[float] = Field(default_factory=list, max_length=100)


def normalize_creation_options(options: list[ProductCreationOption]) -> list[dict[str, Any]]:
    result = []
    names: set[str] = set()
    for option in options:
        name = option.name.strip()
        if not name or name.casefold() in names:
            raise ValueError("invalid_product_option_name")
        names.add(name.casefold())
        values = [value.strip() for value in option.values]
        if option.type == "choice":
            if (
                len(values) < 2
                or any(not value or len(value) > 100 for value in values)
                or len({value.casefold() for value in values}) != len(values)
            ):
                raise ValueError("invalid_product_option_values")
        elif values:
            raise ValueError("text_option_cannot_have_values")
        prices = option.value_prices
        if prices and (
            option.type != "choice" or len(prices) != len(values)
            or any(not math.isfinite(price) or price < 0 or price > 100000000 for price in prices)
        ):
            raise ValueError("invalid_product_option_prices")
        normalized = {
            "name": name, "type": option.type,
            "required": option.required, "values": values,
        }
        if option.description.strip():
            normalized["description"] = option.description.strip()
        if prices:
            normalized["value_prices"] = prices
        if option.condition:
            normalized["condition"] = {
                **option.condition.model_dump(),
                "value": option.condition.value.strip(),
            }
        result.append(normalized)
    for index, option in enumerate(result):
        condition = option.get("condition")
        if not condition:
            continue
        parent = condition["option_index"]
        if (
            parent >= len(result) or parent == index
            or result[parent]["type"] != "choice"
            or condition["value"] not in result[parent]["values"]
        ):
            raise ValueError("invalid_product_option_condition")
        seen = {index}
        current = option
        while current.get("condition"):
            parent = current["condition"]["option_index"]
            if parent in seen:
                raise ValueError("cyclic_product_option_condition")
            seen.add(parent)
            if parent >= len(result):
                raise ValueError("invalid_product_option_condition")
            current = result[parent]
    return result


class ProductCreationSEO(BaseModel):
    """Only product SEO fields supported by the documented Salla writer."""

    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=1000)


class ProductCreationDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=200)
    sku: str = Field(min_length=1, max_length=100)
    price: float = Field(ge=0, le=100000000, allow_inf_nan=False)
    description: str | None = Field(default=None, max_length=50000)
    short_description: str | None = Field(default=None, max_length=1000)
    barcode: str | None = Field(default=None, max_length=14,
        description="Product GTIN barcode: 8, 12, 13 or 14 digits; variant barcodes use the variant workflow.")
    sale_price: float | None = Field(default=None, ge=0, le=100000000, allow_inf_nan=False)
    sale_starts_at: str | None = Field(default=None, max_length=40)
    sale_ends_at: str | None = Field(default=None, max_length=40)
    seo: ProductCreationSEO | None = None
    visibility: Literal["hidden", "sale"] | None = None
    product_type: str = Field(default="product", max_length=40)
    weight: float | None = Field(default=None, gt=0, le=1000000, allow_inf_nan=False)
    options: list[ProductCreationOption] = Field(default_factory=list, max_length=20)
    category_ids: list[int] = Field(default_factory=list, max_length=50)
    image_urls: list[str] = Field(default_factory=list, max_length=20)
    fulfillment_type: str = Field(
        default=FROZEN_FULFILLMENT_TYPE,
        max_length=40,
    )
    inventory_policy: str = Field(
        default=FROZEN_INVENTORY_POLICY,
        max_length=60,
    )
    stockout_policy: str = Field(
        default=STOCKOUT_POLICY_CLOSE,
        max_length=60,
    )
    low_stock_threshold: int = Field(
        default=DEFAULT_LOW_STOCK_THRESHOLD,
        ge=0,
        le=100000,
    )

    @model_validator(mode="before")
    @classmethod
    def discard_legacy_product_inventory_fields(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        sanitized = dict(value)
        sanitized.pop("warehouse_id", None)
        sanitized.pop("quantity", None)
        return sanitized


def _sale_timestamp(value: str) -> datetime:
    """Date-only schedules use the store day; timed inputs require an offset."""
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return datetime.fromisoformat(value).replace(tzinfo=ZoneInfo("Asia/Riyadh"))
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, TypeError) as exc:
        raise ValueError("invalid_sale_schedule_date") from exc
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("sale_schedule_timezone_required")
    return stamp


def _creation_metadata(payload: ProductCreationDraftRequest) -> dict[str, Any]:
    result = {key: getattr(payload, key) for key in CREATION_METADATA_FIELDS
              if key != "seo" and getattr(payload, key) is not None}
    for key in ("short_description", "barcode", "sale_starts_at", "sale_ends_at"):
        if key in result:
            result[key] = result[key].strip()
    if "barcode" in result:
        if not re.fullmatch(r"(?:\d{8}|\d{12}|\d{13}|\d{14})", result["barcode"], flags=re.ASCII):
            raise ValueError("product_barcode_must_be_gtin")
        if payload.product_type.strip().casefold() != "product":
            raise ValueError("product_type_does_not_support_gtin")
    if payload.seo is not None:
        result["seo"] = {key: value.strip() for key, value in payload.seo.model_dump(exclude_none=True).items()}
    if payload.sale_price is not None and payload.sale_price >= payload.price:
        raise ValueError("sale_price_must_be_below_regular_price")
    dates = {key: _sale_timestamp(result[key]) for key in ("sale_starts_at", "sale_ends_at") if key in result}
    if dates and payload.sale_price is None:
        raise ValueError("sale_schedule_requires_sale_price")
    if len(dates) == 2 and dates["sale_starts_at"] >= dates["sale_ends_at"]:
        raise ValueError("sale_schedule_order")
    return result


def normalize_creation_input(payload: ProductCreationDraftRequest) -> dict[str, Any]:
    name = _text(payload.name)
    if len(name) < 2:
        raise ValueError("name_required")
    sku = _safe_sku(payload.sku)
    product_type = _text(payload.product_type).casefold()
    if product_type not in ALLOWED_PRODUCT_TYPES:
        raise ValueError("unsupported_product_type")
    if product_type == "service" and payload.weight is None:
        raise ValueError("shipping_weight_required")
    # Product operation choices are temporarily frozen. Inputs are accepted
    # for compatibility with older clients, but cannot alter effective rules.
    if PRODUCT_OPERATION_CHOICES_FROZEN:
        fulfillment_type = FROZEN_FULFILLMENT_TYPE
        inventory_policy = FROZEN_INVENTORY_POLICY
        stockout_policy = STOCKOUT_POLICY_CLOSE
        low_stock_threshold = DEFAULT_LOW_STOCK_THRESHOLD
    else:
        fulfillment_type = normalize_fulfillment_type(
            payload.fulfillment_type
        )
        inventory_policy = normalize_inventory_policy(
            payload.inventory_policy
        )
        stockout_policy = normalize_stockout_policy(
            payload.stockout_policy
        )
        low_stock_threshold = normalize_low_stock_threshold(
            payload.low_stock_threshold
        )
    image_urls: list[str] = []
    for value in payload.image_urls:
        url = _text(value)
        if not url:
            continue
        if not re.match(r"^https://", url, flags=re.IGNORECASE):
            raise ValueError("image_url_must_use_https")
        image_urls.append(url)
    return {
        "name": name,
        "sku": sku,
        "price": float(payload.price),
        "description": _text(payload.description) or None,
        "product_type": product_type,
        "weight": payload.weight,
        "options": normalize_creation_options(payload.options),
        "category_ids": list(dict.fromkeys(payload.category_ids)),
        "image_urls": list(dict.fromkeys(image_urls)),
        "fulfillment_type": fulfillment_type,
        "inventory_policy": inventory_policy,
        "stockout_policy": stockout_policy,
        "low_stock_threshold": low_stock_threshold,
        **_creation_metadata(payload),
    }


def _serialize_draft(row: dict[str, Any] | None) -> dict[str, Any] | None:
    result = _serialize(row)
    if result:
        result.pop("warehouse_id", None)
        result.pop("quantity", None)
        if isinstance(result.get("inventory_policy"), dict):
            result["inventory_policy"] = result["inventory_policy"].get("mode")
        if PRODUCT_OPERATION_CHOICES_FROZEN:
            result.update({
                "fulfillment_type": FROZEN_FULFILLMENT_TYPE,
                "inventory_policy": FROZEN_INVENTORY_POLICY,
                "stockout_policy": STOCKOUT_POLICY_CLOSE,
                "low_stock_threshold": DEFAULT_LOW_STOCK_THRESHOLD,
                "operation_choices_frozen": True,
            })
        else:
            if (
                result.get("inventory_policy") not in INVENTORY_POLICIES
                and result.get("fulfillment_type") in FULFILLMENT_TYPES
            ):
                result["inventory_policy"] = (
                    inventory_policy_for_fulfillment(
                        result["fulfillment_type"]
                    )["mode"]
                )
                result["inventory_policy_inferred_from_legacy"] = True
            if not result.get("stockout_policy"):
                result["stockout_policy"] = STOCKOUT_POLICY_CLOSE
                result["stockout_policy_inferred_from_legacy"] = True
            try:
                result["low_stock_threshold"] = (
                    normalize_low_stock_threshold(
                        result.get(
                            "low_stock_threshold",
                            DEFAULT_LOW_STOCK_THRESHOLD,
                        )
                    )
                )
            except ValueError:
                result["low_stock_threshold"] = (
                    DEFAULT_LOW_STOCK_THRESHOLD
                )
    return result


def _draft_inventory_policy(draft: dict[str, Any]) -> dict[str, Any]:
    if PRODUCT_OPERATION_CHOICES_FROZEN:
        return inventory_policy_details(FROZEN_INVENTORY_POLICY)
    value = draft.get("inventory_policy")
    if isinstance(value, dict):
        value = value.get("mode")
    if value in INVENTORY_POLICIES:
        return inventory_policy_details(value)
    return inventory_policy_for_fulfillment(draft["fulfillment_type"])


def _separate_service_options(draft: dict[str, Any]) -> bool:
    # Large service forms must use the option endpoint, not the inline
    # create-product variant expansion. Small existing forms retain their path.
    return draft.get("product_type") == "service" and len(draft.get("options") or []) > 3


def _creation_target_status(draft: dict[str, Any]) -> str:
    # Showing a product cannot override a stock policy. Hiding always wins.
    if draft.get("visibility") == "hidden":
        return "hidden"
    return _draft_inventory_policy(draft)["initial_salla_status"]


def _creation_publish_blockers(draft: dict[str, Any]) -> list[str]:
    # Salla requires a per-variant price update for physical-product option
    # pricing. This workflow's value_prices are additive service prices.
    if draft.get("product_type") == "product" and any(
        price > 0 for option in draft.get("options") or [] for price in option.get("value_prices") or []
    ):
        return ["physical_option_prices_require_variant_workflow"]
    return []


def _salla_option_payload(option: dict[str, Any]) -> dict[str, Any]:
    result = {
        "name": option["name"],
        "type": "radio" if option["type"] == "choice" else "text",
        "required": option["required"], "display_type": "text",
        **({"description": option["description"]} if option.get("description") else {}),
    }
    if option["type"] == "choice":
        prices = option.get("value_prices") or []
        result["values"] = [
            {"name": value, **({"price": prices[index]} if prices else {})}
            for index, value in enumerate(option["values"])
        ]
    return result


def build_salla_product_payload(draft: dict[str, Any], *, include_options: bool = True) -> dict[str, Any]:
    """Build the bounded payload accepted by Salla's create-product API."""
    payload: dict[str, Any] = {
        "name": draft["name"],
        "sku": draft["sku"],
        "price": float(draft["price"]),
        "product_type": draft.get("product_type") or "product",
        "status": _creation_target_status(draft),
        "require_shipping": True,
    }
    if draft.get("description"):
        payload["description"] = draft["description"]
    if draft.get("weight") is not None:
        payload.update(weight=float(draft["weight"]), weight_type="kg")
    # Salla names these product fields differently from the Mezan editor.
    # Source: https://docs.salla.dev/product/create-product.md
    for local, remote in (("short_description", "subtitle"), ("barcode", "gtin"),
                          ("sale_price", "sale_price"), ("sale_starts_at", "sale_start"),
                          ("sale_ends_at", "sale_end")):
        if draft.get(local) is not None:
            payload[remote] = draft[local]
    for key in ("title", "description"):
        if isinstance(draft.get("seo"), dict) and draft["seo"].get(key) is not None:
            payload[f"metadata_{key}"] = draft["seo"][key]
    if draft.get("category_ids"):
        payload["categories"] = list(draft["category_ids"])
    if draft.get("image_urls"):
        payload["images"] = [
            {
                "original": url,
                "thumbnail": url,
                "alt": draft["name"],
                "default": index == 0,
                "sort": index + 1,
            }
            for index, url in enumerate(draft["image_urls"])
        ]
    if include_options and draft.get("options"):
        payload["options"] = [_salla_option_payload(option) for option in draft["options"]]
    if _separate_service_options(draft) or any(option.get("condition") for option in draft.get("options") or []):
        # Salla's conditional references require real option/value IDs. Keep
        # this new product hidden and at zero stock until those IDs are linked.
        payload.update(status="hidden", quantity=0, unlimited_quantity=False)
    return payload


def creation_content_snapshot(draft: dict[str, Any]) -> dict[str, Any]:
    """The product content bound by native approval and MCP proposals.

    Administrative status and timestamps are deliberately excluded. Both the
    normalized product input and its complete provider payload are included, so
    changes in visibility/option rules invalidate a previously reviewed draft.
    """
    return {
        "product": {key: draft[key] for key in ProductCreationDraftRequest.model_fields if key in draft},
        "provider_payload": build_salla_product_payload(draft),
    }


def creation_content_fingerprint(draft: dict[str, Any]) -> str:
    encoded = json.dumps(creation_content_snapshot(draft), ensure_ascii=False,
                         sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _content_version_selector(draft: dict[str, Any]) -> dict[str, Any]:
    # Equality to None also matches an absent legacy field. The first successful
    # edit/approval upgrades it; a simultaneous newer writer cannot still match.
    return {
        "content_revision": draft.get("content_revision"),
        "content_fingerprint": draft.get("content_fingerprint"),
    }


def _checked_content_fingerprint(draft: dict[str, Any], expected: str | None = None) -> str:
    actual = creation_content_fingerprint(draft)
    recorded = draft.get("content_fingerprint")
    if recorded is not None and recorded != actual:
        raise HTTPException(409, detail={"code": "product_creation_content_changed"})
    if expected is not None:
        if (not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected)
                or not hmac.compare_digest(expected, actual)):
            raise HTTPException(409, detail={"code": "product_creation_content_changed"})
    return actual


def _option_price_matches(value, expected) -> bool:
    if not isinstance(value, dict):
        return False
    price = value.get("price", 0)
    if isinstance(price, dict):
        price = price.get("amount")
    try:
        return Decimal(str(price)) == Decimal(str(expected))
    except (InvalidOperation, TypeError, ValueError):
        return False


def creation_verification_errors(
    draft: dict[str, Any], raw: dict[str, Any], *, conditions: bool = True,
    include_fields: bool = False,
) -> list[str]:
    """A product ID alone does not prove that customer options were saved."""
    errors = _creation_field_errors(draft, raw) if include_fields else []
    if _text(raw.get("type") or raw.get("product_type")) != (draft.get("product_type") or "product"):
        errors.append("product_type_mismatch")
    expected = draft.get("options") or []
    actual = raw.get("options") or []
    if not isinstance(actual, list) or len(actual) != len(expected):
        return errors + ["product_options_mismatch"]
    by_name = {_text(option.get("name")): option for option in actual if isinstance(option, dict)}
    if len(by_name) != len(expected):
        return errors + ["product_options_mismatch"]
    for option in expected:
        saved = by_name.get(option["name"], {})
        types = {"select", "radio"} if option["type"] == "choice" else {"text", "textarea"}
        values = saved.get("values") or []
        saved_names = [_text(value.get("name")) for value in values if isinstance(value, dict)] if isinstance(values, list) else []
        if (
            saved.get("type") not in types
            or (saved.get("required") in (True, 1, "1", "true")) != option["required"]
            or saved_names != option["values"]
            or _text(saved.get("description")) != option.get("description", "")
        ):
            errors.append(f"product_option_mismatch:{option['name']}")
        if option["type"] == "choice":
            prices = option.get("value_prices") or [0] * len(option["values"])
            if len(values) == len(prices) and any(
                not _option_price_matches(value, price) for value, price in zip(values, prices)
            ):
                errors.append(f"product_option_price_mismatch:{option['name']}")
        if conditions and option.get("condition"):
            if not _condition_matches(draft, option, saved, by_name):
                errors.append(f"product_option_condition_mismatch:{option['name']}")
        elif conditions and saved.get("visibility") not in (None, "always"):
            errors.append(f"product_option_condition_mismatch:{option['name']}")
    return errors


def _creation_field_errors(draft: dict[str, Any], raw: dict[str, Any]) -> list[str]:
    """Verify final provider values, without using the draft as readback data."""
    errors = []
    for key in ("name", "sku", "description"):
        if draft.get(key) is not None and _text(raw.get(key)) != _text(draft[key]):
            errors.append(f"product_{key}_mismatch")
    prices = normalize_product_prices(raw)
    for key in ("price", "sale_price"):
        actual = raw.get("sale_price") if key == "sale_price" and "sale_price" in raw else prices.get(key)
        if draft.get(key) is not None and not _option_price_matches({"price": actual}, draft[key]):
            errors.append(f"product_{key}_mismatch")
    if draft.get("weight") is not None:
        weight = raw.get("weight")
        unit = raw.get("weight_type")
        try:
            amount = Decimal(str(weight)) / (1000 if unit == "g" else 1)
            if unit not in {"kg", "g"} or not amount.is_finite() or amount != Decimal(str(draft["weight"])):
                raise ValueError
        except (InvalidOperation, ValueError, TypeError):
            errors.append("product_weight_mismatch")
    if draft.get("short_description") is not None:
        promotion = raw.get("promotion") if isinstance(raw.get("promotion"), dict) else {}
        actual = raw.get("subtitle", promotion.get("sub_title", raw.get("short_description")))
        if _text(actual) != _text(draft["short_description"]):
            errors.append("product_short_description_mismatch")
    if draft.get("barcode") is not None and _text(raw.get("gtin")) != draft["barcode"]:
        errors.append("product_barcode_mismatch")
    metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
    for key, expected in (draft.get("seo") or {}).items():
        if _text(metadata.get(key, raw.get(f"metadata_{key}"))) != _text(expected):
            errors.append(f"product_seo_{key}_mismatch")
    for key in ("sale_starts_at", "sale_ends_at"):
        if draft.get(key) is None:
            continue
        actual = prices.get(key)
        try:
            if not isinstance(actual, str) or _sale_timestamp(actual) != _sale_timestamp(draft[key]):
                raise ValueError
        except ValueError:
            errors.append(f"product_{key}_mismatch")
    # A legacy draft's implicit visibility can legitimately stay hidden when
    # Salla has no image. An explicit requested visibility is never assumed.
    if draft.get("visibility") is not None and raw.get("status") != _creation_target_status(draft):
        errors.append("product_visibility_mismatch")
    if draft.get("category_ids"):
        rows = raw.get("categories") if isinstance(raw.get("categories"), list) else []
        actual = {str(row.get("id")) if isinstance(row, dict) else str(row)
                  for row in rows}
        if actual != {str(value) for value in draft["category_ids"]}:
            errors.append("product_categories_mismatch")
    images = raw.get("images") if isinstance(raw.get("images"), list) else []
    if draft.get("image_urls") and len(images) != len(draft["image_urls"]):
        errors.append("product_images_mismatch")
    return errors


async def _ensure_service_options(db, *, merchant_id, draft, salla_id):
    """Resume only a newly created service; preserve confirmed option IDs."""
    path = f"/products/{quote(salla_id, safe='')}"
    expected = {option["name"]: option for option in draft["options"]}
    await call_salla(db, merchant_id, "POST", f"{path}/status", json={"status": "hidden"})
    for option in draft["options"]:
        response = await call_salla(db, merchant_id, "GET", path)
        raw = response.get("data") if isinstance(response, dict) else None
        if not isinstance(raw, dict) or _text(raw.get("id")) != salla_id or raw.get("type") != "service" or raw.get("status") != "hidden":
            raise RuntimeError("service_option_product_not_hidden")
        actual = raw.get("options") or []
        if not isinstance(actual, list) or any(not isinstance(saved, dict) for saved in actual):
            raise RuntimeError("service_option_conflict")
        names = [_text(saved.get("name")) for saved in actual]
        if len(names) != len(set(names)) or any(name not in expected for name in names):
            raise RuntimeError("service_option_conflict")
        subset = {**draft, "options": [expected[name] for name in names]}
        errors = creation_verification_errors(subset, raw, conditions=False)
        if errors:
            raise RuntimeError(", ".join(errors))
        if option["name"] not in names:
            await call_salla(db, merchant_id, "POST", f"{path}/options", json=_salla_option_payload(option))
    response = await call_salla(db, merchant_id, "GET", path)
    raw = response.get("data") if isinstance(response, dict) else None
    if not isinstance(raw, dict) or raw.get("status") != "hidden":
        raise RuntimeError("service_option_product_not_hidden")
    errors = creation_verification_errors(draft, raw, conditions=False)
    if errors:
        raise RuntimeError(", ".join(errors))
    return raw


def _condition_payload(
    draft: dict[str, Any], option: dict[str, Any], by_name: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    condition = option["condition"]
    parent = by_name[draft["options"][condition["option_index"]]["name"]]
    value = next(value for value in parent["values"] if _text(value.get("name")) == condition["value"])
    return {
        "visibility": "on_condition",
        "visibility_condition_type": condition["operator"],
        "visibility_condition_option": int(parent["id"]),
        "visibility_condition_value": int(value["id"]),
    }


def _condition_matches(draft, option, saved, by_name) -> bool:
    try:
        expected = _condition_payload(draft, option, by_name)
        return all(_text(saved.get(key)) == _text(value) for key, value in expected.items())
    except (KeyError, TypeError, ValueError, StopIteration):
        return False


async def _apply_salla_creation_conditions(db, *, merchant_id, draft, salla_id):
    """Link only existing options; never resend values and regenerate variants."""
    path = f"/products/{quote(salla_id, safe='')}"
    await call_salla(db, merchant_id, "POST", f"{path}/status", json={"status": "hidden"})
    response = await call_salla(db, merchant_id, "GET", path)
    raw = response.get("data") if isinstance(response, dict) else None
    if not isinstance(raw, dict) or raw.get("status") != "hidden":
        raise RuntimeError("conditional_product_not_hidden")
    errors = creation_verification_errors(draft, raw, conditions=False)
    if errors:
        raise RuntimeError(", ".join(errors))
    by_name = {_text(option["name"]): option for option in raw["options"]}
    for option in draft["options"]:
        if not option.get("condition"):
            continue
        saved = by_name[option["name"]]
        if _condition_matches(draft, option, saved, by_name):
            continue
        try:
            condition = _condition_payload(draft, option, by_name)
            option_id = int(saved["id"])
        except (KeyError, TypeError, ValueError, StopIteration) as exc:
            raise RuntimeError("salla_option_reference_missing") from exc
        await call_salla(db, merchant_id, "PUT", f"/products/options/{option_id}", json={
            "name": option["name"], "type": saved["type"],
            "required": option["required"], "display_type": "text",
            "description": option.get("description", ""), **condition,
        })
    response = await call_salla(db, merchant_id, "GET", path)
    raw = response.get("data") if isinstance(response, dict) else None
    if not isinstance(raw, dict) or raw.get("status") != "hidden":
        raise RuntimeError("conditional_product_not_hidden")
    errors = creation_verification_errors(draft, raw)
    if errors:
        raise RuntimeError(", ".join(errors))
    return raw


async def _apply_salla_inventory_policy(
    db: Any,
    *,
    merchant_id: str,
    salla_product_id: str,
    inventory_policy: str,
) -> dict[str, Any]:
    """Apply the documented zero-stock policy after product creation.

    Tracked products remain out of stock until branch inventory is entered.
    Products explicitly configured not to track finished goods are switched
    to unlimited quantity. Preparation services do not change either policy.
    """
    policy = inventory_policy_details(inventory_policy)
    if not policy["unlimited_quantity"]:
        return {
            **policy,
            "external_update_required": False,
            "external_update_queued": False,
        }
    await call_salla(
        db,
        merchant_id,
        "POST",
        "/products/quantities/bulk",
        json={
            "products": [{
                "identifer_type": "id",
                "identifer": salla_product_id,
                "quantity": 0,
                "mode": "overwrite",
                "unlimited_quantity": True,
            }],
        },
    )
    return {
        **policy,
        "external_update_required": True,
        "external_update_queued": True,
    }


async def ensure_product_creation_indexes(db: Any) -> None:
    await db[DRAFTS].create_index(
        [("user_id", ASCENDING), ("sku", ASCENDING)],
        unique=True,
        name="uq_product_creation_draft_sku_v2",
    )
    await db[DRAFTS].create_index(
        [("user_id", ASCENDING), ("updated_at", DESCENDING)],
        name="ix_product_creation_drafts_v2",
    )
    await db[EVENTS].create_index(
        [
            ("user_id", ASCENDING),
            ("draft_id", ASCENDING),
            ("occurred_at", DESCENDING),
        ],
        name="ix_product_creation_events_v2",
    )


async def _actor_context(db: Any, user: dict[str, Any]) -> dict[str, Any]:
    from web_page_access import INTAKE_PAGE, delegated_page_owner

    actor_id = _text(user.get("id"))
    delegated_owner = await delegated_page_owner(db, user, INTAKE_PAGE, write=True)
    if delegated_owner:
        return {
            "actor_id": actor_id, "merchant_id": delegated_owner,
            "permissions": {"products.create"}, "is_owner": False, "draft_owner": actor_id,
        }
    if _text(user.get("role")).casefold() == "owner" or user.get("is_owner"):
        return {
            "actor_id": actor_id,
            "merchant_id": actor_id,
            "permissions": {"products.create", "products.publish"},
            "is_owner": True,
        }
    merchant_id = _text(user.get("created_by"))
    assignment = await find_role_assignment(
        db,
        owner_user_id=merchant_id,
        user_id=actor_id,
    )
    return {
        "actor_id": actor_id,
        "merchant_id": merchant_id,
        "permissions": set(effective_permissions(assignment)),
        "is_owner": False,
    }


def _require_permission(context: dict[str, Any], permission: str) -> None:
    if not context.get("merchant_id"):
        raise HTTPException(
            status_code=409,
            detail={"code": "employee_store_not_linked"},
        )
    if permission not in context["permissions"]:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "product_creation_permission_required",
                "permission": permission,
            },
        )


async def _event(
    db: Any,
    *,
    context: dict[str, Any],
    draft_id: str,
    event_type: str,
    details: dict[str, Any] | None = None,
) -> None:
    await db[EVENTS].insert_one({
        "id": uuid.uuid4().hex,
        "user_id": context["merchant_id"],
        "draft_id": draft_id,
        "actor_id": context["actor_id"],
        "event_type": event_type,
        "details": details or {},
        "occurred_at": _now(),
    })


async def _draft(
    db: Any,
    *,
    merchant_id: str,
    draft_id: str,
    draft_owner: str | None = None,
) -> dict[str, Any]:
    selector = {"user_id": merchant_id, "id": draft_id}
    if draft_owner:
        selector["created_by"] = draft_owner
    row = await db[DRAFTS].find_one(
        selector,
        {"_id": 0},
    )
    if not row:
        raise HTTPException(
            status_code=404,
            detail={"code": "product_creation_draft_not_found"},
        )
    return row


async def _validate_unique_sku(
    db: Any,
    *,
    merchant_id: str,
    sku: str,
    draft_id: str | None = None,
) -> None:
    draft_query: dict[str, Any] = {"user_id": merchant_id, "sku": sku}
    if draft_id:
        draft_query["id"] = {"$ne": draft_id}
    existing_draft = await db[DRAFTS].find_one(
        draft_query,
        {"_id": 0, "id": 1, "status": 1},
    )
    existing_product = await db[PRODUCTS].find_one(
        {"user_id": merchant_id, "sku": sku, "archived": {"$ne": True}},
        {"_id": 0, "salla_product_id": 1},
    )
    if existing_draft or existing_product:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "product_sku_already_used",
                "draft_id": (existing_draft or {}).get("id"),
                "salla_product_id": (existing_product or {}).get(
                    "salla_product_id"
                ),
            },
        )


async def _require_salla_scope(db: Any, merchant_id: str) -> None:
    integration = await db.salla_integrations.find_one(
        {"user_id": merchant_id},
        {"_id": 0, "status": 1, "scope": 1},
    )
    if not integration or integration.get("status") != "connected":
        raise HTTPException(
            status_code=409,
            detail={"code": "salla_not_connected"},
        )
    scopes = set(_text(integration.get("scope")).split())
    if REQUIRED_SALLA_SCOPE not in scopes:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "salla_product_write_scope_required",
                "required_scope": REQUIRED_SALLA_SCOPE,
                "reconnect_required": True,
            },
        )


async def _salla_product_by_sku(
    db: Any,
    *,
    merchant_id: str,
    sku: str,
) -> dict[str, Any] | None:
    try:
        response = await call_salla(
            db,
            merchant_id,
            "GET",
            f"/products/sku/{quote(sku, safe='')}",
        )
    except SallaError as exc:
        if exc.status_code == 404:
            return None
        raise
    raw = response.get("data") if isinstance(response, dict) else None
    return raw if isinstance(raw, dict) else None


async def _save_created_product(
    db: Any,
    *,
    merchant_id: str,
    draft: dict[str, Any],
    raw: dict[str, Any],
    actor_id: str,
) -> dict[str, Any]:
    now = _now()
    normalized_raw = dict(raw)
    if not _text(normalized_raw.get("name")):
        normalized_raw["name"] = draft["name"]
    if not _text(normalized_raw.get("sku")):
        normalized_raw["sku"] = draft["sku"]
    if not _text(normalized_raw.get("description")) and draft.get(
        "description"
    ):
        normalized_raw["description"] = draft["description"]
    if not _text(
        normalized_raw.get("type")
        or normalized_raw.get("product_type")
    ):
        normalized_raw["product_type"] = draft.get("product_type") or "product"
    if normalized_raw.get("price") in (None, ""):
        normalized_raw["price"] = draft["price"]
    product = normalize_salla_product(
        normalized_raw,
        user_id=merchant_id,
        synced_at=now,
    )
    await ensure_product_v2_indexes(db)
    await db[PRODUCTS].update_one(
        {
            "user_id": merchant_id,
            "salla_product_id": product["salla_product_id"],
        },
        {
            "$set": {
                **product,
                "source": "mezan_created_in_salla",
                "creation_request_id": draft["creation_request_id"],
                "created_from_mezan_draft_id": draft["id"],
                "updated_at": now,
            },
            "$setOnInsert": {
                "id": uuid.uuid4().hex,
                "created_at": now,
            },
        },
        upsert=True,
    )
    await ensure_product_fulfillment_indexes(db)
    await db[PRODUCT_OPERATION_PROFILES].update_one(
        {
            "user_id": merchant_id,
            "salla_product_id": product["salla_product_id"],
        },
        {
            "$set": {
                "user_id": merchant_id,
                "salla_product_id": product["salla_product_id"],
                "mezan_product_id": product["mezan_product_id"],
                "fulfillment_type": (
                    FROZEN_FULFILLMENT_TYPE
                    if PRODUCT_OPERATION_CHOICES_FROZEN
                    else draft["fulfillment_type"]
                ),
                "inventory_policy": _draft_inventory_policy(draft)["mode"],
                "stockout_policy": (
                    STOCKOUT_POLICY_CLOSE
                    if PRODUCT_OPERATION_CHOICES_FROZEN
                    else draft.get(
                        "stockout_policy",
                        STOCKOUT_POLICY_CLOSE,
                    )
                ),
                "low_stock_threshold": (
                    DEFAULT_LOW_STOCK_THRESHOLD
                    if PRODUCT_OPERATION_CHOICES_FROZEN
                    else draft.get(
                        "low_stock_threshold",
                        DEFAULT_LOW_STOCK_THRESHOLD,
                    )
                ),
                "configured": True,
                "updated_at": now,
                "updated_by": actor_id,
            },
            "$unset": {"warehouse_id": ""},
            "$setOnInsert": {
                "id": uuid.uuid4().hex,
                "created_at": now,
            },
        },
        upsert=True,
    )
    return product


def make_product_creation_router(
    db: Any,
    current_user: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(
        prefix="/products-v2/creation-drafts",
        tags=["Product V2 Creation"],
    )

    @router.get("")
    async def list_creation_drafts(
        status: str | None = Query(default=None, max_length=40),
        limit: int = Query(default=100, ge=1, le=500),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        await ensure_product_creation_indexes(db)
        context = await _actor_context(db, user)
        _require_permission(context, "products.create")
        query: dict[str, Any] = {"user_id": context["merchant_id"]}
        if context.get("draft_owner"):
            query["created_by"] = context["draft_owner"]
        if status:
            query["status"] = status
        rows = await db[DRAFTS].find(
            query,
            {"_id": 0, "salla_response": 0},
        ).sort("updated_at", -1).limit(limit).to_list(limit)
        return {
            "ok": True,
            "items": [_serialize_draft(row) for row in rows],
            "rules": {
                "direction": "mezan_to_salla",
                "mode": "create_only",
                "bulk_import_used": False,
                "publish_confirmation": PUBLISH_CONFIRMATION,
                "product_type_immutable_after_creation": True,
                "product_catalog_scope": "store",
                "inventory_scope": "branch_location",
                "warehouse_resolution": [
                    "inventory_location",
                ],
                "employee_assignment_role": "visibility_and_permissions_only",
                "inventory_and_preparation_are_independent": True,
                "product_service_applies_to_every_order": True,
                "allowed_inventory_policies": sorted(INVENTORY_POLICIES),
                "allowed_product_types": sorted(ALLOWED_PRODUCT_TYPES),
                "allowed_option_types": ["text", "choice"],
            },
        }

    @router.post("")
    async def create_draft(
        payload: ProductCreationDraftRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        await ensure_product_creation_indexes(db)
        context = await _actor_context(db, user)
        _require_permission(context, "products.create")
        try:
            values = normalize_creation_input(payload)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": str(exc),
                    "allowed_product_types": sorted(ALLOWED_PRODUCT_TYPES),
                    "allowed_fulfillment_types": sorted(FULFILLMENT_TYPES),
                    "allowed_inventory_policies": sorted(INVENTORY_POLICIES),
                },
            ) from exc
        await _validate_unique_sku(
            db,
            merchant_id=context["merchant_id"],
            sku=values["sku"],
        )
        now = _now()
        row = {
            "id": uuid.uuid4().hex,
            "creation_request_id": uuid.uuid4().hex,
            "user_id": context["merchant_id"],
            "status": "draft",
            **values,
            "created_at": now,
            "updated_at": now,
            "created_by": context["actor_id"],
            "updated_by": context["actor_id"],
            "content_revision": 1,
        }
        row["content_fingerprint"] = creation_content_fingerprint(row)
        await db[DRAFTS].insert_one(row)
        await _event(
            db,
            context=context,
            draft_id=row["id"],
            event_type="product_creation_draft_created",
        )
        return {"ok": True, "draft": _serialize_draft(row)}

    @router.get("/{draft_id}")
    async def get_creation_draft(
        draft_id: str,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, "products.create")
        row = await _draft(
            db,
            merchant_id=context["merchant_id"],
            draft_id=draft_id,
            draft_owner=context.get("draft_owner"),
        )
        return {
            "ok": True,
            "draft": _serialize_draft(row),
            "preview": build_salla_product_payload(row),
        }

    @router.put("/{draft_id}")
    async def update_draft(
        draft_id: str,
        payload: ProductCreationDraftRequest,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, "products.create")
        current = await _draft(
            db,
            merchant_id=context["merchant_id"],
            draft_id=draft_id,
            draft_owner=context.get("draft_owner"),
        )
        editable = {"draft"} if context.get("draft_owner") else EDITABLE_STATUSES
        if current.get("status") not in editable:
            raise HTTPException(
                status_code=409,
                detail={"code": "product_creation_draft_not_editable"},
            )
        try:
            # Older clients omit the later fields. Validate the merged draft
            # so a preserved discount is checked against an edited base price.
            merged = payload.model_dump()
            for key in {"options", "product_type", "weight"} | CREATION_METADATA_FIELDS:
                if key not in payload.model_fields_set and key in current:
                    merged[key] = current[key]
            values = normalize_creation_input(ProductCreationDraftRequest.model_validate(merged))
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail={"code": str(exc)},
            ) from exc
        await _validate_unique_sku(
            db,
            merchant_id=context["merchant_id"],
            sku=values["sku"],
            draft_id=draft_id,
        )
        now = _now()
        selector = {"user_id": context["merchant_id"], "id": draft_id,
                    "status": current["status"], **_content_version_selector(current)}
        if context.get("draft_owner"):
            selector.update(created_by=context["draft_owner"], status="draft")
        next_content = {**current, **values}
        for key in CREATION_METADATA_FIELDS & payload.model_fields_set:
            if getattr(payload, key) is None:
                next_content.pop(key, None)
        revision = current.get("content_revision")
        if type(revision) is not int or revision < 0:
            revision = 0
        updated = await db[DRAFTS].find_one_and_update(
            selector,
            {
                "$set": {
                    **values,
                    "status": "draft",
                    "approved_at": None,
                    "approved_by": None,
                    "approved_content_fingerprint": None,
                    "approved_content_revision": None,
                    "content_revision": revision + 1,
                    "content_fingerprint": creation_content_fingerprint(next_content),
                    "updated_at": now,
                    "updated_by": context["actor_id"],
                },
                "$unset": {
                    "warehouse_id": "",
                    "quantity": "",
                    **{key: "" for key in CREATION_METADATA_FIELDS & payload.model_fields_set
                       if getattr(payload, key) is None},
                },
            },
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            raise HTTPException(409, detail={"code": "product_creation_draft_not_editable"})
        await _event(
            db,
            context=context,
            draft_id=draft_id,
            event_type="product_creation_draft_updated",
        )
        return {"ok": True, "draft": _serialize_draft(updated)}

    @router.post("/{draft_id}/preview")
    async def preview_draft(
        draft_id: str,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, "products.create")
        row = await _draft(
            db,
            merchant_id=context["merchant_id"],
            draft_id=draft_id,
        )
        blockers = _creation_publish_blockers(row)
        return {
            "ok": True,
            "draft_id": draft_id,
            "salla_payload": build_salla_product_payload(row),
            "validation": {
                "valid": not blockers,
                "blockers": blockers,
                "sku_idempotency": True,
                "product_type_locked_after_publish": True,
                "inventory_policy": _draft_inventory_policy(row),
                "inventory_and_preparation_are_independent": True,
                "image_required_for_salla_visibility": True,
            },
            "external_calls_made": False,
            "writes_made": False,
        }

    @router.post("/{draft_id}/approve")
    async def approve_draft(
        draft_id: str,
        user: dict = Depends(current_user),
        expected_content_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, "products.publish")
        current = await _draft(db, merchant_id=context["merchant_id"], draft_id=draft_id)
        fingerprint = _checked_content_fingerprint(current, expected_content_fingerprint)
        blockers = _creation_publish_blockers(current)
        if blockers:
            raise HTTPException(422, detail={"code": "product_creation_not_publishable", "blockers": blockers})
        row = await db[DRAFTS].find_one_and_update(
            {
                "user_id": context["merchant_id"],
                "id": draft_id,
                "status": "draft",
                **_content_version_selector(current),
            },
            {"$set": {
                "status": "approved",
                "approved_at": _now(),
                "approved_by": context["actor_id"],
                "updated_at": _now(),
                "content_fingerprint": fingerprint,
                "content_revision": current.get("content_revision") or 1,
                "approved_content_fingerprint": fingerprint,
                "approved_content_revision": current.get("content_revision") or 1,
            }},
            return_document=ReturnDocument.AFTER,
        )
        if not row:
            raise HTTPException(
                status_code=409,
                detail={"code": "product_creation_draft_not_approvable"},
            )
        await _event(
            db,
            context=context,
            draft_id=draft_id,
            event_type="product_creation_draft_approved",
        )
        return {"ok": True, "draft": _serialize_draft(row)}

    @router.post("/{draft_id}/publish")
    async def publish_draft(
        draft_id: str,
        payload: dict = Body(default={}),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        context = await _actor_context(db, user)
        _require_permission(context, "products.publish")
        if payload.get("confirmation") != PUBLISH_CONFIRMATION:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "product_creation_confirmation_required",
                    "confirmation": PUBLISH_CONFIRMATION,
                },
            )
        await _require_salla_scope(db, context["merchant_id"])
        current = await _draft(
            db,
            merchant_id=context["merchant_id"],
            draft_id=draft_id,
        )
        fingerprint = _checked_content_fingerprint(current, payload.get("expected_content_fingerprint"))
        if current.get("status") in {"published", "published_unverified"}:
            return {
                "ok": True,
                "idempotent": True,
                "draft": _serialize_draft(current),
                "salla_product_id": current.get("salla_product_id"),
                "verified": current.get("verified") is True,
            }
        blockers = _creation_publish_blockers(current)
        if blockers:
            raise HTTPException(422, detail={"code": "product_creation_not_publishable", "blockers": blockers})
        if current.get("status") not in {"approved", "publish_unknown"}:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "product_creation_draft_not_approved",
                    "status": current.get("status"),
                },
            )
        approved = current.get("approved_content_fingerprint")
        if approved is not None and approved != fingerprint:
            raise HTTPException(409, detail={"code": "product_creation_approval_changed"})
        if payload.get("expected_content_fingerprint") is not None and approved != fingerprint:
            raise HTTPException(409, detail={"code": "product_creation_approval_changed"})
        previous_status = current["status"]
        locked = await db[DRAFTS].find_one_and_update(
            {
                "user_id": context["merchant_id"],
                "id": draft_id,
                "status": previous_status,
                **_content_version_selector(current),
                "approved_content_fingerprint": approved,
                "approved_content_revision": current.get("approved_content_revision"),
            },
            {"$set": {
                "status": "publishing",
                "publish_started_at": _now(),
                "publish_started_by": context["actor_id"],
                "updated_at": _now(),
            }},
            return_document=ReturnDocument.AFTER,
        )
        if not locked:
            raise HTTPException(
                status_code=409,
                detail={"code": "product_creation_publish_in_progress"},
            )

        try:
            if previous_status == "publish_unknown" and locked.get("salla_product_id"):
                response = await call_salla(db, context["merchant_id"], "GET",
                    f"/products/{quote(str(locked['salla_product_id']), safe='')}")
                remote_existing = response.get("data") if isinstance(response, dict) else None
                if not isinstance(remote_existing, dict) or _text(remote_existing.get("id")) != _text(locked["salla_product_id"]):
                    raise SallaError("created_product_reconciliation_missing", status_code=409)
            else:
                remote_existing = await _salla_product_by_sku(
                    db, merchant_id=context["merchant_id"], sku=locked["sku"],
                )
        except SallaError as exc:
            await db[DRAFTS].update_one(
                {"user_id": context["merchant_id"], "id": draft_id},
                {"$set": {
                    "status": previous_status,
                    "updated_at": _now(),
                    "last_error": str(exc)[:500],
                }},
            )
            raise HTTPException(
                status_code=exc.status_code if exc.status_code != 200 else 400,
                detail={
                    "code": "salla_sku_reconciliation_failed",
                    "message": str(exc),
                    "needs_reauth": exc.needs_reauth,
                },
            ) from exc

        if remote_existing and previous_status != "publish_unknown":
            await db[DRAFTS].update_one(
                {"user_id": context["merchant_id"], "id": draft_id},
                {"$set": {"status": "approved", "updated_at": _now()}},
            )
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "sku_exists_in_salla",
                    "salla_product_id": _text(remote_existing.get("id")),
                },
            )

        raw_created: dict[str, Any] | None = remote_existing
        reconciled = bool(remote_existing)
        if not raw_created:
            try:
                response = await call_salla(
                    db,
                    context["merchant_id"],
                    "POST",
                    "/products",
                    json=build_salla_product_payload(locked, include_options=not _separate_service_options(locked)),
                )
                raw = response.get("data") if isinstance(response, dict) else None
                if not isinstance(raw, dict) or not _text(raw.get("id")):
                    raise RuntimeError("salla_create_response_missing_product")
                raw_created = raw
            except SallaError as exc:
                ambiguous = exc.status_code >= 500 or exc.status_code == 429
                await db[DRAFTS].update_one(
                    {"user_id": context["merchant_id"], "id": draft_id},
                    {"$set": {
                        "status": (
                            "publish_unknown" if ambiguous else "approved"
                        ),
                        "updated_at": _now(),
                        "last_error": str(exc)[:500],
                    }},
                )
                raise HTTPException(
                    status_code=exc.status_code if exc.status_code != 200 else 400,
                    detail={
                        "code": (
                            "salla_product_creation_uncertain"
                            if ambiguous
                            else "salla_product_creation_failed"
                        ),
                        "message": str(exc),
                        "safe_to_retry": not ambiguous,
                        "reconciliation_required": ambiguous,
                        "needs_reauth": exc.needs_reauth,
                    },
                ) from exc
            except (httpx.TimeoutException, httpx.NetworkError, RuntimeError) as exc:
                await db[DRAFTS].update_one(
                    {"user_id": context["merchant_id"], "id": draft_id},
                    {"$set": {
                        "status": "publish_unknown",
                        "updated_at": _now(),
                        "last_error": str(exc)[:500],
                    }},
                )
                raise HTTPException(
                    status_code=503,
                    detail={
                        "code": "salla_product_creation_uncertain",
                        "safe_to_retry": False,
                        "reconciliation_required": True,
                    },
                ) from exc

        salla_id = _text(raw_created.get("id"))
        has_conditions = any(option.get("condition") for option in locked.get("options") or [])
        separate_options = _separate_service_options(locked)
        if has_conditions or separate_options:
            await db[DRAFTS].update_one(
                {"user_id": context["merchant_id"], "id": draft_id},
                {"$set": {"salla_product_id": salla_id, "updated_at": _now()}},
            )
            try:
                if separate_options:
                    raw_created = await _ensure_service_options(
                        db, merchant_id=context["merchant_id"], draft=locked, salla_id=salla_id,
                    )
                if has_conditions:
                    raw_created = await _apply_salla_creation_conditions(
                        db, merchant_id=context["merchant_id"], draft=locked, salla_id=salla_id,
                    )
            except (SallaError, httpx.TimeoutException, httpx.NetworkError, RuntimeError) as exc:
                await db[DRAFTS].update_one(
                    {"user_id": context["merchant_id"], "id": draft_id},
                    {"$set": {
                        "status": "publish_unknown", "salla_product_id": salla_id,
                        "updated_at": _now(), "last_error": str(exc)[:500],
                    }},
                )
                raise HTTPException(status_code=503, detail={
                    "code": "salla_product_options_uncertain", "product_created": True,
                    "salla_product_id": salla_id, "safe_to_retry": False,
                    "reconciliation_required": True,
                }) from exc
        try:
            inventory_policy = await _apply_salla_inventory_policy(
                db,
                merchant_id=context["merchant_id"],
                salla_product_id=salla_id,
                inventory_policy=_draft_inventory_policy(locked)["mode"],
            )
            if has_conditions or separate_options or locked.get("visibility") is not None:
                target_status = (
                    _creation_target_status(locked)
                    if raw_created.get("images") else "hidden"
                )
                await call_salla(
                    db, context["merchant_id"], "POST",
                    f"/products/{quote(salla_id, safe='')}/status",
                    json={"status": target_status},
                )
        except (SallaError, httpx.TimeoutException, httpx.NetworkError) as exc:
            await db[DRAFTS].update_one(
                {"user_id": context["merchant_id"], "id": draft_id},
                {"$set": {
                    "status": "publish_unknown",
                    "salla_product_id": salla_id,
                    "updated_at": _now(),
                    "last_error": str(exc)[:500],
                }},
            )
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "salla_product_inventory_policy_uncertain",
                    "safe_to_retry": False,
                    "reconciliation_required": True,
                    "product_created": True,
                    "salla_product_id": salla_id,
                },
            ) from exc
        verified = False
        verify_error = None
        try:
            verification = await call_salla(
                db,
                context["merchant_id"],
                "GET",
                f"/products/{quote(salla_id, safe='')}",
            )
            verified_raw = (
                verification.get("data")
                if isinstance(verification, dict)
                else None
            )
            if isinstance(verified_raw, dict) and _text(verified_raw.get("id")) == salla_id:
                raw_created = verified_raw
                errors = creation_verification_errors(locked, verified_raw, include_fields=True)
                verified = not errors
                verify_error = ", ".join(errors) or None
            else:
                verify_error = "product_readback_identity_mismatch"
        except (SallaError, httpx.TimeoutException, httpx.NetworkError) as exc:
            verify_error = str(exc)[:500]

        product = await _save_created_product(
            db,
            merchant_id=context["merchant_id"],
            draft=locked,
            raw=raw_created,
            actor_id=context["actor_id"],
        )
        completed_at = _now()
        final_status = "published" if verified else "published_unverified"
        await db[DRAFTS].update_one(
            {"user_id": context["merchant_id"], "id": draft_id},
            {"$set": {
                "status": final_status,
                "salla_product_id": salla_id,
                "mezan_product_id": product["mezan_product_id"],
                "published_at": completed_at,
                "updated_at": completed_at,
                "published_by": context["actor_id"],
                "verified": verified,
                "verify_error": verify_error,
                "reconciled_after_unknown": reconciled,
                "inventory_policy": inventory_policy["mode"],
                "inventory_policy_result": inventory_policy,
            }},
        )
        await _event(
            db,
            context=context,
            draft_id=draft_id,
            event_type="product_created_in_salla",
            details={
                "salla_product_id": salla_id,
                "verified": verified,
                "reconciled_after_unknown": reconciled,
                "inventory_policy": inventory_policy,
            },
        )
        saved = await _draft(
            db,
            merchant_id=context["merchant_id"],
            draft_id=draft_id,
        )
        return {
            "ok": True,
            "draft": _serialize_draft(saved),
            "product": _serialize(product),
            "salla_product_id": salla_id,
            "verified": verified,
            "reconciled_after_unknown": reconciled,
            "inventory_policy": inventory_policy,
            "bulk_import_used": False,
        }

    return router
