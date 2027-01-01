"""Pure listing-exposure analysis over one already-net synthetic ATP source.

Existing native listings count first, including unchanged and ineligible plans.
Only proved positive deltas are considered. No quota, reservation, reduction
confirmation, provider call, inventory read or writing authority is inferred.
"""
from copy import deepcopy

from .contract import CHANNELS, ContractError, identity
from .fulfillment import preview_flags

MAX_RECORDS = 200


def _text(value, limit=200):
    return (isinstance(value, str) and 0 < len(value) <= limit and value == value.strip()
            and not any(ord(char) < 32 for char in value))


def _quantity(value):
    return value if type(value) is int and 0 <= value <= 1000000 else None


def _native_key(value):
    if (not isinstance(value, dict) or value.get("channel") not in CHANNELS
            or not _text(value.get("seller_id"), 80) or not _text(value.get("sku"), 100)):
        return None
    return identity(value["channel"], value["seller_id"], value["sku"])


def _identity(value):
    if (_native_key(value) is None or not _text(value.get("product_id")) or "variant_id" not in value
            or (value["variant_id"] is not None and not _text(value["variant_id"]))):
        return None
    options = value.get("options")
    if (not isinstance(options, list) or len(options) > 20
            or any(not isinstance(row, dict) or not _text(row.get("name"), 100) or not _text(row.get("value"), 100) for row in options)
            or len({row["name"] for row in options}) != len(options)):
        return None
    return {"channel": value["channel"], "seller_id": value["seller_id"], "product_id": value["product_id"],
            "sku": value["sku"], "variant_id": value["variant_id"],
            "options": sorted(({"name": row["name"], "value": row["value"]} for row in options), key=lambda row: (row["name"], row["value"]))}


def _parts(value):
    if (not isinstance(value, list) or not 1 <= len(value) <= 30
            or any(not isinstance(row, dict) or not _text(row.get("component_sku"))
                   or type(row.get("units_per_product")) is not int or not 1 <= row["units_per_product"] <= 10000 for row in value)
            or len({row["component_sku"] for row in value}) != len(value)):
        return None
    return dict(sorted((row["component_sku"], row["units_per_product"]) for row in value))


def _source(value):
    if (not isinstance(value, dict) or value.get("synthetic") is not True
            or value.get("source") != "synthetic_shared_net_atp" or not _text(value.get("generation"))
            or value.get("already_net") is not True or value.get("safety_stock_applied") is not True
            or value.get("platform_inventory") is not False):
        raise ContractError("catalog_exposure_source_unproven")
    resources = value.get("net_available_after_safety")
    if (not isinstance(resources, dict) or not 1 <= len(resources) <= 100
            or any(not _text(sku) or (units is not None and _quantity(units) is None) for sku, units in resources.items())):
        raise ContractError("catalog_exposure_source_unproven")
    return deepcopy(resources)


def reconcile_catalog_observations(source, observed_listings, published_observations):
    """Collect both supplied views before any request or channel is prepared.

    Only the explicit bulk can attest coverage. A listing map, including every
    requested product, cannot establish that no other listing exists. Versions
    disagreeing on quantity, binding or old BOM are retained for the analyzer.
    """
    _source(source)
    if observed_listings is not None and (
            not isinstance(observed_listings, dict) or len(observed_listings) > MAX_RECORDS):
        raise ContractError("catalog_exposure_observations_invalid")
    bulk = published_observations
    if bulk is not None and (not isinstance(bulk, dict)
            or not isinstance(bulk.get("listings"), list) or len(bulk["listings"]) > MAX_RECORDS):
        raise ContractError("catalog_exposure_observations_invalid")
    header = (isinstance(bulk, dict) and bulk.get("synthetic") is True
              and bulk.get("generation") == source["generation"])
    rows, bindings = {}, {}

    def append(binding, parts, quantity, witnessed):
        canonical = _identity(binding)
        # Retain a usable native key even when its internal binding is invalid.
        # Invalid/unscoped rows must introduce uncertainty, never disappear.
        if canonical is None:
            canonical = ({name: binding.get(name) for name in ("channel", "seller_id", "sku")}
                         if _native_key(binding) is not None else {})
        components = _parts(parts)
        row = {"synthetic": True, "observed": bool(witnessed), "identity": canonical,
            "components": ([{"component_sku": sku, "units_per_product": units}
                            for sku, units in components.items()] if components is not None else None),
            "quantity": _quantity(quantity)}
        rows[identity(row)] = row
        # Deduplicate equivalent records before applying the combined bound.
        # Never truncate extra listings while claiming complete coverage.
        if len(rows) > MAX_RECORDS:
            raise ContractError("catalog_exposure_observations_invalid")

    for value in bulk["listings"] if bulk is not None else []:
        value = value if isinstance(value, dict) else {}
        witnessed = header and value.get("synthetic") is True and value.get("observed") is True
        append(value.get("identity"), value.get("components"), value.get("quantity"), witnessed)
        binding = _identity(value.get("identity"))
        if witnessed and binding is not None:
            bindings.setdefault(identity(binding), []).append(deepcopy(value.get("components")))

    for value in (observed_listings or {}).values():
        value = value if isinstance(value, dict) else {}
        binding = _identity(value.get("identity"))
        snapshot = value.get("snapshot") if isinstance(value.get("snapshot"), dict) else {}
        witnessed = (value.get("synthetic") is True and value.get("observed") is True
                     and type(value.get("exists")) is bool
                     and ("generation" not in value or value["generation"] == source["generation"]))
        quantity = snapshot.get("quantity") if value.get("exists") is True else None
        if value.get("exists") is False:
            quantity = 0
            if "quantity" in snapshot and _quantity(snapshot["quantity"]) != 0:
                quantity = None
        parts = [value["components"]] if "components" in value else []
        if "components" in snapshot:
            parts.append(snapshot["components"])
        if not parts and binding is not None:
            # The other supplied view can prove this exact old binding's BOM.
            # The desired product's current components are never substituted.
            parts = bindings.get(identity(binding), [])
        for components in parts or [None]:
            append(value.get("identity"), components, quantity, witnessed)
    return {"synthetic": True, "complete": bool(header and bulk.get("complete") is True),
            "generation": source["generation"], "listings": list(rows.values())}


