"""Pure isolated journey from sanitized native reads to synthetic proposals.

No provider, database, stock, shipping, Salla or accounting writer is imported.
Missing native evidence remains missing unless separately labelled synthetic
enrichment supplies it. The shared ProposalStore alone owns pool allocation.
"""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal, InvalidOperation

from .contract import CHANNELS, ContractError, identity
from .impact import lifecycle_issue, mapping_identity, matching_components, preview_impact

_CANONICAL = frozenset({"pending", "confirmed", "partially_shipped", "shipped", "cancelled", "partially_returned", "returned"})
_TRENDYOL = {"Created": "confirmed", "Picking": "confirmed", "Invoiced": "confirmed", "Awaiting": "pending", "Verified": "pending",
             "Shipped": "shipped", "Delivered": "shipped", "Cancelled": "cancelled", "UnSupplied": "cancelled"}
_ORDER_FIELDS = ("external_order_id", "package_id", "status", "currency", "occurred_at", "fulfillment")
_LINE_FIELDS = ("external_line_id", "seller_sku", "quantity", "shipped_quantity", "cancelled_quantity", "returned_quantity", "unit_price", "variant_id", "listing_id", "options")
_FILL_LINE = frozenset({"quantity", "shipped_quantity", "cancelled_quantity", "returned_quantity", "unit_price", "variant_id", "listing_id", "options", "seller_sku"})
_MAX_AGGREGATED_RECORDS = 200


def _id(value):
    return isinstance(value, str) and 0 < len(value) <= 200 and value == value.strip() and not any(ord(char) < 32 for char in value)


def _order_key(channel, seller, order):
    if not isinstance(order, dict) or not _id(order.get("external_order_id")):
        return None
    package = order.get("package_id")
    if package is not None and not _id(package):
        return None
    return identity(channel, seller, order["external_order_id"], package)


def _copy_native(source):
    if not isinstance(source, dict):
        return {"external_order_id": None, "package_id": None, "lines": None}
    order = {key: deepcopy(source.get(key)) for key in _ORDER_FIELDS}
    order["review_required"] = source.get("review_required") is True or source.get("review_status") == "conflicted"
    lines = source.get("lines")
    order["lines"] = [{key: deepcopy(line.get(key)) for key in _LINE_FIELDS} if isinstance(line, dict) else None
                      for line in lines] if isinstance(lines, list) and len(lines) <= 100 else None
    return order


def _money(value):
    if value is None or isinstance(value, bool) or len(str(value)) > 80:
        return None
    try:
        amount = Decimal(str(value))
        return amount if amount.is_finite() and 0 <= amount <= 1000000000 else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _normalized_native(source):
    """Compare complete snapshots, never add repeated line quantities.

    Only value-preserving ordering/decimal representation changes are allowed.
    Unknown and known evidence remain different snapshots. An identical repeated
    line ID is one line; different facts for that ID quarantine the whole order.
    """
    order = _copy_native(source)
    if not isinstance(order.get("lines"), list):
        return order, False, 0
    lines, seen, conflict, repeated = [], {}, False, 0
    for line in order["lines"]:
        if isinstance(line, dict):
            options = line.get("options")
            if (isinstance(options, list) and all(isinstance(row, dict) and _id(row.get("name")) and _id(row.get("value")) for row in options)):
                line["options"] = sorted(({"name": row["name"], "value": row["value"]} for row in options), key=lambda row: (row["name"], row["value"]))
            amount = _money(line.get("unit_price"))
            if amount is not None and amount.as_tuple().exponent >= -20:
                line["unit_price"] = format(amount, ".2f") if amount == amount.quantize(Decimal("0.01")) else format(amount, "f").rstrip("0").rstrip(".")
            line_id = line.get("external_line_id")
            if _id(line_id):
                fingerprint = identity(line)
                if line_id in seen:
                    if fingerprint == seen[line_id]:
                        repeated += 1
                        continue
                    conflict = True
                seen[line_id] = fingerprint
        lines.append(line)
    order["lines"] = sorted(lines, key=lambda row: (row.get("external_line_id", "") if isinstance(row, dict) and _id(row.get("external_line_id")) else "", identity(row)))
    return order, conflict, repeated


