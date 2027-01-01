"""The MCP product adapter runs real native workflows against a fake provider."""
import asyncio
from copy import deepcopy
from datetime import timedelta

import httpx
import pytest
import pytest_asyncio
from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient

import product_creation_routes as creation
import product_control_center_routes as control
import product_media_draft_routes as media
from mezan_mcp import products_write as bridge
from product_v2_routes import PRODUCTS


OWNER = {"id": "owner-1", "role": "owner"}
OTHER = {"id": "owner-2", "role": "owner"}
ORIGINAL_PAYLOAD = control._salla_payload


class Provider:
    def __init__(self):
        self.products = {}
        self.calls = []
        self.ignored = set()
        self.timeout_after_create = False
        self.timeout_after_update = False
        self.update_entered = None
        self.update_release = None
        self.next_id = 700

    @property
    def writes(self):
        return [call for call in self.calls if call[0] != "GET"]

    async def call(self, db, owner, method, path, **kwargs):
        assert owner == OWNER["id"]
        payload = deepcopy(kwargs.get("json") or {})
        self.calls.append((method, path, payload))
        if method == "GET" and path.startswith("/products/sku/"):
            sku = path.rsplit("/", 1)[-1]
            return {"data": deepcopy(next((p for p in self.products.values() if p.get("sku") == sku), None))}
        if method == "POST" and path == "/products":
            product_id = str(self.next_id)
            self.next_id += 1
            raw = {**payload, "id": int(product_id), "type": payload["product_type"],
                   "url": f"https://store.example/products/{product_id}", "options": payload.get("options", [])}
            for key in self.ignored:
                raw.pop(key, None)
            for i, option in enumerate(raw["options"]):
                option["id"] = 100 + i
                for j, value in enumerate(option.get("values", [])):
                    value["id"] = 1000 + i * 100 + j
            self.products[product_id] = raw
            if self.timeout_after_create:
                raise httpx.ReadTimeout("provider accepted request before timeout")
            return {"data": deepcopy(raw)}
        if method == "POST" and path == "/products/quantities/bulk":
            for row in self.products.values():
                row["unlimited_quantity"] = True
            return {"success": True}
        if path.endswith("/status"):
            product_id = path.split("/")[-2]
            self.products[product_id]["status"] = payload["status"]
            return {"data": deepcopy(self.products[product_id])}
        product_id = path.rsplit("/", 1)[-1]
        if method == "GET" and product_id in self.products:
            return {"data": deepcopy(self.products[product_id])}
        if method == "PUT" and product_id in self.products:
            if self.update_entered is not None:
                self.update_entered.set()
                await self.update_release.wait()
            self.products[product_id].update({key: value for key, value in payload.items() if key not in self.ignored})
            if self.timeout_after_update:
                raise httpx.ReadTimeout("provider accepted update before timeout")
            return {"data": deepcopy(self.products[product_id])}
        raise AssertionError((method, path))

    async def multipart(self, db, owner, method, path, fields=None, *, photo=None):
        assert owner == OWNER["id"] and photo is None
        fields = fields or {}
        self.calls.append((method, path, deepcopy(fields)))
        rows = self.products["123"]["images"]
        image_id = path.rsplit("/", 1)[-1]
        if method == "DELETE":
            rows[:] = [row for row in rows if str(row["id"]) != image_id]
            return {"success": True}
        if path == "/products/123/images":
            image = {"id": 900, "url": "https://cdn.example/new.webp"}
            rows.append(image)
        else:
            image = next(row for row in rows if str(row["id"]) == image_id)
        image.update({key: value for key, value in fields.items() if key != "original"})
        rows.sort(key=lambda row: int(row.get("sort") or 0))
        return {"data": deepcopy(image)}


@pytest_asyncio.fixture
async def h(monkeypatch):
    db = AsyncMongoMockClient()["products_mcp_test"]
    provider = Provider()
    await db.users.insert_one(dict(OWNER))
    await db.salla_integrations.insert_one({"user_id": OWNER["id"], "status": "connected", "scope": "products.read_write"})
    monkeypatch.setattr(creation, "call_salla", provider.call)
    monkeypatch.setattr(control, "call_salla", provider.call)
    monkeypatch.setattr(control, "_salla_payload", ORIGINAL_PAYLOAD)
    monkeypatch.setattr(bridge, "call_salla", provider.call)
    monkeypatch.setattr(media, "_salla_multipart", provider.multipart)
    return db, provider


def hoodie(**changes):
    return {"action": "create", "idempotency_key": "hoodie-request-1", "product": {
        "name": "هودي أماسي", "sku": "HOODIE-01", "price": 279, "weight": 0.5,
        "product_type": "service",
        "description": "هودي شتوي مع كرت إهداء وتغليف هدية", "visibility": "hidden",
        "image_urls": ["https://cdn.example/hoodie.webp"],
        "options": [
            {"name": "المقاس", "type": "choice", "required": True, "values": ["S", "M", "L", "XL", "XXL", "XXXL"]},
            {"name": "كرت إهداء", "type": "text", "required": False},
            {"name": "تغليف هدية", "type": "choice", "values": ["بدون تغليف", "بكج هدية"], "value_prices": [0, 25]},
        ], **changes}}


