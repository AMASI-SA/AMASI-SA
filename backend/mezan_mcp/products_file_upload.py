"""Owner-scoped ChatGPT file-to-Salla image attachment.

The ChatGPT host injects a short-lived file download URL via the documented
openai/fileParams tool extension. Never expose, persist, or log that URL.
This additive workflow is deliberately separate from replacement/deletion media
drafts; those continue to use the native Product V2 approval workflow.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import PurePath
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from product_media_draft_routes import _salla_multipart
from product_media_upload_routes import MAX_IMAGE_BYTES, _detected_type
from salla_integration.service import SallaError, call_salla

RECEIPTS = "mezan_mcp_product_image_file_receipts_v1"
PRODUCTS = "mezan_products_v2"
MAX_IMAGE_COUNT = 10
log = logging.getLogger("mezan.mcp.audit")


def _fail(code: str, status: int = 422):
    raise HTTPException(status, {"code": "products_mcp_" + code})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fingerprint(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


_TRUSTED_FILE_ORIGINS = {
    # Select network destinations from server-owned constants; do not pass an
    # untrusted full download URL to an HTTP client (CodeQL py/full-ssrf).
    "files.oaiusercontent.com": "https://files.oaiusercontent.com",
    "files.openai.com": "https://files.openai.com",
    "api.openai.com": "https://api.openai.com",
    "sdmntprindiasocentral.oaiusercontent.com": "https://sdmntprindiasocentral.oaiusercontent.com",
}


def _is_loggable_hostname(hostname: str) -> bool:
    if len(hostname) > 253 or not hostname.isascii():
        return False
    labels = hostname.split(".")
    if len(labels) < 2 or not (2 <= len(labels[-1]) <= 63 and labels[-1].isalpha()):
        return False
    return all(
        1 <= len(label) <= 63
        and label[0].isalnum()
        and label[-1].isalnum()
        and all(char.isalnum() or char == "-" for char in label)
        for label in labels
    )


def _file_url(file: dict) -> str:
    if not isinstance(file, dict) or not isinstance(file.get("download_url"), str):
        _fail("chatgpt_file_required")
    file_id = file.get("file_id")
    if not isinstance(file_id, str) or not re.fullmatch(r"file_[A-Za-z0-9_-]{10,128}", file_id):
        _fail("chatgpt_file_identity_required")
    value = file["download_url"]
    if (len(value) > 4096 or not value or value != value.strip()
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        _fail("chatgpt_file_url_invalid")
    try:
        u = urlsplit(value)
        hostname = (u.hostname or "").lower()
        port = u.port
    except ValueError:
        _fail("chatgpt_file_url_invalid")
    if (u.scheme != "https" or not hostname or u.username or u.password or u.fragment
            or (port is not None and port != 443)):
        _fail("chatgpt_file_url_invalid")
    # Avoid accepting arbitrary hostnames or subdomains; a strict exact match
    # prevents attacker-controlled DNS records and unrelated cloud storage.
    origin = _TRUSTED_FILE_ORIGINS.get(hostname)
    if origin is None:
        extras = [item.strip().lower() for item in os.getenv(
            "MEZAN_MCP_CHATGPT_FILE_HOSTS", "").split(",") if item.strip()]
        if (any(not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,63}", item) for item in extras)
                or len(extras) > 10):
            _fail("chatgpt_file_host_configuration_invalid", 503)
        for configured_host in extras:
            if hostname == configured_host:
                # This hostname comes only from trusted runtime configuration.
                origin = "https://" + configured_host
                break
    if origin is None:
        # Record only a bounded DNS hostname for operators. Never log the
        # signed path, query, file identifier, or filename.
        if _is_loggable_hostname(hostname):
            log.warning("mezan_product_image_file_host_rejected hostname=%s", hostname)
        _fail("chatgpt_file_host_not_allowed", 403)
    if not u.path.startswith("/") or u.path.startswith("//"):
        _fail("chatgpt_file_url_invalid")
    # The authority is ALWAYS a server-controlled exact origin. User content
    # can supply only the signed relative path and query string, never a host.
    return origin + u.path + ("?" + u.query if u.query else "")


async def _download(file: dict) -> tuple[bytes, str, str]:
    url = _file_url(file)
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(25.0), follow_redirects=False, trust_env=False) as client:
            async with client.stream("GET", url, headers={"Accept": "image/jpeg, image/png, image/webp"}) as response:
                if response.status_code != 200:
                    _fail("chatgpt_file_download_unavailable", 502)
                length = response.headers.get("content-length")
                if length and length.isdecimal() and int(length) > MAX_IMAGE_BYTES:
                    _fail("image_too_large", 413)
                parts, size = [], 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_IMAGE_BYTES:
                        _fail("image_too_large", 413)
                    parts.append(chunk)
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        _fail("chatgpt_file_download_unavailable", 502)
    data = b"".join(parts)
    if not data:
        _fail("image_empty")
    detected = _detected_type(data)
    if detected not in {"image/jpeg", "image/png", "image/webp"}:
        _fail("image_type_unsupported", 415)
    hint = file.get("mime_type")
    if hint and hint != detected:
        _fail("image_mime_mismatch", 415)
    extension = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}[detected]
    name = file.get("file_name") or "chatgpt-product" + extension
    name = re.sub(r"[^A-Za-z0-9._-]", "_", PurePath(str(name)).name)[:100]
    if not name.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
        name += extension
    return data, detected, name


def _public(row: dict) -> dict:
    fields = ("status", "product_id", "idempotency_key", "image_id", "image_url",
              "is_main", "sort", "alt", "verified", "provider_write_attempted",
              "reconciliation_required", "updated_at", "local_projection_pending")
    return {key: row[key] for key in fields if key in row}


async def _remote(db, owner: str, product_id: str) -> dict:
    try:
        result = await call_salla(db, owner, "GET", "/products/" + product_id)
    except SallaError:
        _fail("provider_product_unavailable", 404)
    row = result.get("data") if isinstance(result, dict) else None
    if not isinstance(row, dict) or str(row.get("id")) != product_id:
        _fail("provider_product_identity_mismatch", 403)
    return row


async def upload(db, owner_user: dict, arguments: dict) -> dict:
    owner = owner_user["id"]
    product_id, key, file = arguments["product_id"], arguments["idempotency_key"], arguments["file"]
    alt = arguments.get("alt", "")
    sort = arguments.get("sort", 1)
    main = arguments.get("is_main", False)
    if type(main) is not bool or type(sort) is not int or not 0 <= sort <= 10 or type(alt) is not str or len(alt) > 250:
        _fail("image_metadata_invalid")
    # Validate the file source BEFORE reading an external URL, even if a prior
    # receipt exists. A signed URL is never persisted in the receipt.
    _file_url(file)
    identity = {"file_id": file["file_id"], "product_id": product_id,
                "alt": alt, "sort": sort, "is_main": main}
    fp = _fingerprint(identity)
    receipts = db[RECEIPTS]
    await receipts.create_index([("user_id", 1), ("product_id", 1), ("idempotency_key", 1)], unique=True)
    filter_ = {"user_id": owner, "product_id": product_id, "idempotency_key": key}
    existing = await receipts.find_one(filter_, {"_id": 0})
    if existing:
        if existing["fingerprint"] != fp:
            _fail("image_idempotency_conflict", 409)
        return _public(existing)
    remote = await _remote(db, owner, product_id)
    if len(remote.get("images") or []) >= MAX_IMAGE_COUNT:
        _fail("image_limit_reached", 409)
    data, mime, filename = await _download(file)
    record = {**filter_, "fingerprint": fp, "status": "prepared", "sha256": hashlib.sha256(data).hexdigest(),
              "is_main": main, "sort": sort, "alt": alt, "provider_write_attempted": False,
              "verified": False, "updated_at": _now()}
    try:
        await receipts.insert_one(record.copy())
    except DuplicateKeyError:
        existing = await receipts.find_one(filter_, {"_id": 0})
        if existing and existing.get("fingerprint") == fp:
            return _public(existing)
        _fail("image_idempotency_conflict", 409)
    claim = await receipts.update_one({**filter_, "status": "prepared"}, {"$set": {
        "status": "executing", "provider_write_attempted": True, "updated_at": _now(),
    }})
    if claim.modified_count != 1:
        _fail("image_concurrent_execution", 409)
    try:
        response = await _salla_multipart(
            db, owner, "POST", f"/products/{product_id}/images",
            {"default": 1 if main else 0, "sort": sort, "alt": alt},
            photo=(filename, data, mime),
        )
    except (SallaError, httpx.HTTPError) as exc:
        await receipts.update_one(filter_, {"$set": {"status": "unknown", "reconciliation_required": True, "updated_at": _now()}})
        return _public({**record, "status": "unknown", "provider_write_attempted": True,
                        "reconciliation_required": True, "updated_at": _now()})
    result = response.get("data") if isinstance(response, dict) else None
    image_id = str(result.get("id") or "") if isinstance(result, dict) else ""
    if not re.fullmatch(r"[1-9][0-9]{0,29}", image_id):
        await receipts.update_one(filter_, {"$set": {"status": "unknown", "reconciliation_required": True, "updated_at": _now()}})
        return _public({**record, "status": "unknown", "provider_write_attempted": True,
                        "reconciliation_required": True, "updated_at": _now()})
    image = result.get("image") or {}
    original = image.get("original") or {}
    url = original.get("url") if isinstance(original, dict) else None
    await receipts.update_one(filter_, {"$set": {"image_id": image_id,
        "image_url": url if isinstance(url, str) and url.startswith("https://") else None,
        "status": "unverified", "reconciliation_required": True, "updated_at": _now()}})
    return await receipt(db, owner_user, {"product_id": product_id, "idempotency_key": key})


async def receipt(db, owner_user: dict, arguments: dict) -> dict:
    owner = owner_user["id"]
    product_id, key = arguments["product_id"], arguments["idempotency_key"]
    row = await db[RECEIPTS].find_one({"user_id": owner, "product_id": product_id, "idempotency_key": key}, {"_id": 0})
    if not row:
        _fail("image_receipt_not_found", 404)
    result = _public(row)
    image_id = row.get("image_id")
    if not image_id:
        return result
    try:
        remote = await _remote(db, owner, product_id)
    except HTTPException:
        return result
    found = next((image for image in remote.get("images", [])
                  if isinstance(image, dict) and str(image.get("id")) == image_id), None)
    if not found:
        return result
    result["status"] = "completed"
    result["verified"] = True
    result["reconciliation_required"] = False
    result["image_url"] = found.get("url") or result.get("image_url")
    # Existing Mezan projection is updated only if it exists. Never create an
    # incomplete independent product record from the upload tool.
    images = remote.get("images") or []
    if images:
        await db[PRODUCTS].update_one({"user_id": owner, "salla_product_id": product_id},
            {"$set": {"images": images,
                      "main_image": next((img.get("url") for img in images if img.get("main")), images[0].get("url")),
                      "details_synced_at": _now()}})
    await db[RECEIPTS].update_one({"user_id": owner, "product_id": product_id, "idempotency_key": key},
        {"$set": {"status": "completed", "verified": True, "reconciliation_required": False,
                  "image_url": result["image_url"], "updated_at": _now()}})
    return result
