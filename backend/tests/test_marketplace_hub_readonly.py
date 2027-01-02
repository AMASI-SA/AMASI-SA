"""Official-read control plane only: fake transport, isolated stores, no PII."""
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import sys

import httpx
import pytest
from fastapi import FastAPI
from mongomock_motor import AsyncMongoMockClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.contract import CHANNELS, ReviewConflict, identity
from marketplace_hub.impact import preview_impact
from marketplace_hub.providers.base import ProviderReadError, ReadPage
from marketplace_hub.readonly import AUTH_HOSTS, CONNECTIONS, HOSTS, ReadBroker, private_secret, secret_variable
from marketplace_hub.readonly_routes import make_readonly_router

pytestmark = pytest.mark.asyncio
OWNER = "synthetic-owner"
WINDOW = {"last_updated_after": "2026-12-29T08:00:00+03:00", "last_updated_before": "2026-12-29T09:00:00+03:00"}


@pytest.fixture
def db():
    return AsyncMongoMockClient()["synthetic_official_readonly_tests"]


def record(order="SYNTHETIC-OFFICIAL-ORDER"):
    return {"external_order_id": order, "package_id": "SYNTHETIC-PACKAGE", "status": "confirmed", "currency": "SAR",
            "occurred_at": "2026-12-29T08:30:00+03:00", "fulfillment": "merchant",
            "buyer": {"name": "synthetic-private-person", "email": "synthetic@example.invalid"},
            "lines": [{"external_line_id": "SYNTHETIC-LINE", "seller_sku": "SYNTHETIC-SKU", "quantity": 2,
                       "shipped_quantity": 0, "cancelled_quantity": 0, "returned_quantity": 0,
                       "unit_price": "10.00", "title": "synthetic-private-person", "options": [{"name": "personalization", "value": "synthetic-private-person"}]}]}


async def secret(*args):
    return {"api_key": "synthetic-only-key", "api_secret": "synthetic-only-secret"}


async def configure(broker, channel="amazon_sa"):
    return await broker.configure(OWNER, {"channel": channel, "seller_id": "12345", "secret_ref": "private-alias", **WINDOW})


async def approve_in_test(db, channel="amazon_sa"):
    # This is a fixture action in an isolated mock database, never a browser API.
    await db[CONNECTIONS].update_one({"_id": identity(OWNER, channel)}, {"$set": {"enabled": True}})


class FakeProvider:
    def __init__(self, read):
        self.read = read

    async def read_orders(self, *args, **kwargs):
        return await self.read(*args, **kwargs)


def fake_clients(seen):
    @asynccontextmanager
    async def factory(channel, request_hook, response_hook):
        async def handler(request):
            seen.append(str(request.url))
            return httpx.Response(200, json={})
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(base_url=HOSTS[channel], transport=transport,
                                    event_hooks={"request": [request_hook], "response": [response_hook]}) as client:
            if AUTH_HOSTS[channel] == HOSTS[channel]:
                yield client, client
            else:
                async with httpx.AsyncClient(base_url=AUTH_HOSTS[channel], transport=transport,
                                            event_hooks={"request": [request_hook], "response": [response_hook]}) as auth:
                    yield client, auth
    return factory


@pytest.mark.parametrize("channel", CHANNELS)
async def test_connection_configuration_stays_disabled_and_has_no_secret_values(db, channel):
    broker = ReadBroker(db, secret_resolver=secret, allow_network=lambda: False)
    result = await configure(broker, channel)
    assert result["status"] == "disabled" and result["enabled"] is False
    assert result["preview_available"] is False and result["connection_verified"] is False
    assert result["secret_configured"] is True
    saved = await db[CONNECTIONS].find_one({})
    assert "synthetic-only-secret" not in str(saved) and "synthetic-only-key" not in str(saved)
    assert set(await db.list_collection_names()) == {CONNECTIONS}