async def seed(db, provider):
    raw = {"id": 123, "name": "Original", "sku": "OLD-123", "type": "product", "price": 279.0,
           "sale_price": 249.0, "status": "sale", "weight": 0.5, "weight_type": "kg", "options": [],
           "images": [{"id": 10, "url": "https://cdn.example/old.jpg", "alt": "old", "default": True, "sort": 1}],
           "url": "https://store.example/products/123"}
    provider.products["123"] = deepcopy(raw)
    await db[PRODUCTS].insert_one({"id": "local-123", "mezan_product_id": "mpv2_123", "user_id": OWNER["id"],
        "salla_product_id": "123", **{key: deepcopy(value) for key, value in raw.items() if key != "id"},
        "images": [{"id": "10", "url": "https://cdn.example/old.jpg", "alt": "old", "is_main": True, "sort": 1}]})


async def execute(db, proposal):
    return await bridge.execute(db, OWNER, proposal["proposal_id"], proposal["confirmation_digest"])


@pytest.mark.asyncio
async def test_full_native_create_and_repeated_execution_are_idempotent(h):
    db, provider = h
    prepared = await bridge.preview(db, OWNER, hoodie())
    assert prepared["status"] == "ready" and not provider.writes
    assert (await bridge.preview(db, OWNER, hoodie()))["proposal_id"] == prepared["proposal_id"]
    assert await db[creation.DRAFTS].count_documents({}) == 1
    result = await execute(db, prepared)
    assert result["status"] == "completed" and result["verified"], result
    raw = provider.products["700"]
    assert raw["price"] == 279 and raw["weight"] == 0.5 and raw["status"] == "hidden"
    assert [v["name"] for v in raw["options"][0]["values"]] == ["S", "M", "L", "XL", "XXL", "XXXL"]
    assert raw["options"][2]["values"][1]["price"] == 25
    assert await db[PRODUCTS].count_documents({"user_id": OWNER["id"], "salla_product_id": "700"}) == 1
    writes = len(provider.writes)
    assert (await execute(db, prepared))["verified"]
    assert len(provider.writes) == writes
    assert await db[bridge.FENCES].count_documents({}) == 0


@pytest.mark.asyncio
async def test_idempotency_key_cannot_be_reused_for_changed_product(h):
    db, provider = h
    await bridge.preview(db, OWNER, hoodie())
    with pytest.raises(HTTPException) as error:
        await bridge.preview(db, OWNER, hoodie(price=199))
    assert error.value.detail["code"] == "product_mcp_idempotency_conflict"
    assert await db[creation.DRAFTS].count_documents({}) == 1 and not provider.writes


@pytest.mark.asyncio
async def test_physical_paid_options_report_native_blocker_before_execution(h):
    db, provider = h
    prepared = await bridge.preview(db, OWNER, hoodie(product_type="product"))
    assert prepared["status"] == "blocked"
    assert "physical_option_prices_require_variant_workflow" in prepared["validation"]["blockers"]
    assert "confirmation_digest" not in prepared and not provider.writes


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["digest", "expired", "draft_changed", "scope"])
async def test_create_rejects_changed_authority_or_proposal_before_provider(h, failure):
    db, provider = h
    proposal = await bridge.preview(db, OWNER, hoodie())
    if failure == "digest":
        proposal["confirmation_digest"] = "0" * 64
    elif failure == "expired":
        await db[bridge.PROPOSALS].update_one({}, {"$set": {"expires_at": bridge._now() - timedelta(seconds=1)}})
    elif failure == "draft_changed":
        await db[creation.DRAFTS].update_one({}, {"$set": {"price": 10}})
    elif failure == "scope":
        await db.salla_integrations.update_one({}, {"$set": {"scope": "products.read"}})
    with pytest.raises(HTTPException):
        await execute(db, proposal)
    assert not provider.writes


@pytest.mark.asyncio
async def test_tenant_and_staff_cannot_access_owner_proposal(h):
    db, provider = h
    proposal = await bridge.preview(db, OWNER, hoodie())
    with pytest.raises(HTTPException) as error:
        await bridge.get_proposal(db, OTHER, proposal["proposal_id"])
    assert error.value.status_code == 404
    with pytest.raises(HTTPException) as error:
        await bridge.preview(db, {"id": "staff", "role": "staff", "is_owner": True}, hoodie())
    assert error.value.status_code == 403 and not provider.writes


@pytest.mark.asyncio
async def test_native_content_edit_preserves_price_and_uses_status_endpoint(h):
    db, provider = h
    await seed(db, provider)
    proposal = await bridge.preview(db, OWNER, {"action": "update", "product_id": "123", "idempotency_key": "edit-1",
        "changes": {"name": "New name", "status": "hidden", "weight": 750, "weight_type": "g"}})
    result = await execute(db, proposal)
    assert result["verified"], result
    update = next(c for c in provider.writes if c[0] == "PUT")
    assert update[2]["price"] == 279 and update[2]["sale_price"] == 249
    assert "status" not in update[2]
    assert any(c[:2] == ("POST", "/products/123/status") for c in provider.writes)
    assert provider.products["123"]["weight"] == 0.75


@pytest.mark.asyncio
async def test_ignored_content_is_unverified_and_cannot_be_reexecuted(h):
    db, provider = h
    await seed(db, provider)
    provider.ignored = {"name"}
    proposal = await bridge.preview(db, OWNER, {"action": "update", "product_id": "123", "idempotency_key": "ignored",
        "changes": {"name": "New name"}})
    result = await execute(db, proposal)
    assert result["status"] == "unverified" and "name" in result["verification"]["mismatched_fields"]
    writes = len(provider.writes)
    await execute(db, proposal)
    await bridge.reconcile(db, OWNER, proposal["proposal_id"])
    assert len(provider.writes) == writes


