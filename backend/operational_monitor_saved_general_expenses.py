"""Partial, owner-scoped saved *general expense* posting-review candidates.

The existing financial_movements POST route owns the original accounting
writer and records `movement_type=general_expense`, `status=posted` or
`status=ledger_failed`, plus `ledger_txn_group_id` if available. This
optional monitor reads only those saved metadata fields, never triggers
retry or writes a journal, and never assumes a missing group marker proves
an unposted debit. Other expense rails require separate validated adapters.

Explicitly outside startup, HTTP reports and financial posting requests.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

COLLECTION = "financial_movements"
CATEGORY = "expenses"
SOURCE = "general_expense"
MAX_ROWS = 350
MAX_ID = 180
STATUSES = frozenset({"posted", "ledger_failed"})
FIELDS = {
    "_id": 0, "user_id": 1, "id": 1, "movement_type": 1,
    "status": 1, "ledger_txn_group_id": 1,
    "created_at": 1,
}


def _id(value, *, limit=MAX_ID):
    return (
        type(value) is str and 0 < len(value) <= limit
        and value.strip() == value
        and all(31 < ord(ch) < 127 for ch in value)
    )


def prepared_saved_general_expense_candidates(rows, *, owner_id):
    """Classify source status contradictions for human review, not GL absence.

    A `ledger_failed` marker is a writer-reported outcome, not verified
    absence of a partially committed GL transaction. Never recommend an
    automatic retry, since the existing journal may already have been posted.
    A `posted` marker + group ID is also not a completeness certificate:
    the original GL group/legs are not loaded by this reader.
    """
    if not _id(owner_id, limit=256):
        raise ValueError("expense monitor owner invalid")
    if type(rows) not in (list, tuple) or len(rows) > MAX_ROWS:
        raise ValueError("expense monitor source unbounded")
    seen, findings = set(), []
    for rec in rows:
        if (type(rec) is not dict or rec.get("user_id") != owner_id
                or rec.get("movement_type") != SOURCE):
            raise ValueError("expense monitor source or tenant mismatch")
        rid, status, group = (
            rec.get("id"), rec.get("status"), rec.get("ledger_txn_group_id")
        )
        if not _id(rid) or rid in seen or status not in STATUSES:
            raise ValueError("expense monitor row identity/status invalid")
        seen.add(rid)
        if group not in (None, "") and not _id(group):
            raise ValueError("expense monitor journal marker invalid")
        if status == "ledger_failed":
            # Even a failed writer acknowledgement might be racing a
            # committed transaction; never infer no journal is present.
            status_out, code, label = (
                "needs_review",
                "general_expense_writer_reported_failure",
                "سجل المصروف يذكر تعثر الترحيل؛ راجع القيد المحفوظ قبل أي إعادة",
            )
        elif not group:
            status_out, code, label = (
                "needs_review",
                "general_expense_posted_marker_without_group",
                "المصروف موسوم مرحلًا دون مرجع مجموعة قيد؛ يحتاج مطابقة مستقلة",
            )
        else:
            # A stored group ID is not independently validated GL evidence.
            # No alert is appropriate until the GL source is checked.
            continue
        findings.append({
            **identity_fields(owner_id, "movement", rid),
            "source_id": rid,
            "reference": "مصروف " + rid[-12:],
            "source_type": "saved_general_expense_financial_movement",
            "status": status_out, "reason_code": code,
            "reason_label": label,
        })
    return {
        "category": CATEGORY, "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "saved_financial_movement_expense_status_only_no_gl_attestation",
    }


async def collect_saved_general_expense_candidates(db, owner_id):
    """Optional worker-only read of bounded metadata; no bank/GL/PDF reads."""
    if not _id(owner_id, limit=256):
        raise ValueError("expense monitor owner invalid")
    cursor = db[COLLECTION].find(
        {"user_id": owner_id, "movement_type": SOURCE,
         "status": {"$in": sorted(STATUSES)}},
        FIELDS, max_time_ms=1500,
    ).sort([("created_at", -1), ("id", 1)]).limit(MAX_ROWS + 1)
    rows = await cursor.to_list(MAX_ROWS + 1)
    if len(rows) > MAX_ROWS:
        raise ValueError("expense monitor saved source cursor truncated")
    return prepared_saved_general_expense_candidates(rows, owner_id=owner_id)
