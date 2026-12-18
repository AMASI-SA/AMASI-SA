"""Real disposable Mongo: denied epochs survive replicas and stale CAS cannot win."""
import asyncio
from copy import deepcopy
from hashlib import sha256
import os
from uuid import uuid4

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from salla_integration.order_transaction_read_policy import (
    BLOCK_FIELD, GRANT_ENV, authorize_order_transaction_read,
    binding_fingerprint, deny_order_transaction_grant,
)

URI = "mongodb://127.0.0.1:27018/?replicaSet=sallaRecoveryTest"
OWNER = "grant-fixture-owner"
BINDING = {"_id": "binding", "user_id": OWNER, "store_id": "12345",
           "merchant_binding_key": "12345", "scope": "orders.read_write transactions.read",
           "status": "connected", "token_revision": 3,
           "access_token_encrypted": "PRIVATE FIXTURE, NEVER REAL"}


@pytest.fixture
async def db(monkeypatch):
    assert os.environ.get("MZ2_TEST_MONGO_URI") == URI, "explicit disposable replica set required"
    client = AsyncIOMotorClient(URI, serverSelectionTimeoutMS=5000)
    await client.admin.command("ping")
    name = "salla_tx_grant_" + uuid4().hex
    database = client[name]
    try:
        await database.users.insert_one({"id": OWNER, "role": "owner", "is_active": True})
        await database.salla_integrations.insert_one(deepcopy(BINDING))
        monkeypatch.setenv(GRANT_ENV, "v1:" + binding_fingerprint(OWNER, BINDING) + ":" + "a" * 32)
        yield database
    finally:
        await client.drop_database(name)  # Only this fixture-created unique database.
        client.close()


async def authorized(db):
    return await authorize_order_transaction_read(db, OWNER, "/transactions", {"order_id": "98765"})


@pytest.mark.asyncio
async def test_real_denial_is_durable_and_only_changes_exact_integration_metadata(db):
    financial = {"_id": "saved-journal", "amount": "17.00", "status": "posted"}
    await db.general_ledger.insert_one(deepcopy(financial))
    context = await authorized(db)
    assert context is not None and "PRIVATE" not in repr(context)
    # A token refresh racing the denied GET is not a new permission proof.
    await db.salla_integrations.update_one({"_id": "binding"}, {"$inc": {"token_revision": 1}})
    assert await deny_order_transaction_grant(db, context)
    assert await authorized(db) is None
    await db.salla_integrations.update_one({"_id": "binding"}, {"$inc": {"token_revision": 1}})
    assert await authorized(db) is None  # Credential refresh cannot grant permission.
    binding = await db.salla_integrations.find_one({"_id": "binding"})
    assert binding[BLOCK_FIELD] == {"schema": 1, "grant_sha256": context.grant_sha256, "status_code": 403}
    del binding[BLOCK_FIELD]
    assert binding == {**BINDING, "token_revision": 5}
    assert await db.general_ledger.find_one({"_id": financial["_id"]}) == financial
    assert set(await db.list_collection_names()) == {"users", "salla_integrations", "general_ledger"}


@pytest.mark.asyncio
async def test_concurrent_responses_cannot_replace_a_newer_denial_epoch(db, monkeypatch):
    first, delayed = await asyncio.gather(authorized(db), authorized(db))
    assert await deny_order_transaction_grant(db, first)
    assert not await deny_order_transaction_grant(db, delayed)
    new_value = "v1:" + binding_fingerprint(OWNER, BINDING) + ":" + "b" * 32
    monkeypatch.setenv(GRANT_ENV, new_value)
    newer = await authorized(db)
    assert newer is not None and await deny_order_transaction_grant(db, newer)
    monkeypatch.setenv(GRANT_ENV, "v1:" + binding_fingerprint(OWNER, BINDING) + ":" + "a" * 32)
    assert not await deny_order_transaction_grant(db, delayed)
    saved = await db.salla_integrations.find_one({"_id": "binding"})
    assert saved[BLOCK_FIELD]["grant_sha256"] == sha256(new_value.encode()).hexdigest()


@pytest.mark.asyncio
async def test_changed_binding_or_owner_revocation_prevents_authorized_read(db):
    context = await authorized(db)
    await db.salla_integrations.update_one({"_id": "binding"}, {"$set": {"merchant_binding_key": "changed"}})
    assert await authorized(db) is None
    assert not await deny_order_transaction_grant(db, context)
    assert BLOCK_FIELD not in await db.salla_integrations.find_one({"_id": "binding"})
    await db.salla_integrations.replace_one({"_id": "binding"}, deepcopy(BINDING))
    await db.users.update_one({"id": OWNER}, {"$set": {"disabled": True}})
    assert await authorized(db) is None