@pytest.mark.asyncio
async def test_remote_change_after_preview_blocks_publish(h):
    db, provider = h
    await seed(db, provider)
    proposal = await bridge.preview(db, OWNER, {"action": "update", "product_id": "123", "idempotency_key": "stale",
        "changes": {"name": "New name"}})
    provider.products["123"]["price"] = 299
    with pytest.raises(HTTPException) as error:
        await execute(db, proposal)
    assert error.value.detail["code"] == "product_mcp_product_changed" and not provider.writes


@pytest.mark.asyncio
async def test_sale_price_is_validated_against_remote_regular_price(h):
    db, provider = h
    await seed(db, provider)
    with pytest.raises(HTTPException) as error:
        await bridge.preview(db, OWNER, {"action": "update", "product_id": "123", "idempotency_key": "bad-sale",
            "changes": {"sale_price": 300}})
    assert error.value.detail["code"] == "product_mcp_sale_price_must_be_below_price"
    assert not provider.writes


@pytest.mark.asyncio
async def test_timeout_after_create_never_creates_duplicate(h):
    db, provider = h
    proposal = await bridge.preview(db, OWNER, hoodie())
    provider.timeout_after_create = True
    result = await execute(db, proposal)
    assert result["status"] == "unknown" and len(provider.products) == 1
    writes = len(provider.writes)
    await execute(db, proposal)
    result = await bridge.reconcile(db, OWNER, proposal["proposal_id"])
    assert not result["verified"] and len(provider.writes) == writes
    assert "mezan_projection" in result["verification"]["mismatched_fields"]


@pytest.mark.asyncio
async def test_timeout_after_update_does_not_claim_native_audit_finished(h):
    db, provider = h
    await seed(db, provider)
    proposal = await bridge.preview(db, OWNER, {"action": "update", "product_id": "123", "idempotency_key": "timeout",
        "changes": {"name": "New name"}})
    provider.timeout_after_update = True
    result = await execute(db, proposal)
    assert result["status"] == "unknown"
    writes = len(provider.writes)
    result = await bridge.reconcile(db, OWNER, proposal["proposal_id"])
    assert not result["verified"] and "native_publication_incomplete" in result["verification"]["mismatched_fields"]
    assert len(provider.writes) == writes


@pytest.mark.asyncio
async def test_concurrent_repeat_never_sends_second_native_update(h):
    db, provider = h
    await seed(db, provider)
    proposal = await bridge.preview(db, OWNER, {"action": "update", "product_id": "123", "idempotency_key": "concurrent",
        "changes": {"name": "New name"}})
    provider.update_entered, provider.update_release = asyncio.Event(), asyncio.Event()
    first = asyncio.create_task(execute(db, proposal))
    await asyncio.wait_for(provider.update_entered.wait(), 2)
    second = await execute(db, proposal)
    assert second["status"] == "executing"
    provider.update_release.set()
    assert (await first)["verified"]
    assert sum(method == "PUT" for method, _, _ in provider.writes) == 1


@pytest.mark.asyncio
async def test_media_rejects_image_id_from_another_product(h):
    db, provider = h
    await seed(db, provider)
    with pytest.raises(HTTPException) as error:
        await bridge.preview(db, OWNER, {"action": "media", "product_id": "123", "idempotency_key": "bad-media",
            "media": [{"id": "999", "url": "https://cdn.example/other.jpg", "is_main": True}]})
    assert error.value.detail["code"] == "product_mcp_image_not_owned_by_product"
    assert not provider.writes


@pytest.mark.asyncio
async def test_native_media_addition_and_metadata_are_read_back(h):
    db, provider = h
    await seed(db, provider)
    proposal = await bridge.preview(db, OWNER, {"action": "media", "product_id": "123", "idempotency_key": "media-1",
        "media": [{"url": "https://cdn.example/new.jpg", "alt": "New photo", "is_main": True},
                  {"id": "10", "url": "https://cdn.example/old.jpg", "alt": "Old photo", "is_main": False}]})
    assert not provider.writes
    result = await execute(db, proposal)
    assert result["verified"], result
    assert [row["id"] for row in provider.products["123"]["images"]] == [900, 10]
    assert await db[media.MEDIA_VERSIONS].count_documents({}) == 1
    writes = len(provider.writes)
    await execute(db, proposal)
    assert len(provider.writes) == writes

    cleanup = await bridge.preview(db, OWNER, {"action": "media", "product_id": "123", "idempotency_key": "media-1-cleanup",
        "media": [{"id": "10", "url": "https://cdn.example/old.jpg", "alt": "Old photo", "is_main": True}]})
    assert (await execute(db, cleanup))["verified"]
    assert [row["id"] for row in provider.products["123"]["images"]] == [10]
    assert [(method, path) for method, path, _ in provider.writes if method == "DELETE"] == [
        ("DELETE", "/products/images/900")]


def test_media_treats_null_salla_alt_as_empty_but_still_requires_nonempty_alt():
    raw = {"images": [{"id": 10, "alt": None, "main": True, "sort": 1}]}
    native = {"published_images": [{"id": "10"}]}
    image = {"id": "10", "alt": "", "is_main": True}
    assert not bridge._media_errors([image], raw, native)
    assert bridge._media_errors([{**image, "alt": "عنوان الصورة"}], raw, native) == ["images.metadata"]


