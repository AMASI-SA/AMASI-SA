"""Private, read-only order economics for WhatsApp sales.

Reuse Mezan's current catalog cost authority. This is an estimate, not a
Salla cart quote, discount application, payment or order writer. Never expose
internal costs, source records or margins in the customer-facing projection.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import asyncio
import re

CENT = Decimal("0.01")
MAX_LINES = 10
MAX_BINDINGS = 500
MAX_AMOUNT = Decimal("100000000")
APPROVED_RATES = (0, 5, 10)
FREE_SHIPPING_THRESHOLD = Decimal("400")
CUSTOMER_SHIPPING = Decimal("26")
ID = re.compile(r"[1-9][0-9]{0,15}\Z", re.ASCII)


class OfferUnavailable(ValueError):
    pass


def _decimal(value, *, maximum=MAX_AMOUNT):
    if type(value) not in (str, int, float, Decimal):
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and 0 <= result <= maximum else None
    except (InvalidOperation, ValueError):
        return None


def _round(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _text(value):
    return None if value is None else format(_round(value), "f")


def _pid(value):
    if type(value) not in (int, str) or ID.fullmatch(str(value)) is None:
        raise OfferUnavailable("canonical_product_identity_required")
    return str(value)


def _one_by(rows, field):
    result = {}
    for row in rows:
        key = str(row.get(field) or "")
        if not key or key in result:
            raise OfferUnavailable("ambiguous_cost_source")
        result[key] = row
    return result


async def _bounded(db, name, query, maximum):
    rows = await db[name].find(query, {"_id": 0}).to_list(length=maximum + 1)
    if len(rows) > maximum or any(type(row) is not dict for row in rows):
        raise OfferUnavailable("cost_read_limit")
    return rows


def cost_item(product, fact):
    """Translate server-validated Salla choices, not private personalization."""
    if (_pid(product.identifier) != _pid(fact["product_id"])
            or type(product.quantity) is not int or product.quantity != fact["quantity"]
            or not 1 <= product.quantity <= 100):
        raise OfferUnavailable("validated_line_mismatch")
    pid = _pid(product.identifier)
    texts = {str(x) for x in fact["selected_text_option_ids"]}
    selected = []
    for option in product.options:
        oid = _pid(option.id)
        if oid in texts:
            # Only presence, never the actual engraving/recipient text.
            selected.append({"option_id": oid, "text": "provided", "value": "provided"})
        else:
            selected.append({"option_id": oid,
                             "values": [{"value_id": _pid(x)} for x in option.value]})
    values = sorted(x["value_id"] for row in selected for x in row.get("values", []))
    if values != sorted(_pid(x) for x in fact["option_value_ids"]):
        raise OfferUnavailable("validated_option_mismatch")
    variant = fact["variant_id"]
    return {"product_id": pid, "parent_product_id": pid,
            "variant_id": None if variant is None else _pid(variant),
            "quantity": product.quantity, "options_raw": selected}


def project_native_cost(result, *, quantity):
    """Consume the existing cost engine's quantity-extended result once."""
    if (type(result) is not dict or result.get("currency") != "SAR"
            or result.get("quantity") != quantity):
        return {"status": "unavailable", "cost_sar": None}
    amount = _decimal(result.get("line_total"))
    if (result.get("calculation_cost_available") is not True
            or amount is None or result.get("missing_cost_reasons")):
        return {"status": "unavailable", "cost_sar": None}
    status = ("complete" if result.get("mezan_cost_complete") is True
              and result.get("uses_salla_fallback") is False else "provisional")
    return {"status": status, "cost_sar": _text(amount)}


MAX_BUNDLE_PRODUCTS = 64
MAX_BUNDLE_DEPTH = 5
MAX_BUNDLE_RECIPE_ROWS = 500


