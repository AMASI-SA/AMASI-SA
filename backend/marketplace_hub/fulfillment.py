"""Pure, explicitly synthetic fulfillment evidence; no execution authority.

Drop-off and pickup describe merchant handoff, not platform inventory. Context
is supplied by a trusted server-side caller, never inferred from a native read.
"""
from decimal import Decimal, InvalidOperation
import re

from .contract import CHANNELS, COUNTERS
from .impact_evidence import lifecycle_issue, mapping_identity

CONTRACT_VERSION = "synthetic-fulfillment-v1"
ZERO_EFFECTS = {"salla": 0, "erp": 0, "qoyod": 0, "inventory": 0, "financial": 0}


def preview_flags():
    return {"synthetic": True, "operational_effect": False, "authorization_proven": False,
            "effects": dict(ZERO_EFFECTS)}


def _identifier(value):
    return (isinstance(value, str) and 0 < len(value) <= 200 and value == value.strip()
            and not any(ord(char) < 32 for char in value))


def money_value(value):
    """Only explicit finite decimal strings, with at most two decimal places."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,2})?", value):
        return None
    try:
        result = Decimal(value)
        return result if result.is_finite() and 0 <= result <= Decimal("1000000000") else None
    except InvalidOperation:
        return None


def amount_value(node, currency):
    return (money_value(node.get("amount")) if isinstance(node, dict)
            and node.get("currency") == currency else None)


def money_text(value):
    return format(value, ".2f") if value is not None else None


def fulfillment_scope(order):
    """Exact order/package/line snapshot; absent options never mean no options."""
    if (not isinstance(order, dict) or order.get("channel") not in CHANNELS
            or not all(_identifier(order.get(key)) for key in ("seller_id", "external_order_id"))
            or "package_id" not in order
            or (order["package_id"] is not None and not _identifier(order["package_id"]))
            or not isinstance(order.get("currency"), str) or not re.fullmatch(r"[A-Z]{3}", order["currency"])):
        return None
    lines = order.get("lines")
    if not isinstance(lines, list) or not 1 <= len(lines) <= 100:
        return None
    scoped, seen = [], set()
    for line in lines:
        key = mapping_identity(line)
        if (key is None or not _identifier(line.get("external_line_id"))
                or line["external_line_id"] in seen
                or any(type(line.get(name)) is not int or not (1 if name == "quantity" else 0) <= line[name] <= 100000
                       for name in COUNTERS)):
            return None
        seen.add(line["external_line_id"])
        price = money_value(line.get("unit_price"))
        if line.get("unit_price") is not None and price is None:
            return None
        scoped.append({"external_line_id": line["external_line_id"], "seller_sku": key[0],
            "variant_id": key[1], "listing_id": key[2],
            "options": [{"name": name, "value": value} for name, value in key[3]],
            **{name: line[name] for name in COUNTERS}, "unit_price": money_text(price)})
    return {**{name: order[name] for name in ("channel", "seller_id", "external_order_id", "package_id", "currency")},
            "status": order.get("status"), "fulfillment": order.get("fulfillment"),
            "lines": sorted(scoped, key=lambda line: line["external_line_id"])}


def scoped_context(context, scope):
    return (isinstance(context, dict) and context.get("synthetic") is True
            and context.get("approved") is True and context.get("source") == "synthetic_server_context"
            and scope is not None and context.get("scope") == scope)


def _reference(value):
    if isinstance(value, dict) and value.get("synthetic") is True and _identifier(value.get("reference")):
        return {"proof": "proved_synthetic", "reference": value["reference"]}
    return {"proof": "unproven", "reference": None}


def preview_fulfillment(order, *, approved_context=None):
    scope = fulfillment_scope(order)
    currency = scope["currency"] if scope else None
    result = {**preview_flags(), "scope": scope, "status": "held", "fulfillment": "unknown",
        "handoff": {"method": None, "proof": "unproven"},
        "preparation": {"known": False, "status": "held", "remaining_units": None, "lines": []},
        "shipping_fee": {"known": False, "amount": None, "currency": currency},
        "payment": {"method": "unknown", "proof": "unproven", "collectable_amount": None,
                    "collected_amount": None, "collection_proof": "unproven", "currency": currency},
        "returns": {"status": "unknown", "lines": [], "refund_known": False,
                    "refund_total": None, "currency": currency,
                    "inventory_restock_proven": False, "proposed_restock_units": None},
        "label": _reference(None), "tracking": _reference(None), "evidence": [], "blockers": []}
    blockers, evidence = result["blockers"], result["evidence"]
    if not isinstance(order, dict) or order.get("synthetic") is not True:
        blockers.append("synthetic_order_required")
        return result
    issue = lifecycle_issue(order)
    if scope is None or issue:
        blockers.append(issue or "exact_line_scope_unproven")
        return result
    evidence.append("synthetic_order_lifecycle")
    context_ok = scoped_context(approved_context, scope)
    if not context_ok:
        blockers.append("approved_fulfillment_scope_missing")
    context = approved_context if context_ok else {}
    if context_ok:
        evidence.append("exact_server_scope")
    shipping = context.get("shipping") if isinstance(context.get("shipping"), dict) else {}
    native_model, model = order.get("fulfillment"), shipping.get("fulfillment")
    if model not in ("merchant", "platform") or native_model not in (model, "unknown", None):
        blockers.append("fulfillment_model_unproven")
    else:
        result["fulfillment"] = model
    if native_model == "platform" or model == "platform":
        # A platform unit never becomes merchant preparation, even if context
        # contradicts it. No stock return or merchant-label action is proposed.
        result["fulfillment"] = "platform"
        result["status"] = "isolated_platform"
        result["preparation"]["status"] = "excluded_platform"
        result["handoff"] = {"method": "platform" if model == "platform" and context_ok else None,
                             "proof": "isolated_platform" if model == "platform" and context_ok else "unproven"}
        blockers.append("platform_execution_not_merchant")
    elif result["fulfillment"] == "merchant":
        if shipping.get("handoff") in ("drop_off", "pickup"):
            result["handoff"] = {"method": shipping["handoff"], "proof": "proved_synthetic"}
            evidence.append("merchant_" + shipping["handoff"])
        else:
            blockers.append("merchant_handoff_unproven")
        prepared = [{"external_line_id": line["external_line_id"],
                     "remaining_units": line["quantity"] - line["shipped_quantity"] - line["cancelled_quantity"]}
                    for line in scope["lines"]]
        result["preparation"] = {"known": True, "status": "preview_only",
                                 "remaining_units": sum(line["remaining_units"] for line in prepared), "lines": prepared}
        fee = amount_value(shipping.get("fee"), currency)
        result["shipping_fee"] = {"known": fee is not None, "amount": money_text(fee), "currency": currency}
        if fee is None:
            blockers.append("shipping_fee_unproven")
        result["label"], result["tracking"] = _reference(context.get("label")), _reference(context.get("tracking"))
        for key in ("label", "tracking"):
            if result[key]["proof"] == "unproven":
                blockers.append(key + "_unproven")
    payment = context.get("payment") if isinstance(context.get("payment"), dict) else {}
    method = payment.get("method")
    if method in ("cod", "prepaid"):
        result["payment"].update(method=method, proof="proved_synthetic")
        collectable = amount_value(payment.get("collectable"), currency) if method == "cod" else None
        result["payment"]["collectable_amount"] = money_text(collectable)
        if method == "cod" and collectable is None:
            blockers.append("cod_collectable_unproven")
        collected = amount_value(payment.get("collection"), currency)
        receipt = payment.get("collection")
        if collected is not None and isinstance(receipt, dict) and _identifier(receipt.get("reference")):
            if method == "cod" and (collectable is None or collected != collectable):
                blockers.append("cod_collection_conflict")
            else:
                result["payment"].update(collected_amount=money_text(collected), collection_proof="proved_synthetic")
    else:
        blockers.append("payment_method_unproven")
    proofs = context.get("return_proofs")
    proof_conflict = proofs is not None and (not isinstance(proofs, list) or len(proofs) > 100)
    proofs = proofs if isinstance(proofs, list) and len(proofs) <= 100 else []
    expected_returns = {line["external_line_id"]: line["returned_quantity"] for line in scope["lines"]}
    seen_proofs = set()
    for proof in proofs:
        if (not isinstance(proof, dict) or not _identifier(proof.get("external_line_id"))
                or proof["external_line_id"] not in expected_returns or proof["external_line_id"] in seen_proofs
                or type(proof.get("returned_quantity")) is not int
                or proof["returned_quantity"] != expected_returns[proof["external_line_id"]]
                or (proof["returned_quantity"] == 0 and amount_value(proof.get("refund"), currency) != Decimal("0"))):
            proof_conflict = True
            continue
        seen_proofs.add(proof["external_line_id"])
    if proof_conflict:
        blockers.append("return_proof_scope_conflict")
    refund_total, return_lines, refund_known = Decimal("0"), [], not proof_conflict
    shipped_total, returned_total, ordered_total, cancelled_total = 0, 0, 0, 0
    for line in scope["lines"]:
        quantity = line["returned_quantity"]
        shipped_total += line["shipped_quantity"]
        returned_total += quantity
        ordered_total += line["quantity"]
        cancelled_total += line["cancelled_quantity"]
        matches = [proof for proof in proofs if isinstance(proof, dict) and proof.get("external_line_id") == line["external_line_id"]]
        refund = Decimal("0") if quantity == 0 else None
        if (quantity and len(matches) == 1 and type(matches[0].get("returned_quantity")) is int
                and matches[0]["returned_quantity"] == quantity):
            refund = amount_value(matches[0].get("refund"), currency)
        if refund is None:
            refund_known = False
        else:
            refund_total += refund
        return_lines.append({"external_line_id": line["external_line_id"], "returned_quantity": quantity,
                             "refund_amount": money_text(refund)})
    fully_returned = returned_total == shipped_total and shipped_total + cancelled_total == ordered_total
    result["returns"].update(status="none" if not returned_total else "full" if fully_returned else "partial",
        lines=return_lines, refund_known=refund_known, refund_total=money_text(refund_total) if refund_known else None)
    if not refund_known:
        blockers.append("return_refund_unproven")
    blockers[:] = sorted(set(blockers))
    if result["status"] != "isolated_platform" and not blockers:
        result["status"] = "proved_synthetic"
    return result


def build_fulfillment_demo():
    """Fixed local scenarios only; callable without a database or provider."""
    from .fulfillment_fixtures import fulfillment_demo_inputs
    from .settlement import preview_settlement

    scenarios = []
    for item in fulfillment_demo_inputs():
        fulfillment = preview_fulfillment(item["order"], approved_context=item["fulfillment_context"])
        settlement = preview_settlement(item["order"], fulfillment,
            approved_context=item["settlement_context"], observations=item["observations"])
        scenarios.append({"id": item["id"], "title": item["title"], "channel": item["order"]["channel"],
            "status": "proved_synthetic" if fulfillment["status"] == settlement["status"] == "proved_synthetic" else
                      "isolated_platform" if fulfillment["status"] == "isolated_platform" else "held",
            "evidence": sorted(set(fulfillment["evidence"] + settlement["evidence"])),
            "blockers": sorted(set(fulfillment["blockers"] + settlement["blockers"])),
            "fulfillment": fulfillment, "settlement": settlement})
    return {"mode": "synthetic_fulfillment_preview", "contract_version": CONTRACT_VERSION, **preview_flags(),
        "scenarios": scenarios,
        "paths": [{"id": item["id"], "status": item["status"], "evidence": item["evidence"], "blockers": item["blockers"]}
                  for item in scenarios],
        "release_blockers": ["official_shipping_permissions_unproven", "production_writer_contract_unapproved",
            "native_finance_and_bank_match_unproven", "returns_inspection_and_stock_authority_unproven",
            "live_operational_approval_required"]}