@pytest.mark.asyncio
async def test_public_proposal_omits_tenant_identity_and_internal_snapshots(h):
    db, _ = h
    prepared = await bridge.preview(db, OWNER, hoodie())
    stored = await bridge.get_proposal(db, OWNER, prepared["proposal_id"])
    assert not {"_id", "user_id", "request", "native_fingerprint", "request_fingerprint"} & stored.keys()
    assert OWNER["id"] not in str(stored)


@pytest_asyncio.fixture
async def provider_h(monkeypatch):
    from tests.test_mezan_mcp_products_provider import FakeSalla
    from mezan_mcp import products_provider
    owner = {"id": "owner", "role": "owner"}
    db = AsyncMongoMockClient()["products_provider_proposal_test"]
    await db[PRODUCTS].insert_one({"user_id": "owner", "salla_product_id": "100", "mezan_product_id": "mpv2_100"})
    await db.salla_integrations.insert_one({"user_id": "owner", "status": "connected", "scope": "products.read_write specialoffers.read_write"})
    fake = FakeSalla()
    monkeypatch.setattr(products_provider, "call_salla", fake)
    return db, fake, owner


@pytest.mark.asyncio
async def test_provider_creation_identity_is_saved_before_readback_and_never_repeated(provider_h, monkeypatch):
    db, fake, owner = provider_h
    from mezan_mcp import products_provider
    proposal = await bridge.preview(db, owner, {"action": "provider", "idempotency_key": "option-create",
        "operation": {"kind": "option_create", "product_id": "100", "option": {"name": "Gift wrap", "values": [{"name": "No"}, {"name": "Yes"}]}}})
    async def transport(db_arg, owner_id, method, path, **kwargs):
        if path == "/products/options/400" and method == "GET":
            stored = await db[bridge.PROPOSALS].find_one({"proposal_id": proposal["proposal_id"]})
            assert stored["execution_result"]["provider_id"] == "400"
        return await fake(db_arg, owner_id, method, path, **kwargs)
    monkeypatch.setattr(products_provider, "call_salla", transport)
    result = await bridge.execute(db, owner, proposal["proposal_id"], proposal["confirmation_digest"])
    assert result["verified"] and result["provider_id"] == "400", result
    writes = len([c for c in fake.calls if c[0] != "GET"])
    await bridge.execute(db, owner, proposal["proposal_id"], proposal["confirmation_digest"])
    assert len([c for c in fake.calls if c[0] != "GET"]) == writes == 1


@pytest.mark.asyncio
async def test_provider_creation_unknown_without_id_never_searches_or_resubmits(provider_h, monkeypatch):
    db, fake, owner = provider_h
    from mezan_mcp import products_provider
    proposal = await bridge.preview(db, owner, {"action": "provider", "idempotency_key": "option-unknown",
        "operation": {"kind": "option_create", "product_id": "100", "option": {"name": "Gift wrap", "values": [{"name": "No"}, {"name": "Yes"}]}}})
    async def transport(db_arg, owner_id, method, path, **kwargs):
        result = await fake(db_arg, owner_id, method, path, **kwargs)
        if method == "POST":
            raise httpx.ReadTimeout("created but response lost")
        return result
    monkeypatch.setattr(products_provider, "call_salla", transport)
    result = await bridge.execute(db, owner, proposal["proposal_id"], proposal["confirmation_digest"])
    assert result["status"] == "unknown" and not result["verified"]
    calls = len(fake.calls)
    result = await bridge.reconcile(db, owner, proposal["proposal_id"])
    assert not result["verified"] and len(fake.calls) == calls
    await bridge.execute(db, owner, proposal["proposal_id"], proposal["confirmation_digest"])
    assert sum(c[0] == "POST" for c in fake.calls) == 1


@pytest.mark.asyncio
async def test_provider_stale_state_is_rejected_without_an_uncertain_write(provider_h):
    db, fake, owner = provider_h
    proposal = await bridge.preview(db, owner, {"action": "provider", "idempotency_key": "variant-stale",
        "operation": {"kind": "variant_update", "product_id": "100", "variant_id": "200", "changes": {"price": 299}}})
    fake.product["skus"][0]["weight"] = 0.8
    with pytest.raises(HTTPException) as error:
        await bridge.execute(db, owner, proposal["proposal_id"], proposal["confirmation_digest"])
    assert error.value.detail["code"] == "products_mcp_provider_state_changed"
    stored = await bridge.get_proposal(db, owner, proposal["proposal_id"])
    assert stored["status"] == "rejected" and not stored["provider_write_attempted"]
    assert await db[bridge.FENCES].count_documents({}) == 0
    assert all(c[0] == "GET" for c in fake.calls)


@pytest.mark.asyncio
async def test_provider_and_native_product_paths_share_one_execution_fence(provider_h):
    db, fake, owner = provider_h
    proposal = await bridge.preview(db, owner, {"action": "provider", "idempotency_key": "variant-fenced",
        "operation": {"kind": "variant_update", "product_id": "100", "variant_id": "200", "changes": {"price": 299}}})
    row = await db[bridge.PROPOSALS].find_one({"proposal_id": proposal["proposal_id"]})
    native_row = {"action": "update", "salla_product_id": "100"}
    assert bridge._fence_id(owner["id"], row) == bridge._fence_id(owner["id"], native_row)
    await db[bridge.FENCES].insert_one({"_id": bridge._fence_id(owner["id"], native_row), "user_id": owner["id"], "proposal_id": "foreign"})
    with pytest.raises(HTTPException) as error:
        await bridge.execute(db, owner, proposal["proposal_id"], proposal["confirmation_digest"])
    assert error.value.detail["code"] == "product_mcp_product_execution_busy"
    assert all(c[0] == "GET" for c in fake.calls)


