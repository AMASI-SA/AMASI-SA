"""Operable Amazon read provider; every HTTP operation uses MockTransport."""
from copy import deepcopy
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import httpx
import pytest

from marketplace_hub.providers.amazon import AmazonReadProvider, MAX_RESPONSE_BYTES
from marketplace_hub.providers.base import ProviderReadError


pytestmark = pytest.mark.asyncio
FIXTURE = Path(__file__).parent / "fixtures" / "marketplace_hub" / "amazon" / "get_order_saudi_synthetic_derivative.json"
CREDS = {"client_id": "synthetic-client-id", "client_secret": "synthetic-client-secret", "refresh_token": "synthetic-refresh-token"}
CONFIG = {"seller_id": "synthetic-amazon-seller", "region": "SA", "last_updated_after": "2024-12-01T00:00:00Z", "last_updated_before": "2024-12-28T00:00:00Z"}
TOKEN = {"access_token": "synthetic-access-token", "token_type": "bearer", "expires_in": 3600}


def page(*, next_token=None, currency="SAR"):
    order = json.loads(FIXTURE.read_text(encoding="utf-8"))["order"]
    order["proceeds"]["grandTotal"]["currencyCode"] = currency
    order["orderItems"][0]["product"]["price"]["unitPrice"]["currencyCode"] = currency
    # Deliberate adversarial extra fields are discarded by the public read DTO.
    order["buyer"] = {"buyerEmail": "synthetic-private@example.invalid"}
    order["recipient"] = {"deliveryAddress": {"addressLine1": "synthetic private address"}}
    body = {"orders": [order], "lastUpdatedBefore": CONFIG["last_updated_before"]}
    if next_token is not None:
        body["pagination"] = {"nextToken": next_token}
    return body


async def call(handler, *, config=None, credentials=None, cursor=None, limit=20, auth_handler=None, sp_base="https://sellingpartnerapi-eu.amazon.com", auth_base="https://api.amazon.com"):
    async with httpx.AsyncClient(base_url=sp_base, transport=httpx.MockTransport(handler)) as client:
        async with httpx.AsyncClient(base_url=auth_base, transport=httpx.MockTransport(auth_handler or (lambda _: httpx.Response(200, json=TOKEN)))) as auth:
            return await AmazonReadProvider(client, auth_client=auth).read_orders(
                deepcopy(CONFIG) if config is None else config, deepcopy(CREDS) if credentials is None else credentials, cursor=cursor, limit=limit)


async def test_lwa_then_saudi_search_order_read_is_sanitized_and_does_not_mutate_credentials_or_config(caplog):
    requests, auth_requests = [], []
    def handler(request):
        requests.append(request)
        assert request.method == "GET" and request.url.path == "/orders/2026-01-01/orders"
        assert request.headers["x-amz-access-token"] == TOKEN["access_token"]
        assert request.headers["user-agent"].startswith("MezanMarketplaceHub/")
        assert request.url.params["marketplaceIds"] == "A17E79C6D8DWNP"
        assert request.url.params["includedData"] == "FULFILLMENT,PROCEEDS,CANCELLATION"
        assert request.url.params["maxResultsPerPage"] == "20"
        assert request.url.params["lastUpdatedAfter"] == "2024-12-01T00:00:00+00:00"
        return httpx.Response(200, json=page())
    def authorize(request):
        auth_requests.append(request)
        assert request.method == "POST" and request.url.path == "/auth/o2/token"
        body = request.content.decode()
        assert "grant_type=refresh_token" in body and "scope=" not in body
        return httpx.Response(200, json=TOKEN)
    config, credentials = deepcopy(CONFIG), deepcopy(CREDS)
    result = await call(handler, config=config, credentials=credentials, auth_handler=authorize)
    assert result.complete is True and result.next_cursor is None
    assert result.source_version == "amazon.sp-api.orders.2026-01-01"
    assert result.country_evidence == "response_marketplace_id:A17E79C6D8DWNP"
    assert len(requests) == len(auth_requests) == 1
    assert len(result.records) == 1
    assert set(result.records[0]) == {"external_order_id", "status", "currency", "occurred_at", "fulfillment", "lines"}
    record = result.records[0]
    assert record["status"] == "shipped" and record["currency"] == "SAR" and record["fulfillment"] == "merchant"
    assert record["lines"][0]["shipped_quantity"] == record["lines"][0]["quantity"] == 3
    assert record["lines"][0]["returned_quantity"] is record["lines"][0]["cancelled_quantity"] is record["lines"][0]["options"] is None
    assert "buyer" not in repr(result) and "recipient" not in repr(result)
    assert "synthetic-private" not in repr(result)
    for secret in (*CREDS.values(), TOKEN["access_token"]):
        assert secret not in repr(result) and secret not in caplog.text
    assert config == CONFIG and credentials == CREDS


