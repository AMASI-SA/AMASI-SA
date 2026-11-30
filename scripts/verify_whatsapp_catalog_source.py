#!/usr/bin/env python3
"""Bounded offline audit of original Salla category ordering evidence.

Usage: python3 -B scripts/verify_whatsapp_catalog_source.py [FILE|-]
Omitting FILE reads JSON from standard input. No network, database, environment
or credentials are used. Input is {category_id: str, pages: [full envelopes]}.

Ready means only that the supplied category pages are structurally complete and
every row has explicit original creation/sales evidence for the stated ordering.
source_complete concerns page/envelope/identity completeness independently of
creation/sales fields. category_scope_valid proves membership for every supplied
row, never an empty or partially inspected input; it does not establish paging
completeness by itself.
It does not authenticate a capture, establish freshness or an atomic provider
snapshot, verify product type/audience/sale eligibility, or implement bot paging.
Missing evidence never falls back to update/import time, pinning or product ID.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import re
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SCHEMA = "amasi_whatsapp_catalog_source_readiness_v1"
MAX_INPUT_BYTES = 16 * 1024 * 1024
MAX_PAGES = 250
MAX_PRODUCTS = 10_000
MAX_PAGE_SIZE = 100
MAX_CATEGORIES_PER_PRODUCT = 128
BATCH_SIZE = 5

IDENTIFIER = re.compile(r"[1-9][0-9]{0,15}\Z", re.ASCII)
DATE_TEXT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})?\Z", re.ASCII
)
ZONE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_+/-]{0,63}\Z", re.ASCII)
PAGINATION_KEYS = ("count", "total", "perPage", "currentPage", "totalPages")
DIAGNOSTICS = frozenset({
    "invalid_usage", "input_unreadable", "input_size_limit_exceeded",
    "invalid_json", "invalid_input_shape", "invalid_category_id",
    "invalid_pages", "page_limit_exceeded", "invalid_source_envelope",
    "invalid_page_rows", "page_size_limit_exceeded", "product_limit_exceeded",
    "invalid_pagination", "pagination_metadata_changed",
    "pagination_sequence_invalid", "pagination_count_mismatch",
    "pagination_total_pages_mismatch", "pagination_incomplete",
    "product_total_mismatch", "empty_category", "invalid_product",
    "invalid_product_id", "duplicate_product_id", "invalid_product_categories",
    "category_membership_missing", "missing_creation_date",
    "invalid_creation_date", "creation_timezone_unverified",
    "conflicting_creation_dates", "missing_sold_quantity",
    "invalid_sold_quantity",
})
SOURCE_FAILURES = frozenset({
    "invalid_usage", "input_unreadable", "input_size_limit_exceeded",
    "invalid_json", "invalid_input_shape", "invalid_category_id",
    "invalid_pages", "page_limit_exceeded", "invalid_source_envelope",
    "invalid_page_rows", "page_size_limit_exceeded", "product_limit_exceeded",
    "invalid_pagination", "pagination_metadata_changed",
    "pagination_sequence_invalid", "pagination_count_mismatch",
    "pagination_total_pages_mismatch", "pagination_incomplete",
    "product_total_mismatch", "invalid_product", "invalid_product_id",
    "duplicate_product_id",
})
SCOPE_FAILURES = frozenset({
    "invalid_source_envelope", "invalid_page_rows", "page_limit_exceeded",
    "page_size_limit_exceeded", "product_limit_exceeded", "invalid_product",
    "invalid_product_id", "invalid_product_categories", "category_membership_missing",
})


class InvalidInput(ValueError):
    """Never retain input values or parser exceptions in a diagnostic."""


class InvalidDate(ValueError):
    def __init__(self, code: str):
        self.code = code


def _report() -> dict:
    return {
        "schema": SCHEMA,
        "ready": False,
        "source_complete": False,
        "category_scope_valid": False,
        "ordering_ready": False,
        "category_id": None,
        "counts": {
            "pages_provided": 0, "products_checked": 0,
            "unique_product_ids": 0, "declared_total": None,
            "invalid_products": 0, "invalid_product_ids": 0,
            "duplicate_product_ids": 0, "invalid_product_categories": 0,
            "category_membership_missing": 0,
            "missing_creation_dates": 0, "invalid_creation_dates": 0,
            "missing_sold_quantities": 0, "invalid_sold_quantities": 0,
        },
        "diagnostics": [],
        "ranked_product_ids": [],
        "batches": [],
    }


def _reject(code: str) -> dict:
    report = _report()
    report["diagnostics"] = [code]
    return report


def _identifier(value) -> str | None:
    if type(value) is int:
        if not 0 < value < 10**16:
            return None
        return str(value)
    if type(value) is str and IDENTIFIER.fullmatch(value):
        return value
    return None


def _datetime_text(value) -> datetime:
    if type(value) is not str or not DATE_TEXT.fullmatch(value):
        raise InvalidDate("invalid_creation_date")
    if value.endswith("-00:00"):
        # RFC 3339's negative zero offset denotes an unknown local offset.
        raise InvalidDate("creation_timezone_unverified")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise InvalidDate("invalid_creation_date") from None


def _creation_value(value) -> datetime:
    if type(value) is str:
        stamp = _datetime_text(value)
        if stamp.tzinfo is None:
            raise InvalidDate("creation_timezone_unverified")
        return stamp.astimezone(timezone.utc)
    if type(value) is not dict or "date" not in value:
        raise InvalidDate("invalid_creation_date")
    stamp = _datetime_text(value["date"])
    zone_name = value.get("timezone")
    if type(zone_name) is not str or not ZONE_NAME.fullmatch(zone_name):
        raise InvalidDate("creation_timezone_unverified")
    try:
        zone = ZoneInfo(zone_name)
    except (ValueError, ZoneInfoNotFoundError):
        raise InvalidDate("creation_timezone_unverified") from None
    if stamp.tzinfo is not None:
        local = stamp.astimezone(zone)
        if local.replace(tzinfo=None) != stamp.replace(tzinfo=None) or local.utcoffset() != stamp.utcoffset():
            raise InvalidDate("creation_timezone_unverified")
        return stamp.astimezone(timezone.utc)
    # A naive wall clock requires one provable instant. Reject DST gaps/folds
    # instead of choosing one of two possible original creation times.
    instants = set()
    for fold in (0, 1):
        candidate = stamp.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
        if candidate.astimezone(zone).replace(tzinfo=None) == stamp:
            instants.add(candidate)
    if len(instants) != 1:
        raise InvalidDate("creation_timezone_unverified")
    return next(iter(instants))


def _original_creation(row: dict) -> datetime | None:
    # Only explicitly named provider creation fields. Generic date/created,
    # source_created_at and all local/updated timestamps are not substitutes.
    values = [row[key] for key in ("created_at", "date_created")
              if key in row and row[key] is not None]
    if not values:
        return None
    try:
        parsed = [_creation_value(value) for value in values]
    except (OverflowError, OSError):
        raise InvalidDate("invalid_creation_date") from None
    if any(value != parsed[0] for value in parsed[1:]):
        raise InvalidDate("conflicting_creation_dates")
    return parsed[0]


def audit(payload) -> dict:
    """Audit already parsed local evidence; return no source text or raw rows."""
    report = _report()
    counts = report["counts"]
    diagnostics = set()
    if type(payload) is not dict or set(payload) != {"category_id", "pages"}:
        return _reject("invalid_input_shape")
    category = payload["category_id"]
    if type(category) is not str or _identifier(category) is None:
        return _reject("invalid_category_id")
    report["category_id"] = category
    pages = payload["pages"]
    if type(pages) is not list or not pages:
        report["diagnostics"] = ["invalid_pages"]
        return report
    counts["pages_provided"] = len(pages)
    if len(pages) > MAX_PAGES:
        report["diagnostics"] = ["page_limit_exceeded"]
        return report

    baseline = None
    identities = set()
    eligible = []
    for position, envelope in enumerate(pages, 1):
        if (type(envelope) is not dict or envelope.get("success") is not True
                or type(envelope.get("status")) is not int or envelope["status"] != 200):
            diagnostics.add("invalid_source_envelope")
            continue
        rows = envelope.get("data")
        if type(rows) is not list:
            diagnostics.add("invalid_page_rows")
            continue
        if len(rows) > MAX_PAGE_SIZE:
            diagnostics.add("page_size_limit_exceeded")
            continue
        if counts["products_checked"] + len(rows) > MAX_PRODUCTS:
            diagnostics.add("product_limit_exceeded")
            break

        pagination = envelope.get("pagination")
        if (type(pagination) is not dict
                or any(type(pagination.get(key)) is not int for key in PAGINATION_KEYS)):
            diagnostics.add("invalid_pagination")
        else:
            count, total, size, current, total_pages = (pagination[key] for key in PAGINATION_KEYS)
            if (not 0 <= count <= MAX_PAGE_SIZE or total < 0
                    or not 1 <= size <= MAX_PAGE_SIZE
                    or not 1 <= current <= MAX_PAGES or not 0 <= total_pages <= MAX_PAGES):
                diagnostics.add("invalid_pagination")
            elif total > MAX_PRODUCTS:
                diagnostics.add("product_limit_exceeded")
            else:
                signature = (total, size, total_pages)
                if baseline is None:
                    baseline = signature
                    counts["declared_total"] = total
                elif signature != baseline:
                    diagnostics.add("pagination_metadata_changed")
                expected_pages = (total + size - 1) // size
                if total_pages != expected_pages and not (total == 0 and total_pages == 1):
                    diagnostics.add("pagination_total_pages_mismatch")
                if current != position:
                    diagnostics.add("pagination_sequence_invalid")
                expected_count = min(size, max(0, total - (current - 1) * size))
                if count != len(rows) or count != expected_count:
                    diagnostics.add("pagination_count_mismatch")

        for row in rows:
            counts["products_checked"] += 1
            if type(row) is not dict:
                counts["invalid_products"] += 1
                diagnostics.add("invalid_product")
                continue
            valid = True
            identifier = _identifier(row.get("id"))
            if identifier is None:
                counts["invalid_product_ids"] += 1
                diagnostics.add("invalid_product_id")
                valid = False
            elif identifier in identities:
                counts["duplicate_product_ids"] += 1
                diagnostics.add("duplicate_product_id")
                valid = False
            else:
                identities.add(identifier)

            categories = row.get("categories")
            if (type(categories) is not list or not categories
                    or len(categories) > MAX_CATEGORIES_PER_PRODUCT
                    or any(type(item) is not dict or _identifier(item.get("id")) is None for item in categories)):
                counts["invalid_product_categories"] += 1
                diagnostics.add("invalid_product_categories")
                valid = False
            elif category not in {_identifier(item["id"]) for item in categories}:
                counts["category_membership_missing"] += 1
                diagnostics.add("category_membership_missing")
                valid = False

            created = None
            try:
                created = _original_creation(row)
            except InvalidDate as exc:
                counts["invalid_creation_dates"] += 1
                diagnostics.add(exc.code)
                valid = False
            else:
                if created is None:
                    counts["missing_creation_dates"] += 1
                    diagnostics.add("missing_creation_date")
                    valid = False

            sold = row.get("sold_quantity")
            if sold is None:
                counts["missing_sold_quantities"] += 1
                diagnostics.add("missing_sold_quantity")
                valid = False
            elif type(sold) is not int or sold < 0:
                counts["invalid_sold_quantities"] += 1
                diagnostics.add("invalid_sold_quantity")
                valid = False
            if valid:
                eligible.append((identifier, created, sold))

    counts["unique_product_ids"] = len(identities)
    if baseline is None:
        diagnostics.add("pagination_incomplete")
    else:
        total, _, total_pages = baseline
        if len(pages) != max(1, total_pages):
            diagnostics.add("pagination_incomplete")
        if total != counts["products_checked"] or total != len(identities):
            diagnostics.add("product_total_mismatch")
        if total == 0:
            diagnostics.add("empty_category")
    report["diagnostics"] = sorted(diagnostics)
    report["source_complete"] = baseline is not None and not bool(diagnostics & SOURCE_FAILURES)
    report["category_scope_valid"] = counts["products_checked"] > 0 and not bool(diagnostics & SCOPE_FAILURES)
    if not diagnostics:
        ordered = sorted(eligible, key=lambda row: (row[1], row[2], -int(row[0])), reverse=True)
        identifiers = [row[0] for row in ordered]
        report.update(ready=True, ordering_ready=True, ranked_product_ids=identifiers,
                      batches=[identifiers[start:start + BATCH_SIZE]
                               for start in range(0, len(identifiers), BATCH_SIZE)])
    return report


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidInput()
        result[key] = value
    return result


def _constant(_value):
    raise InvalidInput()


def audit_bytes(raw: bytes) -> dict:
    if type(raw) is not bytes:
        return _reject("invalid_json")
    if len(raw) > MAX_INPUT_BYTES:
        return _reject("input_size_limit_exceeded")
    try:
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant)
    except (UnicodeError, ValueError, RecursionError):
        return _reject("invalid_json")
    return audit(payload)


def main(argv=None, *, stdin=None, stdout=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    stdin = sys.stdin.buffer if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    if len(argv) > 1 or argv and argv[0].startswith("-") and argv[0] != "-":
        report = _reject("invalid_usage")
    else:
        try:
            if not argv or argv == ["-"]:
                raw = stdin.read(MAX_INPUT_BYTES + 1)
            else:
                with open(argv[0], "rb") as source:
                    raw = source.read(MAX_INPUT_BYTES + 1)
            report = audit_bytes(raw)
        except (OSError, ValueError):
            report = _reject("input_unreadable")
    stdout.write(json.dumps(report, sort_keys=True, separators=(",", ":")) + "\n")
    return 0 if report["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
