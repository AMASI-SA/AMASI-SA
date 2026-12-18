"""Deterministic Mezan-to-Salla branch inventory synchronization rules.

Mezan physical locations are authoritative. Salla quantities are a branch
mirror. The pure functions in this module never perform provider or database
I/O, which keeps previews, execution checks and audit replays identical.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from product_fulfillment_rules import (
    DEFAULT_LOW_STOCK_THRESHOLD,
    INVENTORY_POLICY_BRANCH_STOCK,
    STOCKOUT_POLICY_CLOSE,
    STOCKOUT_POLICY_PREORDER,
)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _whole_available(value: Any) -> int:
    try:
        return max(0, math.floor(float(value or 0)))
    except (TypeError, ValueError, OverflowError):
        return 0


def validate_branch_mappings(
    mappings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Normalize one-to-one active Salla-branch/Mezan-warehouse mappings."""
    normalized = []
    salla_ids: set[str] = set()
    warehouse_ids: set[str] = set()
    for row in mappings:
        salla_branch_id = _text(row.get("salla_branch_id"))
        warehouse_id = _text(row.get("mezan_warehouse_id"))
        if not salla_branch_id or not warehouse_id:
            raise ValueError("inventory_branch_mapping_incomplete")
        if salla_branch_id in salla_ids:
            raise ValueError("inventory_salla_branch_mapped_twice")
        if warehouse_id in warehouse_ids:
            raise ValueError("inventory_mezan_warehouse_mapped_twice")
        salla_ids.add(salla_branch_id)
        warehouse_ids.add(warehouse_id)
        normalized.append({
            "salla_branch_id": salla_branch_id,
            "mezan_warehouse_id": warehouse_id,
        })
    return sorted(
        normalized,
        key=lambda row: (
            row["salla_branch_id"],
            row["mezan_warehouse_id"],
        ),
    )


def remote_quantity_key(row: dict[str, Any]) -> str:
    variant_id = _text(
        row.get("sku_id")
        or row.get("variant_id")
        or row.get("product_sku_id")
    )
    if variant_id:
        return f"variant:{variant_id}"
    product_id = _text(row.get("id") or row.get("product_id"))
    return f"product:{product_id}" if product_id else ""


def _product_identifiers(product: dict[str, Any]) -> set[str]:
    values = {
        _text(product.get("mezan_product_id")),
        _text(product.get("salla_product_id")),
        _text(product.get("sku")),
    }
    values.discard("")
    return values


def _warehouse_matches(products, stock_rows, warehouse_id):
    """Index once. An ambiguous match must never become a zero-stock write."""
    owners = {}
    for product in products:
        pid = _text(product.get("salla_product_id"))
        if pid:
            for identifier in _product_identifiers(product):
                owners.setdefault(identifier, set()).add(pid)

    matches = {}
    ambiguous = set()
    for row in stock_rows:
        if _text(row.get("warehouse_id")) != warehouse_id:
            continue
        candidates = set()
        for identifier in row.get("identifiers") or ():
            candidates.update(owners.get(_text(identifier), ()))
        if len(candidates) > 1:
            ambiguous.update(candidates)
        elif candidates:
            matches.setdefault(candidates.pop(), []).append(row)
    return matches, ambiguous


def _has_shared_stock_options(product, rows):
    if any(_text(row.get("salla_variant_id")) for row in rows):
        return True
    raw = product.get("raw_salla") or {}
    for option in raw.get("options") or []:
        if not isinstance(option, dict) or option.get("type") in {"text", "textarea", "file"}:
            continue
        name = _text(option.get("name")).casefold()
        if option.get("display_type") == "color" or any(
            word in name for word in ("لون", "ألوان", "الوان", "مقاس", "حجم", "color", "colour", "size")
        ):
            return True
    return False


