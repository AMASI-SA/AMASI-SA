"""Operable provider/auth code is tested only with injected MockTransport."""
from copy import deepcopy
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
import jwt
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.providers.base import ProviderReadError
from marketplace_hub.providers.noon import NoonReadProvider
from marketplace_hub.providers.trendyol import TrendyolReadProvider
from marketplace_hub.contract import identity
from marketplace_hub.readonly import CONNECTIONS, HOSTS, ReadBroker
from mongomock_motor import AsyncMongoMockClient

pytestmark = pytest.mark.asyncio
FIXTURES = Path(__file__).parent / "fixtures" / "marketplace_hub"
WINDOW = {"last_updated_after": "2026-12-30T12:00:00+03:00", "last_updated_before": "2026-12-30T13:00:00+03:00"}
NOON_CONFIG = {"seller_id": "SYN-NOON-SELLER", "country": "SA", "fulfillment_model": "FBPI", "warehouse_code": "SYN-WAREHOUSE-SA", "merchant_code": "STR-SYNTHETIC", **WINDOW}
TRENDYOL_CONFIG = {"seller_id": "99999999", "country": "SA", **WINDOW}
NOON_SESSION = {"session_cookie": "synthetic_session=synthetic-private-cookie"}
TRENDYOL_CREDENTIALS = {"api_key": "synthetic-api-key", "api_secret": "synthetic-api-secret"}


def source(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))["response"]


def noon_page(*, count=1, token=""):
    order = source("noon/fbpi_order_schema.json")
    order["order_created_at"] = "2026-12-30T09:30:00Z"
    orders = []
    for index in range(count):
        row = deepcopy(order)
        row["fbpi_order_nr"] += f"-{index}"
        orders.append(row)
    return {"orders": orders, "next_token": token}


def trendyol_page(*, total=1, page=0, size=1, count=1):
    # SA/SAR values below are constructed qualification inputs, not a claim that
    # the public RO/TRY example was a native Saudi seller response.
    row = source("trendyol/order_v2_non_sa.json")["content"][0]
    row["orderCountryCode"] = "SA"
    row["currencyCode"] = "SAR"
    row["lines"][0]["currencyCode"] = "SAR"
    rows = []
    for index in range(count):
        item = deepcopy(row)
        item["shipmentPackageId"] += page * size + index
        rows.append(item)
    return {"content": rows, "totalElements": total, "totalPages": (total + size - 1) // size,
            "page": page, "size": size}


class Replies:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []
        self.transport = httpx.MockTransport(self.handle)

    def handle(self, request):
        self.requests.append(request)
        assert self.responses, "unexpected extra provider request"
        value = self.responses.pop(0)
        if isinstance(value, BaseException):
            raise value
        return value if isinstance(value, httpx.Response) else httpx.Response(200, json=value)


@pytest.fixture(scope="session")
def service_key():
    # Ephemeral standard test key, kept only in memory and never checked in.
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    return key, pem


def assert_public_record(record):
    assert set(record) == {"external_order_id", "package_id", "status", "currency", "occurred_at", "fulfillment", "lines"}
    assert datetime.fromisoformat(record["occurred_at"]).utcoffset() is not None
    for line in record["lines"]:
        assert set(line) == {"external_line_id", "seller_sku", "quantity", "shipped_quantity", "cancelled_quantity", "returned_quantity", "unit_price", "options"}


async def test_noon_service_account_uses_exact_documented_jwt_and_scoped_response_cookie(service_key):
    key, pem = service_key
    replies = Replies(httpx.Response(200, headers={"set-cookie": "synthetic_session=synthetic-auth-cookie; Path=/; Secure; HttpOnly"}), noon_page())
    observed = []

    async def before(request):
        observed.append(("before", request.url.path))

    async def after(response):
        observed.append(("after", response.request.url.path))

    async with httpx.AsyncClient(transport=replies.transport, event_hooks={"request": [before], "response": [after]}) as client:
        result = await NoonReadProvider(client, auth_client=client).read_orders(NOON_CONFIG, {"key_id": "synthetic-key-id", "private_key": pem, "project_code": "SYN-PRJ"}, limit=50)
    assert len(result.records) == 1 and result.complete is None
    first, second = replies.requests
    assert (first.method, first.url.host, first.url.path) == ("POST", "noon-api-gateway.noon.partners", "/identity/public/v1/api/login")
    body = json.loads(first.content)
    claims = jwt.decode(body["token"], key.public_key(), algorithms=["RS256"], options={"verify_iat": False})
    assert set(claims) == {"sub", "iat", "jti"}
    assert claims["sub"] == "synthetic-key-id" and type(claims["iat"]) is int
    assert abs(datetime.now(timezone.utc).timestamp() - claims["iat"]) < 10
    assert body["default_project_code"] == "SYN-PRJ"
    assert pem not in first.content.decode()
    assert second.headers["cookie"] == "synthetic_session=synthetic-auth-cookie"
    assert observed == [("before", first.url.path), ("after", first.url.path), ("before", second.url.path), ("after", second.url.path)]


