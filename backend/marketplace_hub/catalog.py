"""Pure canonical listing plans; no native payload, client, DB or stock writer.

The caller supplies one already-net shared ATP projection. This planner never
adds balances, subtracts safety stock, reserves components or sends a listing.
Synthetic category evidence validates only the bounded canonical draft; public
native category schemas and actual seller authorization remain unproven.
"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
import re
from urllib.parse import urlsplit

from .catalog_contracts import VERSIONS, catalog_contract

_FIELDS = ("sku", "variant_id", "options", "category_id", "brand", "title", "description", "images",
           "price", "identifier", "attributes", "quantity", "provider_fields")
_OVERRIDES = frozenset({"brand", "title", "description", "images", "price", "identifier"})


def _text(value, limit=200):
    return isinstance(value, str) and 0 < len(value) <= limit and value == value.strip() and not any(ord(char) < 32 for char in value)


def _money(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,2})?", value):
        return None
    try:
        parsed = Decimal(value)
        return parsed if parsed.is_finite() and 0 <= parsed <= Decimal("1000000000") else None
    except InvalidOperation:
        return None


def _options(value):
    if not isinstance(value, list) or len(value) > 20:
        return None
    pairs = []
    for option in value:
        if not isinstance(option, dict) or not all(_text(option.get(key), 100) for key in ("name", "value")):
            return None
        pairs.append((option["name"], option["value"]))
    return ([{"name": key, "value": val} for key, val in sorted(pairs)]
            if len({key for key, _ in pairs}) == len(pairs) else None)


def listing_identity(channel, product, context):
    product = product if isinstance(product, dict) else {}
    context = context if isinstance(context, dict) else {}
    scope = context.get("scope") if isinstance(context.get("scope"), dict) else {}
    mapping = context.get("mapping") if isinstance(context.get("mapping"), dict) else {}
    return {"channel": channel, "seller_id": scope.get("seller_id"), "product_id": product.get("product_id"),
            "sku": mapping.get("sku"), "variant_id": product.get("variant_id"), "options": _options(product.get("options"))}


def _components(product):
    rows = product.get("components")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 30:
        return None
    result = {}
    for row in rows:
        if (not isinstance(row, dict) or not _text(row.get("component_sku"))
                or row["component_sku"] in result or type(row.get("units_per_product")) is not int
                or not 1 <= row["units_per_product"] <= 10000):
            return None
        result[row["component_sku"]] = row["units_per_product"]
    return result


def _image(value):
    if not _text(value, 2000):
        return False
    try:
        url = urlsplit(value)
        return (url.scheme == "https" and bool(url.hostname) and not url.username and not url.password
                and url.port in (None, 443) and not url.query and not url.fragment)
    except ValueError:
        return False


def _gtin(value):
    if not isinstance(value, str) or len(value) not in (8, 12, 13, 14) or not re.fullmatch(r"[0-9]+", value):
        return False
    total = sum(int(digit) * (3 if index % 2 == 0 else 1) for index, digit in enumerate(reversed(value[:-1])))
    return (10 - total % 10) % 10 == int(value[-1])


def _compare(field, value):
    if field == "identifier" and isinstance(value, dict):
        return {key: value.get(key) for key in ("type", "value")}
    return value


def plan_listing(channel, product, approved_channel_context, existing_listing, availability):
    product = product if isinstance(product, dict) else {}
    context = approved_channel_context if isinstance(approved_channel_context, dict) else {}
    identity = listing_identity(channel, product, context)
    contract = catalog_contract(channel) if isinstance(channel, str) else catalog_contract(None)
    result = {"identity": identity, "action": "held", "intended_action": "held", "status": "held",
        "desired": {}, "existing": None, "diff": [], "requirements": [], "evidence": [], "blockers": [],
        "contract": {**contract, "preview_scope": "canonical_draft_only"},
        "synthetic": True, "operational_effect": False, "authorization_proven": False, "sendable": False}
    blockers = result["blockers"]

    def require(field, valid, code, *, unknown=False):
        result["requirements"].append({"field": field,
            "status": "proved_synthetic" if valid else "unknown" if unknown else "unproven",
            "evidence": [code] if valid else []})
        if valid:
            result["evidence"].append(code)
        elif code not in blockers:
            blockers.append(code)

    if not isinstance(channel, str) or channel not in VERSIONS:
        blockers.append("catalog_channel_unsupported")
        return result
    scope = context.get("scope") if isinstance(context.get("scope"), dict) else {}
    scoped = (product.get("synthetic") is True and context.get("synthetic") is True
        and context.get("approved") is True and context.get("source") == "synthetic_channel_context"
        and context.get("country") == "SA" and context.get("contract_version") == VERSIONS[channel]
        and scope.get("channel") == channel and _text(scope.get("seller_id"), 80)
        and _text(product.get("product_id")) and scope.get("product_id") == product["product_id"]
        and _text(product.get("sku"), 100) and scope.get("source_sku") == product["sku"]
        and "variant_id" in product and "variant_id" in scope
        and (product["variant_id"] is None or _text(product["variant_id"]))
        and scope["variant_id"] == product["variant_id"] and identity["options"] is not None
        and _options(scope.get("options")) == identity["options"] and _text(identity["sku"], 100))
    require("sku_variant", scoped, "catalog_sku_variant_scope_unproven", unknown=not scope)
    overrides = context.get("overrides", {})
    if not isinstance(overrides, dict) or any(key not in _OVERRIDES for key in overrides):
        blockers.append("catalog_override_unproven")
        overrides = {}
    desired = {field: deepcopy(overrides[field] if field in overrides else product.get(field))
               for field in _OVERRIDES}
    desired.update(sku=identity["sku"], variant_id=identity["variant_id"], options=deepcopy(identity["options"]), quantity=None)
    category = context.get("category") if isinstance(context.get("category"), dict) else {}
    desired["category_id"] = category.get("id")
    require("category", _text(desired["category_id"]), "catalog_category_unknown", unknown=desired["category_id"] is None)
    require("title", _text(desired["title"], 100 if channel == "trendyol_ksa" else 500), "catalog_title_unproven", unknown=desired["title"] is None)
    require("description", isinstance(desired["description"], str) and 0 < len(desired["description"]) <= 30000,
            "catalog_description_unproven", unknown=desired["description"] is None)
    require("brand", _text(desired["brand"], 200), "catalog_brand_unproven", unknown=desired["brand"] is None)
    images = desired["images"]
    require("images", isinstance(images, list) and 1 <= len(images) <= (8 if channel == "trendyol_ksa" else 20)
        and all(_image(image) for image in images) and len(set(images)) == len(images),
        "catalog_images_unproven", unknown=images is None)
    price = desired["price"]
    amount = _money(price.get("amount")) if isinstance(price, dict) else None
    price_ok = isinstance(price, dict) and price.get("currency") == "SAR" and amount is not None and amount > 0
    require("price", price_ok, "catalog_price_unproven", unknown=price is None)
    if price_ok:
        desired["price"] = {"amount": format(amount, ".2f"), "currency": "SAR"}
    schema = category.get("schema") if isinstance(category.get("schema"), dict) else {}
    required, immutable = schema.get("required_attributes"), schema.get("immutable_attributes")
    attributes = context.get("attributes")
    schema_ok = (schema.get("synthetic") is True and schema.get("complete") is True and _text(schema.get("version"))
        and isinstance(required, list) and len(required) <= 100 and all(_text(key, 100) for key in required)
        and len(set(required)) == len(required) and isinstance(immutable, list) and len(immutable) <= 100
        and all(_text(key, 100) for key in immutable) and isinstance(attributes, dict) and len(attributes) <= 100
        and all(_text(key, 100) and isinstance(value, (str, int, bool)) and value not in (None, "") for key, value in attributes.items())
        and all(key in attributes for key in required))
    desired["attributes"] = deepcopy(attributes) if isinstance(attributes, dict) else None
    require("category_attributes", schema_ok, "catalog_category_schema_unproven", unknown=not schema)
    identifier = desired["identifier"]
    proof = context.get("identifier_evidence") if isinstance(context.get("identifier_evidence"), dict) else {}
    identifier_type = identifier.get("type") if isinstance(identifier, dict) else None
    value = identifier.get("value") if isinstance(identifier, dict) else None
    proof_ok = (isinstance(identifier, dict) and _text(identifier.get("evidence_id"))
        and proof.get("synthetic") is True and proof.get("status") == "verified_synthetic"
        and proof.get("evidence_id") == identifier["evidence_id"] and proof.get("type") == identifier_type
        and proof.get("value") == value and proof.get("country") == "SA" and proof.get("channel") == channel
        and proof.get("seller_id") == identity["seller_id"] and proof.get("product_id") == identity["product_id"]
        and "variant_id" in proof and proof["variant_id"] == identity["variant_id"]
        and proof.get("brand") == desired["brand"] and proof.get("category_id") == desired["category_id"])
    identifier_ok = proof_ok and ((identifier_type == "gtin" and _gtin(value))
        or (identifier_type == "exemption" and channel == "amazon_sa" and value is None)
        or (identifier_type == "barcode" and channel in ("noon_ksa", "trendyol_ksa")
            and isinstance(value, str) and re.fullmatch(r"[\w.-]{1,40}", value) is not None))
    require("identifier", identifier_ok, "catalog_identifier_unproven", unknown=identifier is None or not proof)
    provider = context.get("provider_fields") if isinstance(context.get("provider_fields"), dict) else {}
    if channel == "amazon_sa":
        provider_ok = _text(provider.get("product_type")) and provider.get("marketplace_id") == "A17E79C6D8DWNP"
        names = ("product_type", "marketplace_id")
    elif channel == "noon_ksa":
        provider_ok = provider.get("country_code") == "sa" and provider.get("content_offer_separate") is True
        names = ("country_code", "content_offer_separate")
    else:
        list_price = _money(provider.get("list_price"))
        provider_ok = (provider.get("storefront") == "SA" and _text(provider.get("product_main_id"), 40)
            and type(provider.get("brand_id")) is int and provider["brand_id"] > 0
            and type(provider.get("vat_rate")) is int and provider["vat_rate"] in (0, 15)
            and list_price is not None and amount is not None and list_price >= amount)
        names = ("storefront", "product_main_id", "brand_id", "vat_rate", "list_price")
    desired["provider_fields"] = {key: deepcopy(provider.get(key)) for key in names}
    require("provider_fields", provider_ok, "catalog_country_provider_fields_unproven", unknown=not provider)
    components = _components(product)
    available = availability if isinstance(availability, dict) else {}
    rows = available.get("components")
    bound = available.get("available_to_promise")
    offered = available.get("offer_quantity")
    capacity_ok = (components is not None and product.get("kind") in ("single", "bundle")
        and available.get("synthetic") is True and available.get("source") == "synthetic_shared_net_atp"
        and _text(available.get("generation")) and available.get("already_net") is True
        and available.get("safety_stock_applied") is True and available.get("product_id") == product.get("product_id")
        and "variant_id" in available and available["variant_id"] == product.get("variant_id")
        and type(bound) is int and 0 <= bound <= 1000000 and type(offered) is int and 0 <= offered <= bound
        and isinstance(rows, list) and len(rows) == len(components)
        and all(isinstance(row, dict) and _text(row.get("component_sku"))
            and type(row.get("units_per_product")) is int and row["units_per_product"] == components.get(row["component_sku"])
            and type(row.get("net_available_after_safety")) is int
            and row["net_available_after_safety"] >= bound * row["units_per_product"] for row in rows)
        and len({row["component_sku"] for row in rows}) == len(rows)
        and available.get("platform_inventory") is not True and context.get("platform_inventory") is not True)
    require("availability", capacity_ok, "catalog_net_atp_unproven", unknown=bound is None or offered is None)
    if capacity_ok:
        desired["quantity"] = offered
    result["desired"] = {field: desired.get(field) for field in _FIELDS}
    existing = existing_listing if isinstance(existing_listing, dict) else {}
    exists = existing.get("exists")
    observed = (existing.get("synthetic") is True and existing.get("observed") is True
                and type(exists) is bool and existing.get("identity") == identity)
    snapshot = existing.get("snapshot")
    complete_snapshot = isinstance(snapshot, dict) and all(field in snapshot for field in _FIELDS)
    require("existing_listing", observed and (exists is False or complete_snapshot),
            "catalog_existing_listing_unproven", unknown=not existing or (exists is True and not isinstance(snapshot, dict)))
    if observed:
        result["intended_action"] = "create" if exists is False else "update"
    if observed and exists is True and isinstance(snapshot, dict):
        result["existing"] = {field: deepcopy(snapshot[field]) for field in _FIELDS if field in snapshot}
    if observed:
        for field in _FIELDS:
            before = snapshot.get(field) if exists and isinstance(snapshot, dict) else None
            after = result["desired"][field]
            if _compare(field, before) != _compare(field, after):
                result["diff"].append({"field": field, "before": deepcopy(before), "after": deepcopy(after)})
        if exists and complete_snapshot and not result["diff"]:
            result["intended_action"] = "unchanged"
    if observed and exists is True and isinstance(snapshot, dict):
        if _compare("identifier", snapshot.get("identifier")) != _compare("identifier", desired["identifier"]):
            blockers.append("catalog_identifier_change_unproven")
        if channel == "trendyol_ksa":
            listing_status = existing.get("listing_status")
            if listing_status not in ("approved", "unapproved"):
                blockers.append("catalog_listing_status_unproven")
            if listing_status == "approved":
                content_change = any(row["field"] in ("title", "description", "images", "attributes") for row in result["diff"])
                if content_change:
                    provider_ids = existing.get("provider_ids") if isinstance(existing.get("provider_ids"), dict) else {}
                    content_id = provider_ids.get("content_id")
                    require("provider_listing_id", type(content_id) is int and content_id > 0,
                            "catalog_provider_listing_id_unproven", unknown=content_id is None)
                prior_provider = snapshot.get("provider_fields") if isinstance(snapshot.get("provider_fields"), dict) else {}
                immutable_changed = (snapshot.get("category_id") != desired["category_id"] or snapshot.get("brand") != desired["brand"]
                    or any(prior_provider.get(key) != provider.get(key) for key in ("product_main_id", "brand_id")))
                prior_attributes = snapshot.get("attributes") if isinstance(snapshot.get("attributes"), dict) else {}
                if schema_ok and any(prior_attributes.get(key) != attributes.get(key) for key in immutable):
                    immutable_changed = True
                if immutable_changed:
                    blockers.append("catalog_approved_immutable_field_change")
    result["blockers"] = sorted(set(blockers))
    if not result["blockers"]:
        result.update(action=result["intended_action"], status="proved_synthetic")
    return result