def build_mezan_branch_targets(
    *,
    products: list[dict[str, Any]],
    profiles: list[dict[str, Any]],
    stock_rows: list[dict[str, Any]],
    warehouse_id: str,
) -> dict[str, list[dict[str, Any]]]:
    """Build branch-specific Salla targets from available Mezan quantities.

    Variant products require an explicit Salla variant id (or exact variant
    SKU on legacy stock). Unassigned variant stock is reported and excluded,
    never copied to the parent product or another option.
    """
    profiles_by_product = {
        _text(row.get("salla_product_id")): row
        for row in profiles
        if _text(row.get("salla_product_id"))
    }
    targets: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    matches, ambiguous = _warehouse_matches(products, stock_rows, warehouse_id)
    for product in products:
        salla_product_id = _text(product.get("salla_product_id"))
        if not salla_product_id:
            skipped.append({
                "mezan_product_id": product.get("mezan_product_id"),
                "name": product.get("name"),
                "code": "product_not_published_to_salla",
            })
            continue
        profile = profiles_by_product.get(salla_product_id) or {}
        if profile.get("inventory_policy") != INVENTORY_POLICY_BRANCH_STOCK:
            skipped.append({
                "mezan_product_id": product.get("mezan_product_id"),
                "salla_product_id": salla_product_id,
                "name": product.get("name"),
                "code": "finished_goods_inventory_not_tracked",
            })
            continue

        stockout_policy = (
            profile.get("stockout_policy")
            if profile.get("stockout_policy")
            in {STOCKOUT_POLICY_CLOSE, STOCKOUT_POLICY_PREORDER}
            else STOCKOUT_POLICY_CLOSE
        )
        try:
            low_stock_threshold = max(
                0,
                min(
                    100000,
                    int(
                        profile.get(
                            "low_stock_threshold",
                            DEFAULT_LOW_STOCK_THRESHOLD,
                        )
                    ),
                ),
            )
        except (TypeError, ValueError, OverflowError):
            low_stock_threshold = DEFAULT_LOW_STOCK_THRESHOLD

        if salla_product_id in ambiguous:
            issues.append({
                "code": "ambiguous_stock_product",
                "salla_product_id": salla_product_id,
                "blocking": True,
            })
            continue
        base_rows = matches.get(salla_product_id, [])
        # Old receipts may only prove a legacy, collapsed configuration key.
        # A reconciliation hold is not evidence of zero sellable inventory.
        if any(row.get("eligibility_reason") == "receipt_identity_or_configuration_reconciliation_required"
               for row in base_rows):
            issues.append({
                "code": "stock_configuration_requires_reconciliation",
                "salla_product_id": salla_product_id,
                "blocking": True,
            })
            continue
        variants = [
            row
            for row in product.get("variants") or []
            if isinstance(row, dict) and _text(row.get("id"))
        ]
        variants_count = _whole_available(product.get("variants_count"))
        if variants_count and not variants:
            issues.append({
                "mezan_product_id": product.get("mezan_product_id"),
                "salla_product_id": salla_product_id,
                "name": product.get("name"),
                "code": "product_variants_not_loaded",
                "blocking": True,
            })
            continue

        if variants:
            # Explicit variant IDs win. Legacy rows must match exactly one SKU.
            assigned = set()
            start = len(targets)
            collision = False
            for variant in variants:
                variant_id = _text(variant.get("id"))
                variant_sku = _text(variant.get("sku")).upper()
                matching = []
                for row in base_rows:
                    explicit_variant_id = _text(
                        row.get("salla_variant_id")
                    )
                    row_skus = {
                        _text(value).upper()
                        for value in row.get("identifiers") or set()
                        if _text(value)
                    }
                    if (
                        explicit_variant_id == variant_id
                        or (
                            not explicit_variant_id
                            and variant_sku
                            and variant_sku in row_skus
                        )
                    ):
                        matching.append(row)
                        if id(row) in assigned:
                            collision = True
                        assigned.add(id(row))
                available = sum(
                    _whole_available(row.get("remaining"))
                    for row in matching
                )
                desired_unlimited = (
                    stockout_policy == STOCKOUT_POLICY_PREORDER
                    and available <= 0
                )
                targets.append({
                    "target_key": f"variant:{variant_id}",
                    "identifier_type": "variant_id",
                    "identifier": variant_id,
                    "mezan_product_id": product.get("mezan_product_id"),
                    "salla_product_id": salla_product_id,
                    "salla_variant_id": variant_id,
                    "name": product.get("name"),
                    "variant_name": (
                        variant.get("display_name")
                        or variant.get("name")
                    ),
                    "sku": variant.get("sku") or product.get("sku"),
                    "warehouse_id": warehouse_id,
                    "has_stock_evidence": any(not row.get("eligibility_reason") for row in matching),
                    "desired_quantity": available,
                    "desired_unlimited": desired_unlimited,
                    "stockout_policy": stockout_policy,
                    "low_stock_threshold": low_stock_threshold,
                })
            if collision:
                del targets[start:]
                issues.append({
                    "code": "ambiguous_stock_variant",
                    "salla_product_id": salla_product_id,
                    "blocking": True,
                })
                continue
            unassigned = [
                row
                for row in base_rows
                if id(row) not in assigned
                and _whole_available(row.get("remaining")) > 0
            ]
            if unassigned:
                issues.append({
                    "mezan_product_id": product.get("mezan_product_id"),
                    "salla_product_id": salla_product_id,
                    "name": product.get("name"),
                    "code": "variant_stock_not_linked",
                    "blocking": True,
                    "quantity": sum(
                        _whole_available(row.get("remaining"))
                        for row in unassigned
                    ),
                })
            continue

        available = sum(
            _whole_available(row.get("remaining"))
            for row in base_rows
        )
        desired_unlimited = (
            stockout_policy == STOCKOUT_POLICY_PREORDER
            and available <= 0
        )
        targets.append({
            "target_key": f"product:{salla_product_id}",
            "has_stock_evidence": any(not row.get("eligibility_reason") for row in base_rows),
            "shared_stock_warning": _has_shared_stock_options(product, base_rows),
            "identifier_type": "id",
            "identifier": salla_product_id,
            "mezan_product_id": product.get("mezan_product_id"),
            "salla_product_id": salla_product_id,
            "salla_variant_id": None,
            "name": product.get("name"),
            "variant_name": None,
            "sku": product.get("sku"),
            "warehouse_id": warehouse_id,
            "desired_quantity": available,
            "desired_unlimited": desired_unlimited,
            "stockout_policy": stockout_policy,
            "low_stock_threshold": low_stock_threshold,
        })

    return {
        "targets": sorted(
            targets,
            key=lambda row: (
                _text(row.get("name")).casefold(),
                _text(row.get("variant_name")).casefold(),
                row["target_key"],
            ),
        ),
        "issues": issues,
        "skipped": skipped,
    }