async def test_noon_preprovisioned_session_read_is_pii_free_and_unknown_fields_remain_unknown():
    payload = noon_page()
    payload["orders"][0].update(customer_name="SYNTHETIC-PRIVATE-NAME", customer_address={"phone": "synthetic-private-phone"})
    replies = Replies(payload)
    async with httpx.AsyncClient(transport=replies.transport, headers={"Authorization": "synthetic-foreign-default"}, cookies={"foreign_session": "synthetic-foreign"}) as client:
        result = await NoonReadProvider(client).read_orders(NOON_CONFIG, NOON_SESSION, limit=50)
    record = result.records[0]
    assert_public_record(record)
    assert record["fulfillment"] == "merchant" and record["status"] is None
    assert record["lines"][0]["quantity"] is None and record["lines"][0]["unit_price"] is None
    assert record["lines"][0]["options"] is None
    assert result.complete is None and result.next_cursor is None
    assert "PRIVATE-NAME" not in json.dumps(result.records)
    request = replies.requests[0]
    assert (request.method, request.url.path) == ("POST", "/fbpi/v1/fbpi-orders/list")
    assert request.headers["cookie"] == NOON_SESSION["session_cookie"]
    assert "foreign" not in request.headers["cookie"] and not request.headers.get("authorization")
    assert json.loads(request.content) == {"warehouse_code": "SYN-WAREHOUSE-SA", "created_after": "2026-12-30T09:00:00Z", "created_before": "2026-12-30T10:00:00Z"}


async def test_noon_cursors_are_preserved_but_empty_tokens_never_claim_complete_history():
    replies = Replies(noon_page(token="opaque+/cursor="), noon_page(count=0))
    async with httpx.AsyncClient(transport=replies.transport) as client:
        provider = NoonReadProvider(client)
        first = await provider.read_orders(NOON_CONFIG, NOON_SESSION, limit=50)
        second = await provider.read_orders(NOON_CONFIG, NOON_SESSION, cursor=first.next_cursor, limit=50)
    assert first.next_cursor == "opaque+/cursor="
    assert second.records == [] and second.complete is None
    assert replies.requests[1].url.params["next_token"] == "opaque+/cursor="
    assert json.loads(replies.requests[0].content) == json.loads(replies.requests[1].content)


@pytest.mark.parametrize("provider,config,credentials", [
    (NoonReadProvider, NOON_CONFIG, {}),
    (NoonReadProvider, NOON_CONFIG, {"key_id": "synthetic-only-key"}),
    (NoonReadProvider, NOON_CONFIG, {"session_cookie": "bad\r\ncookie"}),
    (TrendyolReadProvider, TRENDYOL_CONFIG, {}),
    (TrendyolReadProvider, TRENDYOL_CONFIG, {"api_key": "synthetic-only-key"}),
])
async def test_missing_or_invalid_credentials_make_no_http_request(provider, config, credentials):
    replies = Replies()
    async with httpx.AsyncClient(transport=replies.transport) as client:
        with pytest.raises(ProviderReadError, match="credentials_missing"):
            await provider(client).read_orders(config, credentials)
    assert replies.requests == []


async def test_expired_noon_preprovisioned_session_does_not_fallback_to_other_credentials(service_key):
    _, pem = service_key
    replies = Replies()
    credentials = {**NOON_SESSION, "session_expires_at": "2026-01-01T00:00:00Z", "key_id": "synthetic-key", "private_key": pem, "project_code": "SYN-PRJ"}
    async with httpx.AsyncClient(transport=replies.transport) as client:
        with pytest.raises(ProviderReadError, match="authorization_expired"):
            await NoonReadProvider(client).read_orders(NOON_CONFIG, credentials)
    assert replies.requests == []