async def _selected_bundle_inputs(db, owner_id, roots, initial_definitions,
                                  catalog_map, profile_map, option_rows, product_rows):
    """Bound the native current-recipe estimator to the selected graph.

    No order number, history, historical-cost snapshots or all-tenant recipe
    scan. Incomplete identity/advanced recipes remain unknown rather than
    being replaced with the parent product's ordinary cost.
    """
    from collections import defaultdict
    from product_catalog_cost_resolution import enrich_current_salla_cost

    products = dict(catalog_map)
    profiles = dict(profile_map)
    definitions = _one_by(initial_definitions, "product_id")
    # The native reporting estimate uses canonical Salla product keys.
    # Unsupported local aliases are explicitly unavailable.
    if any(pid not in definitions or pid not in products for pid in roots):
        raise OfferUnavailable("bundle_root_identity_unverified")
    frontier = set(roots)
    visited = set()
    recipe_count = 0
    all_options, all_bindings = list(option_rows), list(product_rows)
    for depth in range(MAX_BUNDLE_DEPTH):
        if not frontier:
            break
        if len(visited | frontier) > MAX_BUNDLE_PRODUCTS:
            raise OfferUnavailable("bundle_graph_limit")
        missing = sorted(frontier - products.keys())
        if missing:
            scope = {"user_id": owner_id, "salla_product_id": {"$in": missing}}
            found = _one_by(await _bounded(db, "mezan_products_v2", scope, len(missing)),
                            "salla_product_id")
            if set(found) != set(missing):
                raise OfferUnavailable("bundle_child_identity_unverified")
            products.update(found)
            profiles.update(_one_by(await _bounded(db, "mezan_product_cost_profiles_v2",
                                                  scope, len(missing)), "salla_product_id"))
            all_options.extend(await _bounded(db, "mezan_product_option_cost_bindings_v2",
                                              scope, MAX_BINDINGS))
            all_bindings.extend(await _bounded(db, "mezan_product_resource_bindings_v2",
                                               scope, MAX_BINDINGS))
        # Roots have already been checked for definitions. A child might be
        # another composite or an ordinary product; request only these IDs.
        new_keys = sorted(frontier - set(roots))
        if new_keys:
            found = _one_by(await _bounded(db, "mezan_bundle_definitions_v2", {
                "user_id": owner_id, "product_type": "composite",
                "product_id": {"$in": new_keys}}, len(new_keys)), "product_id")
            if not set(found) <= set(new_keys):
                raise OfferUnavailable("bundle_definition_scope_unverified")
            definitions.update(found)
        if len(all_options) > MAX_BINDINGS or len(all_bindings) > MAX_BINDINGS:
            raise OfferUnavailable("bundle_bindings_limit")
        children = set()
        for pid in frontier:
            definition = definitions.get(pid)
            if definition is None:
                continue
            rows = definition.get("items")
            if type(rows) is not list or not 1 <= len(rows) <= 100:
                raise OfferUnavailable("bundle_recipe_invalid")
            recipe_count += len(rows)
            if recipe_count > MAX_BUNDLE_RECIPE_ROWS:
                raise OfferUnavailable("bundle_recipe_limit")
            for row in rows:
                if type(row) is not dict:
                    raise OfferUnavailable("bundle_recipe_invalid")
                if row.get("kind") == "product":
                    children.add(_pid(row.get("product_id")))
        visited.update(frontier)
        frontier = children - visited
    if frontier:
        raise OfferUnavailable("bundle_depth_limit")
    # The existing native estimator detects cycles, missing or unresolved
    # choices, component scope, overlapping recipes and unsupported mappings.
    options, bindings = defaultdict(list), defaultdict(list)
    for row in all_options:
        options[str(row.get("salla_product_id"))].append(row)
    for row in all_bindings:
        bindings[str(row.get("salla_product_id"))].append(row)
    resource_ids = {str(row["resource_id"]) for row in all_options + all_bindings
                    if row.get("resource_id")}
    resource_ids.update(str(row["resource_id"]) for pid in visited
                        for row in (definitions.get(pid) or {}).get("items", [])
                        if row.get("kind") == "resource" and row.get("resource_id"))
    if len(resource_ids) > MAX_BINDINGS:
        raise OfferUnavailable("bundle_resource_limit")
    resources = _one_by(await _bounded(db, "mezan_cost_resources_v2", {
        "user_id": owner_id, "id": {"$in": sorted(resource_ids)}},
        len(resource_ids)), "id") if resource_ids else {}
    return definitions, {pid: enrich_current_salla_cost(row) for pid, row in products.items()}, profiles, options, bindings, resources