def _native_groups(channel, seller, records):
    groups, keyed, duplicates = [], {}, 0
    for source in records:
        order, line_conflict, repeated_lines = _normalized_native(source)
        key = _order_key(channel, seller, order)
        fingerprint = identity(order)
        group = keyed.get(key) if key is not None else None
        if group is None:
            group = {"versions": {fingerprint: order}, "conflict": line_conflict,
                     "input_records": 1, "duplicate_records": 0, "duplicate_lines": repeated_lines}
            groups.append(group)
            if key is not None:
                keyed[key] = group
        else:
            group["input_records"] += 1
            group["duplicate_lines"] += repeated_lines
            if fingerprint in group["versions"]:
                group["duplicate_records"] += 1
                duplicates += 1
            else:
                group["versions"][fingerprint] = order
                group["conflict"] = True
            group["conflict"] = group["conflict"] or line_conflict
    return groups, duplicates


def _totals(order, *, trustworthy):
    units, gross = None, None
    if trustworthy:
        units = sum(line["quantity"] for line in order["lines"])
        prices = [_money(line.get("unit_price")) for line in order["lines"]]
        if order.get("currency") == "SAR" and all(price is not None for price in prices):
            gross = sum((price * line["quantity"] for price, line in zip(prices, order["lines"])), Decimal(0))
    return {"units": units, "listed_gross": format(gross, ".2f") if gross is not None else None, "currency": "SAR"}


def _summary(orders, duplicates):
    if not orders:
        return {"order_count": 0, "duplicate_records": duplicates, "units": None, "listed_gross": None, "currency": "SAR",
                "known_units_subtotal": None, "known_listed_gross_subtotal": None, "unknown_orders": None, "held_orders": None}
    totals = [row["totals"] for row in orders]
    known_units = [row["units"] for row in totals if row["units"] is not None]
    known_gross = [Decimal(row["listed_gross"]) for row in totals if row["listed_gross"] is not None]
    units, gross = sum(known_units), sum(known_gross, Decimal(0))
    return {"order_count": len(orders), "duplicate_records": duplicates,
            "units": units if all(row["units"] is not None for row in totals) else None,
            "listed_gross": format(gross, ".2f") if all(row["listed_gross"] is not None for row in totals) else None,
            "currency": "SAR", "known_units_subtotal": units if known_units else None,
            "known_listed_gross_subtotal": format(gross, ".2f") if known_gross else None,
            "unknown_orders": sum(row["units"] is None or row["listed_gross"] is None for row in totals),
            "held_orders": sum(row["match_status"] == "held" for row in orders)}


def _patches(channel, seller, enrichment):
    if enrichment is None:
        return {}, [], []
    if not isinstance(enrichment, dict) or enrichment.get("synthetic") is not True or not isinstance(enrichment.get("records"), list) or len(enrichment["records"]) > _MAX_AGGREGATED_RECORDS:
        return {}, ["enrichment_not_synthetic"], []
    patches, ambiguous = {}, []
    for patch in enrichment["records"]:
        key = _order_key(channel, seller, patch)
        if key is None:
            continue
        if key in patches:
            ambiguous.append(key)
        patches[key] = patch
    return patches, [], ambiguous


def _metadata(patch):
    if not isinstance(patch, dict) or not _id(patch.get("event_id")):
        return None
    revision = patch.get("synthetic_revision")
    if type(revision) is not int or not 1 <= revision <= 1000000000:
        return None
    return {"event_id": patch["event_id"], "synthetic_revision": revision}


def _fill(target, values, allowed, prefix, sources, errors):
    if not isinstance(values, dict):
        errors.append("enrichment_fields_invalid")
        return
    for key, value in values.items():
        if key not in allowed:
            errors.append("enrichment_field_unsupported")
            continue
        prior = target.get(key)
        missing = prior is None or (key == "fulfillment" and prior == "unknown")
        if key == "seller_sku" and prior != value:
            errors.append("enrichment_conflict")
        elif missing:
            target[key] = deepcopy(value)
            sources[prefix + key] = "synthetic_enrichment"
        elif prior != value:
            errors.append("enrichment_conflict")