@pytest.mark.parametrize("provider,config,credentials,change", [
    (NoonReadProvider, NOON_CONFIG, NOON_SESSION, {"enabled": False}),
    (TrendyolReadProvider, TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS, {"enabled": False}),
    (NoonReadProvider, NOON_CONFIG, NOON_SESSION, {"fulfillment_model": "FBN"}),
    (NoonReadProvider, NOON_CONFIG, NOON_SESSION, {"country": "AE"}),
    (TrendyolReadProvider, TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS, {"country": "TR"}),
    (TrendyolReadProvider, TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS, {"order_version": "v1"}),
    (TrendyolReadProvider, TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS, {"seller_id": "not/numeric"}),
    (NoonReadProvider, NOON_CONFIG, NOON_SESSION, {"last_updated_after": None}),
    (TrendyolReadProvider, TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS, {"last_updated_before": "2026-12-30T10:00:00"}),
])
async def test_disabled_unqualified_and_unbounded_configurations_never_request(provider, config, credentials, change):
    replies = Replies()
    async with httpx.AsyncClient(transport=replies.transport) as client:
        with pytest.raises(ProviderReadError):
            await provider(client).read_orders({**config, **change}, credentials)
    assert replies.requests == []


@pytest.mark.parametrize("provider,config,credentials", [(NoonReadProvider, NOON_CONFIG, NOON_SESSION), (TrendyolReadProvider, TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS)])
@pytest.mark.parametrize("status,code,retryable", [(401, "authorization_expired", False), (403, "permission_missing", False), (429, "rate_limited", True), (500, "provider_unavailable", True), (503, "provider_unavailable", True), (302, "invalid_response", False)])
async def test_read_failures_are_fixed_codes_no_fallback_no_internal_retry(provider, config, credentials, status, code, retryable):
    replies = Replies(httpx.Response(status, json={"private": "synthetic-private-provider-error"}, headers={"Retry-After": "7", "Location": "https://example.invalid/"}))
    async with httpx.AsyncClient(transport=replies.transport) as client:
        with pytest.raises(ProviderReadError) as error:
            await provider(client).read_orders(config, credentials)
    assert error.value.code == code and error.value.retryable is retryable
    assert error.value.retry_after == ("7" if retryable else None)
    assert "private" not in str(error.value) and len(replies.requests) == 1


async def test_trendyol_basic_auth_sa_header_and_current_v2_read_are_operable_without_pii():
    payload = trendyol_page()
    payload["content"][0].update(customerFirstName="SYNTHETIC-PRIVATE-NAME", shipmentAddress={"phone": "synthetic-private-phone"})
    replies = Replies(payload)
    async with httpx.AsyncClient(transport=replies.transport) as client:
        result = await TrendyolReadProvider(client).read_orders(TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS, limit=1)
    assert result.complete is True and result.next_cursor is None
    record = result.records[0]
    assert_public_record(record)
    assert record["package_id"] == "3330001"
    assert record["lines"][0]["quantity"] == 1
    assert record["lines"][0]["shipped_quantity"] is None
    assert record["fulfillment"] == "unknown"
    assert "PRIVATE-NAME" not in json.dumps(result.records)
    request = replies.requests[0]
    assert (request.method, request.url.host, request.url.path) == ("GET", "apigw.trendyol.com", "/integration/order/sellers/99999999/v2/orders")
    assert request.headers["storeFrontCode"] == "SA"
    assert request.headers["User-Agent"] == "99999999 - SelfIntegration"
    assert request.headers["authorization"].startswith("Basic ")
    assert request.url.params["size"] == "1"
    assert request.url.params["startDate"] == str(int(datetime(2026, 12, 30, 9, tzinfo=timezone.utc).timestamp() * 1000))


async def test_trendyol_paging_keeps_filters_and_has_no_duplicate_or_missing_package_identity():
    replies = Replies(trendyol_page(total=2), trendyol_page(total=2, page=1))
    async with httpx.AsyncClient(transport=replies.transport) as client:
        provider = TrendyolReadProvider(client)
        first = await provider.read_orders(TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS, limit=1)
        second = await provider.read_orders(TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS, cursor=first.next_cursor, limit=1)
    assert first.complete is False and first.next_cursor
    assert second.complete is True and second.next_cursor is None
    assert first.records[0]["external_order_id"] == second.records[0]["external_order_id"]
    assert first.records[0]["package_id"] != second.records[0]["package_id"]
    assert replies.requests[0].url.params["startDate"] == replies.requests[1].url.params["startDate"]
    assert replies.requests[1].url.params["page"] == "1"