async def read_selected_cart_costs(db, owner_id, products, *, catalog_by_product_id,
                                   checked_at, now):
    """Trusted server boundary: native cart validation + bounded cost reads.

    No caller/model-provided price or cost, no full report and no ledger writes.
    Supported bundles reuse the native current-recipe cost estimator over a
    bounded selected dependency graph. Unsupported recipes are unknown, not
    ordinary-product prices. Sales dialogue remains independent of costs.
    """
    from salla_order_creation.catalog_validation import validate_catalog_products
    from order_cost_authority import calculate_catalog_line_cost
    from product_catalog_cost_resolution import enrich_current_salla_cost
    from product_cost_revision import get_product_cost_revision

    if (type(owner_id) is not str or not owner_id or len(owner_id) > 200
            or not isinstance(products, (list, tuple)) or not 1 <= len(products) <= MAX_LINES):
        raise OfferUnavailable("invalid_cart_scope")
    facts = validate_catalog_products(products, catalog_by_product_id=catalog_by_product_id,
                                      checked_at=checked_at, now=now)
    items = [cost_item(product, fact) for product, fact in zip(products, facts)]
    ids = sorted({item["product_id"] for item in items})
    scope = {"user_id": owner_id, "salla_product_id": {"$in": ids}}
    before = await get_product_cost_revision(db, owner_id)
    if type(before) is not int or before < 0:
        raise OfferUnavailable("cost_revision_unavailable")
    # Sequential bounded reads avoid additional heavy dashboard work.
    catalog = await _bounded(db, "mezan_products_v2", scope, len(ids))
    profiles = await _bounded(db, "mezan_product_cost_profiles_v2", scope, len(ids))
    option_rows = await _bounded(db, "mezan_product_option_cost_bindings_v2", scope, MAX_BINDINGS)
    product_rows = await _bounded(db, "mezan_product_resource_bindings_v2", scope, MAX_BINDINGS)
    catalog_map = _one_by(catalog, "salla_product_id")
    profile_map = _one_by(profiles, "salla_product_id")
    aliases = sorted(set(ids) | {str(row.get(key)) for row in catalog
                               for key in ("id", "mezan_product_id") if row.get(key)})
    definitions = await _bounded(db, "mezan_bundle_definitions_v2", {
        "user_id": owner_id, "product_type": "composite",
        "product_id": {"$in": aliases}}, len(aliases))
    composite = {str(row.get("product_id")) for row in definitions}
    resource_ids = sorted({str(row["resource_id"]) for row in option_rows + product_rows
                           if row.get("resource_id")})
    resources = _one_by(await _bounded(db, "mezan_cost_resources_v2", {
        "user_id": owner_id, "id": {"$in": resource_ids}}, len(resource_ids)), "id") if resource_ids else {}
    bundle_inputs = None
    bundle_roots = {pid for pid in ids if pid in composite}
    if bundle_roots:
        try:
            bundle_inputs = await _selected_bundle_inputs(
                db, owner_id, bundle_roots, definitions, catalog_map, profile_map,
                option_rows, product_rows)
        except (ValueError, TypeError, KeyError, OverflowError):
            # Do not invalidate independent ordinary product costs.
            bundle_inputs = None
    results = []
    for item in items:
        pid = item["product_id"]
        product = catalog_map.get(pid)
        identifiers = {pid}
        if product is not None:
            identifiers.update(str(product[key]) for key in ("id", "mezan_product_id") if product.get(key))
        if identifiers & composite:
            projected = {"status": "unavailable", "cost_sar": None,
                         "reason": "composite_cost_required"}
            if bundle_inputs is not None and pid in bundle_roots:
                from current_bundle_reporting_estimate import _build_line_cost
                try:
                    native = _build_line_cost(item, pid, *bundle_inputs)
                    projected = project_native_cost(native, quantity=item["quantity"])
                    if projected["status"] == "unavailable":
                        projected["reason"] = "composite_cost_incomplete"
                except (ValueError, TypeError, KeyError, OverflowError):
                    pass
        elif product is None:
            projected = {"status": "unavailable", "cost_sar": None,
                         "reason": "catalog_cost_missing"}
        else:
            native = calculate_catalog_line_cost(
                item, product=enrich_current_salla_cost(product), profile=profile_map.get(pid),
                product_bindings=[row for row in product_rows if str(row.get("salla_product_id")) == pid],
                option_bindings=[row for row in option_rows if str(row.get("salla_product_id")) == pid],
                resources=resources)
            projected = project_native_cost(native, quantity=item["quantity"])
        results.append({"product_id": pid, "variant_id": item["variant_id"],
                        "quantity": item["quantity"], **projected})
    if await get_product_cost_revision(db, owner_id) != before:
        raise OfferUnavailable("cost_revision_changed")
    return {"source": "mezan_current_catalog_cost", "revision": before,
            "lines": results, "internal_only": True, "currency": "SAR"}