def _status(channel, native, canonical, order, sources, errors):
    if native is not None and not isinstance(native, str):
        errors.append("native_status_invalid")
        order["status"] = "unknown"
        return
    if canonical is None:
        if native is None:
            errors.append("status_unproven")
        elif native not in _CANONICAL:
            errors.append("canonical_status_required" if channel == "trendyol_ksa" and native in _TRENDYOL else "status_semantics_unproven")
        return
    if not isinstance(canonical, str) or canonical not in _CANONICAL:
        errors.append("canonical_status_unproven")
        return
    expected = native if isinstance(native, str) and native in _CANONICAL else _TRENDYOL.get(native) if channel == "trendyol_ksa" and isinstance(native, str) else None
    if native is not None and expected is None:
        errors.append("status_semantics_unproven")
    elif expected is not None and expected != canonical:
        errors.append("canonical_status_conflict")
    else:
        order["status"] = canonical
        sources["status"] = "synthetic_canonical_status"


def _enrich(channel, order, patch):
    errors, sources = [], {}
    for key, value in order.items():
        if key != "lines" and value is not None:
            sources[key] = "native"
    if isinstance(order.get("lines"), list):
        for line in order["lines"]:
            if not isinstance(line, dict):
                continue
            for key, value in line.items():
                if value is not None:
                    sources[f"lines.{line.get('external_line_id')}.{key}"] = "native"
    native_status = order.get("status")
    if patch is None:
        _status(channel, native_status, None, order, sources, errors)
        return errors, sources
    _fill(order, patch.get("fields", {}), {"currency", "fulfillment"}, "", sources, errors)
    _status(channel, native_status, patch.get("canonical_status"), order, sources, errors)
    lines = order.get("lines")
    edits = patch.get("lines", [])
    if not isinstance(lines, list) or any(not isinstance(line, dict) for line in lines) or not isinstance(edits, list) or len(edits) > 100:
        return errors + ["enrichment_line_scope_invalid"], sources
    by_id = {line.get("external_line_id"): line for line in lines if _id(line.get("external_line_id"))}
    seen = set()
    for edit in edits:
        line_id = edit.get("external_line_id") if isinstance(edit, dict) else None
        if not _id(line_id) or line_id not in by_id or line_id in seen:
            errors.append("enrichment_line_scope_invalid")
            continue
        seen.add(line_id)
        _fill(by_id[line_id], edit.get("fields", {}), _FILL_LINE, f"lines.{line_id}.", sources, errors)
    return errors, sources


def _mapping(line, scoped, sources):
    if not isinstance(line, dict):
        return None, "mapping_identity_incomplete"
    # None external IDs only acquire absence evidence through explicit synthetic
    # enrichment; a missing broker field is not proof that no variant exists.
    key = mapping_identity(line)
    if key is None:
        return None, "mapping_identity_incomplete"
    for name in ("variant_id", "listing_id"):
        if line.get(name) is None and sources.get(f"lines.{line['external_line_id']}.{name}") != "synthetic_enrichment":
            return None, "variant_evidence_missing"
    components, error = matching_components(line, scoped)
    if error:
        return None, error
    candidates = [row for row in scoped if mapping_identity(row) == key]
    selected = candidates[0]
    if not _id(selected.get("mezan_product_id")) or (selected.get("mezan_variant_id") is not None and not _id(selected["mezan_variant_id"])):
        return None, "internal_product_mapping_unproven"
    return {"external_line_id": line["external_line_id"], "mezan_product_id": selected["mezan_product_id"],
            "mezan_variant_id": selected.get("mezan_variant_id"), "components": deepcopy(components)}, None