@pytest.mark.parametrize("channel", CHANNELS)
async def test_network_and_channel_gates_precede_client_creation_and_never_use_staging_fallback(db, channel):
    calls = []
    @asynccontextmanager
    async def forbidden(*args):
        calls.append(True)
        raise AssertionError("network client must not be created")
        yield
    broker = ReadBroker(db, secret_resolver=secret, allow_network=lambda: False, client_factory=forbidden)
    await configure(broker, channel)
    await approve_in_test(db, channel)
    with pytest.raises(ProviderReadError, match="disabled"):
        await broker.preview(OWNER, channel)
    assert calls == [] and (await db[CONNECTIONS].find_one({}))["preview"] is None
    broker.allowed = lambda: True
    await broker.stop(OWNER, channel)
    with pytest.raises(ProviderReadError, match="disabled"):
        await broker.preview(OWNER, channel)
    assert calls == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_sanitized_real_read_plane_is_separate_and_repeated_import_is_idempotent(db, channel):
    async def read(*args, **kwargs):
        return ReadPage([record()], complete=True, source_version="documented-synthetic-contract", country_evidence="response_confirmed")
    broker = ReadBroker(db, secret_resolver=secret, allow_network=lambda: True,
                        client_factory=fake_clients([]), provider_factory=lambda *args: FakeProvider(read))
    await configure(broker, channel)
    await approve_in_test(db, channel)
    first = await broker.preview(OWNER, channel)
    second = await broker.preview(OWNER, channel)
    assert first["duplicate_records"] == 0 and second["duplicate_records"] == 1
    assert "synthetic-private-person" not in str(second)
    assert second["records"][0]["lines"][0]["options"] is None
    assert second["impact_preview"]["settlement"]["known"] is False
    assert second["impact_preview"]["settlement"]["net_payout_estimate"] is None
    row = await db[CONNECTIONS].find_one({})
    assert len(row["seen"]) == 1 and len(row["preview"]["records"]) == 1
    assert set(await db.list_collection_names()) == {CONNECTIONS}


@pytest.mark.parametrize("channel", CHANNELS)
async def test_stop_during_provider_read_fences_publication_and_other_channels_continue(db, channel):
    async def read(*args, **kwargs):
        await broker.stop(OWNER, channel, expected_revision=0)
        return ReadPage([record()], complete=True)
    broker = ReadBroker(db, secret_resolver=secret, allow_network=lambda: True,
                        client_factory=fake_clients([]), provider_factory=lambda *args: FakeProvider(read))
    for item in CHANNELS:
        await configure(broker, item)
        await approve_in_test(db, item)
    with pytest.raises(ProviderReadError, match="disabled"):
        await broker.preview(OWNER, channel)
    stopped = await db[CONNECTIONS].find_one({"channel": channel})
    assert stopped["enabled"] is False and stopped["preview"] is None
    assert stopped.get("lease_id") is None
    assert all(row["enabled"] for row in await db[CONNECTIONS].find({"channel": {"$ne": channel}}).to_list(length=3))


async def test_hooks_refuse_unauthorized_operations_before_any_fake_transport_send(db):
    seen = []
    class Provider:
        def __init__(self, client): self.client = client
        async def read_orders(self, *args, **kwargs):
            await self.client.post("/unapproved-write")
            return ReadPage([record()])
    broker = ReadBroker(db, secret_resolver=secret, allow_network=lambda: True,
                        client_factory=fake_clients(seen), provider_factory=lambda c, client, auth: Provider(client))
    await configure(broker)
    await approve_in_test(db)
    with pytest.raises(ProviderReadError, match="contract_unproven"):
        await broker.preview(OWNER, "amazon_sa")
    assert seen == []


@pytest.mark.parametrize("retry_after", ["2", 2])
async def test_bounded_retry_handles_rate_limit_without_replaying_auth_or_permissions(db, retry_after):
    attempts, delays = [], []
    async def wait(delay): delays.append(delay)
    async def read(*args, **kwargs):
        attempts.append(True)
        if len(attempts) == 1:
            raise ProviderReadError("rate_limited", retryable=True, retry_after=retry_after)
        return ReadPage([record()], complete=True)
    broker = ReadBroker(db, secret_resolver=secret, allow_network=lambda: True, sleep=wait,
                        client_factory=fake_clients([]), provider_factory=lambda *args: FakeProvider(read))
    await configure(broker)
    await approve_in_test(db)
    assert (await broker.preview(OWNER, "amazon_sa"))["records"]
    assert len(attempts) == 2 and delays == [2]
    for code in ("authorization_expired", "permission_missing"):
        count = []
        async def failed(*args, **kwargs):
            count.append(True)
            raise ProviderReadError(code)
        broker.provider = lambda *args: FakeProvider(failed)
        with pytest.raises(ProviderReadError, match=code):
            await broker.preview(OWNER, "amazon_sa")
        assert len(count) == 1
        assert (await db[CONNECTIONS].find_one({}))["status"] == code


