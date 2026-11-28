"""Canonical private receipt source identity (ADR-001: 4, 9, 11, 14).

The signed intake persists image, document or text source metadata. Both the
quote writer and the one-order executor must accept the same validated pair.
Older image rows lack source_kind; their original image source remains valid.
No evidence content or payment confirmation is returned by this helper.
"""

from typing import Any


def bank_receipt_source_kind(record: Any) -> str | None:
    if not isinstance(record, dict):
        return None
    kind = record.get("source_kind", "image")
    if kind not in ("image", "file", "text"):
        return None
    if record.get("source") != f"chatwoot_verified_{kind}_bank_receipt_v1":
        return None
    attachment = record.get("source_attachment_id")
    if type(attachment) is not int:
        return None
    if (kind == "text" and attachment != 0) or (kind != "text" and attachment <= 0):
        return None
    return kind
