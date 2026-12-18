"""Read-only supplier receiving candidates from the EXISTING saved comparison.

No new invoice eligibility rule, financial posting, source refresh or extra
check on an accounting writer. This is an unmounted/unscheduled monitoring
adapter for operational_supplier_invoice_preview(receiving_only=True).
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields, identifier

from decimal import Decimal, InvalidOperation

MAX_INVOICES = 2000
MAX_EFFECTS = 3000
MAX_ID = 180
NOT_POSTED = frozenset({"missing"})


def _amount(value):
    if isinstance(value, bool) or not isinstance(value, str):
        return None
    try:
        n = Decimal(value)
        if not n.is_finite() or n < 0 or n != n.quantize(Decimal("0.01")):
            return None
    except (ValueError, InvalidOperation):
        return None
    return format(n, ".2f")


def prepared_receiving_candidates(preview, *, owner_id):
    if (not isinstance(owner_id, str) or not owner_id
            or not isinstance(preview, dict)
            or preview.get("schema") != "receiving_component_coverage_v1"
            or preview.get("read_only") is not True
            or preview.get("posting_allowed") is not False
            or preview.get("snapshot_consistent") is not True
            or type(preview.get("state_revision")) is not int
            or preview["state_revision"] < 0
            or not isinstance(preview.get("started_at"), str)
            or not isinstance(preview.get("saved_balance_as_of"), str)
            or not isinstance(preview.get("rows"), list)
            or len(preview["rows"]) > MAX_INVOICES
            or type(preview.get("invoice_count")) is not int
            or preview["invoice_count"] != len(preview["rows"])
            or type(preview.get("after_snapshot_count")) is not int
            or preview["after_snapshot_count"] < 0):
        raise ValueError("supplier saved comparison scope or evidence invalid")

    found, invoice_ids = [], set()
    for row in preview["rows"]:
        if not isinstance(row, dict):
            raise ValueError("supplier invoice candidate invalid")
        iid = row.get("invoice_id")
        if not isinstance(iid, str) or not iid or iid in invoice_ids or len(iid) > MAX_ID:
            raise ValueError("supplier invoice candidate identity ambiguous")
        invoice_ids.add(iid)
        reference = row.get("invoice_number")
        reference = reference if isinstance(reference, str) and reference else iid
        if len(reference) > MAX_ID:
            raise ValueError("supplier invoice reference exceeds bound")
        differences = row.get("differences")
        if not isinstance(differences, list) or len(differences) > MAX_EFFECTS:
            raise ValueError("supplier invoice component candidates unbounded")
        approved = row.get("approved_at")
        date = approved[:10] if isinstance(approved, str) and len(approved) >= 10 else None
        base = {
            **identity_fields(owner_id, "invoice", iid,
                              *(('supplier', row['supplier_id']) if identifier(row.get('supplier_id')) else ())),
            "reference": reference, "source_type": "approved_supplier_receiving_invoice",
            "currency": "SAR", **({"business_date": date} if date else {}),
        }
        if row.get("source_issue"):
            found.append({
                **base, "source_id": iid + ":source",
                "status": "needs_review", "reason_code": "supplier_invoice_source_invalid",
                "reason_label": "مستند فاتورة المورد غير مكتمل؛ راجع المصدر",
            })
            continue
        if (type(row.get("extra_saved_count")) is not int or row["extra_saved_count"] < 0
                or type(row.get("matched_components")) is not int
                or type(row.get("component_count")) is not int
                or not 0 <= row["matched_components"] <= row["component_count"]):
            raise ValueError("supplier receiving evidence counts invalid")
        if row["extra_saved_count"]:
            found.append({
                **base, "source_id": iid + ":extra",
                "status": "needs_review",
                "reason_code": "supplier_invoice_extra_saved_component",
                "reason_label": "توجد بنود مالية محفوظة لا تطابق مكونات فاتورة المورد",
            })
        seen_components = set()
        for piece in differences:
            if not isinstance(piece, dict):
                raise ValueError("supplier invoice component invalid")
            pid, component = piece.get("piece_id"), piece.get("component")
            if not isinstance(pid, str) or not pid or not isinstance(component, str) or not component:
                raise ValueError("supplier invoice component identity missing")
            effect = "receipt:" + iid + ":" + pid + ":" + component
            if effect in seen_components or len(effect) > MAX_ID:
                raise ValueError("supplier invoice component duplicate/overbound")
            seen_components.add(effect)
            why = piece.get("status")
            gross = _amount(piece.get("source_amount_sar"))
            # A zero-value or unverified component is not a missing monetary
            # payable. Preserve it for review without inventing a journal leg.
            missing = why in NOT_POSTED and gross is not None and Decimal(gross) > 0
            found.append({
                **base, "source_id": effect,
                "status": "not_posted" if missing else "needs_review",
                "reason_code": ("supplier_receipt_component_missing" if missing
                                else "supplier_receipt_component_evidence_conflict"),
                "reason_label": ("بند استلام معتمد لم يظهر له الأثر المحاسبي المحفوظ"
                                 if missing else "دليل بند المورد غير مطابق؛ يحتاج مراجعة"),
                "expected_effect": "supplier_receipt_component",
                **({"amount": gross} if gross is not None else {}),
            })
    if len(found) > MAX_EFFECTS:
        raise ValueError("supplier receiving monitor output unbounded")
    return {
        "category": "suppliers", "coverage": "partial", "count": None,
        "observed_count": len(found), "findings": found,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "verified_saved_receiving_comparison_not_live_source_completeness",
        "saved_balance_as_of": preview["saved_balance_as_of"],
        "after_snapshot_count": preview["after_snapshot_count"],
    }


async def collect_saved_receiving_candidates(db, owner_id):
    """Optional worker-only invocation of an existing read-only snapshot reader."""
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise ValueError("supplier monitor owner missing")
    from operational_supplier_invoice_preview import supplier_invoice_preview
    result = await supplier_invoice_preview(db, owner_id, receiving_only=True)
    return prepared_receiving_candidates(result, owner_id=owner_id)
