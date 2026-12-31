"""Independent integration review: actual providers, MockTransport, no live I/O."""
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import httpx
import pytest
import pytest_asyncio
from mongomock_motor import AsyncMongoMockClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.contract import CHANNELS, identity
from marketplace_hub.impact import preview_impact
from marketplace_hub.providers.base import ProviderReadError
from marketplace_hub.readonly import AUTH_HOSTS, CONNECTIONS, HOSTS, ReadBroker

pytestmark = pytest.mark.asyncio
OWNER = "synthetic-independent-owner"
WINDOW = {"last_updated_after": "2026-12-29T12:00:00Z", "last_updated_before": "2026-12-29T13:00:00Z"}
FIXTURES = Path(__file__).parent / "fixtures" / "marketplace_hub"
SECRETS = {
    "amazon_sa": {"client_id": "synthetic-client-id", "client_secret": "synthetic-client-secret", "refresh_token": "synthetic-refresh-token"},
    "noon_ksa": {"session_cookie": "synthetic_session=synthetic-noon-private-session"},
    "trendyol_ksa": {"api_key": "synthetic-trendyol-key", "api_secret": "synthetic-trendyol-private-secret"},
}
TOKEN = {"access_token": "synthetic-amazon-private-access", "token_type": "bearer", "expires_in": 3600}


def payload(channel):
    if channel == "amazon_sa":
        row = json.loads((FIXTURES / "amazon/get_order_saudi_synthetic_derivative.json").read_text(encoding="utf-8"))["order"]
        row["lastUpdatedTime"] = "2026-12-29T12:30:00Z"
        row["buyer"] = {"buyerEmail": "synthetic-private@example.invalid"}
        row["recipient"] = {"addressLine1": "synthetic-private-address"}
        return {"orders": [row], "lastUpdatedBefore": WINDOW["last_updated_before"]}
    if channel == "noon_ksa":
        row = json.loads((FIXTURES / "noon/fbpi_order_schema.json").read_text(encoding="utf-8"))["response"]
        row["order_created_at"] = "2026-12-29T12:30:00Z"
        row["buyer"] = {"name": "synthetic-private-person"}
        return {"orders": [row], "next_token": ""}
    data = json.loads((FIXTURES / "trendyol/order_v2_non_sa.json").read_text(encoding="utf-8"))["response"]
    row = data["content"][0]
    # Constructed SA qualification data; public RO/TRY fixture is not relabelled
    # in provenance and is separately retained as a rejection fixture.
    row["orderCountryCode"] = "SA"
    row["currencyCode"] = "SAR"
    row["lines"][0]["currencyCode"] = "SAR"
    row["lastModifiedDate"] = int(datetime(2026, 12, 29, 12, 30, tzinfo=timezone.utc).timestamp() * 1000)
    row["shipmentAddress"] = {"phone": "synthetic-private-phone"}
    return data


class Harness:
    def __init__(self):
        self.database = AsyncMongoMockClient()["synthetic_independent_provider_review"]
        self.network = True
        self.factory_calls = []
        self.requests = []
        self.status = {channel: 200 for channel in CHANNELS}
        self.before_yield = None
        self.on_read = None
        self.replies = {channel: [] for channel in CHANNELS}
        self.delays = []
        self.broker = ReadBroker(self.database, secret_resolver=self.secret, allow_network=lambda: self.network,
                                 client_factory=self.clients, sleep=self.sleep)

    async def secret(self, owner_id, channel, alias):
        assert owner_id == OWNER and alias == "synthetic-qualified-alias"
        return deepcopy(SECRETS[channel])

    async def sleep(self, delay):
        self.delays.append(delay)

    async def setup(self):
        await self.broker.initialize()
        for channel in CHANNELS:
            await self.broker.configure(OWNER, {"channel": channel, "seller_id": "99999999",
                "secret_ref": "synthetic-qualified-alias", "merchant_code": "STR-SYNTHETIC",
                "warehouse_code": "SYN-WAREHOUSE-SA", **WINDOW})
            # Only this isolated test database receives an explicit approval row.
            await self.database[CONNECTIONS].update_one({"_id": identity(OWNER, channel)}, {"$set": {"enabled": True}})

    @asynccontextmanager
    async def clients(self, channel, request_hook, response_hook):
        self.factory_calls.append(channel)

        async def handler(request):
            self.requests.append((channel, request.method, request.url.host, request.url.path))
            if request.url.host == "api.amazon.com":
                return httpx.Response(200, json=TOKEN)
            if self.on_read is not None:
                await self.on_read(channel)
            if self.replies[channel]:
                return self.replies[channel].pop(0)
            return httpx.Response(self.status[channel], json=payload(channel) if self.status[channel] == 200 else {"message": "synthetic-private-provider-detail"})

        hooks = {"request": [request_hook], "response": [response_hook]}
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(base_url=HOSTS[channel], transport=transport, event_hooks=hooks) as client:
            if self.before_yield is not None:
                await self.before_yield(channel)
            if AUTH_HOSTS[channel] == HOSTS[channel]:
                yield client, client
            else:
                async with httpx.AsyncClient(base_url=AUTH_HOSTS[channel], transport=transport, event_hooks=hooks) as auth:
                    yield client, auth

    async def preview(self, channel):
        return await self.broker.preview(OWNER, channel, limit=50 if channel == "noon_ksa" else 1)


@pytest_asyncio.fixture
async def harness():
    value = Harness()
    await value.setup()
    return value


