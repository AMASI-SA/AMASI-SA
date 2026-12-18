"""Read-only candidate screening of existing SAVED shipping source issues.

This is not a complete shipping reconciliation and never checks external
Salla/carrier sources. It only moves existing saved source exceptions into an
independent, partial-only monitor candidate; no financial writer or GET calls it.
"""
from __future__ import annotations

MAX_ISSUES = 3500
MAX_FINDINGS = 500


def shipping_issue(issue):
    if not isinstance(issue, dict):
        return False
    code = str(issue.get("code") or "")
    return (
        issue.get("component") in {"shipping_fee", "base_shipping", "cod_commission"}
        or issue.get("courier_fee_review") is not None
        or issue.get("completed_shipping_review") is not None
        or any(part in code for part in (
            "shipping_", "courier_", "delivery_", "aramex_", "waybill_",
        ))
    )


def prepared_saved_shipping_issues(snapshot, *, owner_id):
    if (not isinstance(owner_id, str) or not owner_id
            or not isinstance(snapshot, dict)
            or snapshot.get("_id") != owner_id or snapshot.get("owner_id") != owner_id
            or snapshot.get("status") != "active"
            or not isinstance(snapshot.get("started_at"), str)
            or not snapshot["started_at"]
            or not isinstance((snapshot.get("engine") or {}).get("as_of"), str)
            or not (snapshot.get("engine") or {}).get("as_of")):
        raise ValueError("saved shipping monitor owner or snapshot invalid")
    issues = (snapshot.get("engine") or {}).get("issues", [])
    if not isinstance(issues, list) or len(issues) > MAX_ISSUES:
        raise ValueError("saved shipping issue inventory not bounded")
    results, seen = [], set()
    for issue in issues:
        if not isinstance(issue, dict):
            raise ValueError("saved shipping source issue invalid")
        if not shipping_issue(issue):
            continue
        # Explicitly retain global storage/financial-integrity incidents in
        # the original report. They cannot be recast as a shipping-only fault.
        code = issue.get("code")
        if not isinstance(code, str) or not code or len(code) > 80:
            raise ValueError("shipping issue code ambiguous")
        source = issue.get("source_id")
        if not isinstance(source, str) or not source or len(source) > 130:
            # Anonymous source faults are not a proven missing courier entry.
            # A complete source collector must later resolve its identity.
            continue
        identity = "shipping_issue:" + source + ":" + code
        if len(identity) > 180:
            raise ValueError("saved shipping monitor identity too long")
        if identity in seen:
            continue
        seen.add(identity)
        reference = issue.get("order_number")
        reference = reference if isinstance(reference, str) and reference.strip() else source
        if len(reference) > 180:
            raise ValueError("shipping order reference overlong")
        from operational_monitor_saved_source_issues import issue_label
        results.append({
            "source_id": identity,
            "source_type": "saved_shipping_source_exception",
            "reference": reference,
            "status": "needs_review",
            "reason_code": code,
            "reason_label": issue_label(code),
            "currency": "SAR",
        })
    if len(results) > MAX_FINDINGS:
        raise ValueError("saved shipping monitor output beyond safe bound")
    return {
        "category": "shipping", "coverage": "partial", "count": None,
        "observed_count": len(results), "findings": results,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "saved_shipping_issues_not_complete_source_inventory",
        "saved_balance_as_of": snapshot["engine"]["as_of"],
    }


async def collect_saved_shipping_issue_candidates(db, owner_id):
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise ValueError("saved shipping monitor owner invalid")
    from operational_state_pages import read_view
    snapshot = await read_view(
        db, {"_id": owner_id, "owner_id": owner_id},
        {"_id": 1, "owner_id": 1, "status": 1,
         "started_at": 1, "engine.as_of": 1, "engine.issues": 1},
    )
    issues = (snapshot.get("engine") or {}).get("issues") if isinstance(snapshot, dict) else None
    if not isinstance(issues, list):
        raise ValueError("saved shipping issues unavailable")
    from operational_monitor_source_batches import combine_candidates
    # Filter by the same source classifier before each bounded transform;
    # unrelated saved issues must not consume the shipping page allowance.
    relevant = [issue for issue in issues if shipping_issue(issue)]
    pages = []
    for offset in range(0, max(1, len(relevant)), MAX_FINDINGS):
        view = {**snapshot, "engine": {**snapshot["engine"], "issues": relevant[offset:offset + MAX_FINDINGS]}}
        pages.append(prepared_saved_shipping_issues(view, owner_id=owner_id))
    result = combine_candidates("shipping", pages, "paged_saved_shipping_issues_not_complete_source_inventory",
                                deduplicate=True)
    result["saved_balance_as_of"] = snapshot["engine"]["as_of"]
    return result