async def test_empty_authorized_page_is_complete_for_only_the_explicit_window():
    result = await call(lambda _: httpx.Response(200, json={"orders": []}))
    assert result.records == [] and result.complete is True and result.next_cursor is None
    assert result.country_evidence == "requested_marketplace_id:A17E79C6D8DWNP"


async def test_paging_keeps_native_token_and_fixed_filters_and_bounds_one_page():
    first = await call(lambda _: httpx.Response(200, json=page(next_token="synthetic-next-1")), limit=1)
    assert first.complete is False and first.next_cursor.startswith("amz2026.")
    requests = []
    def second(request):
        requests.append(request)
        assert request.url.params["paginationToken"] == "synthetic-next-1"
        assert request.url.params["lastUpdatedBefore"] == "2024-12-28T00:00:00+00:00"
        assert request.url.params["maxResultsPerPage"] == "1"
        return httpx.Response(200, json={"orders": []})
    last = await call(second, cursor=first.next_cursor, limit=1)
    assert last.records == [] and last.complete is True and len(requests) == 1


async def test_source_response_cutoff_can_freeze_optional_before_for_next_page():
    config = {key: value for key, value in CONFIG.items() if key != "last_updated_before"}
    first = await call(lambda _: httpx.Response(200, json=page(next_token="synthetic-next-1")), config=config)
    def second(request):
        assert "lastUpdatedBefore" not in request.url.params
        return httpx.Response(200, json={"orders": []})
    assert (await call(second, config=config, cursor=first.next_cursor)).complete is True


async def test_unknown_pagination_cutoff_is_not_guessed():
    body = page(next_token="synthetic-next-1")
    del body["lastUpdatedBefore"]
    config = {key: value for key, value in CONFIG.items() if key != "last_updated_before"}
    with pytest.raises(ProviderReadError, match="pagination_unproven"):
        await call(lambda _: httpx.Response(200, json=body), config=config)


async def test_cursor_cannot_move_between_seller_window_or_limit():
    first = await call(lambda _: httpx.Response(200, json=page(next_token="synthetic-next-1")))
    calls = []
    def no_calls(request):
        calls.append(request)
        pytest.fail("invalid cursor must be refused before either HTTP operation")
    for config, limit in (({**CONFIG, "seller_id": "synthetic-other-seller"},20), ({**CONFIG,"last_updated_after":"2024-12-02T00:00:00Z"},20), (CONFIG,1)):
        with pytest.raises(ProviderReadError, match="pagination_unproven"):
            await call(no_calls, auth_handler=no_calls, config=config, cursor=first.next_cursor, limit=limit)
    assert calls == []


async def test_immediate_cursor_loop_is_refused():
    first = await call(lambda _: httpx.Response(200, json=page(next_token="synthetic-next-1")))
    with pytest.raises(ProviderReadError, match="pagination_unproven"):
        await call(lambda _: httpx.Response(200, json=page(next_token="synthetic-next-1")), cursor=first.next_cursor)


@pytest.mark.parametrize("cursor", ["", "garbage", "amz2026.invalid", "X"*8193])
async def test_invalid_cursor_is_rejected_before_network(cursor):
    def handler(_):
        pytest.fail("invalid cursor reached HTTP")
    with pytest.raises(ProviderReadError, match="pagination_unproven"):
        await call(handler, auth_handler=handler, cursor=cursor)