@pytest.mark.asyncio
async def test_provider_variant_projection_preserves_other_variants_costs_and_stock(provider_h):
    db, fake, owner = provider_h
    await db[PRODUCTS].update_one({}, {"$set": {"base_cost": 77, "quantity": 21, "cost_price_from_salla": 99,
        "variants_count": 2, "variants": [{"id": "200", "sku": "OLD", "price": 279, "weight": 0.5,
             "cost_price_from_salla": 88, "quantity": 8, "selections": [{"value": "S"}]},
            {"id": "201", "sku": "SECOND", "price": 300, "quantity": 13}]}})
    before = await db[PRODUCTS].find_one({})
    proposal = await bridge.preview(db, owner, {"action": "provider", "idempotency_key": "variant-project",
        "operation": {"kind": "variant_update", "product_id": "100", "variant_id": "200", "changes": {"price": 299, "weight": 0.75}}})
    result = await bridge.execute(db, owner, proposal["proposal_id"], proposal["confirmation_digest"])
    assert result["verified"] and result["local_projection_updated"], result
    saved = await db[PRODUCTS].find_one({})
    assert saved["variants"][0]["price"] == 299 and saved["variants"][0]["weight"] == 0.75
    for field in ("base_cost", "quantity", "cost_price_from_salla", "variants_count"):
        assert saved[field] == before[field]
    for field in ("cost_price_from_salla", "quantity", "selections"):
        assert saved["variants"][0][field] == before["variants"][0][field]
    assert saved["variants"][1] == before["variants"][1]
    assert saved["mcp_product_projection"]["full_product_refresh"] is False


@pytest.mark.asyncio
async def test_option_projection_preserves_quantity_and_cost_fields(provider_h):
    db, fake, owner = provider_h
    await db[PRODUCTS].update_one({}, {"$set": {"base_cost": 30, "quantity": 8, "options": [{"id": "300", "name": "المقاس",
        "required": True, "type": "select", "private_cost_binding": "cost-1", "values": [
            {"id": "301", "name": "S", "quantity": 3, "unit_cost": 9}, {"id": "302", "name": "M", "quantity": 5, "unit_cost": 10}]}]}})
    proposal = await bridge.preview(db, owner, {"action": "provider", "idempotency_key": "option-project",
        "operation": {"kind": "option_update", "product_id": "100", "option_id": "300", "changes": {"name": "المقاسات"}}})
    result = await bridge.execute(db, owner, proposal["proposal_id"], proposal["confirmation_digest"])
    assert result["verified"] and result["local_projection_updated"], result
    saved = await db[PRODUCTS].find_one({})
    assert saved["options"][0]["name"] == "المقاسات"
    assert saved["options"][0]["private_cost_binding"] == "cost-1"
    assert saved["options"][0]["values"][0]["quantity"] == 3
    assert saved["options"][0]["values"][0]["unit_cost"] == 9
    assert saved["base_cost"] == 30 and saved["quantity"] == 8


@pytest.mark.asyncio
async def test_projection_failure_reconciles_local_only_without_another_provider_write(provider_h, monkeypatch):
    db, fake, owner = provider_h
    proposal = await bridge.preview(db, owner, {"action": "provider", "idempotency_key": "projection-retry",
        "operation": {"kind": "variant_update", "product_id": "100", "variant_id": "200", "changes": {"price": 299}}})
    original = bridge._project_provider_product
    async def unavailable(*args, **kwargs):
        raise RuntimeError("database projection temporarily unavailable")
    monkeypatch.setattr(bridge, "_project_provider_product", unavailable)
    result = await bridge.execute(db, owner, proposal["proposal_id"], proposal["confirmation_digest"])
    assert result["status"] == "local_projection_pending" and result["provider_verified"]
    assert not result["verified"] and result["local_projection_pending"]
    writes = len([c for c in fake.calls if c[0] != "GET"])
    monkeypatch.setattr(bridge, "_project_provider_product", original)
    result = await bridge.reconcile(db, owner, proposal["proposal_id"])
    assert result["verified"] and result["local_projection_updated"]
    assert len([c for c in fake.calls if c[0] != "GET"]) == writes == 1


@pytest.mark.asyncio
async def test_executing_reconciliation_observes_but_never_claims_or_unfences_active_work(provider_h):
    db, fake, owner = provider_h
    proposal = await bridge.preview(db, owner, {"action": "provider", "idempotency_key": "interrupted",
        "operation": {"kind": "variant_update", "product_id": "100", "variant_id": "200", "changes": {"price": 299}}})
    row = await db[bridge.PROPOSALS].find_one({"proposal_id": proposal["proposal_id"]})
    fake.product["skus"][0]["price"] = 299
    await db[bridge.PROPOSALS].update_one({"_id": row["_id"]}, {"$set": {"status": "executing", "provider_write_started": True}})
    await db[bridge.FENCES].insert_one({"_id": bridge._fence_id(owner["id"], row), "user_id": owner["id"], "proposal_id": row["proposal_id"]})
    result = await bridge.reconcile(db, owner, proposal["proposal_id"])
    assert result["status"] == "executing" and not result["verified"]
    assert result["last_observation"]["verified"] and result["manual_recovery_required"]
    assert await db[bridge.FENCES].count_documents({}) == 1
    assert all(c[0] == "GET" for c in fake.calls)