def _request_groups(requests):
    if not isinstance(requests, list) or len(requests) > MAX_RECORDS:
        raise ContractError("catalog_exposure_requests_invalid")
    groups = {}
    for source in requests:
        canonical = _identity(source.get("identity")) if isinstance(source, dict) else None
        if canonical is None:
            raise ContractError("catalog_exposure_request_identity_unproven")
        row = {"identity": canonical, "components": _parts(source.get("components")),
               "quantity": _quantity(source.get("quantity")), "eligible": source.get("eligible") is True}
        groups.setdefault(_native_key(canonical), {})[identity(row)] = row
    return groups


def _observation_groups(observations, generation):
    rows = observations.get("listings") if isinstance(observations, dict) else None
    if not isinstance(rows, list) or len(rows) > MAX_RECORDS:
        raise ContractError("catalog_exposure_observations_invalid")
    header = observations.get("synthetic") is True and observations.get("generation") == generation
    groups, unscoped = {}, []
    for source in rows:
        source = source if isinstance(source, dict) else {}
        canonical, components = _identity(source.get("identity")), _parts(source.get("components"))
        quantity = _quantity(source.get("quantity"))
        row = {"identity": canonical, "components": components, "quantity": quantity,
            "proved": header and source.get("synthetic") is True and source.get("observed") is True
                      and canonical is not None and components is not None and quantity is not None}
        key = _native_key(source.get("identity"))
        if key is None:
            unscoped.append(row)
        else:
            groups.setdefault(key, {})[identity(row)] = row
    return groups, unscoped, header and observations.get("complete") is True


def _policy_groups(policy, generation):
    proved = (isinstance(policy, dict) and policy.get("synthetic") is True and policy.get("approved") is True
              and policy.get("source") == "synthetic_listing_distribution_policy" and policy.get("generation") == generation
              and isinstance(policy.get("targets"), list) and len(policy["targets"]) <= MAX_RECORDS)
    groups = {}
    if proved:
        for source in policy["targets"]:
            if not isinstance(source, dict):
                continue
            key = _native_key(source.get("identity"))
            if key is not None:
                row = {"identity": _identity(source["identity"]), "quantity": _quantity(source.get("quantity"))}
                groups.setdefault(key, {})[identity(row)] = row
    return groups, bool(proved)


