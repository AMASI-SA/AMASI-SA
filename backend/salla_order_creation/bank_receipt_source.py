"""Canonical private receipt source identity (ADR-001: 4, 9, 11, 14).

The signed intake persists image, document or text source metadata. Both the
quote writer and the one-order executor must accept the same validated pair.
Older image rows lack source_kind; their original image source remains valid.
No evidence content or payment confirmation is returned by this helper.
"""

from typing import Any
import re
from .bank_receipt_review import _money

CLASSIFICATION_POLICY = "receipt_amount_visible_v1"
CLASSIFICATION_STATE = "classified_transfer_receipt"


def bank_receipt_source_kind(record: Any) -> str | None:
    if not isinstance(record, dict):
        return None
    kind = record.get("source_kind", "image")
    if kind not in ("image", "file", "text"):
        return None
    if record.get("receipt_screening_policy") == CLASSIFICATION_POLICY:
        return kind if classified_receipt_valid(record) else None
    if (record.get("receipt_screening_policy") is not None
            or record.get("source") != f"chatwoot_verified_{kind}_bank_receipt_v1"):
        return None
    attachment = record.get("source_attachment_id")
    if type(attachment) is not int:
        return None
    if (kind == "text" and attachment != 0) or (kind != "text" and attachment <= 0):
        return None
    return kind


def classified_receipt_valid(record: Any) -> bool:
    """Type classification only, tied to an actual original private attachment."""
    if not isinstance(record, dict):
        return False
    kind = record.get("source_kind")
    fingerprint = record.get("receipt_source_fingerprint")
    return (
        kind in ("image", "file")
        and record.get("source") == f"chatwoot_classified_{kind}_bank_receipt_v1"
        and record.get("state") == CLASSIFICATION_STATE
        and record.get("receipt_screening_policy") == CLASSIFICATION_POLICY
        and record.get("bank_transfer_shown") is True
        and _money(record.get("receipt_visible_amount")) is not None
        and (record.get("receipt_visible_currency") is None
             or (type(record["receipt_visible_currency"]) is str
                 and re.fullmatch(r"[A-Z]{3}", record["receipt_visible_currency"]) is not None))
        and record.get("receipt_amount_sar") == (
            record["receipt_visible_amount"] if record.get("receipt_visible_currency") == "SAR" else None)
        and record.get("beneficiary_verified") is False
        and record.get("credit_received") is False
        and record.get("staff_review_required") is True
        and record.get("bank_id") is None
        and record.get("reference_fingerprint") is None
        and type(record.get("source_attachment_id")) is int
        and record["source_attachment_id"] > 0
        and type(fingerprint) is str and re.fullmatch(r"[0-9a-f]{64}", fingerprint) is not None
    )


async def load_pending_receipt(db, scope):
    """Existing strict evidence remains valid; classification is explicitly distinct."""
    rows = db.salla_ai_bank_receipt_evidence
    legacy = await rows.find_one({**scope, "state": "appearance_plausible"})
    if legacy is not None:
        if (legacy.get("receipt_screening_policy") is not None
                or bank_receipt_source_kind(legacy) is None):
            return None
        return legacy
    classified = await rows.find_one({**scope, "state": CLASSIFICATION_STATE})
    return classified if classified_receipt_valid(classified) else None
