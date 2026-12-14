"""ChatGPT file parameter ingestion to Mezan/Salla: schema, security and idempotency."""
import copy

import httpx
import pytest
from fastapi import HTTPException
from jsonschema import Draft202012Validator
from mongomock_motor import AsyncMongoMockClient

from mezan_mcp import products
from mezan_mcp.gateway import _tool
from mezan_mcp import products_file_upload as images


def _file(*, filename="brown.jpg", url="https://files.oaiusercontent.com/private.jpg?token=do-not-log"):
    return {"file_id": "file_0123456789abcdef", "download_url": url, "mime_type": "image/jpeg", "file_name": filename}


def _args(*, key="brown_abaya_front_20261212", file=None):
    return {"product_id": "1152623234", "idempotency_key": key, "file": file or _file(),
            "is_main": True, "sort": 0, "alt": "عباية هودي بنية من الأمام"}


def test_chatgpt_schema_supports_file_params_without_changing_existing_tools(monkeypatch):
    monkeypatch.setenv("MEZAN_MCP_PRODUCTS_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_PRODUCTS_WRITE_ENABLED", "true")
    descriptors = products.descriptors(_tool)
    by_name = {x["name"]: x for x in descriptors}
    assert len(descriptors) == 13
    x = by_name["mezan_product_upload_file_image"]
    Draft202012Validator.check_schema(x["inputSchema"])
    assert x["_meta"]["openai/fileParams"] == ["file"]
    file_schema = x["inputSchema"]["properties"]["file"]
    assert set(file_schema["properties"]) == {"download_url", "file_id", "mime_type", "file_name"}
    assert file_schema["required"] == ["download_url", "file_id"]
    assert x["annotations"]["readOnlyHint"] is False
    assert x["annotations"]["destructiveHint"] is True
    assert products.WRITE_SCOPE in x["securitySchemes"][0]["scopes"]
    assert by_name["mezan_product_file_image_receipt"]["annotations"]["readOnlyHint"] is False


@pytest.mark.parametrize("url", [
    "http://files.oaiusercontent.com/x", "https://localhost/x",
    "https://127.0.0.1/x", "https://files.oaiusercontent.com.evil.test/x",
    "https://someone:password@files.oaiusercontent.com/x",
    "https://files.oaiusercontent.com:444/x",
    "https://files.oaiusercontent.com/x#fragment",
    "https://uploads.oaiusercontent.com/x",
    "https://sdmntprindiasocentral.oaiusercontent.com.evil.test/x",
    "https://other-sdmntprindiasocentral.oaiusercontent.com/x",
    "https://files.oaiusercontent.com//internal/path",
    "https://files.oaiusercontent.com",
    " https://files.oaiusercontent.com/x",
])
def test_signed_url_is_strictly_host_allowlisted(url):
    with pytest.raises(HTTPException):
        images._file_url(_file(url=url))


def test_chatgpt_work_attachment_origin_is_allowed_by_exact_hostname():
    url = "https://sdmntprindiasocentral.oaiusercontent.com/private.jpg?token=fixture"
    assert images._file_url(_file(url=url)) == url


def test_rejected_file_host_is_diagnosable_without_logging_signed_url(caplog):
    with pytest.raises(HTTPException) as exc:
        images._file_url(_file(url="https://uploads.example.test/private.jpg?token=do-not-log"))
    assert exc.value.status_code == 403
    assert exc.value.detail["code"] == "products_mcp_chatgpt_file_host_not_allowed"
    assert "hostname=uploads.example.test" in caplog.text
    assert "private.jpg" not in caplog.text
    assert "do-not-log" not in caplog.text


@pytest.mark.parametrize("hostname", ["127.0.0.1", "bad..test", "-bad.test", "bad%0a.test", "a" * 64 + ".test"])
def test_non_dns_host_is_not_included_in_diagnostics(hostname, caplog):
    with pytest.raises(HTTPException):
        images._file_url(_file(url=f"https://{hostname}/private.jpg"))
    assert "mezan_product_image_file_host_rejected" not in caplog.text