@pytest.mark.parametrize("channel", CHANNELS)
async def test_global_and_persisted_channel_stop_precede_default_provider_creation(harness, channel):
    harness.network = False
    with pytest.raises(ProviderReadError, match="disabled"):
        await harness.preview(channel)
    assert harness.factory_calls == [] and harness.requests == []
    harness.network = True
    await harness.broker.stop(OWNER, channel)
    with pytest.raises(ProviderReadError, match="disabled"):
        await harness.preview(channel)
    assert harness.factory_calls == [] and harness.requests == []


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("stop_kind", ["global", "channel"])
async def test_stop_after_factory_creation_prevents_every_actual_http_operation(harness, channel, stop_kind):
    async def stop(_):
        if stop_kind == "global":
            harness.network = False
        else:
            await harness.broker.stop(OWNER, channel)
    harness.before_yield = stop
    with pytest.raises(ProviderReadError, match="disabled"):
        await harness.preview(channel)
    assert harness.requests == []
    row = await harness.database[CONNECTIONS].find_one({"channel": channel})
    assert row["preview"] is None and "lease_id" not in row


@pytest.mark.parametrize("channel", CHANNELS)
async def test_actual_response_hook_stop_discards_body_and_prevents_preview_publication(harness, channel):
    async def stop(_):
        await harness.broker.stop(OWNER, channel)
    harness.on_read = stop
    with pytest.raises(ProviderReadError, match="disabled"):
        await harness.preview(channel)
    row = await harness.database[CONNECTIONS].find_one({"channel": channel})
    assert row["enabled"] is False and row["preview"] is None
    assert row.get("last_read_generation") is None and "lease_id" not in row
    assert all(item["enabled"] for item in await harness.database[CONNECTIONS].find({"channel": {"$ne": channel}}).to_list(length=3))


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("stop_kind", ["global", "channel"])
async def test_stop_after_actual_provider_parse_and_before_final_cas_prevents_publication(harness, channel, stop_kind):
    async def stop_before_effects(owner, current_channel, records):
        assert owner == OWNER and current_channel == channel and records
        if stop_kind == "global":
            harness.network = False
        else:
            await harness.broker.stop(OWNER, channel)
        return None
    harness.broker.impact_resolver = stop_before_effects
    with pytest.raises(ProviderReadError, match="disabled"):
        await harness.preview(channel)
    row = await harness.database[CONNECTIONS].find_one({"channel": channel})
    assert row["preview"] is None and row.get("last_read_generation") is None
    assert "lease_id" not in row


async def test_actual_amazon_int_retry_metadata_is_normalized_and_one_order_is_recorded(harness):
    harness.replies["amazon_sa"] = [httpx.Response(429, json={}, headers={"Retry-After": "7"}), httpx.Response(200, json=payload("amazon_sa"))]
    result = await harness.preview("amazon_sa")
    assert len(result["records"]) == 1 and result["duplicate_records"] == 0
    assert harness.delays == [7]
    assert len([item for item in harness.requests if item[2] == "api.amazon.com"]) == 2
    assert len([item for item in harness.requests if item[2] == "sellingpartnerapi-eu.amazon.com"]) == 2
    row = await harness.database[CONNECTIONS].find_one({"channel": "amazon_sa"})
    assert len(row["seen"]) == 1


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("status,code", [(401, "authorization_expired"), (403, "permission_missing")])
async def test_latest_auth_failure_invalidates_current_connection_proof_but_preserves_secret_presence(harness, channel, status, code):
    await harness.preview(channel)
    before = await harness.broker.connection(OWNER, channel)
    assert before["connection_verified"] is True and before["secret_configured"] is True
    harness.status[channel] = status
    with pytest.raises(ProviderReadError, match=code):
        await harness.preview(channel)
    after = await harness.broker.connection(OWNER, channel)
    assert after["status"] == code
    assert after["secret_configured"] is True
    assert after["connection_verified"] is False


@pytest.mark.parametrize("channel", CHANNELS)
async def test_actual_three_provider_broker_output_and_storage_omit_private_values(harness, channel):
    result = await harness.preview(channel)
    serialized = json.dumps(result, default=str)
    row = await harness.database[CONNECTIONS].find_one({"channel": channel})
    stored = json.dumps(row, default=str)
    for secret in (*SECRETS[channel].values(), TOKEN["access_token"], "synthetic-private"):
        assert secret not in serialized and secret not in stored
    assert result["records"][0]["lines"][0]["options"] is None
    assert result["impact_preview"]["operational_effect"] is False
    assert set(await harness.database.list_collection_names()) == {CONNECTIONS}


def settled_record(*, status="cancelled", cancelled=2, returned=0, shipped=0):
    return {"external_order_id": "SYN-IMPACT-ORDER", "package_id": None, "status": status,
            "currency": "SAR", "occurred_at": "2026-12-29T12:30:00Z", "fulfillment": "merchant",
            "lines": [{"external_line_id": "SYN-IMPACT-LINE", "seller_sku": "SYN-IMPACT-SKU", "quantity": 2,
                       "shipped_quantity": shipped, "cancelled_quantity": cancelled, "returned_quantity": returned,
                       "unit_price": "100.00", "options": None}]}


@pytest.mark.parametrize("record", [
    settled_record(),
    settled_record(status="returned", cancelled=0, shipped=2, returned=2),
    settled_record(status="unknown", cancelled=None, shipped=None, returned=None),
])
async def test_settlement_does_not_claim_a_known_payout_without_lifecycle_qualification(record):
    context = {"approved": True, "shipping_quote": {"amount": "10.00", "currency": "SAR"},
               "settlement_policy": {"commission": "5.00", "tax": "3.00", "other_fees": "2.00", "product_cost": "20.00", "currency": "SAR"}}
    result = preview_impact([record], context)
    assert result["settlement"]["known"] is False
    assert result["settlement"]["net_payout_estimate"] is None
    assert result["settlement"]["net_profit_estimate"] is None
