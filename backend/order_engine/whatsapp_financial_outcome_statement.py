"""Reconstruct per-order fees from the immutable, hash-bound original file.

The mutable analytics rows are never their own fee proof. Parsing has fixed
compressed/uncompressed byte, archive member, row and column limits; larger
statements remain unavailable on this synchronous one-order review path.
"""
import asyncio
import hashlib
import io
from types import SimpleNamespace
import zipfile

from .whatsapp_financial_outcome_sources import EvidenceUnavailable, money, text_money

MAX_FILE_BYTES = 512 * 1024
MAX_XML_BYTES = 2 * 1024 * 1024
MAX_MEMBERS = 64
MAX_ROWS = 2048
MAX_COLUMNS = 48
AMOUNTS = ("actual_gross_amount", "actual_payment_fee", "actual_payment_vat",
           "actual_refund_amount", "actual_partial_refund_amount")


class _Sheet:
    def __init__(self, title, rows):
        self.title, self.rows = title, rows

    def iter_rows(self, *, values_only=True, max_row=None):
        if values_only is not True:
            raise ValueError("statement_parser_contract_changed")
        return iter(self.rows if max_row is None else self.rows[:max_row])

    def calculate_dimension(self):
        return "A1:B2"  # Already fully read with independently enforced bounds.


def _parse(content, provider):
    import openpyxl
    from settlements_import.registry import parse, detect_provider
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            members = archive.infolist()
            if (len(members) > MAX_MEMBERS or any(member.flag_bits & 1 for member in members)
                    or sum(member.file_size for member in members) > MAX_XML_BYTES):
                raise EvidenceUnavailable("payment_statement_review_limit")
        workbook = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True, keep_links=False)
        try:
            source = workbook.active
            source.reset_dimensions()
            rows = []
            for row in source.iter_rows(values_only=True):
                if len(rows) >= MAX_ROWS or len(row) > MAX_COLUMNS:
                    raise EvidenceUnavailable("payment_statement_review_limit")
                rows.append(tuple(row))
            bounded = SimpleNamespace(active=_Sheet(source.title, rows))
            if detect_provider(bounded) != provider:
                raise EvidenceUnavailable("payment_statement_parser_conflict")
            return parse(provider, bounded)
        finally:
            workbook.close()
    except EvidenceUnavailable:
        raise
    except Exception:
        raise EvidenceUnavailable("payment_statement_parser_conflict") from None


def _identity(row):
    from settlements_import.service import _normalize_order_number
    return (_normalize_order_number(row.get("order_number")), row.get("event_type"),
            *(text_money(money(row.get(field), signed=field in AMOUNTS[:3])) for field in AMOUNTS))


async def verify_statement_order_rows(db, *, owner, number, file_id, file_hash, provider, rows, metadata,
                                      recognition_identity=None):
    from order_cost_bounded_reads import bounded_read
    source_number = number
    if provider == "emkan":
        # Only the caller's sealed, tenant-verified recognition journal binds
        # Emkan's UUID to this merchant order. Importer analytics are checks,
        # never authority to select another order's immutable statement rows.
        if (not isinstance(recognition_identity, dict)
                or recognition_identity.get("provider") != provider
                or recognition_identity.get("order_number") != number
                or not recognition_identity.get("journal")
                or type(recognition_identity.get("provider_id")) is not str
                or not recognition_identity["provider_id"]):
            raise EvidenceUnavailable("payment_fee_order_identity_unverified")
        source_number = recognition_identity["provider_id"]
        if any(row.get("provider_order_id") != source_number
               or row.get("source_order_number") != source_number for row in rows):
            raise EvidenceUnavailable("payment_statement_order_rows_changed")
    key = hashlib.sha256((owner + ":" + file_id).encode()).hexdigest()
    description = await bounded_read(db, "accounting_source_files", {"_id": key, "user_id": owner},
        {"_id": 0, "sha256": 1, "size": 1, "file_id": 1}, 1)
    if not description:
        raise EvidenceUnavailable("payment_statement_original_missing")
    info = description[0]
    if (info.get("sha256") != file_hash or info.get("file_id") != file_id
            or type(info.get("size")) is not int or info["size"] <= 0):
        raise EvidenceUnavailable("payment_statement_original_conflict")
    if info["size"] > MAX_FILE_BYTES:
        raise EvidenceUnavailable("payment_statement_review_limit")
    originals = await bounded_read(db, "accounting_source_files", {"_id": key, "user_id": owner,
        "sha256": file_hash, "size": info["size"]}, {"_id": 0, "content": 1}, 1)
    if len(originals) != 1:
        raise EvidenceUnavailable("payment_statement_original_conflict")
    content = bytes(originals[0].get("content") or b"")
    if len(content) != info["size"] or hashlib.sha256(content).hexdigest() != file_hash:
        raise EvidenceUnavailable("payment_statement_original_conflict")
    parsed = await asyncio.to_thread(_parse, content, provider)
    source_rows = [row for row in parsed["entries"] if _identity(row)[0] == source_number]
    if provider == "emkan":
        if any(row.get("provider_order_id") != source_number for row in source_rows):
            raise EvidenceUnavailable("payment_statement_order_rows_changed")
        source_rows = [{**row, "order_number": number} for row in source_rows]
    if sorted(_identity(row) for row in source_rows) != sorted(_identity(row) for row in rows):
        raise EvidenceUnavailable("payment_statement_order_rows_changed")
    # A reviewed draft may include manual adjustments. Those are not an
    # allocation to this order: require the native posted monetary components
    # to agree with the immutable source before using any per-order share.
    source_fields = {"gross_sales": "gross", "commission": "fees", "commission_vat": "fees_vat",
                     "refund_full": "refund_full", "refund_partial": "refund_partial"}
    for posted, original in source_fields.items():
        if money(metadata.get("amounts", {}).get(posted), signed=True) != money(parsed["totals"].get(original), signed=True):
            raise EvidenceUnavailable("payment_statement_posted_amount_conflict")
    proof = {"file_id": file_id, "file_hash": file_hash, "parser": provider, "order_rows": len(source_rows)}
    if provider == "emkan":
        proof["order_identity"] = recognition_identity
    return proof
