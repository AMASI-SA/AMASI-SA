"""Preview noon Statement Detail CSV; no fee estimation or ledger posting.

Official schema:
https://helpcenter.noon.partners/en/category/finance-and-payments/new-statement-detail-report
An actual export must still be validated before connecting this parser to a route.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
import hashlib
import io

from .core import AccountScope, BindingIndex, Provider, identifier, integer, money, source_key


AMOUNT_COLUMNS = (
    "net_proceeds", "referral_fee", "fbn_outbound_fee", "noon_markup",
    "noon_promo", "shipping_fee", "other_amounts", "total_payment",
)
REQUIRED_COLUMNS = frozenset({"id_partner", "statement_nr", "currency_code", "total_payment"})
MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 10000


@dataclass(frozen=True)
class StatementRowPreview:
    source_key: str
    source_line: int
    statement_nr: str
    order_nr: str | None
    item_nr: str | None
    awb_nr: str | None
    partner_sku: str | None
    product_id: str | None
    fee_name: str | None
    currency: str
    amounts: dict[str, Decimal | None]
    review_flags: tuple[str, ...]


@dataclass(frozen=True)
class StatementPreview:
    account: AccountScope
    source_file_sha256: str
    rows: tuple[StatementRowPreview, ...]
    total_payment_sum: Decimal | None
    can_post: bool = field(default=False, init=False)


def preview_statement_csv(
    content: bytes, *, account: AccountScope, sku_bindings: BindingIndex,
    expected_partner_id: str, max_rows: int = MAX_ROWS,
) -> StatementPreview:
    """Retain every source row, including repeated fees. Unknown totals stay unknown.

    File hash + physical source line is stable for re-reading the same file only.
    Different exports can overlap; this is not a cross-statement deduplication key.
    expected_partner_id must come from an actual noon export/account confirmation;
    Seller Lab store/project numbers must not be assumed equivalent to id_partner.
    """
    if account.provider != Provider.NOON or sku_bindings.account != account:
        raise ValueError("noon account and matching SKU scope required")
    identifier(expected_partner_id, "expected_partner_id")
    if not isinstance(content, bytes) or len(content) > MAX_BYTES:
        raise ValueError("CSV bytes required, maximum 5 MiB")
    integer(max_rows, "max_rows", 1)
    if max_rows > MAX_ROWS:
        raise ValueError("max_rows exceeds supported limit")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("UTF-8 CSV required") from exc
    if "\x00" in text:
        raise ValueError("CSV contains NUL characters")
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        raw_headers = next(reader)
        headers = [header.strip() for header in raw_headers]
        if len(headers) != len(set(headers)) or not all(headers):
            raise ValueError("duplicate or empty CSV column")
        if not REQUIRED_COLUMNS.issubset(headers):
            raise ValueError("CSV does not match noon Statement Detail schema")
        file_hash = hashlib.sha256(content).hexdigest()
        rows = []
        seen_rows = set()
        previous_line = reader.line_num
        for values in reader:
            line = previous_line + 1
            previous_line = reader.line_num
            if not values or not any(value.strip() for value in values):
                continue
            if len(rows) >= max_rows:
                raise ValueError("CSV row limit exceeded")
            if len(values) != len(headers):
                raise ValueError(f"CSV row {line}: unexpected column count")
            data = {name: value.strip() for name, value in zip(headers, values)}
            if data["id_partner"] != expected_partner_id:
                raise ValueError(f"CSV row {line}: foreign or missing partner identity")
            if data["currency_code"] != account.currency:
                raise ValueError(f"CSV row {line}: foreign or missing currency")
            statement_nr = identifier(data["statement_nr"], "statement_nr")
            amounts = {name: money(data.get(name)) for name in AMOUNT_COLUMNS}
            flags = []
            if amounts["total_payment"] is None:
                flags.append("missing_total_payment")
            sku = data.get("partner_sku") or None
            binding = sku_bindings.resolve(sku) if sku else None
            if sku and binding is None:
                flags.append("unbound_sku")
            fingerprint = tuple(values)
            if fingerprint in seen_rows:
                flags.append("repeated_business_row")
            seen_rows.add(fingerprint)
            rows.append(StatementRowPreview(
                source_key(account.key, "noon_statement", file_hash, str(line)),
                line, statement_nr, data.get("order_nr") or None,
                data.get("item_nr") or None, data.get("awb_nr") or None,
                sku, binding.product_id if binding else None,
                data.get("fee_name") or None, account.currency, amounts, tuple(flags),
            ))
    except (StopIteration, csv.Error) as exc:
        raise ValueError("empty or malformed CSV") from exc
    if not rows:
        raise ValueError("CSV contains no statement data rows")
    total = None
    if all(row.amounts["total_payment"] is not None for row in rows):
        with localcontext() as context:
            context.prec = 38
            total = sum((row.amounts["total_payment"] for row in rows), Decimal("0"))
    return StatementPreview(account, file_hash, tuple(rows), total)
