"""Strict normalized archive compatibility preview, before any snapshot import."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from .comparison import parse_time, validate_products

MAX_ARCHIVE_SNAPSHOTS = 200
MAX_ARCHIVE_PRODUCTS = 50000
MAX_ARCHIVE_BYTES = 12 * 1024 * 1024


def _public_link_host(value):
    try:
        parsed = urlsplit(value)
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443):
            return None
        return parsed.hostname
    except (TypeError, ValueError):
        return None


def fingerprint(payload):
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    if len(encoded) > MAX_ARCHIVE_BYTES:
        raise ValueError("archive_too_large")
    return hashlib.sha256(encoded).hexdigest()


def snapshot_fingerprint(snapshot):
    fields = {key: snapshot.get(key) for key in ("source_id", "definition_key", "sort", "captured_at", "products")}
    return fingerprint(fields)


def preview_compatibility(payload, sources, existing_fingerprints=()):
    """An old archive lacking identities, sort proof, or exhaustion is incompatible.

    The caller's trusted tenant source map binds every imported row; user_id,
    definition keys, and flags supplied in an archive never grant authority.
    """
    problems, accepted, duplicate_count = [], [], 0
    if not isinstance(payload, dict) or type(payload.get("schema_version")) is not int or payload.get("schema_version") != 1:
        return {"compatible": False, "issues": ["unsupported_archive_schema"], "snapshots": [],
                "snapshot_count": 0, "duplicate_count": 0, "product_count": 0}
    entries = payload.get("snapshots")
    if not isinstance(entries, list) or not entries or len(entries) > MAX_ARCHIVE_SNAPSHOTS:
        return {"compatible": False, "issues": ["invalid_archive_snapshot_count"], "snapshots": [],
                "snapshot_count": 0, "duplicate_count": 0, "product_count": 0}
    try:
        digest = fingerprint(payload)
    except (TypeError, ValueError):
        return {"compatible": False, "issues": ["invalid_or_oversized_archive"], "snapshots": [],
                "snapshot_count": 0, "duplicate_count": 0, "product_count": 0}
    seen = set(existing_fingerprints)
    product_count = 0
    for index, entry in enumerate(entries):
        issue = None
        if not isinstance(entry, dict):
            problems.append({"index": index, "code": "invalid_snapshot"})
            continue
        source = sources.get(str(entry.get("source_id") or ""))
        if source is None:
            issue = "source_not_in_account"
        elif entry.get("sort") != source.get("sort"):
            issue = "archive_sort_mismatch"
        elif entry.get("definition_key") != source.get("definition_key"):
            issue = "archive_source_definition_mismatch"
        elif entry.get("complete") is not True or entry.get("sort_verified") is not True:
            issue = "archive_unqualified_snapshot"
        elif not isinstance(entry.get("evidence"), dict) or entry["evidence"].get("exhausted") is not True:
            issue = "archive_missing_exhaustion_proof"
        else:
            try:
                captured = parse_time(entry.get("captured_at"))
                if captured > datetime.now(timezone.utc) + timedelta(minutes=5):
                    issue = "archive_future_timestamp"
                if entry.get("slot"):
                    parse_time(entry["slot"])
            except (ValueError, TypeError):
                issue = "archive_invalid_timestamp"
            if not issue:
                issue = validate_products(entry.get("products"))
            if not issue:
                trusted_host = urlsplit(source.get("url") or "").hostname
                allowed_images = set(source.get("_allowed_image_hosts", [])) | {trusted_host}
                for product in entry["products"]:
                    if trusted_host and _public_link_host(product["url"]) != trusted_host:
                        issue = "archive_product_destination_mismatch"
                        break
                    if product.get("image_url"):
                        if trusted_host and _public_link_host(product["image_url"]) not in allowed_images:
                            issue = "archive_image_destination_mismatch"
                            break
        if issue:
            problems.append({"index": index, "code": issue})
            continue
        # Copy only the normalized observation contract, not arbitrary archive fields.
        normalized = {key: entry.get(key) for key in (
            "source_id", "definition_key", "sort", "captured_at", "slot", "products",
            "complete", "sort_verified", "evidence")}
        normalized["captured_at"] = parse_time(normalized["captured_at"]).isoformat()
        normalized["products"] = [{**{field: product.get(field) for field in (
            "title", "url", "image_url", "rank", "price", "currency", "availability", "rating", "rating_count")},
            "product_id": str(product["product_id"])} for product in normalized["products"]]
        record_digest = snapshot_fingerprint(normalized)
        if record_digest in seen:
            duplicate_count += 1
            continue
        seen.add(record_digest)
        product_count += len(normalized["products"])
        if product_count > MAX_ARCHIVE_PRODUCTS:
            problems.append({"index": index, "code": "archive_product_limit"})
            break
        normalized["fingerprint"] = record_digest
        accepted.append(normalized)
    return {"compatible": not problems, "issues": problems, "fingerprint": digest,
            "snapshots": accepted, "snapshot_count": len(accepted), "duplicate_count": duplicate_count,
            "product_count": product_count, "schema_version": 1}