async def test_trendyol_continuation_is_bound_to_window_seller_and_preview_size():
    replies = Replies(trendyol_page(total=2))
    async with httpx.AsyncClient(transport=replies.transport) as client:
        provider = TrendyolReadProvider(client)
        first = await provider.read_orders(TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS, limit=1)
        for config, limit in (({**TRENDYOL_CONFIG, "seller_id": "12345"}, 1), ({**TRENDYOL_CONFIG, "last_updated_before": "2026-12-30T13:01:00+03:00"}, 1), (TRENDYOL_CONFIG, 2)):
            with pytest.raises(ProviderReadError, match="invalid_configuration"):
                await provider.read_orders(config, TRENDYOL_CREDENTIALS, cursor=first.next_cursor, limit=limit)
    assert len(replies.requests) == 1


@pytest.mark.parametrize("provider,config,credentials,payload", [
    (NoonReadProvider, NOON_CONFIG, NOON_SESSION, {"orders": [], "next_token": None}),
    (NoonReadProvider, NOON_CONFIG, NOON_SESSION, {"orders": "not-a-list", "next_token": ""}),
    (TrendyolReadProvider, TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS, source("trendyol/order_v2_non_sa.json")),
    (TrendyolReadProvider, TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS, {**trendyol_page(), "totalElements": 10001}),
    (TrendyolReadProvider, TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS, {**trendyol_page(), "content": []}),
])
async def test_unqualified_or_incomplete_responses_never_become_simulated_success(provider, config, credentials, payload):
    replies = Replies(payload)
    async with httpx.AsyncClient(transport=replies.transport) as client:
        with pytest.raises(ProviderReadError):
            await provider(client).read_orders(config, credentials, limit=1)
    assert len(replies.requests) == 1


async def test_noon_limit_is_not_an_invented_api_size_or_silent_slice():
    replies = Replies(noon_page(count=2))
    async with httpx.AsyncClient(transport=replies.transport) as client:
        with pytest.raises(ProviderReadError, match="request_limit"):
            await NoonReadProvider(client).read_orders(NOON_CONFIG, NOON_SESSION, limit=1)
    request = replies.requests[0]
    assert "size" not in json.loads(request.content)
    assert "limit" not in json.loads(request.content)


async def test_noon_nonadvancing_cursor_is_not_a_successful_continuation():
    replies = Replies(noon_page(token="synthetic-repeated-token"))
    async with httpx.AsyncClient(transport=replies.transport) as client:
        with pytest.raises(ProviderReadError, match="pagination_unproven"):
            await NoonReadProvider(client).read_orders(NOON_CONFIG, NOON_SESSION, cursor="synthetic-repeated-token", limit=50)


async def test_noon_order_creation_time_must_match_the_explicit_documented_filter():
    payload = noon_page()
    payload["orders"][0]["order_created_at"] = "2026-12-29T00:00:00Z"
    replies = Replies(payload)
    async with httpx.AsyncClient(transport=replies.transport) as client:
        with pytest.raises(ProviderReadError, match="invalid_response"):
            await NoonReadProvider(client).read_orders(NOON_CONFIG, NOON_SESSION, limit=50)


async def test_noon_auth_refusal_has_no_read_or_simulation_fallback(service_key):
    _, pem = service_key
    replies = Replies(httpx.Response(401, json={"private": "synthetic-private-auth-detail"}))
    async with httpx.AsyncClient(transport=replies.transport) as client:
        with pytest.raises(ProviderReadError, match="authorization_expired"):
            await NoonReadProvider(client).read_orders(NOON_CONFIG, {"key_id": "synthetic-key", "private_key": pem, "project_code": "SYN-PRJ"})
    assert len(replies.requests) == 1 and replies.requests[0].url.path == "/identity/public/v1/api/login"


@pytest.mark.parametrize("cookie", [None, "synthetic_session=synthetic-cookie; Domain=example.invalid; Path=/; Secure"])
async def test_noon_auth_success_requires_a_cookie_for_the_official_read_scope(service_key, cookie):
    _, pem = service_key
    replies = Replies(httpx.Response(200, headers={"set-cookie": cookie} if cookie else {}))
    async with httpx.AsyncClient(transport=replies.transport) as client:
        with pytest.raises(ProviderReadError, match="authorization_expired"):
            await NoonReadProvider(client).read_orders(NOON_CONFIG, {"key_id": "synthetic-key", "private_key": pem, "project_code": "SYN-PRJ"})
    assert len(replies.requests) == 1