def estimate_offers(*, merchandise_gross_sar, cost_evidence, carrier_expense_sar,
                    payment_percent_all_in, payment_fixed_all_in_sar, vat_percent,
                    extra_direct_cost_sar, authorized_rates=APPROVED_RATES,
                    free_shipping_min_gross=FREE_SHIPPING_THRESHOLD):
    """Compare permitted scenarios, for a domestic all-standard-tax basket.

    Inputs are verified server facts from pricing/fee configuration, not the
    conversational model. Percent+fixed fee is only supported when the native
    provider's verified fee basis is total collected and VAT-inclusive.
    Costs are conservatively charged as recorded, without assumed VAT credits.
    Unknown cost or fee never becomes zero; the price estimate still exists.
    No historical averages authorize a new order or final price.
    """
    merchandise = _decimal(merchandise_gross_sar)
    minimum = _decimal(free_shipping_min_gross)
    tax = _decimal(vat_percent, maximum=Decimal("100"))
    shipping = _decimal(carrier_expense_sar)
    extra = _decimal(extra_direct_cost_sar)
    pct = _decimal(payment_percent_all_in, maximum=Decimal("100"))
    fixed = _decimal(payment_fixed_all_in_sar)
    if (merchandise is None or merchandise <= 0 or minimum is None
            or type(authorized_rates) is not tuple or not authorized_rates
            or len(authorized_rates) > 3 or 0 not in authorized_rates
            or any(type(rate) is not int or rate not in APPROVED_RATES for rate in authorized_rates)
            or len(set(authorized_rates)) != len(authorized_rates)):
        raise OfferUnavailable("invalid_authorized_offer_terms")
    merchandise = _round(merchandise)
    evidence = cost_evidence if type(cost_evidence) is dict else {}
    lines = evidence.get("lines")
    complete = (evidence.get("source") == "mezan_current_catalog_cost"
                and evidence.get("internal_only") is True and evidence.get("currency") == "SAR"
                and type(lines) is list and 1 <= len(lines) <= MAX_LINES)
    amounts = []
    provisional = False
    if complete:
        for row in lines:
            if type(row) is not dict or row.get("status") not in ("complete", "provisional"):
                complete = False
                break
            amount = _decimal(row.get("cost_sar"))
            if amount is None:
                complete = False
                break
            provisional |= row["status"] == "provisional"
            amounts.append(amount)
    product_cost = sum(amounts, Decimal(0)) if complete else None
    if product_cost is not None and product_cost > MAX_AMOUNT:
        product_cost = None
    scenarios = []
    for rate in sorted(authorized_rates):
        discount = _round(merchandise * Decimal(rate) / 100)
        for free in (False, True) if merchandise >= minimum else (False,):
            customer_shipping = Decimal(0) if free else CUSTOMER_SHIPPING
            total = _round(merchandise - discount + customer_shipping)
            net = _round(total / (1 + tax / 100)) if tax is not None else None
            fee = _round(total * pct / 100 + fixed) if pct is not None and fixed is not None else None
            profit = (_round(net - product_cost - shipping - fee - extra)
                      if all(value is not None for value in (net, product_cost, shipping, fee, extra)) else None)
            quality = "unknown" if profit is None else "provisional" if provisional else "estimated"
            # A useful intermediate margin even if the payment rail or a
            # direct expense has not yet been verified. Unknown amounts
            # remain null; this is expressly NOT the full contribution.
            missing = [key for key, value in (
                ("product_cost", product_cost), ("carrier_cost", shipping),
                ("payment_fee", fee), ("other_direct_cost", extra), ("tax_basis", tax),
            ) if value is None]
            recorded_margin = (_round(net - product_cost - sum(
                (x for x in (shipping, fee, extra) if x is not None), Decimal(0)))
                if net is not None and product_cost is not None else None)
            scenarios.append({"discount_percent": rate, "free_shipping": free,
                              "discount_sar": _text(discount),
                              "customer_shipping_sar": _text(customer_shipping),
                              "customer_total_estimate_sar": _text(total),
                              "net_revenue_sar": _text(net),
                              "payment_fee_estimate_sar": _text(fee),
                              "contribution_estimate_sar": _text(profit),
                              "recorded_component_margin_sar": _text(recorded_margin),
                              "unverified_cost_components": missing,
                              "profit_quality": quality,
                              "profitable_estimate": None if profit is None else profit > 0,
                              "can_commit_offer": False})
    return {"status": "estimate_only", "internal_only": True,
            "product_cost_sar": _text(product_cost),
            "carrier_expense_sar": _text(shipping), "extra_direct_cost_sar": _text(extra),
            "scenarios": scenarios, "provider_quote_required": True,
            "can_create_order": False}


def dialogue_projection(plan):
    """Only proposed customer amounts and advisory eligibility leave planner."""
    return {"status": "estimate_only", "provider_quote_required": True,
            "can_create_order": False,
            "offers": [{key: row[key] for key in (
                "discount_percent", "free_shipping", "discount_sar",
                "customer_shipping_sar", "customer_total_estimate_sar",
                "profit_quality", "profitable_estimate", "can_commit_offer")}
                for row in plan["scenarios"]]}