def build_branch_sync_plan(
    *,
    salla_branch_id: str,
    warehouse_id: str,
    targets: list[dict[str, Any]],
    remote_quantities: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    remote_by_key = {}
    duplicates = set()
    for remote in remote_quantities:
        key = remote_quantity_key(remote)
        if key in remote_by_key:
            duplicates.add(key)
        remote_by_key[key] = remote
    rows: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    for target in targets:
        key = target["target_key"]
        remote = remote_by_key.get(key)
        if remote and (key in duplicates or type(remote.get("unlimited_quantity")) is not bool):
            issues.append({**target, "code": "inventory_remote_policy_ambiguous", "blocking": True})
            continue
        if not remote:
            issues.append({
                **target,
                "code": "salla_quantity_target_not_found",
                "blocking": True,
            })
            continue
        remote_quantity = _whole_available(remote.get("quantity"))
        remote_unlimited = bool(remote.get("unlimited_quantity"))
        desired_quantity = _whole_available(target.get("desired_quantity"))
        # A normal refresh never toggles a sales policy, even at zero.
        target = {**target, "desired_unlimited": remote_unlimited}
        if remote_unlimited:
            operation = "noop"
            operation_quantity = 0
        else:
            delta = desired_quantity - remote_quantity
            operation = (
                "increment"
                if delta > 0
                else "decrement"
                if delta < 0
                else "noop"
            )
            operation_quantity = abs(delta)

        if desired_quantity <= 0:
            health_status = (
                "preorder"
                if remote_unlimited
                else "out_of_stock"
            )
        elif desired_quantity <= int(
            target.get("low_stock_threshold") or 0
        ):
            health_status = "low_stock"
        else:
            health_status = "healthy"
        rows.append({
            **target,
            "salla_branch_id": _text(salla_branch_id),
            "warehouse_id": _text(warehouse_id),
            "remote_quantity": remote_quantity,
            "remote_unlimited": remote_unlimited,
            "operation": operation,
            "operation_quantity": operation_quantity,
            "health_status": health_status,
        })
    return {"rows": rows, "issues": issues}


# Internal grouping keys only. Never send these as provider identifiers.
PRODUCT_SCOPE = "product-total"
ALL_LOCATIONS = "all-active-warehouses"


def product_scope_plan(products, profiles, stock_rows, details):
    """Reconcile fresh product or variant IDs against one pooled inventory."""
    selected = {}
    remote = []
    seen = set()
    for product in details:
        pid = _text(product.get("id"))
        split = product.get("customized_sku_quantity")
        if not pid or pid in selected or product.get("managed_by_branches") is not False:
            raise ValueError("inventory_direct_scope_unknown")
        if type(split) is not bool:
            raise ValueError("inventory_direct_scope_unknown")
        variants = product.get("skus") if split else []
        if split and (not isinstance(variants, list) or not variants):
            raise ValueError("inventory_direct_variants_missing")
        selected[pid] = []
        labels = {
            _text(v.get("id")): _text(v.get("name"))
            for option in product.get("options") or [] if isinstance(option, dict)
            for v in option.get("values") or [] if isinstance(v, dict)
        }
        for record in variants or [product]:
            if not isinstance(record, dict):
                raise ValueError("inventory_direct_scope_unknown")
            vid = _text(record.get("id")) if split else ""
            if split:
                if not vid.isdecimal() or vid in seen or _text(record.get("product_id")) not in ("", pid):
                    raise ValueError("inventory_direct_variants_missing")
                seen.add(vid)
                name = " / ".join(labels.get(_text(v), _text(v))
                                  for v in record.get("related_option_values") or [])
                selected[pid].append({"id": vid, "display_name": name or vid})
            unlimited = record.get("unlimited_quantity")
            qty = record.get("stock_quantity" if split else "quantity")
            if type(unlimited) is not bool or (not unlimited and (type(qty) is not int or qty < 0)):
                raise ValueError("inventory_direct_quantity_unknown")
            remote.append({"id": pid, "sku_id": vid, "quantity": qty, "unlimited_quantity": unlimited})

    # Keep all catalog identifiers for collision detection; only selected
    # products can generate targets. No fallback from variant ID to SKU.
    catalog = []
    for product in products:
        pid = _text(product.get("salla_product_id"))
        if pid in selected:
            variants = selected[pid]
            product = {**product, "variants": variants, "variants_count": len(variants)}
        catalog.append(product)
    pooled = [{**row, "warehouse_id": ALL_LOCATIONS} for row in stock_rows]
    # Do not publish a parent total while Mezan still holds split lots.
    for product in catalog:
        pid = _text(product.get("salla_product_id"))
        if pid in selected and not selected[pid]:
            ids = _product_identifiers(product)
            if any(row.get("salla_variant_id") and not ids.isdisjoint(row.get("identifiers") or ())
                   for row in pooled):
                raise ValueError("inventory_direct_identity_conflict")
    tracked = {
        _text(p.get("salla_product_id")) for p in profiles
        if p.get("inventory_policy") == INVENTORY_POLICY_BRANCH_STOCK
    }
    # Use the same identity checks for read-only comparisons. A missing
    # operational profile may never create a publishable stock adjustment.
    view_profiles = [
        {"salla_product_id": pid, "inventory_policy": INVENTORY_POLICY_BRANCH_STOCK}
        for pid in selected
    ]
    targets = build_mezan_branch_targets(
        products=catalog, profiles=view_profiles,
        stock_rows=pooled, warehouse_id=ALL_LOCATIONS,
    )
    issues = targets["issues"]
    if any(p.get("salla_product_id") in selected for p in targets["skipped"]):
        raise ValueError("inventory_direct_not_tracked")
    if issues:
        raise ValueError("inventory_direct_identity_conflict")
    plan = build_branch_sync_plan(
        salla_branch_id=PRODUCT_SCOPE, warehouse_id=ALL_LOCATIONS,
        targets=targets["targets"], remote_quantities=remote,
    )
    if plan["issues"] or not remote or len(plan["rows"]) != len(remote):
        raise ValueError("inventory_direct_identity_conflict")
    for row in plan["rows"]:
        row["product_scope"] = True
        if not row["has_stock_evidence"] or row["salla_product_id"] not in tracked:
            # A missing balance is not an instruction to zero the listing.
            row.update(operation="noop", operation_quantity=0, comparison_only=True)
    return {**plan, "skipped": [], "branch_summaries": [],
            "plan_signature": plan_signature(plan["rows"])}


def manual_policy_plan(plan, selections):
    """Return only explicitly selected changes, priced in live available units."""
    if not selections or len(selections) > 100:
        raise ValueError("inventory_policy_review_required")
    affected = set()
    for issue in plan["issues"]:
        if not issue.get("salla_product_id") or not issue.get("salla_branch_id"):
            raise ValueError("inventory_policy_review_required")
        affected.add((issue["salla_branch_id"], issue["salla_product_id"]))
    lookup = {}
    for row in plan["rows"]:
        key = (row["salla_branch_id"], row["warehouse_id"], row["target_key"])
        if key in lookup:
            raise ValueError("inventory_policy_review_required")
        lookup[key] = row
    rows = []
    for selection in selections:
        key = (selection["salla_branch_id"], selection["warehouse_id"], selection["target_key"])
        row = lookup.pop(key, None)
        requested = selection["unlimited"]
        if not row or type(requested) is not bool or requested == row["remote_unlimited"]:
            raise ValueError("inventory_sync_preview_stale")
        if (row["salla_branch_id"], row["salla_product_id"]) in affected:
            raise ValueError("inventory_policy_review_required")
        if row.get("comparison_only") or (not requested and not row.get("has_stock_evidence")):
            raise ValueError("inventory_policy_stock_unproven")
        rows.append({
            **row, "manual_policy": True, "desired_unlimited": requested,
            "operation": "overwrite", "operation_quantity": row["desired_quantity"],
        })
    summaries = []
    for branch in sorted({row["salla_branch_id"] for row in rows}):
        selected = [row for row in rows if row["salla_branch_id"] == branch]
        summaries.append({
            "salla_branch_id": branch, "warehouse_id": selected[0]["warehouse_id"],
            "sync_rows": len(selected), "changes": len(selected),
        })
    return {
        "rows": rows, "issues": [], "skipped": [], "branch_summaries": summaries,
        "plan_signature": plan_signature(rows),
    }


def executable_payload_row(
    row: dict[str, Any],
    *,
    reason_id: str,
) -> dict[str, Any] | None:
    operation = row.get("operation")
    if row.get("comparison_only"):
        return None
    if operation == "overwrite":
        if (row.get("manual_policy") is not True
                or row.get("remote_unlimited") == row.get("desired_unlimited")
                or row.get("operation_quantity") != row.get("desired_quantity")):
            return None
    elif operation == "noop" or row.get("remote_unlimited") or row.get("desired_unlimited"):
        return None
    return {
        "identifer_type": row["identifier_type"],
        "identifer": row["identifier"],
        "quantity": int(row["operation_quantity"]),
        "mode": operation,
        **({} if row.get("product_scope") else {"branch": row["salla_branch_id"]}),
        "reason_id": (
            int(reason_id)
            if str(reason_id).isdigit()
            else reason_id
        ),
        "unlimited_quantity": bool(row["desired_unlimited"]),
    }


def plan_signature(rows: list[dict[str, Any]]) -> str:
    material = [
        {
            "target_key": row.get("target_key"),
            "manual_policy": bool(row.get("manual_policy")),
            "product_scope": bool(row.get("product_scope")),
            "comparison_only": bool(row.get("comparison_only")),
            "salla_product_id": row.get("salla_product_id"),
            "mezan_product_id": row.get("mezan_product_id"),
            "identifier": row.get("identifier"),
            "identifier_type": row.get("identifier_type"),
            "salla_branch_id": row.get("salla_branch_id"),
            "warehouse_id": row.get("warehouse_id"),
            "desired_quantity": int(row.get("desired_quantity") or 0),
            "desired_unlimited": bool(row.get("desired_unlimited")),
            "remote_quantity": int(row.get("remote_quantity") or 0),
            "remote_unlimited": bool(row.get("remote_unlimited")),
            "operation": row.get("operation"),
            "operation_quantity": int(row.get("operation_quantity") or 0),
        }
        for row in sorted(
            rows,
            key=lambda value: (
                _text(value.get("salla_branch_id")),
                _text(value.get("target_key")),
            ),
        )
    ]
    encoded = json.dumps(
        material,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


__all__ = [
    "build_branch_sync_plan",
    "build_mezan_branch_targets",
    "executable_payload_row",
    "product_scope_plan",
    "manual_policy_plan",
    "plan_signature",
    "remote_quantity_key",
    "validate_branch_mappings",
]