@pytest.mark.parametrize("limit", [0, -1, 101, True, "20", 1.5])
async def test_invalid_limit_does_not_send_any_request(limit):
    def handler(_):
        pytest.fail("invalid limit reached HTTP")
    with pytest.raises(ProviderReadError, match="request_limit"):
        await call(handler, auth_handler=handler, limit=limit)


@pytest.mark.parametrize("patch", [{"region":"TR"}, {"region":"EU"}, {"seller_id":""}, {"last_updated_after":None},
    {"last_updated_after":"2024-12-01T00:00:00"}, {"last_updated_before":"2024-11-30T00:00:00Z"}])
async def test_missing_or_wrong_region_or_window_does_not_authenticate(patch):
    def handler(_):
        pytest.fail("invalid configuration reached HTTP")
    with pytest.raises(ProviderReadError, match="invalid_configuration"):
        await call(handler, auth_handler=handler, config={**CONFIG,**patch})


async def test_recent_cutoff_must_obey_official_two_minute_lag():
    recent = datetime.now(timezone.utc) - timedelta(seconds=10)
    with pytest.raises(ProviderReadError, match="invalid_configuration"):
        await call(lambda _: pytest.fail("too recent cutoff reached HTTP"), config={**CONFIG,"last_updated_before":recent.isoformat()})


@pytest.mark.parametrize("field", ["refresh_token", "client_id", "client_secret"])
async def test_missing_credentials_do_not_fall_back_to_synthetic_data(field):
    credentials = {key:value for key,value in CREDS.items() if key != field}
    def handler(_):
        pytest.fail("incomplete credentials reached HTTP")
    with pytest.raises(ProviderReadError, match="credentials_missing"):
        await call(handler, auth_handler=handler, credentials=credentials)


@pytest.mark.parametrize("auth_status,body,code", [(400,{"error":"invalid_grant","private":CREDS["refresh_token"]},"authorization_expired"),
    (400,{"error":"invalid_client"},"invalid_configuration"), (400,{"error":"unauthorized_client"},"permission_missing"),
    (401,{"private":CREDS["client_secret"]},"authorization_expired"), (403,{},"permission_missing")])
async def test_authorization_failure_is_sanitized_and_prevents_spapi(auth_status,body,code,caplog):
    with pytest.raises(ProviderReadError) as caught:
        await call(lambda _: pytest.fail("SP-API attempted after failed LWA"), auth_handler=lambda _:httpx.Response(auth_status,json=body))
    assert caught.value.code == code
    assert all(secret not in str(caught.value) and secret not in caplog.text for secret in CREDS.values())


@pytest.mark.parametrize("status,body,code,retryable", [(401,{},"authorization_expired",False),
    (403,{"errors":[{"code":"Unauthorized","message":"Access token expired"}]},"authorization_expired",False),
    (403,{"errors":[{"code":"Unauthorized","message":"Access denied"}]},"permission_missing",False),
    (429,{},"rate_limited",True), (500,{},"provider_unavailable",True), (503,{},"provider_unavailable",True)])
async def test_spapi_failures_have_fixed_codes_retry_advice_and_no_hidden_retry(status,body,code,retryable):
    calls=[]
    def handler(request):
        calls.append(request)
        return httpx.Response(status,json=body,headers={"Retry-After":"7"})
    with pytest.raises(ProviderReadError) as caught:
        await call(handler)
    assert caught.value.code == code and caught.value.retryable is retryable
    assert len(calls)==1
    if retryable:
        assert caught.value.retry_after == 7


async def test_network_error_is_retryable_without_echoing_secret_exception():
    def handler(request):
        raise httpx.ConnectError(CREDS["client_secret"],request=request)
    with pytest.raises(ProviderReadError) as caught:
        await call(handler)
    assert caught.value.code == "provider_unavailable" and caught.value.retryable is True
    assert CREDS["client_secret"] not in str(caught.value)


@pytest.mark.parametrize("base", ["http://sellingpartnerapi-eu.amazon.com", "https://sellingpartnerapi-na.amazon.com", "https://example.invalid", "https://sellingpartnerapi-eu.amazon.com/other"])
async def test_injected_client_must_target_only_the_fixed_saudi_region_endpoint(base):
    with pytest.raises(ProviderReadError, match="invalid_configuration"):
        await call(lambda _:pytest.fail("wrong endpoint used"), sp_base=base)