def test_provider_clear_fields_and_documented_main_image_readback():
    assert bridge._content_errors({"description": None, "short_description": None, "barcode": None},
        {"description": "", "promotion": {"sub_title": ""}, "gtin": ""}) == []
    assert bridge._content_errors({"brand": 123}, {"brand_id": 123}) == []
    assert bridge._media_errors([{"id": "10", "alt": "", "is_main": True}],
        {"images": [{"id": 10, "alt": "", "main": True, "sort": 1}]},
        {"published_images": [{"id": "10"}]}) == []


@pytest.mark.asyncio
async def test_browser_edit_between_bridge_check_and_native_approval_cannot_change_approved_price(h, monkeypatch):
    db, provider = h
    prepared = await bridge.preview(db, OWNER, hoodie())
    original_routes = bridge._routes
    def with_concurrent_edit(db_arg, actor, action):
        routes = original_routes(db_arg, actor, action)
        if action == "create":
            approve = routes["approve_draft"]
            async def raced_approve(draft_id, user, **kwargs):
                changed = hoodie(price=99)["product"]
                await routes["update_draft"](draft_id, creation.ProductCreationDraftRequest.model_validate(changed), user)
                return await approve(draft_id, user, **kwargs)
            routes["approve_draft"] = raced_approve
        return routes
    monkeypatch.setattr(bridge, "_routes", with_concurrent_edit)
    with pytest.raises(HTTPException) as error:
        await execute(db, prepared)
    assert error.value.detail["code"] == "product_creation_content_changed"
    assert not provider.writes and not provider.products
    assert (await bridge.get_proposal(db, OWNER, prepared["proposal_id"]))["status"] == "rejected"


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["approval", "publication"])
async def test_native_atomic_content_version_claim_rejects_same_status_content_race(h, boundary):
    db, provider = h
    prepared = await bridge.preview(db, OWNER, hoodie())

    class DraftCollection:
        def __init__(self, proxy):
            self.proxy = proxy
            self.base = db[creation.DRAFTS]
        def __getattr__(self, key):
            return getattr(self.base, key)
        async def find_one_and_update(self, query, update, **kwargs):
            state = update.get("$set", {}).get("status")
            target = "approved" if boundary == "approval" else "publishing"
            if state == target and not self.proxy.raced:
                self.proxy.raced = True
                routes = bridge._routes(self.proxy, OWNER, "create")
                await routes["update_draft"](prepared["draft_id"],
                    creation.ProductCreationDraftRequest.model_validate(hoodie(price=99)["product"]), OWNER)
                if boundary == "publication":
                    # The status is approved again, but now refers to revision
                    # 2. The revision-1 publisher must not claim that content.
                    await routes["approve_draft"](prepared["draft_id"], OWNER)
            return await self.base.find_one_and_update(query, update, **kwargs)

    class Database:
        raced = False
        def __getitem__(self, key):
            return DraftCollection(self) if key == creation.DRAFTS else db[key]
        def __getattr__(self, key):
            return getattr(db, key)

    proxy = Database()
    with pytest.raises(HTTPException):
        await execute(proxy, prepared)
    saved = await db[creation.DRAFTS].find_one({"id": prepared["draft_id"]})
    assert proxy.raced and saved["price"] == 99 and saved["content_revision"] == 2
    assert saved["status"] == ("draft" if boundary == "approval" else "approved")
    assert not provider.writes and not provider.products


@pytest.mark.asyncio
async def test_late_native_save_cannot_reopen_a_publishing_draft(h, monkeypatch):
    db, provider = h
    prepared = await bridge.preview(db, OWNER, hoodie())
    routes = bridge._routes(db, OWNER, "create")
    edit_ready, release_edit = asyncio.Event(), asyncio.Event()
    publish_claimed, release_publish = asyncio.Event(), asyncio.Event()
    original_unique = creation._validate_unique_sku
    async def delayed_validation(*args, **kwargs):
        await original_unique(*args, **kwargs)
        if kwargs.get("draft_id") == prepared["draft_id"]:
            edit_ready.set()
            await release_edit.wait()
    async def provider_after_claim(db_arg, owner, method, path, **kwargs):
        if method == "GET" and path.startswith("/products/sku/"):
            publish_claimed.set()
            await release_publish.wait()
        return await provider.call(db_arg, owner, method, path, **kwargs)
    monkeypatch.setattr(creation, "_validate_unique_sku", delayed_validation)
    monkeypatch.setattr(creation, "call_salla", provider_after_claim)
    edit = asyncio.create_task(routes["update_draft"](prepared["draft_id"],
        creation.ProductCreationDraftRequest.model_validate(hoodie(price=99)["product"]), OWNER))
    await asyncio.wait_for(edit_ready.wait(), 2)
    publish = asyncio.create_task(execute(db, prepared))
    await asyncio.wait_for(publish_claimed.wait(), 2)
    release_edit.set()
    try:
        with pytest.raises(HTTPException) as error:
            await edit
        assert error.value.detail["code"] == "product_creation_draft_not_editable"
        claimed = await db[creation.DRAFTS].find_one({"id": prepared["draft_id"]})
        assert claimed["status"] == "publishing" and claimed["price"] == 279 and claimed["content_revision"] == 1
    finally:
        release_publish.set()
    result = await publish
    assert result["verified"] and provider.products["700"]["price"] == 279


