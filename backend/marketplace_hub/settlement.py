"""Pure synthetic reconciliation, never an invoice, ledger or balance writer.

An approved, exact-scope policy maps explicit system references to one economic
effect and its sole writing system. References in the other systems are mirrors.
Amounts alone cannot identify effects or establish a production writer policy.
"""
from decimal import Decimal

from .fulfillment import (amount_value, fulfillment_scope, money_text, money_value,
                          preview_flags, scoped_context, _identifier)
from .impact_evidence import lifecycle_issue

SYSTEMS = frozenset({"salla", "erp", "qoyod"})
KINDS = frozenset({"invoice", "deduction", "refund"})


def _same_order(left, right):
    return isinstance(left, dict) and all(left.get(key) == right.get(key)
        for key in ("channel", "seller_id", "external_order_id", "package_id"))


def preview_settlement(order, fulfillment_preview, *, approved_context=None, observations=()):
    scope = fulfillment_scope(order)
    currency = scope["currency"] if scope else None
    result = {**preview_flags(), "scope": scope, "status": "held", "known": False, "currency": currency,
        "gross": None, "deductions": None, "refunds": None, "net": None,
        "matched_effects": [], "conflicts": [], "ignored_observations": 0,
        "bank_match": "unproven", "evidence": [], "blockers": []}
    blockers, conflicts, evidence = result["blockers"], result["conflicts"], result["evidence"]

    def conflict(effect_id, code, systems=()):
        row = {"effect_id": effect_id, "code": code, "systems": sorted(set(systems))}
        if row not in conflicts:
            conflicts.append(row)
        if code not in blockers:
            blockers.append(code)

    if (not isinstance(order, dict) or order.get("synthetic") is not True or scope is None or lifecycle_issue(order)):
        blockers.append("settlement_order_evidence_unproven")
        return result
    if (not isinstance(fulfillment_preview, dict) or fulfillment_preview.get("scope") != scope
            or fulfillment_preview.get("synthetic") is not True or fulfillment_preview.get("operational_effect") is not False):
        blockers.append("settlement_fulfillment_scope_mismatch")
        return result
    if order.get("fulfillment") == "platform" or fulfillment_preview.get("fulfillment") == "platform":
        result["status"] = "isolated_platform"
        blockers.append("platform_settlement_contract_unproven")
        return result
    if not scoped_context(approved_context, scope):
        blockers.append("approved_settlement_scope_missing")
        return result
    evidence.append("exact_settlement_server_scope")
    policy = approved_context
    if policy.get("reconciliation_complete") is not True:
        blockers.append("settlement_manifest_incomplete")
    if fulfillment_preview.get("fulfillment") != "merchant":
        blockers.append("settlement_fulfillment_unproven")
    fee = amount_value(fulfillment_preview.get("shipping_fee"), currency)
    if fee is None or fulfillment_preview.get("shipping_fee", {}).get("known") is not True:
        blockers.append("shipping_fee_unproven")
    payment = fulfillment_preview.get("payment", {})
    if payment.get("proof") != "proved_synthetic":
        blockers.append("payment_method_unproven")
    if payment.get("method") == "cod" and payment.get("collection_proof") != "proved_synthetic":
        blockers.append("cod_collection_unproven")
    returns = fulfillment_preview.get("returns", {})
    if returns.get("refund_known") is not True:
        blockers.append("return_refund_unproven")
    effects = policy.get("effects")
    if not isinstance(effects, list) or not 1 <= len(effects) <= 50:
        blockers.append("effect_policy_unproven")
        return result
    by_id, aliases = {}, {}
    invalid_policy = False
    for effect in effects:
        if not isinstance(effect, dict) or not _identifier(effect.get("effect_id")):
            conflict(None, "effect_policy_unproven")
            invalid_policy = True
            continue
        key = effect["effect_id"]
        references = effect.get("references")
        if (key in by_id or not isinstance(effect.get("kind"), str) or effect["kind"] not in KINDS
                or not isinstance(effect.get("writer"), str) or effect["writer"] not in SYSTEMS
                or effect.get("currency") != currency or money_value(effect.get("amount")) is None
                or not isinstance(references, list) or not 1 <= len(references) <= 3
                or any(not isinstance(ref, dict) or not isinstance(ref.get("system"), str) or ref["system"] not in SYSTEMS
                       or not _identifier(ref.get("reference")) for ref in references)
                or len({ref["system"] for ref in references}) != len(references)
                or effect.get("writer") not in {ref["system"] for ref in references}):
            conflict(key, "effect_policy_unproven")
            invalid_policy = True
            continue
        by_id[key] = effect
        for ref in references:
            alias = (ref["system"], ref["reference"])
            if alias in aliases:
                conflict(key, "effect_reference_ambiguous", [ref["system"]])
                conflict(aliases[alias], "effect_reference_ambiguous", [ref["system"]])
                invalid_policy = True
            else:
                aliases[alias] = key
    if len([effect for effect in by_id.values() if effect["kind"] == "invoice"]) != 1:
        conflict(None, "invoice_policy_ambiguous")
        invalid_policy = True
    if not isinstance(observations, (tuple, list)) or len(observations) > 500:
        blockers.append("settlement_observations_invalid")
        return result
    grouped = {key: [] for key in by_id}
    for observation in observations:
        if not isinstance(observation, dict) or not _same_order(observation.get("scope"), scope):
            result["ignored_observations"] += 1
            continue
        system, reference = observation.get("system"), observation.get("reference")
        alias = (system, reference) if isinstance(system, str) and isinstance(reference, str) else None
        key = aliases.get(alias)
        if observation.get("scope") != scope:
            conflict(key, "effect_order_scope_conflict", [system] if isinstance(system, str) and system in SYSTEMS else [])
            continue
        if key is None:
            conflict(None, "effect_reference_unmatched", [system] if isinstance(system, str) and system in SYSTEMS else [])
            continue
        effect = by_id[key]
        amount = money_value(observation.get("amount"))
        if (observation.get("synthetic") is not True or observation.get("kind") != effect["kind"]
                or observation.get("currency") != currency or amount is None
                or amount != money_value(effect["amount"]) or observation.get("role") not in ("writer", "reference")):
            conflict(key, "effect_value_conflict", [system])
            continue
        if observation["role"] == "writer" and system != effect["writer"]:
            conflict(key, "effect_multiple_writers", [system, effect["writer"]])
        grouped[key].append(observation)
    totals = {kind: Decimal("0") for kind in KINDS}
    all_matched = not invalid_policy
    for key, effect in by_id.items():
        rows = grouped[key]
        fingerprints = {(row["system"], row["reference"], row["role"]) for row in rows}
        # A source reference cannot be both a mirror and a writer. Exact retries
        # of a recorded fact remain one observation, not another economic effect.
        for ref in effect["references"]:
            roles = {row["role"] for row in rows if row["system"] == ref["system"] and row["reference"] == ref["reference"]}
            if len(roles) > 1:
                conflict(key, "effect_role_conflict", [ref["system"]])
        has_writer = any(row["system"] == effect["writer"] and row["role"] == "writer" for row in rows)
        conflicted = any(row["effect_id"] == key for row in conflicts)
        matched = has_writer and not conflicted
        if not has_writer:
            if "effect_writer_unproven" not in blockers:
                blockers.append("effect_writer_unproven")
        all_matched = all_matched and matched
        if matched:
            totals[effect["kind"]] += money_value(effect["amount"])
        result["matched_effects"].append({"effect_id": key, "kind": effect["kind"], "writer": effect["writer"],
            "status": "conflicted" if conflicted else "matched" if matched else "unproven",
            "amount": money_text(money_value(effect["amount"])), "counted_once": matched,
            "observed_systems": sorted({row["system"] for row in rows}),
            "duplicate_observations": len(rows) - len(fingerprints)})
    expected_gross = Decimal("0")
    for line in scope["lines"]:
        price = money_value(line["unit_price"])
        if price is None:
            expected_gross = None
            break
        expected_gross += price * (line["quantity"] - line["cancelled_quantity"])
    if expected_gross is None or totals["invoice"] != expected_gross:
        blockers.append("invoice_order_total_unproven")
    if payment.get("method") == "cod" and (expected_gross is None or money_value(payment.get("collected_amount")) != expected_gross):
        blockers.append("cod_collection_total_unproven")
    shipping_effects = [effect for effect in by_id.values() if effect.get("category") == "shipping"]
    if len(shipping_effects) != 1 or shipping_effects[0]["kind"] != "deduction" or money_value(shipping_effects[0]["amount"]) != fee:
        blockers.append("shipping_deduction_unproven")
    refund_by_line = {line["external_line_id"]: 0 for line in scope["lines"]}
    refund_amount_by_line = {line_id: Decimal("0") for line_id in refund_by_line}
    refund_allocations_total, allocations_valid = Decimal("0"), True
    for key, effect in by_id.items():
        if effect["kind"] != "refund":
            continue
        allocations = effect.get("line_allocations")
        if not isinstance(allocations, list) or not 1 <= len(allocations) <= 100:
            allocations_valid = False
            continue
        effect_total, seen = Decimal("0"), set()
        for allocation in allocations:
            if (not isinstance(allocation, dict) or not _identifier(allocation.get("external_line_id"))
                    or allocation["external_line_id"] not in refund_by_line
                    or allocation["external_line_id"] in seen or type(allocation.get("returned_quantity")) is not int
                    or not 1 <= allocation["returned_quantity"] <= 100000 or money_value(allocation.get("amount")) is None):
                allocations_valid = False
                continue
            seen.add(allocation["external_line_id"])
            refund_by_line[allocation["external_line_id"]] += allocation["returned_quantity"]
            amount = money_value(allocation["amount"])
            refund_amount_by_line[allocation["external_line_id"]] += amount
            effect_total += amount
        if effect_total != money_value(effect["amount"]):
            allocations_valid = False
        refund_allocations_total += effect_total
    # Equal aggregate money cannot conceal moving a refund between lines.
    # Compare each allocation to that line's independent fulfillment proof.
    return_proofs, proved_lines = returns.get("lines"), {}
    if not isinstance(return_proofs, list) or len(return_proofs) != len(scope["lines"]):
        allocations_valid = False
    else:
        for proof in return_proofs:
            if (not isinstance(proof, dict) or not _identifier(proof.get("external_line_id"))
                    or proof["external_line_id"] not in refund_by_line
                    or proof["external_line_id"] in proved_lines or type(proof.get("returned_quantity")) is not int
                    or money_value(proof.get("refund_amount")) is None):
                allocations_valid = False
                continue
            proved_lines[proof["external_line_id"]] = proof
    if (not allocations_valid or any(refund_by_line[line["external_line_id"]] != line["returned_quantity"]
            or line["external_line_id"] not in proved_lines
            or proved_lines[line["external_line_id"]]["returned_quantity"] != line["returned_quantity"]
            or refund_amount_by_line[line["external_line_id"]] != money_value(proved_lines[line["external_line_id"]]["refund_amount"])
            for line in scope["lines"])
            or refund_allocations_total != money_value(returns.get("refund_total")) or totals["refund"] != refund_allocations_total):
        blockers.append("refund_line_allocation_unproven")
    if all_matched:
        result.update(gross=money_text(totals["invoice"]), deductions=money_text(totals["deduction"]),
                      refunds=money_text(totals["refund"]))
        evidence.append("single_writer_effects_matched")
        if any(len(rows) > 1 for rows in grouped.values()):
            evidence.append("cross_system_effect_counted_once")
    result["blockers"] = sorted(set(blockers))
    if all_matched and not result["blockers"]:
        result.update(status="proved_synthetic", known=True,
                      net=money_text(totals["invoice"] - totals["deduction"] - totals["refund"]))
    return result
