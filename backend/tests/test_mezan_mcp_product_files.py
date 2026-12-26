"""ChatGPT file parameter ingestion to Mezan/Salla: schema, security and idempotency."""
import asyncio
import copy
import hashlib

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
            "is_main": True, "sort": 1, "alt": "عباية هودي بنية من الأمام"}


def test_chatgpt_schema_supports_file_params_without_changing_existing_tools(monkeypatch):
    monkeypatch.setenv("MEZAN_MCP_PRODUCTS_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_PRODUCTS_WRITE_ENABLED", "true")
    descriptors = products.descriptors(_tool)
    by_name = {x["name"]: x for x in descriptors}
    assert len(descriptors) == 14
    x = by_name["mezan_product_upload_file_image"]
    Draft202012Validator.check_schema(x["inputSchema"])
    assert x["_meta"]["openai/fileParams"] == ["file"]
    file_schema = x["inputSchema"]["properties"]["file"]
    assert set(file_schema["properties"]) == {"download_url", "file_id", "mime_type", "file_name"}
    assert file_schema["required"] == ["download_url", "file_id"]
    fields = x["inputSchema"]["properties"]
    assert fields["sort"]["minimum"] == 1
    assert all("default" not in fields[name] for name in ("is_main", "sort", "alt"))
    validator = Draft202012Validator(x["inputSchema"])
    assert validator.is_valid({"product_id": "1152623234", "file": _file(),
                               "idempotency_key": "bare_photo_schema"})
    assert not validator.is_valid({**_args(), "sort": 0})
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
        assert fields == {"default": 1, "sort": 1, "alt": "عباية هودي بنية من الأمام"}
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
    assert initial["failure_code"] == "provider_http_error"
    assert initial["provider_http_status"] == 503
    assert initial["safe_to_retry"] is False and initial["provider_attempts"] == 1
    assert "downstream timeout" not in str(initial)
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


def _mock_upload_transport(monkeypatch, state, write):
    async def remote(_db, owner, product_id):
        assert owner == "owner" and product_id == "1152623234"
        return {"id": 1152623234, "images": copy.deepcopy(state["images"])}

    async def download(_file):
        return state.get("bytes", b"\xff\xd8\xffcontent"), "image/jpeg", "brown.jpg"

    async def no_wait(_seconds):
        pass

    monkeypatch.setattr(images, "_remote", remote)
    monkeypatch.setattr(images, "_download", download)
    monkeypatch.setattr(images, "_salla_multipart", write)
    monkeypatch.setattr(asyncio, "sleep", no_wait)


@pytest.mark.asyncio
@pytest.mark.parametrize("mime,filename,content", [
    ("image/jpeg", "flower.jpg", b"\xff\xd8\xffcontent"),
    ("image/png", "flower.png", b"\x89PNG\r\n\x1a\ncontent"),
    ("image/webp", "flower.webp", b"RIFF\x08\x00\x00\x00WEBPcontent"),
])
async def test_default_attachment_sends_photo_only(monkeypatch, mime, filename, content):
    db = AsyncMongoMockClient().amasi_images
    state = {"images": [], "attempts": 0}

    async def write(_db, owner, method, path, fields, *, photo):
        state["attempts"] += 1
        assert fields == {}
        assert photo == (filename, content, mime)
        state["images"].append({"id": 2222, "main": True, "url": "https://cdn.salla.sa/store/new"})
        return {"data": {"id": 2222}}

    _mock_upload_transport(monkeypatch, state, write)
    async def download(_file):
        return content, mime, filename
    monkeypatch.setattr(images, "_download", download)
    args = {"product_id": "1152623234", "idempotency_key": "bare_photo_upload",
            "file": {**_file(filename=filename), "mime_type": mime}}
    result = await images.upload(db, {"id": "owner"}, args)
    assert result["verified"] and result["status"] == "completed"
    assert (await images.upload(db, {"id": "owner"}, args))["verified"]
    assert state["attempts"] == 1
    assert not any(key in result for key in ("alt", "sort", "is_main"))


