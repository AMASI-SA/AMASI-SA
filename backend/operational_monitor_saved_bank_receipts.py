"""Saved operational courier bank statement receipts awaiting classification.

Independent and unscheduled monitor. This reads an already imported,
owner-scoped, immutable bank fact's METADATA (not XLSX bytes) and validates
its existing seal before displaying a review candidate. An unclassified
incoming bank row is not proof of an unposted courier receipt, missing cash
or a ledger entry; only the existing accountant approval flow can consume it.

Other personal/merchant banking sources are outside this reader's scope.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields, identifier

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from zoneinfo import ZoneInfo

COLLECTION = "operational_driver_bank_movements_v1"
SOURCE = "operational_driver_bank_statement"
MAX_ROWS = 300
EXCLUDE_SEAL = frozenset({
    "_id", "seal", "content", "status", "operational_event_id",
    "operational_consumed_at",
})
FIELDS = {field: 1 for field in (
    "_id", "id", "user_id", "source", "financial_source", "bank_account_id",
    "bank_identity_source", "bank_identity_version", "started_at", "seal",
    "file_id", "file_hash", "row_no", "row_hash", "movement_date",
    "amount", "currency", "direction", "reference", "description",
    "explicit_provider", "suggested_provider", "status",
    "operational_event_id", "operational_consumed_at",
)}


def _digest(value):
    # Mirrors operational_balance_store.digest, exactly as the existing
    # operational_driver_bank_statements.seal helper does, but avoids its
    # FastAPI/Excel/permission imports inside the monitoring worker.
    return sha256(json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        default=str,
    ).encode("utf-8")).hexdigest()


def _stamp(value):
    if not isinstance(value, str):
        raise ValueError("bank monitor opening requires zoned timestamp")
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.utcoffset() is None:
            raise ValueError("bank monitor opening requires timezone")
        return stamp.astimezone(ZoneInfo("Asia/Riyadh")).date()
    except (ValueError, OverflowError) as exc:
        raise ValueError("bank monitor opening invalid") from exc


def _exact_money(value):
    if isinstance(value, bool) or not isinstance(value, str):
        raise ValueError("bank statement monetary field invalid")
    try:
        n = Decimal(value)
        if not n.is_finite() or n <= 0 or n != n.quantize(Decimal(".01")):
            raise ValueError("bank statement amount not exact positive money")
        return format(n, ".2f")
    except (ValueError, InvalidOperation) as exc:
        raise ValueError("bank statement amount invalid") from exc


def prepared_saved_bank_receipt_reviews(snapshot, rows, *, owner_id, as_of=None):
    if (not isinstance(owner_id, str) or not owner_id
            or not isinstance(snapshot, dict)
            or snapshot.get("_id") != owner_id
            or snapshot.get("owner_id") != owner_id
            or snapshot.get("status") != "active"):
        raise ValueError("bank statement monitor owner scope invalid")
    started = snapshot.get("started_at")
    opening = _stamp(started)
    now = datetime.now(timezone.utc) if as_of is None else as_of
    if (not isinstance(now, datetime) or now.utcoffset() is None
            or datetime.fromisoformat(started.replace("Z", "+00:00")) > now):
        raise ValueError("bank monitor observation or opening invalid")
    today = now.astimezone(ZoneInfo("Asia/Riyadh")).date()
    if not isinstance(rows, (tuple, list)) or len(rows) > MAX_ROWS:
        raise ValueError("saved bank receipt inventory incomplete")
    candidates, seen = [], set()
    for row in rows:
        if (not isinstance(row, dict) or row.get("user_id") != owner_id
                or row.get("source") != SOURCE
                or row.get("financial_source") != "operational"
                or row.get("status") != "unclassified"
                or row.get("direction") != "in"
                or row.get("currency") != "SAR"
                or row.get("started_at") != started
                or row.get("explicit_provider") not in (None, "")
                or row.get("suggested_provider") not in (None, "")
                or row.get("operational_event_id") not in (None, "")
                or row.get("operational_consumed_at") not in (None, "")):
            raise ValueError("saved bank receipt source scope invalid")
        identity = row.get("id")
        if (not isinstance(identity, str) or not identity
                or len(identity) > 180 or row.get("_id") != identity
                or identity in seen or not isinstance(row.get("file_hash"), str)
                or len(row["file_hash"]) != 64):
            raise ValueError("saved bank receipt identity invalid")
        seen.add(identity)
        sealed = _digest({
            key: value for key, value in row.items() if key not in EXCLUDE_SEAL
        })
        if row.get("seal") != sealed:
            raise ValueError("saved bank receipt immutable seal invalid")
        if not isinstance(row.get("movement_date"), str):
            raise ValueError("saved bank receipt date invalid")
        try:
            business = date.fromisoformat(row["movement_date"])
        except ValueError as exc:
            raise ValueError("saved bank receipt date invalid") from exc
        if not opening < business <= today:
            # The native bank reader excludes the opening day and future
            # movement days; neither is a receipt currently due for review.
            continue
        amount = _exact_money(row.get("amount"))
        candidates.append({
            **identity_fields(owner_id, "receipt", identity,
                              *(("bank", row["bank_account_id"]) if identifier(row.get("bank_account_id")) else ())),
            "source_id": identity,
            "reference": "كشف بنكي " + business.isoformat(),
            "source_type": "saved_courier_bank_statement_incoming",
            "status": "needs_review",
            "reason_code": "incoming_bank_receipt_unclassified",
            "reason_label": "حركة واردة بكشف البنك تحتاج تحديد ارتباطها بتحصيل الموصل",
            "business_date": business.isoformat(),
            "amount": amount, "currency": "SAR",
        })
    return {
        "category": "bank_transfers", "coverage": "partial", "count": None,
        "observed_count": len(candidates), "findings": candidates,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "saved_operational_courier_bank_statement_unclassified_only",
    }


async def collect_saved_bank_receipt_reviews(db, owner_id):
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise ValueError("saved bank monitor owner invalid")
    from operational_state_pages import read_view
    snapshot = await read_view(
        db, {"_id": owner_id, "owner_id": owner_id},
        {"_id": 1, "owner_id": 1, "status": 1, "started_at": 1},
    )
    cursor = db[COLLECTION].find(
        {"user_id": owner_id, "source": SOURCE, "status": "unclassified",
         "direction": "in", "financial_source": "operational"},
        FIELDS, max_time_ms=1500,
    ).sort([("movement_date", -1), ("_id", 1)]).limit(MAX_ROWS + 1)
    rows = await cursor.to_list(MAX_ROWS + 1)
    if len(rows) > MAX_ROWS:
        raise ValueError("saved courier bank evidence cursor truncated")
    return prepared_saved_bank_receipt_reviews(
        snapshot, rows, owner_id=owner_id,
    )