async def test_wrong_auth_origin_and_missing_auth_client_are_refused():
    with pytest.raises(ProviderReadError, match="invalid_configuration"):
        await call(lambda _:pytest.fail("wrong auth host used"), auth_base="https://example.invalid")
    async with httpx.AsyncClient(base_url="https://sellingpartnerapi-eu.amazon.com",transport=httpx.MockTransport(lambda _:pytest.fail("no auth client"))) as client:
        with pytest.raises(ProviderReadError, match="invalid_configuration"):
            await AmazonReadProvider(client).read_orders(CONFIG,CREDS)


async def test_redirects_are_not_followed_even_if_client_default_would_follow_them():
    seen=[]
    def handler(request):
        seen.append(request.url.host)
        return httpx.Response(302,headers={"Location":"https://example.invalid/should-never-be-requested"})
    async with httpx.AsyncClient(base_url="https://sellingpartnerapi-eu.amazon.com",transport=httpx.MockTransport(handler),follow_redirects=True) as client:
        async with httpx.AsyncClient(base_url="https://api.amazon.com",transport=httpx.MockTransport(lambda _:httpx.Response(200,json=TOKEN))) as auth:
            with pytest.raises(ProviderReadError,match="invalid_response"):
                await AmazonReadProvider(client,auth_client=auth).read_orders(CONFIG,CREDS)
    assert seen==["sellingpartnerapi-eu.amazon.com"]


@pytest.mark.parametrize("bad", ["wrong-market", "too-many-records", "duplicate-order", "bad-json", "oversized", "html", "clock-outside-window"])
async def test_unproved_responses_are_rejected_instead_of_truncated_or_relabelled(bad):
    body=page()
    if bad=="wrong-market":body["orders"][0]["salesChannel"]["marketplaceId"]="A1F83G8C2ARO7P"
    if bad in {"too-many-records","duplicate-order"}:body["orders"].append(deepcopy(body["orders"][0]))
    if bad=="clock-outside-window":body["orders"][0]["lastUpdatedTime"]="2024-11-01T00:00:00Z"
    def handler(_):
        if bad=="bad-json":return httpx.Response(200,content=b"not json",headers={"Content-Type":"application/json"})
        if bad=="oversized":return httpx.Response(200,content=b"x"*(MAX_RESPONSE_BYTES+1),headers={"Content-Type":"application/json"})
        if bad=="html":return httpx.Response(200,content=b"<html/>",headers={"Content-Type":"text/html"})
        return httpx.Response(200,json=body)
    with pytest.raises(ProviderReadError,match="invalid_response"):
        await call(handler,limit=1 if bad=="too-many-records" else 20)


async def test_missing_native_evidence_remains_null_with_explicit_gaps():
    body=page();order=body["orders"][0]
    del order["proceeds"];del order["orderItems"][0]["product"]["price"];del order["orderItems"][0]["fulfillment"]
    result=await call(lambda _:httpx.Response(200,json=body))
    assert result.records[0]["currency"] is None
    assert result.records[0]["lines"][0]["shipped_quantity"] is None
    assert result.records[0]["lines"][0]["unit_price"] is None
    assert "records.0.currency" in result.gaps
    assert "records.0.lines.0.shipped_quantity" in result.gaps


async def test_injected_hooks_remain_active_for_broker_disable_checks():
    hooks=[]
    async def gate(request):hooks.append((request.method,request.url.host))
    async with httpx.AsyncClient(base_url="https://sellingpartnerapi-eu.amazon.com",transport=httpx.MockTransport(lambda _:httpx.Response(200,json=page())),event_hooks={"request":[gate]}) as client:
        async with httpx.AsyncClient(base_url="https://api.amazon.com",transport=httpx.MockTransport(lambda _:httpx.Response(200,json=TOKEN)),event_hooks={"request":[gate]}) as auth:
            await AmazonReadProvider(client,auth_client=auth).read_orders(CONFIG,CREDS)
    assert hooks==[("POST","api.amazon.com"),("GET","sellingpartnerapi-eu.amazon.com")]


