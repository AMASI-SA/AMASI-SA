"""Dormant, owner-bound and read-only paging of original provider receipts.

A manifest is a bounded list of existing receipt IDs, not proof of merchant-
wide financial completeness. Each selected page is checked against the same
manifest before/after native receipt readback. A changed manifest or an
unavailable source never becomes a certified empty balance, missing journal,
or authorization to post anything.

The module has no route, scheduler, writer, publication or production caller.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
import re

from operational_monitor_provider_receipt_batch import (
    RECEIPT_FLAG, MAX_RECEIPTS as PAGE_SIZE, _unknown,
    project_receipt_sample,
)
from operational_monitor_provider_receipt_findings import _id

FLAG = "MEZAN_MONITOR_PROVIDER_RECEIPT_PAGING_ENABLED"
MAX_MANIFEST = 512
HEX = re.compile(r"[0-9a-f]{64}\Z")


def _digest(owner, identifiers):
    return sha256(json.dumps(
        ["owner-provider-receipt-manifest-v1", owner, identifiers],
        ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def _unavailable_page(reason, enabled):
    return {
        **_unknown(reason, enabled=enabled),
        "manifest_digest": None,
        "page_offset": None,
        "next_offset": None,
        "has_more": None,
        "source_full_inventory_verified": False,
        "eligible_for_independent_category_publication": False,
    }


async def _read_private_receipt_page(
    db, *, owner_id, bound_owner_id, authorize_owner,
    offset=0, expected_manifest_digest=None,
):
    """Explicit opt-in single-page read with a reproducible source manifest.

    The returned _verified_readings field is internal-only; user-facing callers
    must use inspect_provider_receipt_page(), which strips it.
    """
    if os.environ.get(FLAG) != "1" or os.environ.get(RECEIPT_FLAG) != "1":
        return _unavailable_page("receipt_paging_disabled", False)
    if (not _id(owner_id) or owner_id != bound_owner_id
            or not callable(authorize_owner)
            or type(offset) is not int or not 0 <= offset < MAX_MANIFEST
            or (expected_manifest_digest is not None
                and (not isinstance(expected_manifest_digest, str)
                     or not HEX.fullmatch(expected_manifest_digest)))
            or (offset and expected_manifest_digest is None)):
        raise ValueError("receipt page scope, offset or continuation invalid")

    from operational_monitor_provider_receipt_common import _authorized
    from operational_monitor_provider_receipt import read_one_provider_receipt
    from pymongo.errors import PyMongoError

    if await authorize_owner() != owner_id:
        raise PermissionError("receipt paging owner authorization invalid")
    await _authorized(db, owner_id, journal=True)

    async def manifest():
        source = await db.mz2_bank_receipts.find(
            {"user_id": owner_id},
            {"_id": 0, "id": 1}, max_time_ms=1500,
        ).sort("id", 1).limit(MAX_MANIFEST + 1).to_list(MAX_MANIFEST + 1)
        identifiers = [row.get("id") if isinstance(row, dict) else None for row in source]
        if (len(identifiers) > MAX_MANIFEST
                or any(not _id(ident) for ident in identifiers)
                or len(set(identifiers)) != len(identifiers)
                or identifiers != sorted(identifiers)):
            return None
        return identifiers

    try:
        first = await manifest()
        if first is None:
            return _unavailable_page("receipt_manifest_unverified_or_over_limit", True)
        signature = _digest(owner_id, first)
        if expected_manifest_digest is not None and expected_manifest_digest != signature:
            return _unavailable_page("receipt_manifest_changed_since_previous_page", True)
        if offset >= len(first) and offset != 0:
            return _unavailable_page("receipt_continuation_outside_manifest", True)

        selected = first[offset:offset + PAGE_SIZE]
        readings = []
        for receipt_id in selected:
            value = await read_one_provider_receipt(
                db, owner_id=owner_id, bound_owner_id=bound_owner_id,
                authorize_owner=authorize_owner, receipt_id=receipt_id,
            )
            readings.append({"receipt_id": receipt_id, "readback": value})
        second = await manifest()
        if first != second:
            return _unavailable_page("receipt_manifest_changed_during_page", True)
        if await authorize_owner() != owner_id:
            raise PermissionError("receipt paging owner revoked")
        await _authorized(db, owner_id, journal=True)
        sample = project_receipt_sample(owner_id=owner_id, readings=readings)
    except (PyMongoError, ValueError, KeyError, TypeError):
        return _unavailable_page("receipt_page_source_unavailable", True)

    next_offset = offset + len(selected) if offset + len(selected) < len(first) else None
    return {
        **sample,
        "status": "page_inspected", "source_reads_performed": True,
        "manifest_digest": signature,
        "page_offset": offset, "next_offset": next_offset,
        "has_more": next_offset is not None,
        "source_full_inventory_verified": False,
        "eligible_for_independent_category_publication": False,
        "_verified_readings": readings,
    }


async def inspect_provider_receipt_page(
    db, *, owner_id, bound_owner_id, authorize_owner,
    offset=0, expected_manifest_digest=None,
):
    """Return only bounded public findings, continuation and partial coverage."""
    result = await _read_private_receipt_page(
        db, owner_id=owner_id, bound_owner_id=bound_owner_id,
        authorize_owner=authorize_owner, offset=offset,
        expected_manifest_digest=expected_manifest_digest,
    )
    return {key: value for key, value in result.items()
            if key != "_verified_readings"}


def assemble_verified_receipt_pages(pages, *, owner_id):
    """Combine internally checked pages in exact source order, never publish.

    All pages have to cover the same manifest contiguously from offset zero
    through the last page. Completing a finite owner receipt manifest still
    cannot certify all other financial/accounting sources were inspected.
    """
    if (not _id(owner_id) or not isinstance(pages, (list, tuple))
            or not pages or len(pages) > ((MAX_MANIFEST + PAGE_SIZE - 1) // PAGE_SIZE)):
        raise ValueError("receipt page series bounds invalid")
    digest, position, all_readings, findings = None, 0, [], []
    for index, page in enumerate(pages):
        if not isinstance(page, dict) or page.get("enabled") is not True:
            raise ValueError("receipt page series unverified")
        current_digest = page.get("manifest_digest")
        readings = page.get("_verified_readings")
        if (page.get("status") != "page_inspected"
                or page.get("category") != "settlements"
                or page.get("coverage") != "partial"
                or page.get("count") is not None
                or page.get("source_reads_performed") is not True
                or page.get("financial_posting_performed") is not False
                or page.get("source_full_inventory_verified") is not False
                or page.get("eligible_for_independent_category_publication") is not False
                or not isinstance(current_digest, str) or not HEX.fullmatch(current_digest)
                or (digest is not None and digest != current_digest)
                or type(page.get("page_offset")) is not int
                or page["page_offset"] != position
                or not isinstance(readings, list) or len(readings) > PAGE_SIZE
                or type(page.get("inspected_receipts")) is not int
                or page["inspected_receipts"] != len(readings)):
            raise ValueError("receipt page series unverified")
        digest = current_digest
        recalculated = project_receipt_sample(owner_id=owner_id, readings=readings)
        if (recalculated["findings"] != page.get("findings")
                or recalculated["observed_count"] != page.get("observed_count")):
            raise ValueError("receipt page evidence changed")
        if index != len(pages) - 1 and (
            page.get("has_more") is not True
            or page.get("next_offset") != position + len(readings)
            or len(readings) != PAGE_SIZE
        ):
            raise ValueError("receipt page series gap or truncated page")
        if index == len(pages) - 1 and (
            page.get("has_more") is not False or page.get("next_offset") is not None
        ):
            raise ValueError("receipt page series not terminated")
        position += len(readings)
        all_readings.extend(readings)
        findings.extend(recalculated["findings"])
    if position > MAX_MANIFEST:
        raise ValueError("receipt page series over limit")
    receipt_ids = [x["receipt_id"] for x in all_readings]
    if len(receipt_ids) != len(set(receipt_ids)) or _digest(owner_id, receipt_ids) != digest:
        raise ValueError("receipt page series manifest mismatch")
    return {
        "status": "pages_assembled", "category": "settlements",
        "coverage": "partial", "count": None,
        "observed_count": len(findings), "inspected_receipts": position,
        "findings": findings, "manifest_digest": digest,
        "source_reads_performed": False,
        "financial_posting_performed": False,
        "source_full_inventory_verified": False,
        "eligible_for_independent_category_publication": False,
    }
