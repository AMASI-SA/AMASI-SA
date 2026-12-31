"""Pure catalog comparisons over one synthetic net-after-safety source.

The scratch projections below are neither inventory reservations nor published
listings. Only the fixed demo uses them; no persistence or transport is attached.
"""
from copy import deepcopy

from .catalog import listing_identity, plan_listing
from .contract import CHANNELS, ContractError, identity
from .fulfillment import ZERO_EFFECTS

SOURCE = "synthetic_shared_net_atp"
CASE_IDS = ("create", "update", "unchanged", "held", "channel_failure")


def native_listing_key(value):
    # The merchant SKU identifies the provider listing. Internal product/variant
    # bindings are evidence about that listing, not additional listing keys.
    return identity([value.get(name) for name in ("channel", "seller_id", "sku")])


_native_key = native_listing_key


def _source(snapshot):
    expected = {"synthetic", "source", "generation", "already_net", "safety_stock_applied",
                "platform_inventory", "net_available_after_safety"}
    if (not isinstance(snapshot, dict) or set(snapshot) != expected
            or snapshot.get("synthetic") is not True or snapshot.get("source") != SOURCE
            or snapshot.get("already_net") is not True or snapshot.get("safety_stock_applied") is not True
            or snapshot.get("platform_inventory") is not False
            or not isinstance(snapshot.get("generation"), str) or not snapshot["generation"].strip()):
        raise ContractError("catalog_shared_source_unproven")
    values = snapshot.get("net_available_after_safety")
    if (not isinstance(values, dict) or not 1 <= len(values) <= 100
            or any(not isinstance(sku, str) or not sku.strip()
                   or (units is not None and (type(units) is not int or not 0 <= units <= 1000000))
                   for sku, units in values.items())):
        raise ContractError("catalog_shared_source_unproven")
    return deepcopy(snapshot)


def _parts(product):
    parts = product.get("components") if isinstance(product, dict) else None
    if (not isinstance(parts, list) or not 1 <= len(parts) <= 30
            or any(not isinstance(row, dict) or not isinstance(row.get("component_sku"), str)
                   or not row["component_sku"].strip() or type(row.get("units_per_product")) is not int
                   or not 1 <= row["units_per_product"] <= 10000 for row in parts)
            or len({row["component_sku"] for row in parts}) != len(parts)):
        raise ContractError("catalog_components_unproven")
    return deepcopy(parts)


