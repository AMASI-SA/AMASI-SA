"""Exercise actual decision inventory with current Product V2 observations."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

from mongomock_motor import AsyncMongoMockClient
import pytest

import dashboard_v2_routes
from product_v2_routes import PRODUCTS
from integrations_control_center import campaign_product_associations as links
from integrations_control_center import snapchat_campaign_profitability as profitability
from integrations_control_center import snapchat_campaign_result_source_routes as result_source
from integrations_control_center import snapchat_decision_metrics as metrics

CAPTURED = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
FRESH = CAPTURED - timedelta(minutes=5)
STALE = CAPTURED - timedelta(days=2)


@pytest.fixture
def empty_commercial_evidence(monkeypatch):
    # Exclude unrelated commerce/performance inputs; catalogue queries and the
    # entire inventory/freshness calculation below run through their real code.
    monkeypatch.setattr(dashboard_v2_routes, "_filtered_orders", AsyncMock(return_value=[]))
    monkeypatch.setattr(profitability, "_load_cost_context", AsyncMock(return_value={}))
    monkeypatch.setattr(result_source, "_campaign_identities", AsyncMock(return_value=[]))
    monkeypatch.setattr(links, "list_effective_campaign_products", AsyncMock(return_value=[]))


def product(**changes):
    return {"user_id": "owner", "salla_product_id": "1632717766", "mezan_product_id": "mpv2_1632717766",
        "sku": "100", "name": "سلسال وردة ولؤلؤة من أماسي", "status": "active", "product_type": "service",
        "quantity": None, "unlimited_quantity": True, "last_synced_at": FRESH,
        "details_synced_at": STALE, "variants": [{"id": "variant-metadata", "stock_quantity": None}],
        **changes}


async def capture(db, *, variant_id=None):
    return await metrics.capture_decision_baseline(db, "owner", account_id="account-test", campaign_id=None,
        product_ids=["1632717766"], product_refs=[{"product_id": "1632717766", "product_variant_id": variant_id}],
        captured_at=CAPTURED)


@pytest.mark.asyncio
@pytest.mark.parametrize("details_synced_at", [None, STALE])
async def test_explicit_parent_unlimited_uses_current_product_sync_without_selected_variant(
    empty_commercial_evidence, details_synced_at,
):
    db = AsyncMongoMockClient().test
    await db[PRODUCTS].insert_one(product(details_synced_at=details_synced_at))
    baseline = await capture(db)
    assert baseline["inventory_verification_status"] == "verified"
    assert baseline["inventory_delivery_blocked"] is False
    observed = baseline["inventory"][0]
    assert observed["unlimited_quantity"] is True
    assert observed["inventory_freshness_source"] == "last_synced_at"
    assert observed["inventory_synced_at"].replace(tzinfo=timezone.utc) == FRESH
    assert observed["freshness_status"] == "fresh"


@pytest.mark.asyncio
async def test_parent_unlimited_cannot_borrow_fresh_variant_timestamp(empty_commercial_evidence):
    db = AsyncMongoMockClient().test
    await db[PRODUCTS].insert_one(product(last_synced_at=STALE, details_synced_at=FRESH))
    baseline = await capture(db)
    assert baseline["inventory_verification_status"] == "incomplete"
    assert baseline["inventory_delivery_blocked"] is True
    assert baseline["inventory"][0]["inventory_freshness_source"] == "last_synced_at"


@pytest.mark.asyncio
@pytest.mark.parametrize("quantity", [0, None])
async def test_tracked_zero_or_unknown_stock_stays_blocked(empty_commercial_evidence, quantity):
    db = AsyncMongoMockClient().test
    await db[PRODUCTS].insert_one(product(quantity=quantity, unlimited_quantity=False, variants=[]))
    baseline = await capture(db)
    assert baseline["inventory_verification_status"] == "incomplete"
    assert baseline["inventory_delivery_blocked"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("details_synced_at,quantity", [(STALE, 5), (None, 5), (FRESH, 0), (FRESH, None)])
async def test_selected_variant_keeps_its_own_stock_and_freshness_fences(
    empty_commercial_evidence, details_synced_at, quantity,
):
    db = AsyncMongoMockClient().test
    await db[PRODUCTS].insert_one(product(details_synced_at=details_synced_at,
        variants=[{"id": "selected", "quantity": quantity, "unlimited_quantity": False}]))
    baseline = await capture(db, variant_id="selected")
    assert baseline["inventory_verification_status"] == "incomplete"
    assert baseline["inventory_delivery_blocked"] is True
    assert baseline["inventory"][0]["inventory_freshness_source"] == "details_synced_at"
    assert baseline["inventory"][0]["unlimited_quantity"] is False


@pytest.mark.asyncio
async def test_variant_derived_availability_still_requires_fresh_details(empty_commercial_evidence):
    db = AsyncMongoMockClient().test
    await db[PRODUCTS].insert_one(product(unlimited_quantity=False, variants=[
        {"id": "available", "quantity": 10, "unlimited_quantity": False}]))
    baseline = await capture(db)
    assert baseline["inventory_verification_status"] == "incomplete"
    assert baseline["inventory_delivery_blocked"] is True
    assert baseline["inventory"][0]["inventory_freshness_source"] == "details_synced_at"


@pytest.mark.asyncio
@pytest.mark.parametrize("salla_id", ["1632717766", 1632717766])
async def test_string_and_numeric_salla_identity_are_owner_scoped(empty_commercial_evidence, salla_id):
    db = AsyncMongoMockClient().test
    await db[PRODUCTS].insert_many([product(salla_product_id=salla_id),
        product(user_id="someone-else", unlimited_quantity=False, quantity=0)])
    baseline = await capture(db)
    assert baseline["inventory_verification_status"] == "verified"
    assert baseline["inventory_delivery_blocked"] is False
    assert baseline["missing_linked_product_ids"] == []
    assert len(baseline["inventory"]) == 1
    await db[PRODUCTS].delete_one({"user_id": "owner"})
    missing = await capture(db)
    assert missing["inventory_verification_status"] == "incomplete"
    assert missing["inventory_delivery_blocked"] is True
    assert missing["missing_linked_product_ids"] == ["1632717766"]
    assert missing["inventory"] == []


@pytest.mark.asyncio
async def test_tracked_positive_stock_keeps_verified_inventory(empty_commercial_evidence):
    db = AsyncMongoMockClient().test
    await db[PRODUCTS].insert_one(product(quantity=5, unlimited_quantity=False, variants=[]))
    before = deepcopy(await db[PRODUCTS].find_one({"user_id": "owner"}))
    baseline = await capture(db)
    assert baseline["inventory_verification_status"] == "verified"
    assert baseline["inventory_delivery_blocked"] is False
    assert await db[PRODUCTS].find_one({"user_id": "owner"}) == before