def prepare_journey(channel, seller_id, native_preview, mappings, *, synthetic_enrichment=None, approved_context=None):
    """Return visible per-order holds and stable requests for the shared lab pool.

    The function never calls ProposalStore itself. No allocator request is emitted
    without explicit lab event metadata and valid identities. Conflicting native
    snapshots emit held requests even when their lifecycle needs review, so the
    proposal store can quarantine prior claims without releasing any capacity.
    """
    if channel not in CHANNELS or not _id(seller_id):
        raise ContractError("journey_scope_invalid")
    if not isinstance(native_preview, dict) or native_preview.get("channel") != channel:
        raise ContractError("journey_native_scope_unproven")
    records = native_preview.get("records")
    if not isinstance(records, list) or len(records) > _MAX_AGGREGATED_RECORDS:
        raise ContractError("journey_native_records_invalid")
    if not isinstance(mappings, list) or len(mappings) > 200:
        raise ContractError("journey_mappings_invalid")
    scoped = [deepcopy(row) for row in mappings if isinstance(row, dict) and row.get("channel") == channel and row.get("seller_id") == seller_id]
    context_valid = (isinstance(approved_context, dict) and approved_context.get("approved") is True
                     and approved_context.get("channel") == channel and approved_context.get("seller_id") == seller_id)
    impact_context = {**deepcopy(approved_context), "component_bindings": scoped} if context_valid else {}
    patches, common_errors, ambiguous = _patches(channel, seller_id, synthetic_enrichment)
    groups, duplicates = _native_groups(channel, seller_id, records)
    orders, requests = [], []
    for group in groups:
        versions = [group["versions"][key] for key in sorted(group["versions"])]
        order = deepcopy(versions[0])
        native_order = deepcopy(order)
        source_key = _order_key(channel, seller_id, order)
        patch = patches.get(source_key) if source_key not in ambiguous else None
        metadata = _metadata(patch)
        errors = list(common_errors)
        if source_key is None:
            errors.append("native_identity_unproven")
        if group["conflict"]:
            errors.append("native_identity_conflict")
            order["review_required"] = True
        if source_key in ambiguous:
            errors.append("enrichment_ambiguous")
        if metadata is None:
            errors.append("synthetic_event_metadata_missing")
        native_status = order.get("status") if isinstance(order.get("status"), str) else None
        enrichment_errors, sources = _enrich(channel, order, patch)
        errors.extend(enrichment_errors)
        if group["conflict"]:
            sources["review_required"] = "journey_identity_conflict"
        issue = lifecycle_issue(order)
        if issue:
            errors.append(issue)
        if order.get("currency") != "SAR":
            errors.append("currency_unproven")
        if order.get("fulfillment") not in {"merchant", "platform"}:
            errors.append("fulfillment_unproven")
        if not context_valid:
            errors.append("context_scope_unproven")
        matched = []
        for line in order.get("lines") if isinstance(order.get("lines"), list) else []:
            binding, error = _mapping(line, scoped, sources)
            if error:
                errors.append(error)
            else:
                matched.append(binding)
        impact = preview_impact([order], impact_context)
        status = "held" if group["conflict"] else "excluded_platform" if order.get("fulfillment") == "platform" else "held" if errors else "matched"
        demands = deepcopy(impact["inventory"]["requirements"]) if status == "matched" else []
        if any(type(row["required_units"]) is not int or not 1 <= row["required_units"] <= 1000000000 for row in demands):
            errors.append("demands_limit")
            status, demands = "held", []
        reasons = sorted(set(errors))
        if status == "excluded_platform":
            reasons = sorted(set(reasons + ["platform_inventory_excluded"]))
        orders.append({"source_key": source_key, "external_order_id": order.get("external_order_id"),
                       "package_id": order.get("package_id"), "native_status": native_status,
                       "match_status": status, "hold_reasons": reasons, "lifecycle": {"known": issue is None, "issue": issue},
                       "matching": matched, "native_order": native_order, "effective_order": order, "impact": impact,
                       "totals": _totals(order, trustworthy=source_key is not None and issue is None),
                       "native_evidence": {"input_records": group["input_records"], "duplicate_records": group["duplicate_records"],
                                           "duplicate_lines": group["duplicate_lines"], "conflicted": group["conflict"]},
                       "native_versions": deepcopy(versions) if group["conflict"] else [],
                       "provenance": {"synthetic_enrichment": bool(patch), "field_sources": sources,
                                      "native_timestamp_is_update_sequence": False}})
        if metadata is not None and source_key is not None and (issue is None or group["conflict"]):
            requests.append({"synthetic": True, "channel": channel, "seller_id": seller_id,
                             "external_order_id": order["external_order_id"], "package_id": order.get("package_id"),
                             **metadata, "match_status": status, "hold_reasons": reasons, "demands": demands})
    return {"mode": "synthetic_proposal", "channel": channel, "seller_id": seller_id,
            "native_source_version": native_preview.get("source_version"), "native_read_complete": native_preview.get("complete"),
            "native_gaps": deepcopy(native_preview.get("gaps", [])),
            "native_country_evidence": native_preview.get("country_evidence"),
            "orders": orders, "summary": _summary(orders, duplicates), "allocator_requests": requests, "operational_effect": False,
            "effects": {"inventory_write": False, "reservation_write": False, "shipping_write": False,
                        "salla_write": False, "erp_write": False, "qoyod_write": False, "journal_write": False}}