async def test_unknown_trendyol_status_becomes_null_with_gap_instead_of_untrusted_text():
    payload = trendyol_page()
    payload["content"][0]["shipmentPackageStatus"] = "FuturePrivateState"
    payload["content"][0]["status"] = "FuturePrivateState"
    replies = Replies(payload)
    async with httpx.AsyncClient(transport=replies.transport) as client:
        result = await TrendyolReadProvider(client).read_orders(TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS, limit=1)
    assert result.records[0]["status"] is None
    assert "package_status_unproven" in result.gaps
    assert "FuturePrivateState" not in json.dumps(result.records)


@pytest.mark.parametrize("provider,config,credentials", [(NoonReadProvider, NOON_CONFIG, NOON_SESSION), (TrendyolReadProvider, TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS)])
async def test_untrusted_retry_after_is_fixed_metadata_and_no_provider_error_is_echoed(provider, config, credentials):
    replies = Replies(httpx.Response(429, json={"private": "synthetic-private-body"}, headers={"Retry-After": "synthetic-private-not-a-date"}))
    async with httpx.AsyncClient(transport=replies.transport) as client:
        with pytest.raises(ProviderReadError) as error:
            await provider(client).read_orders(config, credentials)
    assert error.value.retry_after == "invalid"
    assert "private" not in str(error.value)


async def test_broker_stop_event_hook_is_preserved_between_authentication_and_read(service_key):
    _, pem = service_key
    replies = Replies(httpx.Response(200, headers={"set-cookie": "synthetic_session=synthetic-cookie; Path=/; Secure"}))
    count = 0

    async def stop_after_auth(request):
        nonlocal count
        count += 1
        if count > 1:
            raise ProviderReadError("disabled")

    async with httpx.AsyncClient(transport=replies.transport, event_hooks={"request": [stop_after_auth]}) as client:
        with pytest.raises(ProviderReadError, match="disabled"):
            await NoonReadProvider(client).read_orders(NOON_CONFIG, {"key_id": "synthetic-key", "private_key": pem, "project_code": "SYN-PRJ"})
    assert len(replies.requests) == 1


@pytest.mark.parametrize("provider,config,credentials", [(NoonReadProvider, NOON_CONFIG, NOON_SESSION), (TrendyolReadProvider, TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS)])
@pytest.mark.parametrize("response", [httpx.Response(200, text="synthetic-private-html"), httpx.Response(200, content=b"{malformed", headers={"Content-Type": "application/json"}), httpx.Response(200, content=b"x" * 2000001, headers={"Content-Type": "application/json"})])
async def test_html_malformed_and_oversized_bodies_are_safely_refused(provider, config, credentials, response):
    replies = Replies(response)
    async with httpx.AsyncClient(transport=replies.transport) as client:
        with pytest.raises(ProviderReadError, match="invalid_response") as error:
            await provider(client).read_orders(config, credentials)
    assert "private" not in str(error.value)


@pytest.mark.parametrize("provider,config,credentials", [(NoonReadProvider, NOON_CONFIG, NOON_SESSION), (TrendyolReadProvider, TRENDYOL_CONFIG, TRENDYOL_CREDENTIALS)])
async def test_transport_timeout_is_retry_metadata_not_synthetic_fallback(provider, config, credentials):
    replies = Replies(httpx.ReadTimeout("synthetic-private-network-detail"))
    async with httpx.AsyncClient(transport=replies.transport) as client:
        with pytest.raises(ProviderReadError) as error:
            await provider(client).read_orders(config, credentials)
    assert error.value.code == "provider_unavailable" and error.value.retryable is True
    assert "private" not in str(error.value)
    assert len(replies.requests) == 1


def broker_factory(replies):
    @asynccontextmanager
    async def factory(channel, request_hook, response_hook):
        async with httpx.AsyncClient(base_url=HOSTS[channel], transport=replies.transport,
                                     event_hooks={"request": [request_hook], "response": [response_hook]}) as client:
            yield client, client
    return factory


