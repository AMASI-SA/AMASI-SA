"""NARROW read-only 'other' monitor: saved fixed-asset purchase source only.

The existing financial_movements native writer supports fixed_asset alongside
general_expense and supplier_invoice. It stores a source row before trying to
post a balanced journal and sets ledger_failed on a reported error or
ledger_txn_group_id on success. This adapter reads ONLY source metadata.

It is NOT a catch-all general-ledger monitor. An unlinked source marker is
NOT proof of a missing GL journal, and a linked marker is NOT proof its
entries are correct. Never retry, post, or change the original movement.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

from hashlib import sha256

CATEGORY = "other"
COLLECTION = "financial_movements"
SOURCE_TYPE = "fixed_asset"
MAX_ROWS = 350
VALID_STATES = frozenset({"posted", "ledger_failed"})
FIELDS = {
    "_id": 0, "user_id": 1, "id": 1, "movement_type": 1,
    "status": 1, "ledger_txn_group_id": 1,
    "created_at": 1,
}


def _identifier(value):
    return (
        type(value) is str and 0 < len(value) <= 200
        and value.strip() == value
        and all(32 <= ord(c) < 127 for c in value)
    )


def prepared_saved_fixed_asset_review(rows, *, owner_id):
    """Review only writer-reported source status; all money totals unknown."""
    if (not _identifier(owner_id) or type(rows) not in (tuple, list)
            or len(rows) > MAX_ROWS):
        raise ValueError("fixed asset monitor owner/source bound invalid")
    seen, findings = set(), []
    for row in rows:
        if (type(row) is not dict or row.get("user_id") != owner_id
                or row.get("movement_type") != SOURCE_TYPE):
            raise ValueError("fixed asset monitor owner or source type invalid")
        ident, state, group = (
            row.get("id"), row.get("status"), row.get("ledger_txn_group_id")
        )
        if (not _identifier(ident) or ident in seen
                or state not in VALID_STATES):
            raise ValueError("fixed asset saved identity or status invalid")
        seen.add(ident)
        if group not in (None, "") and not _identifier(group):
            raise ValueError("fixed asset saved journal marker invalid")
        if state == "ledger_failed":
            state_out, code, label = (
                "needs_review", "fixed_asset_source_reported_journal_failure",
                "سجل شراء الأصل يشير لتعثر تسجيل القيد؛ تحقق من الدفتر قبل أي إعادة",
            )
        elif group in (None, ""):
            state_out, code, label = (
                "needs_review", "fixed_asset_posted_source_without_group",
                "شراء أصل موسوم مرحلًا دون مرجع مجموعة قيد محفوظ؛ يحتاج مطابقة",
            )
        else:
            # The exact committed GL source/legs were NOT verified by this
            # metadata-only scan. Never certify a missing or fully correct GL.
            continue
        digest = sha256(
            ("\0".join(("fixed-asset-source-review-v1", owner_id, ident))).encode()
        ).hexdigest()
        findings.append({
            **identity_fields(owner_id, "asset", ident),
            "source_id": "fixed-asset:" + digest,
            "reference": "أصل ثابت / " + digest[:12],
            "source_type": "saved_fixed_asset_financial_movement",
            "status": state_out, "reason_code": code,
            "reason_label": label,
        })
    return {
        "category": CATEGORY, "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "saved_fixed_asset_source_status_only_not_other_gl_inventory",
    }


async def collect_saved_fixed_asset_review(db, owner_id):
    """Optional read-only owner-scoped worker; no finance or stock writes."""
    if not _identifier(owner_id):
        raise ValueError("fixed asset monitor owner invalid")
    cursor = db[COLLECTION].find(
        {"user_id": owner_id, "movement_type": SOURCE_TYPE,
         "status": {"$in": sorted(VALID_STATES)}},
        FIELDS, max_time_ms=1500,
    ).sort([("created_at", -1), ("id", 1)]).limit(MAX_ROWS + 1)
    rows = await cursor.to_list(MAX_ROWS + 1)
    if len(rows) > MAX_ROWS:
        raise ValueError("fixed asset monitor source truncated")
    return prepared_saved_fixed_asset_review(rows, owner_id=owner_id)