async def test_broker_gate_exception_propagates_and_prevents_spapi_after_auth():
    calls=[]
    async def stop(request):
        raise ProviderReadError("disabled")
    def spapi(request):
        calls.append(request)
        pytest.fail("SP-API transport reached after stop hook")
    async with httpx.AsyncClient(base_url="https://sellingpartnerapi-eu.amazon.com",transport=httpx.MockTransport(spapi),event_hooks={"request":[stop]}) as client:
        async with httpx.AsyncClient(base_url="https://api.amazon.com",transport=httpx.MockTransport(lambda _:httpx.Response(200,json=TOKEN))) as auth:
            with pytest.raises(ProviderReadError,match="disabled"):
                await AmazonReadProvider(client,auth_client=auth).read_orders(CONFIG,CREDS)
    assert calls==[]


async def test_native_pagination_rejection_has_no_silent_restart_or_simulation_fallback():
    first=await call(lambda _:httpx.Response(200,json=page(next_token="synthetic-next-1")))
    with pytest.raises(ProviderReadError,match="pagination_unproven"):
        await call(lambda _:httpx.Response(400,json={"errors":[{"code":"InvalidInput","message":"synthetic expired pagination token"}]}),cursor=first.next_cursor)


async def test_unknown_state_and_platform_fulfillment_are_kept_distinct():
    body=page();body["orders"][0]["fulfillment"]={"fulfillmentStatus":"FUTURE_STATE","fulfilledBy":"AMAZON"}
    result=await call(lambda _:httpx.Response(200,json=body))
    assert result.records[0]["status"]=="unknown"
    assert result.records[0]["fulfillment"]=="platform"


@pytest.mark.parametrize("reply", [{}, {**TOKEN,"access_token":""}, {**TOKEN,"expires_in":0}, {**TOKEN,"token_type":"wrong"}])
async def test_invalid_auth_success_response_does_not_start_order_read(reply):
    with pytest.raises(ProviderReadError):
        await call(lambda _:pytest.fail("bad LWA reply allowed SP-API"),auth_handler=lambda _:httpx.Response(200,json=reply))


@pytest.mark.parametrize("value", ["not-a-delay", "-1", "inf", "1.5"])
async def test_invalid_retry_after_never_becomes_an_unbounded_delay(value):
    with pytest.raises(ProviderReadError) as caught:
        await call(lambda _:httpx.Response(429,json={},headers={"Retry-After":value}))
    assert caught.value.retry_after is None


async def test_large_retry_after_is_bounded_and_no_retry_occurs_inside_provider():
    with pytest.raises(ProviderReadError) as caught:
        await call(lambda _:httpx.Response(429,json={},headers={"Retry-After":"999999999"}))
    assert caught.value.retry_after==3600


async def test_successful_read_does_not_persist_access_token_on_either_injected_client():
    async with httpx.AsyncClient(base_url="https://sellingpartnerapi-eu.amazon.com",transport=httpx.MockTransport(lambda _:httpx.Response(200,json=page()))) as client:
        async with httpx.AsyncClient(base_url="https://api.amazon.com",transport=httpx.MockTransport(lambda _:httpx.Response(200,json=TOKEN))) as auth:
            await AmazonReadProvider(client,auth_client=auth).read_orders(CONFIG,CREDS)
            assert "x-amz-access-token" not in client.headers and "x-amz-access-token" not in auth.headers