async def configured_broker(channel, credentials, replies, *, sleep=None):
    database = AsyncMongoMockClient()["synthetic_provider_broker_tests"]

    async def secret(owner_id, requested_channel, alias):
        assert owner_id == "synthetic-owner" and requested_channel == channel and alias == "synthetic-alias"
        return deepcopy(credentials)

    options = {"secret_resolver": secret, "allow_network": lambda: True, "client_factory": broker_factory(replies)}
    if sleep is not None:
        options["sleep"] = sleep
    broker = ReadBroker(database, **options)
    await broker.initialize()
    config = NOON_CONFIG if channel == "noon_ksa" else TRENDYOL_CONFIG
    await broker.configure("synthetic-owner", {**config, "channel": channel, "secret_ref": "synthetic-alias"})
    # Isolated MockMongo only; tests never alter an actual approval record.
    await database[CONNECTIONS].update_one({"_id": identity("synthetic-owner", channel)}, {"$set": {"enabled": True}})
    return broker, database


@pytest.mark.parametrize("channel,credentials,payload,limit", [
    ("noon_ksa", NOON_SESSION, noon_page(), 50),
    ("trendyol_ksa", TRENDYOL_CREDENTIALS, trendyol_page(), 1),
])
async def test_actual_default_provider_broker_preview_replay_and_persistent_stop(channel, credentials, payload, limit):
    replies = Replies(deepcopy(payload), deepcopy(payload))
    broker, database = await configured_broker(channel, credentials, replies)
    first = await broker.preview("synthetic-owner", channel, limit=limit)
    assert len(first["records"]) == 1 and first["duplicate_records"] == 0
    second = await broker.preview("synthetic-owner", channel, limit=limit)
    assert second["records"] == first["records"] and second["duplicate_records"] == 1
    persisted = await database[CONNECTIONS].find_one({"owner_id": "synthetic-owner", "channel": channel})
    assert len(persisted["seen"]) == 1
    assert persisted["preview"]["records"][0]["lines"][0]["options"] is None
    for value in credentials.values():
        assert value not in json.dumps(persisted, default=str)
    await broker.stop("synthetic-owner", channel)
    with pytest.raises(ProviderReadError, match="disabled"):
        await broker.preview("synthetic-owner", channel, limit=limit)
    assert len(replies.requests) == 2
    assert (await broker.connection("synthetic-owner", channel))["status"] == "disabled"
    assert set(await database.list_collection_names()) == {CONNECTIONS}


@pytest.mark.parametrize("channel,credentials", [("noon_ksa", NOON_SESSION), ("trendyol_ksa", TRENDYOL_CREDENTIALS)])
@pytest.mark.parametrize("status,code", [(401, "authorization_expired"), (403, "permission_missing")])
async def test_actual_provider_broker_records_auth_failure_then_stop_blocks_http(channel, credentials, status, code):
    replies = Replies(httpx.Response(status, json={"private": "synthetic-private-upstream-detail"}))
    broker, database = await configured_broker(channel, credentials, replies)
    with pytest.raises(ProviderReadError, match=code):
        await broker.preview("synthetic-owner", channel)
    row = await database[CONNECTIONS].find_one({"owner_id": "synthetic-owner", "channel": channel})
    assert row["status"] == code and row["preview"] is None
    assert "private-upstream" not in json.dumps(row, default=str)
    await broker.stop("synthetic-owner", channel)
    with pytest.raises(ProviderReadError, match="disabled"):
        await broker.preview("synthetic-owner", channel)
    assert len(replies.requests) == 1


@pytest.mark.parametrize("channel,credentials,payload,limit", [
    ("noon_ksa", NOON_SESSION, noon_page(), 50),
    ("trendyol_ksa", TRENDYOL_CREDENTIALS, trendyol_page(), 1),
])
async def test_actual_provider_broker_retries_only_the_bounded_read_and_counts_once(channel, credentials, payload, limit):
    replies = Replies(httpx.Response(429, json={}, headers={"Retry-After": "0"}), payload)
    delays = []

    async def no_wait(delay):
        delays.append(delay)

    broker, database = await configured_broker(channel, credentials, replies, sleep=no_wait)
    result = await broker.preview("synthetic-owner", channel, limit=limit)
    assert len(result["records"]) == 1 and result["duplicate_records"] == 0
    assert len(replies.requests) == 2 and delays == [1.0]
    row = await database[CONNECTIONS].find_one({"owner_id": "synthetic-owner", "channel": channel})
    assert len(row["seen"]) == 1