@pytest.mark.asyncio
async def test_chatgpt_file_download_is_size_bounded_and_magic_checked(monkeypatch):
    original = httpx.AsyncClient
    jpeg = b"\xff\xd8\xff" + b"safe-test-data"
    def respond(request):
        return httpx.Response(200, content=jpeg, headers={"Content-Type": "application/octet-stream"})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    content, mime, filename = await images._download(_file())
    assert content == jpeg and mime == "image/jpeg" and filename == "brown.jpg"


@pytest.mark.asyncio
async def test_upload_one_image_exactly_once_and_verify_by_salla_id(monkeypatch):
    db = AsyncMongoMockClient().amasi_images
    await db[images.PRODUCTS].insert_one({"user_id": "owner", "salla_product_id": "1152623234", "name": "Brown abaya"})
    state = {"writes": 0, "images": []}
    async def remote(_db, owner, product_id):
        assert owner == "owner" and product_id == "1152623234"
        return {"id": 1152623234, "images": copy.deepcopy(state["images"])}
    async def download(_file):
        return b"\xff\xd8\xffcontent", "image/jpeg", "brown.jpg"
    async def write(_db, owner, method, path, fields, *, photo):
        state["writes"] += 1
        assert owner == "owner" and method == "POST" and path == "/products/1152623234/images"
        assert fields == {"default": 1, "sort": 0, "alt": "عباية هودي بنية من الأمام"}
        assert photo[2] == "image/jpeg"
        state["images"].append({"id": 2222, "main": True, "url": "https://cdn.salla.sa/store/image.jpg"})
        return {"data": {"id": 2222, "image": {"original": {"url": "https://cdn.salla.sa/store/image.jpg"}}}}
    monkeypatch.setattr(images, "_remote", remote)
    monkeypatch.setattr(images, "_download", download)
    monkeypatch.setattr(images, "_salla_multipart", write)
    args = _args()
    first = await images.upload(db, {"id": "owner"}, args)
    assert first["status"] == "completed" and first["verified"] is True
    assert first["image_id"] == "2222"
    assert first["image_url"] == "https://cdn.salla.sa/store/image.jpg"
    second = await images.upload(db, {"id": "owner"}, args)
    assert second["status"] == "completed" and state["writes"] == 1
    with pytest.raises(HTTPException):
        await images.upload(db, {"id": "owner"}, {**args, "alt": "A different change"})
    projection = await db[images.PRODUCTS].find_one({"user_id": "owner"})
    assert projection["main_image"] == first["image_url"]
    receipt = await db[images.RECEIPTS].find_one({"user_id": "owner"})
    assert "download_url" not in str(receipt) and "token=do-not-log" not in str(receipt)


@pytest.mark.asyncio
async def test_unknown_provider_result_is_not_automatically_resubmitted(monkeypatch):
    db = AsyncMongoMockClient().amasi_images
    calls = []
    async def remote(_db, owner, product_id):
        return {"id": 1152623234, "images": []}
    async def download(_file):
        return b"\xff\xd8\xffcontent", "image/jpeg", "brown.jpg"
    async def write(*a, **kw):
        calls.append(1)
        raise SallaError("downstream timeout", status_code=503)
    from salla_integration.service import SallaError
    monkeypatch.setattr(images, "_remote", remote)
    monkeypatch.setattr(images, "_download", download)
    monkeypatch.setattr(images, "_salla_multipart", write)
    initial = await images.upload(db, {"id": "owner"}, _args())
    assert initial["status"] == "unknown" and initial["reconciliation_required"]
    repeat = await images.upload(db, {"id": "owner"}, _args())
    assert repeat["status"] == "unknown" and len(calls) == 1


def test_file_url_rebuilds_from_pinned_origin_with_signed_path_only():
    url = "https://files.oaiusercontent.com:443/api/files/file123?token=signed123"
    assert images._file_url(_file(url=url)) == \
        "https://files.oaiusercontent.com/api/files/file123?token=signed123"


def test_file_url_rejects_unconfigured_subdomains_and_userinfo_lookalikes():
    for url in (
        "https://files.oaiusercontent.com.attacker.example/x",
        "https://files.oaiusercontent.com@127.0.0.1/private",
        "https://127.0.0.1:443/private",
        "https://sub.files.oaiusercontent.com/abc",
    ):
        with pytest.raises(HTTPException):
            images._file_url(_file(url=url))
