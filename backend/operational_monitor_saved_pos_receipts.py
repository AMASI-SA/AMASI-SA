"""Owner-bound, read-only POS ("شبكة") receipt review monitoring.

This is a deliberately NARROW saved-source adapter for store-driver
card-terminal receipts only, reusing the already-reviewed driver receipt
evidence reader. It does not enumerate other bank, shipping-company or
standalone POS terminals and never certifies the full merchant receipt
inventory. It is never a financial writer or receipt approval route.

The SAME underlying review is also visible in the driver_receipts category.
This is a second VIEW of one review, never a second economic event/journal.
"""
from __future__ import annotations

from operational_monitor_saved_driver_receipts import (
    MAX_REVIEWS, MAX_RECEIPTS, REVIEWS, RECEIPTS,
    FIELDS_REVIEW, FIELDS_RECEIPT,
    prepared_driver_receipt_candidates,
    receipt_operational_period,
)

CATEGORY = "pos_receipts"
METHOD = "card_terminal"
ACCEPTED = frozenset({"pending", "approved"})
LABEL_PENDING = "إيصال شبكة موصل محفوظ بانتظار اعتماد المحاسب؛ يظهر أيضًا بقسم إيصالات الموصلين"
LABEL_APPROVED = "تم اعتماد إيصال شبكة الموصل ولم تتأكد مطابقة أثره المحاسبي؛ لا تُكرر القيد"


def prepared_saved_pos_receipt_candidates(reviews, receipts, *, owner_id,
                                          started_at, as_of=None):
    """Project ONLY card-terminal review candidates into monitor-only fields.

    Reuses validation of original receipt token, immutable image digest,
    review status, amount, exact owner and duplicate identities. Neither the
    token, image, bank source, or raw request is exported in a finding.
    """
    if (type(owner_id) is not str or not owner_id.strip()
            or len(owner_id) > 256):
        raise ValueError("pos monitor owner invalid")
    if not isinstance(reviews, (tuple, list)) or len(reviews) > MAX_REVIEWS:
        raise ValueError("pos monitor review scope invalid")
    if not isinstance(receipts, (tuple, list)) or len(receipts) > MAX_RECEIPTS:
        raise ValueError("pos monitor receipt scope invalid")
    for row in reviews:
        if (not isinstance(row, dict) or row.get("user_id") != owner_id
                or row.get("payment_method") != METHOD
                or row.get("status") not in ACCEPTED):
            raise ValueError("pos monitor review source out of scope")

    scoped = prepared_driver_receipt_candidates(
        reviews, receipts, owner_id=owner_id, started_at=started_at, as_of=as_of,
    )
    findings = []
    for item in scoped["findings"]:
        if item.get("status") not in {
            "awaiting_approval", "awaiting_execution", "needs_review", "source_unavailable",
        }:
            raise ValueError("pos receipt monitor unexpected review status")
        out = {
            **{key: value for key, value in item.items() if key.startswith("monitor_")},
            "source_id": item["source_id"],  # original shared review ID
            "reference": item["reference"],
            "source_type": "saved_store_driver_card_terminal_receipt",
            "status": item["status"],
            "reason_code": item["reason_code"],
            "reason_label": (
                LABEL_PENDING
                if item["status"] == "awaiting_approval"
                else LABEL_APPROVED
                if item["reason_code"] == "approved_receipt_effect_not_checked"
                else item["reason_label"]
            ),
        }
        if "amount" in item:
            # Saved review amount is NOT evidence of a bank deposit.
            out["amount"], out["currency"] = item["amount"], "SAR"
        findings.append(out)
    return {
        "category": CATEGORY, "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": False,
        "financial_posting_performed": False,
        "provenance": "saved_driver_card_terminal_reviews_shared_source_not_bank_ledger_proof",
    }


async def collect_saved_pos_receipt_candidates(db, owner_id, *, as_of=None):
    """Optional worker-only bounded metadata read; no original image/GL read."""
    if (type(owner_id) is not str or not owner_id.strip()
            or len(owner_id) > 256):
        raise ValueError("pos monitor owner invalid")

    start, clock = await receipt_operational_period(db, owner_id, as_of=as_of)
    cursor = db[REVIEWS].find(
        {"user_id": owner_id, "payment_method": METHOD,
         "status": {"$in": sorted(ACCEPTED)}},
        FIELDS_REVIEW, max_time_ms=1500,
    ).sort([("id", 1)]).limit(MAX_REVIEWS + 1)
    reviews = await cursor.to_list(MAX_REVIEWS + 1)
    if len(reviews) > MAX_REVIEWS:
        raise ValueError("pos monitor review source truncated")

    ids = [row.get("assignment_id") for row in reviews if isinstance(row, dict)]
    if not reviews:
        return {**prepared_saved_pos_receipt_candidates(
                    [], [], owner_id=owner_id, started_at=start, as_of=clock),
                "source_reads_performed": True}
    if (len(ids) != len(reviews)
            or any(type(x) is not str or not x.strip() for x in ids)):
        raise ValueError("pos monitor assignment source invalid")

    receipts = await db[RECEIPTS].find(
        {"user_id": owner_id, "assignment_id": {"$in": sorted(set(ids))},
         "status": "bound"},
        FIELDS_RECEIPT, max_time_ms=1500,
    ).sort([("assignment_id", 1), ("token", 1)]
    ).limit(MAX_RECEIPTS + 1).to_list(MAX_RECEIPTS + 1)
    if len(receipts) > MAX_RECEIPTS:
        raise ValueError("pos monitor receipt source truncated")

    result = prepared_saved_pos_receipt_candidates(
        reviews, receipts, owner_id=owner_id, started_at=start, as_of=clock,
    )
    return {**result, "source_reads_performed": True}