def analyze_catalog_exposure(source, observations, requests, policy):
    """Return specific allowed proposals, never independently reusable quotas.

    allowed_ceiling is the requested quantity when its complete increase is
    proved collectively. Otherwise it is the known nonincreasing baseline, or
    null. Reductions never credit capacity before provider confirmation.
    """
    net = _source(source)
    request_groups = _request_groups(requests)
    observed, unscoped, complete = _observation_groups(observations, source["generation"])
    targets, policy_proved = _policy_groups(policy, source["generation"])
    skus = set(net)
    for groups in (request_groups, observed):
        for versions in groups.values():
            for row in versions.values():
                skus.update(row["components"] or {})
    for row in unscoped:
        skus.update(row["components"] or {})
    known = dict.fromkeys(skus, 0)
    uncertain = set() if complete else set(skus)
    existing = {}

    def unknown(rows):
        for row in rows:
            uncertain.update(skus if row["components"] is None else row["components"])

    for key, versions in observed.items():
        row = next(iter(versions.values()))
        if len(versions) == 1 and row["proved"]:
            existing[key] = row
            for sku, units in row["components"].items():
                known[sku] += row["quantity"] * units
        elif all(version["proved"] and version["quantity"] == 0 for version in versions.values()):
            # Every binding proves zero consumption. Its identity conflict can
            # still hold the native draft, without hiding independent stock.
            # A positive, unknown or unproved version never takes this path.
            continue
        else:
            unknown(versions.values())
    unknown(unscoped)
    # A bulk flag does not convert a missing candidate row into proof of absence.
    for key, versions in request_groups.items():
        if key not in observed:
            unknown(versions.values())
    decisions, candidates = [], []
    for key in sorted(request_groups):
        versions = request_groups[key]
        row = versions[min(versions)]
        parts = row["components"]
        previous = existing.get(key)
        same_identity = previous is not None and previous["identity"] == row["identity"]
        current = previous["quantity"] if same_identity else None
        limits = [None if net.get(sku) is None else net[sku] // units for sku, units in (parts or {}).items()]
        theoretical = min(limits) if limits and all(value is not None for value in limits) else None
        decision = {"identity": deepcopy(row["identity"]), "theoretical_limit": theoretical,
            "existing_quantity": current, "requested_quantity": row["quantity"],
            "allowed_ceiling": current, "blockers": []}
        errors = decision["blockers"]
        if len(versions) != 1:
            errors.append("catalog_request_identity_conflict")
            decision["allowed_ceiling"] = None
        if row["quantity"] is None:
            errors.append("catalog_requested_quantity_unproven")
            decision["allowed_ceiling"] = None
        if current is None:
            errors.append("catalog_existing_quantity_unproven")
            if key in observed and len(observed[key]) != 1:
                errors.append("catalog_existing_listing_conflict")
            elif previous is not None:
                errors.append("catalog_existing_binding_conflict")
        if previous is not None and (not same_identity or previous["components"] != parts):
            errors.append("catalog_existing_binding_conflict")
            # Equal product quantity is not a safe baseline for a different BOM.
            # Old exposure stays on its old components; the new binding is held.
            decision["allowed_ceiling"] = None
        nonincreasing = current is not None and row["quantity"] is not None and row["quantity"] <= current
        if not nonincreasing:
            if parts is None:
                errors.append("catalog_exposure_components_unproven")
            if not row["eligible"]:
                errors.append("catalog_request_ineligible")
            if not policy_proved:
                errors.append("catalog_distribution_policy_unproven")
            else:
                target_versions = targets.get(key, {})
                target = next(iter(target_versions.values())) if len(target_versions) == 1 else None
                if len(target_versions) > 1:
                    errors.append("catalog_distribution_target_conflict")
                elif target is None or target["identity"] != row["identity"] or target["quantity"] is None:
                    errors.append("catalog_distribution_target_unproven")
                elif row["quantity"] is not None and row["quantity"] > target["quantity"]:
                    errors.append("catalog_distribution_target_exceeded")
            if parts is not None:
                if any(net.get(sku) is None for sku in parts):
                    errors.append("catalog_net_available_unproven")
                if any(sku in uncertain for sku in parts):
                    errors.append("catalog_existing_exposure_unproven")
            if not errors:
                candidates.append((decision, parts, row["quantity"] - current))
        decisions.append(decision)
    proposed = dict.fromkeys(skus, 0)
    for _, parts, delta in candidates:
        for sku, units in parts.items():
            proposed[sku] += delta * units
    over = {sku for sku, units in proposed.items() if units and units > net[sku] - known[sku]}
    additional = dict.fromkeys(skus, 0)
    for decision, parts, delta in candidates:
        if any(sku in over for sku in parts):
            decision["blockers"].append("catalog_exposure_capacity_exceeded")
        else:
            decision["allowed_ceiling"] = decision["requested_quantity"]
            for sku, units in parts.items():
                additional[sku] += delta * units
    for decision in decisions:
        decision["blockers"] = sorted(set(decision["blockers"]))
    resources = []
    for sku in sorted(skus):
        exposure = None if sku in uncertain else known[sku]
        total = None if exposure is None else exposure + additional[sku]
        resources.append({"component_sku": sku, "net_available_after_safety": net.get(sku),
            "existing_offer_units": exposure, "known_existing_subtotal": known[sku],
            "additional_offer_units": additional[sku], "total_offer_units": total,
            "remaining_units": None if total is None or net.get(sku) is None else net[sku] - total})
    return {"mode": "synthetic_catalog_exposure", **preview_flags(), "source_generation": source["generation"],
            "policy_proved": policy_proved, "observations_complete": complete,
            "decisions": decisions, "resources": resources, "allocation_effect": False, "reservation_effect": False}