@pytest.mark.asyncio
async def test_creation_readback_uses_immutable_proposal_not_mutated_native_row(h):
    db, provider = h
    proposal = await bridge.preview(db, OWNER, hoodie())
    assert (await execute(db, proposal))["verified"]
    await db[creation.DRAFTS].update_one({"id": proposal["draft_id"]}, {"$set": {"price": 99}})
    provider.products["700"]["price"] = 99
    await db[bridge.PROPOSALS].update_one({"proposal_id": proposal["proposal_id"]}, {"$set": {"status": "unknown", "verified": False}})
    result = await bridge.reconcile(db, OWNER, proposal["proposal_id"])
    assert not result["verified"] and "product_price_mismatch" in result["verification"]["mismatched_fields"]


@pytest.mark.asyncio
async def test_legacy_native_approved_draft_can_publish_without_new_query_parameter(h):
    db, provider = h
    routes = bridge._routes(db, OWNER, "create")
    draft = (await routes["create_draft"](creation.ProductCreationDraftRequest.model_validate(hoodie()["product"]), OWNER))["draft"]
    await db[creation.DRAFTS].update_one({"id": draft["id"]}, {"$unset": {
        "content_revision": "", "content_fingerprint": ""}, "$set": {"status": "approved"}})
    result = await routes["publish_draft"](draft["id"], {"confirmation": creation.PUBLISH_CONFIRMATION}, OWNER)
    assert result["verified"] and provider.products["700"]["price"] == 279


@pytest.mark.asyncio
@pytest.mark.parametrize("regular", [None, ""], ids=["null", "empty"])
async def test_preview_regular_price_fallback_uses_native_snapshot_without_publishing(h, regular):
    db, provider = h
    await seed(db, provider)
    provider.products["123"].update(regular_price=regular, price={"amount": 279, "currency": "SAR"})
    await db[PRODUCTS].update_one({"user_id": OWNER["id"]}, {"$set": {"base_cost": 71, "quantity": 19}})
    saved_before = await db[PRODUCTS].find_one({"user_id": OWNER["id"]})
    remote_before = deepcopy(provider.products["123"])
    assert control._price_snapshot(remote_before)["price"] == 279
    proposal = await bridge.preview(db, OWNER, {
        "action": "update", "product_id": "123", "idempotency_key": "native-fallback-" + str(regular),
        "changes": {"sale_price": 239},
    })
    assert proposal["status"] == "ready" and proposal["provider_write_attempted"] is False
    assert proposal["planned"] == {"changes": {"sale_price": 239}}
    assert proposal["verified"] is False
    assert len(proposal["confirmation_digest"]) == 64
    assert await db[PRODUCTS].find_one({"user_id": OWNER["id"]}) == saved_before
    assert provider.products["123"] == remote_before and not provider.writes
    draft = await db[control.DRAFTS].find_one({"id": proposal["draft_id"], "user_id": OWNER["id"]})
    assert draft["status"] == "draft" and draft["changes"] == {"sale_price": 239}


@pytest.mark.asyncio
async def test_preview_regular_price_still_precedes_already_discounted_price(h):
    db, provider = h
    await seed(db, provider)
    provider.products["123"].update(regular_price={"amount": 279}, price={"amount": 249})
    proposal = await bridge.preview(db, OWNER, {
        "action": "update", "product_id": "123", "idempotency_key": "canonical-price-precedence",
        "changes": {"sale_price": 259},
    })
    assert proposal["status"] == "ready" and proposal["planned"] == {"changes": {"sale_price": 259}}
    assert not provider.writes


@pytest.mark.asyncio
@pytest.mark.parametrize("price,sale", [(None, 239), (279, 279)], ids=["unknown", "not-below"])
async def test_preview_regular_price_fallback_preserves_unknown_and_sale_boundary(h, price, sale):
    db, provider = h
    await seed(db, provider)
    provider.products["123"].update(regular_price=None, price=price)
    with pytest.raises(HTTPException) as error:
        await bridge.preview(db, OWNER, {
            "action": "update", "product_id": "123", "idempotency_key": "unqualified-sale-price",
            "changes": {"sale_price": sale},
        })
    assert error.value.detail["code"] == "product_mcp_sale_price_must_be_below_price"
    assert await db[control.DRAFTS].count_documents({"user_id": OWNER["id"]}) == 0
    assert not provider.writes


@pytest.mark.asyncio
async def test_preview_explicit_regular_price_keeps_precedence_over_unknown_remote(h):
    db, provider = h
    await seed(db, provider)
    provider.products["123"].update(regular_price=None, price=None)
    proposal = await bridge.preview(db, OWNER, {
        "action": "update", "product_id": "123", "idempotency_key": "explicit-price-kept",
        "changes": {"price": 279, "sale_price": 239},
    })
    assert proposal["status"] == "ready" and proposal["planned"] == {"changes": {"price": 279, "sale_price": 239}}
    assert not provider.writes


@pytest.mark.asyncio
@pytest.mark.parametrize("price,sale", [(True, 0.5), ({"amount": True}, 0.5), (float("nan"), 239), (float("inf"), 239)],
                         ids=["bool-price", "bool-amount", "nan", "infinity"])