@pytest.mark.asyncio
async def test_zero_sort_rejected_before_file_or_provider_access(monkeypatch):
    db = AsyncMongoMockClient().amasi_images
    async def forbidden(*args, **kwargs):
        pytest.fail("invalid image sort must be rejected before provider or file access")
    monkeypatch.setattr(images, "_remote", forbidden)
    monkeypatch.setattr(images, "_download", forbidden)
    monkeypatch.setattr(images, "_salla_multipart", forbidden)
    with pytest.raises(HTTPException) as exc:
        await images.upload(db, {"id": "owner"}, {**_args(), "sort": 0})
    assert exc.value.status_code == 422
    assert exc.value.detail["code"] == "products_mcp_image_sort_must_start_at_one"
    assert await db[images.RECEIPTS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_422_and_alternate_key_remain_fenced(monkeypatch, caplog):
    from salla_integration.service import SallaError
    db = AsyncMongoMockClient().amasi_images
    state = {"images": [], "attempts": 0}

    async def write(*args, **kwargs):
        state["attempts"] += 1
        raise SallaError("private upstream error", status_code=422)

    _mock_upload_transport(monkeypatch, state, write)
    result = await images.upload(db, {"id": "owner"}, _args())
    assert result["failure_code"] == "provider_validation_rejected"
    assert result["provider_http_status"] == 422
    assert result["status"] == "unknown" and result["safe_to_retry"] is False
    assert "private upstream error" not in caplog.text and "private upstream error" not in str(result)
    assert (await images.upload(db, {"id": "owner"}, _args()))["status"] == "unknown"
    alternate = {**_args(key="alternate_key_same_bytes")}
    for field in ("is_main", "sort", "alt"):
        alternate.pop(field)
    with pytest.raises(HTTPException) as exc:
        await images.upload(db, {"id": "owner"}, alternate)
    assert exc.value.detail["code"] == "products_mcp_image_prior_upload_unresolved"
    assert state["attempts"] == 1
    assert await db[images.RECEIPTS].count_documents({}) == 1


@pytest.mark.asyncio
async def test_legacy_zero_sort_unknown_receipt_remains_readable_and_fenced(monkeypatch):
    db = AsyncMongoMockClient().amasi_images
    args = {**_args(), "sort": 0}
    identity = {"file_id": args["file"]["file_id"], "product_id": args["product_id"],
                "alt": args["alt"], "sort": 0, "is_main": True}
    await db[images.RECEIPTS].insert_one({
        "user_id": "owner", "product_id": args["product_id"],
        "idempotency_key": args["idempotency_key"], "fingerprint": images._fingerprint(identity),
        "status": "unknown", "sha256": hashlib.sha256(b"\xff\xd8\xffcontent").hexdigest(),
        "provider_http_status": 422, "safe_to_retry": False, "reconciliation_required": True,
    })
    async def forbidden(*args, **kwargs):
        pytest.fail("legacy unknown receipt must not read file or post")
    monkeypatch.setattr(images, "_download", forbidden)
    monkeypatch.setattr(images, "_salla_multipart", forbidden)
    result = await images.upload(db, {"id": "owner"}, args)
    assert result["status"] == "unknown" and not result["safe_to_retry"]
    assert (await images.receipt(db, {"id": "owner"}, args))["provider_http_status"] == 422


@pytest.mark.asyncio
async def test_legacy_proven_not_sent_receipt_resumes_original_valid_payload(monkeypatch):
    db = AsyncMongoMockClient().amasi_images
    args = _args()
    identity = {"file_id": args["file"]["file_id"], "product_id": args["product_id"],
                "alt": args["alt"], "sort": args["sort"], "is_main": args["is_main"]}
    await db[images.RECEIPTS].insert_one({
        "user_id": "owner", "product_id": args["product_id"],
        "idempotency_key": args["idempotency_key"], "fingerprint": images._fingerprint(identity),
        "status": "not_sent", "sha256": hashlib.sha256(b"\xff\xd8\xffcontent").hexdigest(),
        "safe_to_retry": True, "provider_attempts": 3,
    })
    state = {"images": [], "attempts": 0}
    async def write(_db, owner, method, path, fields, *, photo):
        assert fields == {"default": 1, "sort": 1, "alt": args["alt"]}
        state["attempts"] += 1
        state["images"].append({"id": 2222, "main": True, "url": "https://cdn.salla.sa/store/new.jpg"})
        return {"data": {"id": 2222}}
    _mock_upload_transport(monkeypatch, state, write)
    result = await images.upload(db, {"id": "owner"}, args)
    assert result["verified"] and result["provider_attempts"] == 4 and state["attempts"] == 1


@pytest.mark.asyncio
async def test_multipart_wire_body_contains_only_photo_when_no_metadata(monkeypatch):
    from product_media_draft_routes import _salla_multipart
    import product_media_draft_routes as media
    original = httpx.AsyncClient
    async def token(*args, **kwargs):
        return "test-token"
    def respond(request):
        assert request.method == "POST"
        body = request.read()
        assert b'name="photo"; filename="flower.jpg"' in body
        assert b"Content-Type: image/jpeg" in body
        assert b"test-image" in body
        assert b'name="default"' not in body and b'name="sort"' not in body and b'name="alt"' not in body
        return httpx.Response(200, json={"data": {"id": 2222}})
    monkeypatch.setattr(media, "ensure_fresh_access_token", token)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(respond), **kwargs))
    result = await _salla_multipart(None, "owner", "POST", "/products/1152623234/images",
                                    {}, photo=("flower.jpg", b"test-image", "image/jpeg"))
    assert result["data"]["id"] == 2222


