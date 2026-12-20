"""Real native media state machine with a fake Snapchat transport boundary."""
import asyncio
from copy import deepcopy
import json

from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient
import pytest

from integrations_control_center import snapchat_media_upload as media
from mezan_mcp import snapchat_file_upload as module

VIDEO = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 16
ARGS = {"account_id": "account-test", "idempotency_key": "test-video-key",
        "name": "Gift Video", "file": {"file_id": "file_abcdefghijklm",
        "download_url": "https://files.oaiusercontent.com/private?signature=private", "mime_type": "video/mp4"}}


class Provider:
    def __init__(self):
        self.creates = self.uploads = self.reads = 0
        self.medium = None
        self.timeout = False
        self.processing = False

    async def management_role(self, account, action):
        return {"allowed": True}

    async def create_media(self, row):
        self.creates += 1
        self.medium = {"id": "video-test", "type": "VIDEO", "ad_account_id": row["account_id"],
                       "name": row["provider_name"], "media_status": "PENDING_UPLOAD"}
        return deepcopy(self.medium)

    async def upload_media(self, media_id, data, content_type):
        self.uploads += 1
        assert data == VIDEO and content_type == "video/mp4" and media_id == "video-test"
        self.medium["media_status"] = "PENDING_UPLOAD" if self.processing else "READY"
        if self.timeout:
            raise HTTPException(502, {"code": "snapchat_media_upload_interrupted"})
        return deepcopy(self.medium)

    async def read_media(self, media_id):
        self.reads += 1
        return deepcopy(self.medium)


@pytest.fixture
def guards(monkeypatch):
    async def selected(db, user_id, account_id):
        if account_id != "account-test":
            raise HTTPException(403, {"code": "snapchat_account_not_selected"})
        return {"ad_account_id": account_id}
    monkeypatch.setattr(media, "_selected_account", selected)
    monkeypatch.setattr(media, "snapchat_campaign_mutations_enabled", lambda: True)
    monkeypatch.setattr(media, "_UPLOAD_SLOTS", asyncio.BoundedSemaphore(1))
    monkeypatch.setattr(module, "_DOWNLOAD_SLOTS", asyncio.BoundedSemaphore(1))
    calls = []
    async def download(file, max_bytes):
        calls.append(file["file_id"])
        return VIDEO, "video/mp4"
    monkeypatch.setattr(module, "download_video", download)
    return calls


@pytest.mark.asyncio
async def test_chatgpt_file_reaches_native_media_once_without_saved_signed_url(guards):
    db, provider = AsyncMongoMockClient().test, Provider()
    result = await module.upload(db, "owner", ARGS, provider=provider)
    assert result["ready_for_creative"] and result["media_upload_id"] == result["upload_id"]
    again = await module.upload(db, "owner", ARGS, provider=provider)
    assert again["ready_for_creative"] and provider.creates == provider.uploads == 1
    assert len(guards) == 1
    receipts = await db[module.RECEIPTS].find({}).to_list(10)
    rows = await db[media.MEDIA_UPLOAD_COLLECTION].find({}).to_list(10)
    saved = json.dumps(receipts + rows, default=str)
    assert "private?signature" not in saved and "file_abcdefghijklm" not in saved


@pytest.mark.asyncio
async def test_unknown_upload_retries_only_readback_and_never_sends_video_again(guards):
    db, provider = AsyncMongoMockClient().test, Provider()
    provider.timeout = True
    with pytest.raises(HTTPException):
        await module.upload(db, "owner", ARGS, provider=provider)
    result = await module.upload(db, "owner", ARGS, provider=provider)
    assert result["ready_for_creative"]
    assert provider.creates == provider.uploads == 1 and len(guards) == 1


@pytest.mark.asyncio
async def test_processing_is_not_ready_and_retry_does_not_reupload(guards):
    db, provider = AsyncMongoMockClient().test, Provider()
    provider.processing = True
    result = await module.upload(db, "owner", ARGS, provider=provider)
    assert result["status"] == "processing" and not result["ready_for_creative"]
    again = await module.upload(db, "owner", ARGS, provider=provider)
    assert not again["ready_for_creative"] and provider.uploads == 1
    provider.medium["media_status"] = "READY"
    ready = await media.reconcile_media_upload(db, "owner", result["upload_id"], provider=provider)
    assert ready["ready_for_creative"] and provider.uploads == 1


@pytest.mark.asyncio
async def test_same_key_cannot_change_file_or_account(guards):
    db, provider = AsyncMongoMockClient().test, Provider()
    await module.upload(db, "owner", ARGS, provider=provider)
    different = {**ARGS, "file": {**ARGS["file"], "file_id": "file_differentabcd"}}
    with pytest.raises(HTTPException) as raised:
        await module.upload(db, "owner", different, provider=provider)
    assert raised.value.detail["code"] == "snapchat_mcp_video_idempotency_conflict"
    assert provider.creates == provider.uploads == 1
    with pytest.raises(HTTPException):
        await module.upload(db, "owner", {**ARGS, "account_id": "other-account"}, provider=provider)
    assert len(guards) == 1


@pytest.mark.asyncio
async def test_native_mutation_gate_prevents_file_download(guards, monkeypatch):
    monkeypatch.setattr(media, "snapchat_campaign_mutations_enabled", lambda: False)
    with pytest.raises(HTTPException):
        await module.upload(AsyncMongoMockClient().test, "owner", ARGS, provider=Provider())
    assert not guards