def _availability(product, snapshot, used):
    values = snapshot["net_available_after_safety"]
    parts, capacities = _parts(product), []
    rows = []
    for part in parts:
        sku, units = part["component_sku"], part["units_per_product"]
        net = values.get(sku)
        rows.append({**part, "net_available_after_safety": net})
        capacities.append(None if net is None else (net - used.get(sku, 0)) // units)
    bound = None if any(value is None for value in capacities) else min(capacities)
    return {"synthetic": True, "source": SOURCE, "generation": snapshot["generation"],
        "already_net": True, "safety_stock_applied": True,
        "product_id": product.get("product_id"), "variant_id": product.get("variant_id"),
        "available_to_promise": bound, "offer_quantity": product.get("preview_offer_quantity"), "components": rows}


def _existing(channel, product, context, availability, mode, projected):
    key = _native_key(listing_identity(channel, product, context))
    if key in projected:
        return deepcopy(projected[key])
    row = {"synthetic": True, "observed": True, "exists": False,
           "identity": listing_identity(channel, product, context)}
    if mode in ("update", "unchanged"):
        desired = plan_listing(channel, deepcopy(product), deepcopy(context), row, deepcopy(availability))["desired"]
        row.update(exists=True, snapshot=deepcopy(desired), listing_status="approved",
                   provider_ids={"content_id": 123})
        if mode == "update":
            row["snapshot"]["price"] = {"amount": "90.00", "currency": "SAR"}
            row["snapshot"]["description"] = "Earlier synthetic description"
    return row


def _prepare_exposure(case_id, products, contexts, snapshot, projected, observed_listings):
    entries, observation_rows, requests = {}, {}, []
    for channel in CHANNELS:
        rows, native_seen = [], set()
        try:
            for product in products:
                current = deepcopy(product)
                if case_id == "held":
                    current["identifier"] = None
                context = deepcopy(contexts[(channel, product["product_id"])])
                binding = listing_identity(channel, current, context)
                key = _native_key(binding)
                physical = _availability(current, snapshot, {})
                if key in projected:
                    previous = deepcopy(projected[key])
                elif observed_listings is not None:
                    previous = deepcopy(observed_listings.get(key))
                else:
                    previous = _existing(channel, current, context, physical, case_id, {})
                witnessed = (isinstance(previous, dict) and previous.get("synthetic") is True
                    and previous.get("observed") is True and previous.get("identity") == binding)
                quantity = None
                if witnessed and previous.get("exists") is False:
                    quantity = 0
                elif witnessed and previous.get("exists") is True and isinstance(previous.get("snapshot"), dict):
                    value = previous["snapshot"].get("quantity")
                    quantity = value if type(value) is int and 0 <= value <= 1000000 else None
                observation = {"synthetic": True, "observed": witnessed, "identity": deepcopy(binding),
                    "components": _parts(current), "quantity": quantity}
                # Two proven-absent mappings cannot consume stock, even if their
                # native SKU mapping collides. The channel still fails below.
                if key not in observation_rows or quantity != 0 or observation_rows[key]["quantity"] != 0:
                    observation_rows[key] = observation
                if key in native_seen:
                    raise ContractError("catalog_native_listing_collision")
                native_seen.add(key)
                plan = plan_listing(channel, deepcopy(current), deepcopy(context), deepcopy(previous), deepcopy(physical))
                request = {"identity": deepcopy(binding), "components": _parts(current),
                    "quantity": current.get("preview_offer_quantity"),
                    "eligible": not any(code != "catalog_net_atp_unproven" for code in plan["blockers"])}
                rows.append({"product": current, "context": context, "previous": previous,
                             "physical": physical, "request": request})
            entries[channel] = {"entries": rows, "error": None}
            requests.extend(row["request"] for row in rows)
        except Exception as error:
            code = "catalog_native_listing_collision" if isinstance(error, ContractError) and str(error) == "catalog_native_listing_collision" else "catalog_channel_preview_unavailable"
            entries[channel] = {"entries": [], "error": code}
    observations = {"synthetic": True, "complete": True, "generation": snapshot["generation"],
                    "listings": list(observation_rows.values())}
    return entries, observations, requests


def _public_source(snapshot, used, products, read_count, exposure):
    resources = []
    for original in exposure["resources"]:
        row = deepcopy(original)
        sku, net, existing = row["component_sku"], row["net_available_after_safety"], row["existing_offer_units"]
        additional = used.get(sku, 0)
        total = None if existing is None else existing + additional
        row.update(additional_offer_units=additional, proposed_offer_units=additional,
                   total_offer_units=total, remaining_units=None if net is None or total is None else net - total)
        resources.append(row)
    return {"source": SOURCE, "generation": snapshot["generation"], "already_net": True,
        "safety_stock_applied": True, "read_count": read_count, "allocation_effect": False,
        "distribution_policy_proved": exposure["policy_proved"], "observations_complete": exposure["observations_complete"],
        "products": [{"product_id": product["product_id"], "kind": product["kind"],
                      "components": deepcopy(product["components"])} for product in products],
        "resources": resources}


def _evaluate(case_id, products, contexts, snapshot, *, projected=None, failure_channel=None, planner=None,
              observed_listings=None, published_observations=None, distribution_policy=None):
    from .catalog_exposure import analyze_catalog_exposure
    planner = planner or plan_listing
    projection = deepcopy(projected or {})
    entries, auto_observations, requests = _prepare_exposure(case_id, products, contexts, snapshot, projection, observed_listings)
    observations = deepcopy(published_observations) if published_observations is not None else auto_observations
    exposure = analyze_catalog_exposure(snapshot, observations, requests, distribution_policy)
    decisions = {_native_key(row["identity"]): row for row in exposure["decisions"]}
    used, channels, seen = {}, [], set()
    applied = set()
    for channel in CHANNELS:
        channel_used, channel_projection = deepcopy(used), deepcopy(projection)
        drafts, native_seen, channel_applied = [], set(), set()
        try:
            if entries[channel]["error"]:
                raise ContractError(entries[channel]["error"])
            for index, candidate in enumerate(entries[channel]["entries"]):
                if case_id == "channel_failure" and channel == failure_channel and index == 1:
                    raise ContractError("synthetic_catalog_channel_failure")
                current, context = deepcopy(candidate["product"]), deepcopy(candidate["context"])
                native_key = _native_key(listing_identity(channel, current, context))
                if native_key in native_seen:
                    raise ContractError("catalog_native_listing_collision")
                native_seen.add(native_key)
                available = deepcopy(candidate["physical"])
                decision = deepcopy(decisions[native_key])
                available["available_to_promise"] = decision["allowed_ceiling"]
                previous = deepcopy(candidate["previous"])
                plan = planner(channel, current, context, deepcopy(previous), deepcopy(available))
                if (not isinstance(plan, dict) or plan.get("synthetic") is not True
                        or plan.get("operational_effect") is not False or plan.get("sendable") is not False
                        or plan.get("authorization_proven") is not False
                        or plan.get("identity") != listing_identity(channel, current, context)):
                    raise ContractError("catalog_plan_contract_unproven")
                key = _native_key(plan["identity"])
                if key in seen or any(_native_key(row["identity"]) == key for row in drafts):
                    raise ContractError("catalog_duplicate_draft_identity")
                plan["quantity_exposure"] = decision
                if decision["blockers"]:
                    plan["action"], plan["status"] = "held", "held"
                    plan["requirements"].append({"field": "quantity_exposure", "status": "unproven",
                                                  "evidence": deepcopy(decision["blockers"])})
                if plan.get("action") == "held":
                    plan["blockers"] = sorted(set(plan["blockers"] + decision["blockers"]))
                if isinstance(previous, dict) and previous.get("exists") is True:
                    channel_projection[key] = deepcopy(previous)
                if plan.get("action") in ("create", "update", "unchanged") and plan.get("status") == "proved_synthetic":
                    quantity = plan.get("desired", {}).get("quantity")
                    bound = available["available_to_promise"]
                    if type(quantity) is not int or bound is None or not 0 <= quantity <= bound:
                        raise ContractError("catalog_plan_quantity_unproven")
                    prior_quantity = decision["existing_quantity"]
                    if type(prior_quantity) is not int:
                        raise ContractError("catalog_existing_exposure_unproven")
                    increase = max(0, quantity - prior_quantity)
                    for part in _parts(current):
                        sku = part["component_sku"]
                        channel_used[sku] = channel_used.get(sku, 0) + increase * part["units_per_product"]
                    channel_projection[key] = {"synthetic": True, "observed": True, "exists": True,
                        "identity": deepcopy(plan["identity"]), "snapshot": deepcopy(plan["desired"]),
                        "listing_status": "approved", "provider_ids": {"content_id": 123}}
                    channel_applied.add(key)
                elif plan.get("action") != "held":
                    raise ContractError("catalog_plan_action_unproven")
                drafts.append(deepcopy(plan))
            used, projection = channel_used, channel_projection
            applied.update(channel_applied)
            seen.update(_native_key(row["identity"]) for row in drafts)
            channels.append({"channel": channel, "status": "ok", "error_code": None, "blockers": [], "drafts": drafts})
        except Exception as error:
            # The whole channel scratch transaction is discarded; independent
            # channels keep their results. Diagnostics never enter the response;
            # process cancellation and other BaseException signals still escape.
            code = "catalog_native_listing_collision" if isinstance(error, ContractError) and str(error) == "catalog_native_listing_collision" else "catalog_channel_preview_unavailable"
            channels.append({"channel": channel, "status": "error", "error_code": code,
                             "blockers": [code], "drafts": []})
    return channels, used, projection, exposure, observations, applied


def preview_catalog_case(case_id, products, contexts, shared_source, *, read_count=1, failure_channel=None, planner=None,
                         observed_listings=None, published_observations=None, distribution_policy=None):
    if case_id not in CASE_IDS:
        raise ContractError("catalog_case_unknown")
    snapshot = _source(shared_source)
    if (not isinstance(products, list) or not 1 <= len(products) <= 100
            or any(not isinstance(row, dict) or not isinstance(row.get("product_id"), str)
                   or not isinstance(row.get("variant_id"), (str, type(None))) for row in products)
            or len({(row.get("product_id"), row.get("variant_id")) for row in products}) != len(products)):
        raise ContractError("catalog_products_invalid")
    before = deepcopy(shared_source)
    channels, used, projected, exposure, observations, applied = _evaluate(case_id, products, contexts, snapshot,
        failure_channel=failure_channel, planner=planner, observed_listings=observed_listings,
        published_observations=published_observations, distribution_policy=distribution_policy)
    replay_observations = deepcopy(observations)
    replay_rows = [row for row in replay_observations.get("listings", []) if _native_key(row.get("identity", {})) not in applied]
    observed_by_key = {_native_key(row["identity"]): row for row in observations.get("listings", [])}
    for key in applied:
        row = projected[key]
        witnessed = observed_by_key[key]
        # Applying a scratch reduction is not a provider acknowledgement. Keep
        # its old exposure for every replay; positive proposals count as well.
        quantity = max(witnessed["quantity"], row["snapshot"]["quantity"])
        replay_rows.append({"synthetic": True, "observed": True, "identity": deepcopy(row["identity"]),
            "components": deepcopy(witnessed["components"]), "quantity": quantity})
    replay_observations["listings"] = replay_rows
    repeated, _, repeated_projection, _, _, _ = _evaluate(case_id, products, contexts, snapshot,
        projected=projected, failure_channel=failure_channel, planner=planner, observed_listings=observed_listings,
        published_observations=replay_observations, distribution_policy=distribution_policy)
    keys = lambda values: sorted(identity(row["identity"]) for channel in values for row in channel["drafts"])
    return {"id": case_id, "title": case_id, "source": _public_source(snapshot, used, products, read_count, exposure),
        "channels": channels, "source_unchanged": shared_source == before,
        "replay": {"same_identities": keys(channels) == keys(repeated),
            "no_duplicate_drafts": len(projected) == len(repeated_projection) == len(set(repeated_projection)),
            "applied_drafts_before": len(projected), "applied_drafts_after": len(repeated_projection),
            "actions_after_replay": [{"channel": channel["channel"], "actions": [row["action"] for row in channel["drafts"]]}
                                     for channel in repeated]}}


def build_catalog_demo(*, source_reader=None):
    from .catalog_fixtures import catalog_inputs, catalog_distribution_policy, shared_catalog_source
    from .noon_handover_preview import build_noon_handover_demo
    reader = source_reader or shared_catalog_source
    # Load the authority once for the entire request, including every comparison
    # and replay. The source already excludes reservations and safety stock.
    snapshot = _source(reader())
    products, contexts = catalog_inputs()
    policy = catalog_distribution_policy(products, contexts, snapshot)
    cases = [preview_catalog_case(name, products, contexts, snapshot, read_count=1,
        failure_channel="noon_ksa" if name == "channel_failure" else None, distribution_policy=policy) for name in CASE_IDS]
    return {"mode": "synthetic_catalog_preview", "contract_version": "synthetic-catalog-v1",
        "synthetic": True, "operational_effect": False, "authorization_proven": False,
        "effects": dict(ZERO_EFFECTS), "cases": cases, "noon_handover": build_noon_handover_demo(),
        "release_blockers": ["catalog_native_schema_and_grants_unproven", "catalog_media_and_identifiers_unproven",
            "catalog_processing_and_offer_approval_unproven", "catalog_operational_stock_authority_unapproved",
            "catalog_live_publication_approval_required"]}