@pytest.mark.asyncio
async def test_pre_send_connect_failure_retries_then_verifies_without_duplicate(monkeypatch):
    db = AsyncMongoMockClient().amasi_images
    state = {"images": [], "attempts": 0}

    async def write(*args, **kwargs):
        state["attempts"] += 1
        if state["attempts"] == 1:
            raise httpx.ConnectTimeout("secret signed URL must not leak")
        state["images"].append({"id": 2222, "main": True, "url": "https://cdn.salla.sa/store/image.jpg"})
        return {"data": {"id": 2222}}

    _mock_upload_transport(monkeypatch, state, write)
    result = await images.upload(db, {"id": "owner"}, _args())
    assert result["status"] == "completed" and result["verified"]
    assert result["provider_attempts"] == 2 and result["safe_to_retry"] is False
    assert len(state["images"]) == 1
    repeat = await images.upload(db, {"id": "owner"}, _args())
    assert repeat["verified"] and state["attempts"] == 2


@pytest.mark.asyncio
async def test_exhausted_pre_send_failures_allow_only_same_attachment_resume(monkeypatch, caplog):
    db = AsyncMongoMockClient().amasi_images
    state = {"images": [], "attempts": 0, "fail": True}

    async def write(*args, **kwargs):
        state["attempts"] += 1
        if state["fail"]:
            raise httpx.ConnectError("private-token=fixture")
        state["images"].append({"id": 2222, "main": True, "url": "https://cdn.salla.sa/store/image.jpg"})
        return {"data": {"id": 2222}}

    _mock_upload_transport(monkeypatch, state, write)
    result = await images.upload(db, {"id": "owner"}, _args())
    assert result["status"] == "not_sent" and result["safe_to_retry"] is True
    assert result["failure_code"] == "provider_connect_error"
    assert result["provider_attempts"] == 3 and state["attempts"] == 3
    assert result["reconciliation_required"] is False
    assert "private-token" not in str(result) and "private-token" not in caplog.text
    check = await images.receipt(db, {"id": "owner"}, _args())
    assert check["safe_to_retry"] and state["attempts"] == 3
    state["bytes"] = b"\xff\xd8\xffdifferent"
    with pytest.raises(HTTPException) as exc:
        await images.upload(db, {"id": "owner"}, _args())
    assert exc.value.status_code == 409 and state["attempts"] == 3
    state["bytes"] = b"\xff\xd8\xffcontent"
    state["fail"] = False
    resumed = await images.upload(db, {"id": "owner"}, _args())
    assert resumed["verified"] and resumed["provider_attempts"] == 4
    assert len(state["images"]) == 1 and resumed["safe_to_retry"] is False
    assert "failure_code" not in resumed