async def test_preview_new_fallback_rejects_malformed_price_before_native_draft(h, price, sale):
    db, provider = h
    await seed(db, provider)
    provider.products["123"].update(regular_price=None, price=price)
    with pytest.raises(HTTPException) as error:
        await bridge.preview(db, OWNER, {
            "action": "update", "product_id": "123", "idempotency_key": "malformed-price-refusal",
            "changes": {"sale_price": sale},
        })
    assert error.value.detail["code"] == "product_mcp_sale_price_must_be_below_price"
    assert await db[control.DRAFTS].count_documents({"user_id": OWNER["id"]}) == 0
    assert not provider.writes


@pytest.mark.asyncio
async def test_native_price_fallback_through_existing_public_product_preview(h, monkeypatch):
    from contextlib import asynccontextmanager
    from jsonschema import Draft202012Validator
    from tests.test_mezan_mcp_products_gateway_writes import gateway
    db, provider = h
    await seed(db, provider)
    provider.products["123"].update(regular_price=None, price={"amount": 279, "currency": "SAR"})
    # Reuse the original authenticated ASGI fixture, including its normal
    # finally-close through the async context manager. No OAuth or HTTP socket.
    async with asynccontextmanager(gateway.__wrapped__)(h, monkeypatch) as (_, _, rpc, call):
        before = (await rpc("tools/list"))["result"]["tools"]
        schema = next(row["inputSchema"] for row in before if row["name"] == "mezan_product_preview")
        arguments = {"action": "update", "product_id": "123", "idempotency_key": "public-native-fallback",
                     "changes": {"sale_price": 239}}
        Draft202012Validator(schema).validate(arguments)
        result = await call("mezan_product_preview", arguments)
        assert result["isError"] is False, result
        proposal = result["structuredContent"]
        assert proposal["status"] == "ready" and proposal["planned"] == {"changes": {"sale_price": 239}}
        assert proposal["provider_write_attempted"] is False
        assert (await rpc("tools/list"))["result"]["tools"] == before
        assert not provider.writes


@pytest.mark.asyncio
async def test_new_price_fallback_rejects_nonserializable_snapshot_before_superseding_draft(h, monkeypatch, tmp_path):
    import json
    from contextlib import asynccontextmanager
    from pathlib import Path
    import sys
    from tests.test_mezan_mcp_products_gateway_writes import gateway
    db, provider = h
    await seed(db, provider)
    provider.products["123"].update(regular_price=None, price={"amount": 279, "value": float("nan")})
    await db[control.DRAFTS].insert_one({
        "id": "prior-approved-content", "user_id": OWNER["id"], "salla_product_id": "123",
        "status": "approved", "source": "human", "changes": {"name": "Existing reviewed content"},
        "created_at": bridge._now(), "updated_at": bridge._now(),
    })
    projection = {"_id": 0, "id": 1, "status": 1, "changes": 1}
    before = await db[control.DRAFTS].find({"user_id": OWNER["id"]}, projection).sort("id", 1).to_list(length=10)
    catalogue_before = await db[PRODUCTS].find_one({"user_id": OWNER["id"]})
    source_file = Path(bridge.__file__).resolve()
    prior_trace = sys.gettrace()
    events = []
    observer_capacity = False
    result = None
    def observe(frame, event, arg):
        nonlocal observer_capacity
        if Path(frame.f_code.co_filename).resolve() != source_file:
            return None
        if event == "exception" and frame.f_code.co_name in {"_json", "_hash", "preview"}:
            if len(events) == 16:
                observer_capacity = True
            else:
                message = str(arg[1])
                events.append({"function": frame.f_code.co_name, "line": frame.f_lineno,
                               "exception_type": arg[0].__name__, "message": message[:512],
                               "message_truncated": len(message) > 512})
        return observe
    try:
        sys.settrace(observe)
        async with asynccontextmanager(gateway.__wrapped__)(h, monkeypatch) as (_, _, _, call):
            result = await call("mezan_product_preview", {
                "action": "update", "product_id": "123", "idempotency_key": "snapshot-serializability-edge",
                "changes": {"sale_price": 239},
            })
    finally:
        sys.settrace(prior_trace)
        after = await db[control.DRAFTS].find({"user_id": OWNER["id"]}, projection).sort("id", 1).to_list(length=10)
        proposals = await db[bridge.PROPOSALS].find({"user_id": OWNER["id"]},
            {"_id": 0, "status": 1, "provider_write_started": 1, "error_code": 1}).to_list(length=10)
        witness = {"public_calls": 1, "returned_result": result, "before_drafts": before,
                   "after_drafts": after, "proposal_metadata": proposals,
                   "provider_mutations": len(provider.writes), "provider_read_calls": len(provider.calls),
                   "exception_events": events, "observer_capacity_reached": observer_capacity,
                   "observer_restored": sys.gettrace() is prior_trace,
                   "observer_scope": "Passive exception metadata from exact bridge source, current thread only; no locals or query/method replacement"}
        (tmp_path / "snapshot-edge-witness-private.json").write_text(json.dumps(witness, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    assert not observer_capacity and sys.gettrace() is prior_trace
    assert result["isError"] is True
    assert any(row["exception_type"] == "ValueError" and row["function"] == "_hash" for row in events)
    assert not provider.writes
    assert await db[PRODUCTS].find_one({"user_id": OWNER["id"]}) == catalogue_before
    assert after == before, "native_draft_changed_after_rejected_preview"
