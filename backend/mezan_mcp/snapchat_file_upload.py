"""ChatGPT private file transfer into the existing Snapchat media lifecycle.

The receipt maps a host file identity to a native upload; native durable state
owns every provider attempt. Signed download URLs and video bytes are not saved.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re

import httpx
from fastapi import HTTPException

from .products_file_upload import _file_url
from .snapchat import fail

RECEIPTS = "mezan_mcp_snapchat_video_receipts_v1"
_DOWNLOAD_SLOTS = asyncio.BoundedSemaphore(1)


async def download_video(file, max_bytes):
    try:
        url = _file_url(file)
    except HTTPException as exc:
        code = (exc.detail or {}).get("code", "products_mcp_chatgpt_file_url_invalid")
        fail(str(code).removeprefix("products_mcp_"), exc.status_code)
    declared = file.get("mime_type")
    if declared and declared.lower() not in {"video/mp4", "video/quicktime", "application/octet-stream"}:
        fail("video_content_type_required", 415)
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(45), follow_redirects=False, trust_env=False) as client:
            async with client.stream("GET", url, headers={"Accept": "video/mp4, video/quicktime, application/octet-stream"}) as response:
                if response.status_code != 200:
                    fail("chatgpt_file_download_unavailable", 502)
                content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
                if content_type not in {"video/mp4", "video/quicktime", "application/octet-stream"}:
                    fail("video_content_type_required", 415)
                length = response.headers.get("content-length")
                if length and length.isdecimal() and int(length) > max_bytes:
                    fail("video_too_large", 413)
                body = bytearray()
                try:
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > max_bytes:
                            fail("video_too_large", 413)
                        body.extend(chunk)
                    if len(body) < 12 or body[4:8] != b"ftyp":
                        fail("video_container_unsupported", 415)
                    brand = bytes(body[8:12])
                    detected = "video/quicktime" if brand == b"qt  " else "video/mp4"
                    if declared in {"video/mp4", "video/quicktime"} and declared != detected:
                        fail("video_content_type_conflict", 415)
                    return bytes(body), detected
                finally:
                    body.clear()
    except httpx.HTTPError:
        fail("chatgpt_file_download_unavailable", 502)


async def upload(db, owner, arguments, *, provider=None):
    from integrations_control_center import snapchat_media_upload as media
    from integrations_control_center.snapchat_campaign_management import _identifier
    a = dict(arguments)
    account_id = _identifier(a["account_id"], field="account_id")
    key = _identifier(a["idempotency_key"], field="idempotency_key")
    file = a["file"]
    # Check owner, selected account and native write gates BEFORE file transfer.
    provider = provider or media.SnapchatMediaProvider(db, owner)
    await media._guard(db, owner, account_id, provider, writes=True)
    if not isinstance(file, dict):
        fail("chatgpt_file_required", 422)
    # Never include the ephemeral signed URL in a fingerprint or database row.
    if not isinstance(file.get("file_id"), str) or not re.fullmatch(r"file_[A-Za-z0-9_-]{10,128}", file["file_id"]):
        fail("chatgpt_file_identity_required", 422)
    name = a["name"]
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 200 or any(ord(c) < 32 for c in name):
        fail("video_name_invalid", 422)
    if type(a.get("ai_generated", False)) is not bool:
        fail("video_ai_flag_invalid", 422)
    intent = [account_id, file["file_id"], name.strip(), a.get("ai_generated", False)]
    fingerprint = hashlib.sha256(json.dumps(intent, separators=(",", ":")).encode()).hexdigest()
    receipt_id = hashlib.sha256(json.dumps([owner, key], separators=(",", ":")).encode()).hexdigest()
    receipts = db[RECEIPTS]
    await receipts.update_one({"_id": receipt_id}, {"$setOnInsert": {"user_id": owner,
        "fingerprint": fingerprint, "upload_id": None, "created_at": media._iso()}}, upsert=True)
    receipt = await receipts.find_one({"_id": receipt_id, "user_id": owner})
    if not receipt or receipt.get("fingerprint") != fingerprint:
        fail("video_idempotency_conflict", 409)
    if receipt.get("upload_id"):
        result = await media.reconcile_media_upload(db, owner, receipt["upload_id"], provider=provider)
        if not result.get("can_upload"):
            return {**result, "media_upload_id": result["upload_id"]}
    try:
        await asyncio.wait_for(_DOWNLOAD_SLOTS.acquire(), timeout=0.25)
    except TimeoutError:
        fail("file_transfer_busy", 429)
    data = b""
    try:
        data, content_type = await download_video(file, media.MAX_VIDEO_BYTES)
        # Stable basename avoids URL/path injection and mutable host filenames.
        file_name = "chatgpt-video" + media.VIDEO_TYPES[content_type]
        body = media.SnapchatMediaPreviewInput(account_id=account_id, name=name.strip(),
            file_name=file_name, size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(),
            content_type=content_type, ai_generated=a.get("ai_generated", False))
        preview = await media.create_media_upload_preview(db, owner, body, provider=provider)
        if receipt.get("upload_id") and receipt["upload_id"] != preview["upload_id"]:
            fail("video_file_identity_conflict", 409)
        update = await receipts.update_one({"_id": receipt_id, "user_id": owner, "fingerprint": fingerprint,
            "upload_id": receipt.get("upload_id")}, {"$set": {"upload_id": preview["upload_id"]}})
        if update.matched_count != 1:
            # A concurrent call may have reached the native CAS; do not upload.
            current = await receipts.find_one({"_id": receipt_id, "user_id": owner})
            if not current or current.get("upload_id") != preview["upload_id"]:
                fail("video_file_identity_conflict", 409)
            result = await media.reconcile_media_upload(db, owner, preview["upload_id"], provider=provider)
            return {**result, "media_upload_id": result["upload_id"]}
        if not preview.get("can_upload"):
            return {**preview, "media_upload_id": preview["upload_id"]}
        async def source():
            yield data
        result = await media.upload_media_body(db, owner, preview["upload_id"], preview["confirm_token"],
            source(), content_type, provider=provider)
        return {**result, "media_upload_id": result["upload_id"]}
    finally:
        data = b""
        _DOWNLOAD_SLOTS.release()