async def test_real_amazon_provider_behind_broker_uses_only_mock_clients_deduplicates_and_stops():
    from mongomock_motor import AsyncMongoMockClient
    from marketplace_hub.readonly import ReadBroker, CONNECTIONS
    db=AsyncMongoMockClient()["synthetic_amazon_broker_assembly"]
    requests=[]
    async def secrets(owner,channel,alias):
        assert (owner,channel,alias)==("synthetic-owner","amazon_sa","main")
        return deepcopy(CREDS)
    def mock(request):
        requests.append((request.method,request.url.host,request.url.path))
        return httpx.Response(200,json=TOKEN if request.url.host=="api.amazon.com" else page())
    @asynccontextmanager
    async def clients(channel,request_hook,response_hook):
        assert channel=="amazon_sa"
        hooks={"request":[request_hook],"response":[response_hook]}
        async with httpx.AsyncClient(base_url="https://sellingpartnerapi-eu.amazon.com",transport=httpx.MockTransport(mock),event_hooks=hooks) as client:
            async with httpx.AsyncClient(base_url="https://api.amazon.com",transport=httpx.MockTransport(mock),event_hooks=hooks) as auth:
                yield client,auth
    broker=ReadBroker(db,secret_resolver=secrets,allow_network=lambda:True,client_factory=clients)
    await broker.initialize()
    configured=await broker.configure("synthetic-owner",{"channel":"amazon_sa","seller_id":"synthetic-seller","secret_ref":"main",
        "last_updated_after":"2024-12-24T00:00:00Z","last_updated_before":CONFIG["last_updated_before"]})
    assert configured["enabled"] is False
    with pytest.raises(ProviderReadError,match="disabled"):
        await broker.preview("synthetic-owner","amazon_sa")
    assert requests==[]
    # This is an isolated mock database, never the host application database.
    await db[CONNECTIONS].update_one({"owner_id":"synthetic-owner","channel":"amazon_sa"},{"$set":{"enabled":True}})
    first=await broker.preview("synthetic-owner","amazon_sa")
    second=await broker.preview("synthetic-owner","amazon_sa")
    assert first["duplicate_records"]==0 and second["duplicate_records"]==1
    assert len(second["records"])==1
    assert second["records"][0]["lines"][0]["returned_quantity"] is None
    assert len(requests)==4 and all(method in {"POST","GET"} for method,_,_ in requests)
    stored=await db[CONNECTIONS].find_one({"owner_id":"synthetic-owner"})
    assert all(secret not in repr(stored) for secret in (*CREDS.values(),TOKEN["access_token"]))
    assert "synthetic-private" not in repr(stored)
    assert await db.list_collection_names()==[CONNECTIONS]
    await broker.stop("synthetic-owner","amazon_sa")
    with pytest.raises(ProviderReadError,match="disabled"):
        await broker.preview("synthetic-owner","amazon_sa")
    assert len(requests)==4
    assert (await broker.connection("synthetic-owner","amazon_sa"))["connection_verified"] is False


async def test_broker_stop_during_lwa_response_prevents_real_provider_get_and_publication():
    from mongomock_motor import AsyncMongoMockClient
    from marketplace_hub.readonly import ReadBroker, CONNECTIONS
    db=AsyncMongoMockClient()["synthetic_amazon_broker_stop"]
    calls=[]
    async def secrets(*args):return deepcopy(CREDS)
    async def mock(request):
        calls.append((request.method,request.url.host))
        assert request.url.host=="api.amazon.com"
        await broker.stop("synthetic-owner","amazon_sa")
        return httpx.Response(200,json=TOKEN)
    @asynccontextmanager
    async def clients(channel,request_hook,response_hook):
        hooks={"request":[request_hook],"response":[response_hook]}
        async with httpx.AsyncClient(base_url="https://sellingpartnerapi-eu.amazon.com",transport=httpx.MockTransport(mock),event_hooks=hooks) as client:
            async with httpx.AsyncClient(base_url="https://api.amazon.com",transport=httpx.MockTransport(mock),event_hooks=hooks) as auth:
                yield client,auth
    broker=ReadBroker(db,secret_resolver=secrets,allow_network=lambda:True,client_factory=clients)
    await broker.initialize()
    await broker.configure("synthetic-owner",{"channel":"amazon_sa","seller_id":"synthetic-seller","secret_ref":"main",
        "last_updated_after":"2024-12-24T00:00:00Z","last_updated_before":CONFIG["last_updated_before"]})
    await db[CONNECTIONS].update_one({"owner_id":"synthetic-owner","channel":"amazon_sa"},{"$set":{"enabled":True}})
    with pytest.raises(ProviderReadError,match="disabled"):
        await broker.preview("synthetic-owner","amazon_sa")
    assert calls==[("POST","api.amazon.com")]
    row=await db[CONNECTIONS].find_one({"owner_id":"synthetic-owner"})
    assert row["enabled"] is False and row["preview"] is None and "lease_id" not in row