@pytest.mark.asyncio
async def test_ambiguous_read_timeout_never_reposts_even_when_gallery_empty(monkeypatch):
    db = AsyncMongoMockClient().amasi_images
    state = {"images": [], "attempts": 0}

    async def write(*args, **kwargs):
        state["attempts"] += 1
        raise httpx.ReadTimeout("private response")

    _mock_upload_transport(monkeypatch, state, write)
    result = await images.upload(db, {"id": "owner"}, _args())
    assert result["status"] == "unknown" and result["failure_code"] == "provider_read_timeout"
    assert result["safe_to_retry"] is False and state["attempts"] == 1
    for _ in range(2):
        assert (await images.receipt(db, {"id": "owner"}, _args()))["status"] == "unknown"
        assert (await images.upload(db, {"id": "owner"}, _args()))["status"] == "unknown"
    assert state["attempts"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("exact, expected", [(True, "completed"), (False, "unknown")])
async def test_missing_image_id_reconciles_only_unique_exact_original(monkeypatch, exact, expected):
    db = AsyncMongoMockClient().amasi_images
    state = {"images": [{"id": 100, "url": "https://cdn.salla.sa/store/old.jpg"}], "attempts": 0}

    async def write(*args, **kwargs):
        state["attempts"] += 1
        state["images"].append({"id": 2222, "main": True, "url": "https://cdn.salla.sa/store/new.jpg"})
        return {"data": {}}

    async def candidate(image):
        assert image["id"] == 2222
        return hashlib.sha256(b"\xff\xd8\xffcontent" if exact else b"different").hexdigest()

    _mock_upload_transport(monkeypatch, state, write)
    monkeypatch.setattr(images, "_candidate_digest", candidate)
    result = await images.upload(db, {"id": "owner"}, _args())
    assert result["status"] == expected and result["safe_to_retry"] is False
    assert state["attempts"] == 1
    if exact:
        assert result["verified"] and result["image_id"] == "2222"
        assert result["verification_method"] == "exact_original_digest"
    else:
        assert not result["verified"] and result["failure_code"] == "provider_response_missing_image_id"


@pytest.mark.asyncio
async def test_ambiguous_multiple_new_images_are_never_attributed(monkeypatch):
    db = AsyncMongoMockClient().amasi_images
    state = {"images": [], "attempts": 0}

    async def write(*args, **kwargs):
        state["attempts"] += 1
        state["images"].extend({"id": i, "main": True, "url": "https://cdn.salla.sa/store/new.jpg"}
                               for i in (2222, 3333))
        return {}

    async def should_not_fetch(_image):
        pytest.fail("multiple new candidates cannot identify a unique result")

    _mock_upload_transport(monkeypatch, state, write)
    monkeypatch.setattr(images, "_candidate_digest", should_not_fetch)
    result = await images.upload(db, {"id": "owner"}, _args())
    assert result["status"] == "unknown" and state["attempts"] == 1
    assert result["safe_to_retry"] is False


@pytest.mark.asyncio
async def test_salla_cdn_digest_pins_exact_origin_and_blocks_redirect(monkeypatch):
    original = httpx.AsyncClient
    calls = []
    content = b"test-original"
    def respond(request):
        calls.append(str(request.url))
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"Location": "https://elsewhere.example/file"})
        return httpx.Response(200, content=content)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(respond), **kw))
    assert await images._candidate_digest({"url": "https://cdn.salla.sa:443/img.jpg"}) == hashlib.sha256(content).hexdigest()
    assert await images._candidate_digest({"url": "https://cdn.salla.sa.attacker.example/img.jpg"}) is None
    assert await images._candidate_digest({"url": "https://cdn.salla.sa@127.0.0.1/img.jpg"}) is None
    assert await images._candidate_digest({"url": "https://cdn.salla.sa/redirect"}) is None
    assert calls == ["https://cdn.salla.sa/img.jpg", "https://cdn.salla.sa/redirect"]


@pytest.mark.parametrize("status, live, count, ready", [
    ("sale", True, 1, True), ("hidden", True, 1, False),
    ("out", True, 1, False), ("sale", False, 1, False),
    ("sale", True, 0, False),
])
def test_storefront_link_uses_provider_customer_url_and_live_readiness(status, live, count, ready):
    customer_url = "https://amasi-sa.com/ar/قلادة/p1092557007"
    product = {"urls": {"customer": customer_url, "admin": "https://s.salla.sa/products/1092557007"},
               "status": status, "images": [{"id": 1}] * count}
    result = products.product_storefront(product, live=live)
    assert result["product_url"] == customer_url
    assert result["provider_status"] == status and result["status_is_live"] is live
    assert result["ready_to_share"] is ready


@pytest.mark.parametrize("url", ["http://amasi-sa.com/a", "https://s.salla.sa/products/1",
                                 "https://user:pass@amasi-sa.com/a", "https://127.0.0.1/a", None])
def test_storefront_cannot_invent_or_use_admin_or_private_link(url):
    result = products.product_storefront({"url": url, "status": "sale", "images": [{"id": 1}]}, live=True)
    assert result["product_url"] is None and result["ready_to_share"] is False


@pytest.mark.asyncio
async def test_concurrent_same_key_cannot_duplicate_provider_post(monkeypatch):
    db = AsyncMongoMockClient().amasi_images
    state = {"images": [], "attempts": 0}
    began, release = asyncio.Event(), asyncio.Event()

    async def write(*args, **kwargs):
        state["attempts"] += 1
        began.set()
        await release.wait()
        state["images"].append({"id": 2222, "main": True, "url": "https://cdn.salla.sa/store/image.jpg"})
        return {"data": {"id": 2222}}

    _mock_upload_transport(monkeypatch, state, write)
    initial = asyncio.create_task(images.upload(db, {"id": "owner"}, _args()))
    try:
        await asyncio.wait_for(began.wait(), timeout=2)
        repeat = await images.upload(db, {"id": "owner"}, _args())
        assert repeat["status"] == "executing" and repeat["safe_to_retry"] is False
        assert state["attempts"] == 1
    finally:
        release.set()
        result = await initial
    assert result["verified"] and len(state["images"]) == 1
