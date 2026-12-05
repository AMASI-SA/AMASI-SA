"""Exercise pagination and optimistic arbitration against isolated MongoDB."""
import asyncio
import os
from uuid import uuid4

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.uri_parser import parse_uri
from pytest import mark, raises, fail
from pytest_asyncio import fixture

pytestmark = mark.asyncio

from operational_order_source_batches import COLLECTION, ensure_order_source_batch_indexes, scan_batch


@fixture
async def db():
    uri = os.environ.get("OPERATIONAL_TEST_MONGO_URI", "")
    if not uri.startswith("mongodb://127.0.0.1:"):
        fail("Set OPERATIONAL_TEST_MONGO_URI to an isolated loopback server")
    parsed = parse_uri(uri)
    if (len(parsed["nodelist"]) != 1 or parsed["nodelist"][0][0] != "127.0.0.1"
            or parsed["username"] is not None or parsed["database"] is not None):
        fail("Only the uncredentialed isolated fixture may be used")
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=2500)
    database = client["operational_order_batches_test_" + uuid4().hex]
    try:
        await client.admin.command("ping")
        await database.unified_orders.create_index([("user_id", 1), ("order_number", 1)], unique=True)
        await ensure_order_source_batch_indexes(database)
        yield database
    finally:
        await client.drop_database(database.name)
        client.close()


async def allowed():
    return None


def record(index, *, owner="owner", row_id=None):
    return {"_id": row_id if row_id is not None else ObjectId(f"{index:024x}"),
            "user_id": owner, "order_number": str(index),
            "raw_by_source": {"salla_direct": {"id": index, "reference_id": index}}}


async def scan(db, progress=None, *, verify=allowed, owner="owner"):
    return await scan_batch(db, owner, generation=progress["generation"] if progress else None,
                            step=progress["step"] if progress else 0, verify=verify)


async def test_large_owner_cohort_completes_and_preserves_financial_state(db):
    # Exceed the existing operational refresh's 20,000 row ceiling.
    await db.unified_orders.insert_many([record(i) for i in range(1, 20004)])
    await db.unified_orders.insert_one(record(90000, owner="neighbor"))
    saved = {"_id": "owner", "revision": 42, "opening": "100.00"}
    await db.operational_balance_states_v1.insert_one(saved)
    progress = await scan(db)
    assert progress["checked"] == 100
    assert progress["status"] == "pending"
    await db.unified_orders.insert_one(record(30000))
    while progress["status"] != "completed":
        progress = await scan(db, progress)
        assert progress["last_batch"]["checked"] <= 100
    assert progress["checked"] == 20003
    assert progress["counts"]["canonical"] == 20003
    assert progress["step"] == 201
    assert await db.operational_balance_states_v1.find_one() == saved
    assert await db.general_ledger.count_documents({}) == 0


async def test_retry_concurrent_call_and_scope_change_keep_exact_cursor(db):
    await db.unified_orders.insert_many([record(i) for i in range(1, 206)])
    old = await scan(db)
    recorded = await asyncio.gather(scan(db, old), scan(db, old))
    assert recorded[0] == recorded[1]
    assert recorded[0]["checked"] == 200
    assert await scan(db, old) == recorded[0]

    async def changed_scope():
        raise PermissionError("scope changed")

    with raises(PermissionError):
        await scan(db, recorded[0], verify=changed_scope)
    stored = await db[COLLECTION].find_one({"_id": "owner"})
    assert stored["checked"] == 200
    assert (await scan(db, recorded[0]))["checked"] == 205


async def test_mixed_bson_keys_and_unusable_evidence(db):
    await db.unified_orders.insert_many([record(i, row_id=f"legacy-{i:03}") for i in range(1, 101)])
    await db.unified_orders.insert_many([record(101), record(102), record(103)])
    await db.unified_orders.update_one({"_id": ObjectId(f"{101:024x}")},
        {"$unset": {"raw_by_source": ""}})
    await db.unified_orders.update_one({"_id": ObjectId(f"{102:024x}")},
        {"$set": {"raw_by_source.salla_direct.reference_id": "wrong"}})
    await db.unified_orders.update_one({"_id": ObjectId(f"{103:024x}")},
        {"$set": {"g47_salla_snapshot.requires_authoritative_refresh": True}})
    first = await scan(db)
    assert first["counts"]["canonical"] == 100
    second = await scan(db, first)
    assert second["status"] == "completed"
    assert second["counts"] == {"canonical": 100, "missing_source": 1,
                                "identity_mismatch": 1, "refresh_required": 1}
    assert await scan(db, second, owner="neighbor") == {"status": "idle", "generation": None, "step": 0}


async def test_manual_route_uses_owner_and_expected_tenant_scope(db):
    from fastapi import APIRouter, FastAPI, Header
    from httpx import ASGITransport, AsyncClient
    from operational_balance_automation_routes import attach_automation_routes
    from operational_balance_store import digest

    async def user(x_test_actor: str = Header(default="owner")):
        return {"id": x_test_actor, "role": "owner" if x_test_actor == "owner" else "staff"}

    async def scope(database, actor, permission):
        assert database is db and permission == "reports"
        return actor, "owner", "mezan2"

    app = FastAPI()
    router = APIRouter()
    attach_automation_routes(router, db, user, scope)
    app.include_router(router)
    await db.unified_orders.insert_one(record(1))
    url = "/order-source-verification"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(url, headers={"x-test-actor": "staff"})).status_code == 403
        state = await client.get(url)
        assert state.headers["Cache-Control"] == "no-store"
        assert state.json()["status"] == "idle"
        payload = {"generation": None, "step": 0, "expected_session_scope": digest(["other", "other"])}
        assert (await client.post(url, json=payload)).status_code == 403
        assert await db[COLLECTION].count_documents({}) == 0
        payload["expected_session_scope"] = state.json()["session_scope"]
        batch = await client.post(url, json=payload)
        assert batch.status_code == 200
        assert batch.json()["last_batch"]["checked"] == 1
        assert (await client.post(url, json=payload)).json() == batch.json()


async def test_conflicts_across_pages_and_numeric_string_forms(db):
    await db.unified_orders.insert_many([record(i) for i in range(1, 103)])
    # Different type, same order number, beyond the first page.
    await db.unified_orders.update_one({"_id": ObjectId(f"{101:024x}")},
        {"$set": {"order_number": 1, "raw_by_source.salla_direct.reference_id": 1}})
    # A native reference conflict across pages, even though references differ.
    await db.unified_orders.update_one({"_id": ObjectId(f"{102:024x}")},
        {"$set": {"raw_by_source.salla_direct.id": "2"}})
    await db.unified_orders.insert_one(record(4999, owner="neighbor"))
    await db.unified_orders.update_one({"_id": ObjectId(f"{4999:024x}")},
        {"$set": {"raw_by_source.salla_direct.id": 3}})
    first = await scan(db)
    assert first["counts"]["identity_mismatch"] == 2
    assert first["counts"]["canonical"] == 98
    second = await scan(db, first)
    assert second["status"] == "completed"
    assert second["counts"]["identity_mismatch"] == 4
    assert second["counts"]["canonical"] == 98