async def test_exclusive_read_lease_is_released_after_error_and_prevents_overlap(db):
    entered, release = asyncio.Event(), asyncio.Event()
    async def read(*args, **kwargs):
        entered.set()
        await release.wait()
        raise ProviderReadError("authorization_expired")
    broker = ReadBroker(db, secret_resolver=secret, allow_network=lambda: True,
                        client_factory=fake_clients([]), provider_factory=lambda *args: FakeProvider(read))
    await configure(broker)
    await approve_in_test(db)
    pending = asyncio.create_task(broker.preview(OWNER, "amazon_sa"))
    await entered.wait()
    with pytest.raises(ReviewConflict, match="in_progress"):
        await broker.preview(OWNER, "amazon_sa")
    release.set()
    with pytest.raises(ProviderReadError): await pending
    assert (await db[CONNECTIONS].find_one({})).get("lease_id") is None


async def test_secret_reference_is_owner_channel_bound_and_never_reads_arbitrary_environment(monkeypatch):
    monkeypatch.setenv(secret_variable(OWNER, "amazon_sa", "main"), '{"client_id":"synthetic-value"}')
    monkeypatch.setenv("UNRELATED_SECRET", "synthetic-private-unrelated")
    assert (await private_secret(OWNER, "amazon_sa", "main"))["client_id"] == "synthetic-value"
    for owner, channel, alias in (("synthetic-other", "amazon_sa", "main"), (OWNER, "noon_ksa", "main"), (OWNER, "amazon_sa", "UNRELATED_SECRET")):
        with pytest.raises(ProviderReadError, match="credentials_missing"):
            await private_secret(owner, channel, alias)


async def test_impact_calculator_uses_only_approved_context_without_business_effects():
    records = [record()]
    records[0]["lines"][0].update(variant_id=None, listing_id=None)
    context = {"approved": True, "component_bindings": [{"seller_sku": "SYNTHETIC-SKU", "variant_id": None, "listing_id": None,
               "options": deepcopy(records[0]["lines"][0]["options"]), "components": [{"component_sku": "SYNTHETIC-COMPONENT", "units": 2}]}],
               "shipping_quote": {"amount": "2.00", "currency": "SAR"},
               "settlement_policy": {"commission": "1.00", "tax": "0.50", "other_fees": "0.25", "product_cost": "5.00", "currency": "SAR"}}
    result = preview_impact(records, context)
    assert result["inventory"]["requirements"] == [{"component_sku": "SYNTHETIC-COMPONENT", "required_units": 4}]
    assert result["shipping"]["known"] is True
    assert result["settlement"]["net_payout_estimate"] == "16.25"
    assert result["settlement"]["net_profit_estimate"] == "11.25"
    assert result["operational_effect"] is False and result["settlement"]["journal_effect"] is False
    assert preview_impact(records, {**context, "approved": False})["settlement"]["known"] is False
    records[0]["lines"][0]["cancelled_quantity"] = None
    assert preview_impact(records, context)["inventory"]["known"] is False


@pytest.mark.parametrize("role", ["employee", "admin", "meta_reviewer", "store_driver"])
async def test_native_http_plane_does_not_inherit_staging_grants_or_owner_boolean(db, role):
    async def user(): return {"id": "synthetic-actor", "role": role, "is_owner": True}
    app = FastAPI()
    app.include_router(make_readonly_router(db, user), prefix="/api/marketplace-hub")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://synthetic.test") as client:
        assert (await client.get("/api/marketplace-hub/readonly/connections")).status_code == 403
    assert await db.list_collection_names() == []


async def test_native_http_configuration_rejects_secret_values_enablement_and_scope_fields(db):
    async def user(): return {"id": OWNER, "role": "owner"}
    app = FastAPI()
    app.include_router(make_readonly_router(db, user), prefix="/api/marketplace-hub")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://synthetic.test") as client:
        base = {"channel": "amazon_sa", "seller_id": "12345", "secret_ref": "main", **WINDOW}
        for field, value in (("credentials", {}), ("access_token", "synthetic-only-value"), ("enabled", True), ("owner_id", "synthetic-other")):
            assert (await client.post("/api/marketplace-hub/readonly/connections", json={**base, field: value})).status_code == 422
        result = await client.post("/api/marketplace-hub/readonly/connections", json=base)
        assert result.status_code == 200 and result.json()["enabled"] is False
        disabled = await client.post("/api/marketplace-hub/readonly/preview", json={"channel": "amazon_sa"})
        assert disabled.status_code == 403 and disabled.json()["detail"]["code"] == "disabled"
