"""Offline read-only matching of verified external effects to committed movements.

This is NOT mounted on any financial writer or report path. Source collectors
must prove original source eligibility/owner/cutoff separately; this comparator
does not decide whether an order is paid by reading an untrusted list header.
"""
from __future__ import annotations

from collections import defaultdict

MAX_BATCH = 2000


def _str(row, key):
    value = row.get(key)
    return value.strip() if isinstance(value, str) else ""


def match_verified_events(events, recorded, *, owner_id, source_complete,
                          recorded_complete=False):
    """Return monitor-only exceptions, with unknown coverage fail-closed.

    Caller has already bounded and authenticated original source inventory.
    Each expected_effect is a *distinct existing accounting operation* (not a
    new posting instruction). A review receipt can be pending approval; it does
    not become a posting failure until approval authorizes its existing writer.
    """
    if not isinstance(owner_id, str) or not owner_id:
        raise ValueError("owner identity required")
    if type(source_complete) is not bool or type(recorded_complete) is not bool:
        raise ValueError("source and recorded coverage must be explicit booleans")
    if not isinstance(events, (list, tuple)) or not isinstance(recorded, (list, tuple)):
        raise ValueError("bounded materialized input required")
    if len(events) > MAX_BATCH or len(recorded) > MAX_BATCH * 8:
        raise ValueError("monitor input is not bounded")

    committed = defaultdict(list)
    for row in recorded:
        if not isinstance(row, dict) or row.get("owner_id") != owner_id:
            raise ValueError("recorded scope is incomplete")
        if row.get("state") != "committed":
            continue
        source_id, effect = _str(row, "source_id"), _str(row, "effect")
        if source_id and effect:
            committed[(source_id, effect)].append(row)

    findings = []
    evidence_incomplete = not (source_complete and recorded_complete)
    seen = set()
    for event in events:
        if not isinstance(event, dict) or event.get("owner_id") != owner_id:
            raise ValueError("source scope is incomplete")
        source_id = _str(event, "source_id")
        reference = _str(event, "reference")
        if not source_id or not reference or source_id in seen:
            raise ValueError("ambiguous or duplicate source identity")
        seen.add(source_id)
        status = event.get("eligibility")
        source_type = _str(event, "source_type") or "business_event"
        # A source must explicitly attest eligibility; an unknown/failed source
        # is not a non-posted transaction and never counts as 'zero missing'.
        if status not in {"eligible", "not_due", "pending_approval", "unknown"}:
            raise ValueError("invalid eligibility evidence")
        if status == "not_due":
            continue
        if status == "unknown" or event.get("proof_complete") is not True:
            evidence_incomplete = True
            findings.append({
                "source_id": source_id, "reference": reference, "source_type": source_type,
                "status": "source_unavailable", "reason_code": "eligibility_unverified",
                "reason_label": "دليل الاستحقاق أو المصدر غير مكتمل",
            })
            continue
        if status == "pending_approval":
            findings.append({
                "source_id": source_id, "reference": reference, "source_type": source_type,
                "status": "awaiting_approval", "reason_code": "receipt_requires_approval",
                "reason_label": "الإيصال بانتظار الاعتماد قبل التسجيل",
            })
            continue
        effects = event.get("expected_effects")
        if not isinstance(effects, (list, tuple)) or not effects or len(effects) > 12:
            evidence_incomplete = True
            findings.append({
                "source_id": source_id, "reference": reference, "source_type": source_type,
                "status": "source_unavailable", "reason_code": "expected_effects_unverified",
                "reason_label": "أنواع القيود المستحقة غير مثبتة",
            })
            continue
        if any(not isinstance(effect, str) or not effect.strip() for effect in effects) or len(set(effects)) != len(effects):
            raise ValueError("ambiguous expected financial effects")
        matched = {effect: committed.get((source_id, effect), []) for effect in effects}
        if any(len(rows) > 1 for rows in matched.values()):
            for effect, rows in matched.items():
                if len(rows) > 1:
                    findings.append({
                        "source_id": source_id, "reference": reference, "source_type": source_type,
                        "expected_effect": effect, "status": "needs_review",
                        "reason_code": "multiple_committed_effects",
                        "reason_label": "توجد قيود متكررة لهذا الأثر؛ تحتاج مراجعة",
                    })
            # A record with duplicates must not be treated as a normal success.
        missing = [effect for effect, rows in matched.items() if not rows]
        for effect in missing:
            partial = any(bool(rows) for rows in matched.values())
            findings.append({
                "source_id": source_id, "reference": reference, "source_type": source_type,
                "expected_effect": effect,
                "status": ("partial_posting" if partial else "not_posted")
                          if recorded_complete else "needs_review",
                "reason_code": ("expected_effect_missing" if recorded_complete
                                else "recorded_effect_inventory_unverified"),
                "reason_label": ("أثر محاسبي مستحق لم يُسجل" if recorded_complete
                                 else "دليل وجود القيد غير مكتمل؛ راجع لقطة التسجيل الحالية"),
            })
    coverage = "partial" if evidence_incomplete else "complete"
    return {
        "coverage": coverage,
        "count": len(findings) if coverage == "complete" else None,
        "observed_count": len(findings),
        "findings": findings,
        "source_reads_performed": False,
        "recorded_inventory_complete": recorded_complete,
        "source_full_inventory_verified": source_complete,
        "financial_posting_performed": False,
    }
