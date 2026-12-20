"""Receive persisted provider events with either supported Mongo datetime codec."""
from datetime import datetime, timedelta, timezone
import os
import uuid

from cryptography.fernet import Fernet
from mongomock_motor import AsyncMongoMockClient
from motor.motor_asyncio import AsyncIOMotorClient
import pytest

import customer_identity
from customer_intelligence.channel_gateway import (
    ChannelGateway, NormalizedInboundMessage, TrustedChannelContext,
)
from customer_intelligence.foundation import (
    CHANNELS_COLLECTION, CONVERSATIONS_COLLECTION, ChannelRecord,
)

NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)


@pytest.fixture
def pii_key(monkeypatch):
    monkeypatch.setenv("MEZAN_CUSTOMER_PII_ENC_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("MEZAN_CUSTOMER_PII_ENC_KEY_OLD", raising=False)
    monkeypatch.delenv("MEZAN_CUSTOMER_IDENTITY_HMAC_KEY", raising=False)
    monkeypatch.setattr(customer_identity, "_fernet", None)
    yield
    customer_identity._fernet = None


@pytest.fixture(params=[("mock", False), ("mock", True), ("mongo", False), ("mongo", True)],
                ids=["mock-naive", "mock-aware", "mongo-naive", "mongo-aware"])
async def utc_db(request, pii_key):
    engine, aware = request.param
    if engine == "mongo":
        uri = os.environ.get("WHATSAPP_OUTREACH_TEST_MONGO_URI", "")
        if not uri:
            pytest.skip("WHATSAPP_OUTREACH_TEST_MONGO_URI required; no production fallback")
        assert uri.startswith("mongodb://127.0.0.1:")
        client = AsyncIOMotorClient(uri, tz_aware=aware, serverSelectionTimeoutMS=3000)
        await client.admin.command("ping")
    else:
        client = AsyncMongoMockClient(tz_aware=aware)
    name = "whatsapp_gateway_utc_test_" + uuid.uuid4().hex
    try:
        yield client[name], aware
    finally:
        assert name.startswith("whatsapp_gateway_utc_test_")
        await client.drop_database(name)
        client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["whatsapp", "instagram"])
@pytest.mark.parametrize("hours", [-1, 0, 1], ids=["older", "same-instant", "newer"])
@pytest.mark.parametrize("incoming_naive", [False, True], ids=["provider-offset", "legacy-naive"])
async def test_persisted_conversation_keeps_utc_order_and_receive_only(utc_db, provider, hours, incoming_naive):
    db, aware = utc_db
    context = TrustedChannelContext(user_id="synthetic-owner", merchant_id="synthetic-merchant",
                                    channel_id="synthetic-channel", provider=provider)
    await db[CHANNELS_COLLECTION].insert_one(ChannelRecord(
        **context.model_dump(), external_account_key="hmac:synthetic-account",
        status="connected", ingress_enabled=True, created_at=NOW, updated_at=NOW,
    ).model_dump())

    def message(identifier, occurred_at):
        return NormalizedInboundMessage(
            provider=provider, external_conversation_id="synthetic-conversation",
            external_message_id=identifier, external_customer_id="synthetic-customer",
            customer_mobile="+966500000000", content_type="text",
            content_payload={"text": "synthetic receive-only event"},
            occurred_at=occurred_at, source_event="messages",
        )

    gateway = ChannelGateway(db)
    first = await gateway.ingest_inbound(context=context, message=message("first", NOW))
    scope = {"conversation_id": first.conversation_id, "user_id": context.user_id}
    await db[CONVERSATIONS_COLLECTION].update_one(scope, {"$set": {"status": "resolved"}})
    stored = await db[CONVERSATIONS_COLLECTION].find_one(scope)
    assert (stored["last_message_at"].tzinfo is not None) is aware

    event_time = NOW + timedelta(hours=hours)
    incoming = (event_time.replace(tzinfo=None) if incoming_naive
                else event_time.astimezone(timezone(timedelta(hours=3))))
    result = await gateway.ingest_inbound(context=context, message=message("second", incoming))
    assert result.accepted and not result.duplicate
    assert result.conversation_id == first.conversation_id
    assert result.message_send_allowed is False
    assert result.ai_execution_allowed is False
    assert result.commerce_mutation_allowed is False
    stored = await db[CONVERSATIONS_COLLECTION].find_one(scope)
    assert stored["status"] == ("open" if hours > 0 else "resolved")
    # Mongo BSON dates represent UTC, independently of the Python decode codec.
    actual = stored["last_message_at"].replace(tzinfo=timezone.utc)
    assert actual == (event_time if hours > 0 else NOW)
