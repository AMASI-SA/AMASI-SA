"""Saved provider statement review exceptions, never a settlement posting.

The existing operational_provider_statement_reconciliation workflow owns
upload, review and confirmation. This independent worker only sees bounded
owner-scoped immutable statement metadata and the last SAVED review summary.
It reads no original XLSX bytes, bank statements, customer data or journal;
the result is ALWAYS partial until the entire provider ledger is matched.
"""
from __future__ import annotations
from operational_monitor_party_identity import identity_fields

from hashlib import sha256
import json
import re

COLLECTION = "operational_provider_statements_v1"
SUMMARIES = "provider_statement_reconciliation.statement_summaries"
MAX_STATEMENTS = 150
PROVIDERS = frozenset({"tabby", "tamara", "salla", "emkan", "paypal"})
COUNT_FIELDS = frozenset({"matched", "missing", "different", "blocked", "confirmed"})
HEX = re.compile(r"[a-f0-9]{64}\Z")
FIELDS = {
    "_id": 1, "id": 1, "owner_id": 1,
    "metadata": 1, "metadata_hash": 1, "uploaded_at": 1,
}


def _digest(value):
    # Exact operational_balance_store.digest serialization for metadata only.
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), default=str).encode()).hexdigest()


def prepared_saved_statement_reviews(snapshot, documents, *, owner_id):
    if (not isinstance(owner_id, str) or not owner_id
            or not isinstance(snapshot, dict)
            or snapshot.get("_id") != owner_id
            or snapshot.get("owner_id") != owner_id
            or snapshot.get("status") != "active"
            or not isinstance(snapshot.get("started_at"), str)
            or not snapshot["started_at"]):
        raise ValueError("statement monitor saved scope invalid")
    if not isinstance(documents, (tuple, list)) or len(documents) > MAX_STATEMENTS:
        raise ValueError("statement monitor source not bounded")
    section = snapshot.get("provider_statement_reconciliation") or {}
    summaries = section.get("statement_summaries", {})
    if not isinstance(summaries, dict) or len(summaries) > 10000:
        raise ValueError("statement review summaries invalid")

    findings, seen = [], set()
    for doc in documents:
        if not isinstance(doc, dict) or doc.get("owner_id") != owner_id:
            raise ValueError("statement monitor tenant mismatch")
        identity = doc.get("id")
        metadata = doc.get("metadata")
        if (not isinstance(identity, str) or not HEX.fullmatch(identity)
                or identity in seen or doc.get("_id") != identity
                or not isinstance(metadata, dict)
                or metadata.get("id") != identity
                or metadata.get("provider") not in PROVIDERS
                or doc.get("metadata_hash") != _digest(metadata)
                or not isinstance(metadata.get("row_count"), int)
                or isinstance(metadata.get("row_count"), bool)
                or not 0 < metadata["row_count"] <= 100000):
            raise ValueError("statement monitor metadata identity invalid")
        seen.add(identity)
        provider = metadata["provider"]
        summary = summaries.get(identity)
        base = {
            **identity_fields(owner_id, "statement", identity, "provider", provider),
            "source_id": identity, "reference": identity[:16],
            "source_type": "saved_provider_statement_" + provider,
        }
        if summary is None:
            findings.append({
                **base, "status": "needs_review",
                "reason_code": "provider_statement_not_reviewed",
                "reason_label": "كشف منصة دفع محفوظ ولم يكتمل اعتماد مراجعته",
            })
            continue
        counts = summary.get("counts") if isinstance(summary, dict) else None
        if (not isinstance(counts, dict)
                or not counts or not set(counts).issubset(COUNT_FIELDS)
                or any(type(value) is not int or value < 0
                       for value in counts.values())
                or sum(counts.values()) != metadata["row_count"]):
            findings.append({
                **base, "status": "source_unavailable",
                "reason_code": "provider_statement_review_summary_invalid",
                "reason_label": "ملخص مطابقة الكشف غير متسق مع عدد العمليات",
            })
            continue
        unresolved = sum(counts.get(k, 0) for k in ("missing", "different", "blocked"))
        if unresolved > 0:
            findings.append({
                **base, "status": "needs_review",
                "reason_code": "provider_statement_unresolved_rows",
                "reason_label": "كشف منصة دفع يحوي عمليات غير مطابقة أو رسومًا قيد المراجعة",
                # Counts are not posted money. Do not guess a provider fee.
            })
    return {
        "category": "settlements", "coverage": "partial", "count": None,
        "observed_count": len(findings), "findings": findings,
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "saved_provider_statement_metadata_not_full_provider_inventory",
    }


async def collect_saved_statement_review_candidates(db, owner_id):
    if not isinstance(owner_id, str) or not owner_id.strip():
        raise ValueError("statement monitor owner invalid")
    from operational_state_pages import read_view
    state = await read_view(
        db, {"_id": owner_id, "owner_id": owner_id},
        {"_id": 1, "owner_id": 1, "status": 1, "started_at": 1,
         SUMMARIES: 1},
    )
    cursor = db[COLLECTION].find(
        {"owner_id": owner_id}, FIELDS,
    ).sort([("uploaded_at", -1), ("_id", 1)]).limit(MAX_STATEMENTS + 1)
    documents = await cursor.to_list(MAX_STATEMENTS + 1)
    if len(documents) > MAX_STATEMENTS:
        raise ValueError("statement monitor source cursor truncated")
    return prepared_saved_statement_reviews(state, documents, owner_id=owner_id)
