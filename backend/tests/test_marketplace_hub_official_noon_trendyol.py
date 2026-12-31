"""Official read-shape contracts through MockTransport only, never accounts.

Published shape, schema-derived data and constructed Saudi qualification cases
are kept distinct. No result here establishes successful seller authorization.
"""
from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path
import sys

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketplace_hub.reads import noon, trendyol

FIXTURES = Path(__file__).parent / "fixtures" / "marketplace_hub"
START = 1762253333000
END = START + 60000


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class Replies:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []
        self.transport = httpx.MockTransport(self.handle)

    def handle(self, request):
        self.requests.append(request)
        assert self.responses, "unexpected extra request"
        response = self.responses.pop(0)
        return response if isinstance(response, httpx.Response) else httpx.Response(200, json=deepcopy(response))


def noon_client(replies, **changes):
    return noon.NoonReadClient(transport=replies.transport, warehouse_code="SYN-WAREHOUSE-SA", merchant_code="STR-SYNTHETIC", **changes)


def trendyol_client(replies, **changes):
    return trendyol.TrendyolReadClient(transport=replies.transport, seller_id="99999999", **changes)


def noon_order():
    return fixture("noon/fbpi_order_schema.json")["response"]


def constructed_sa_package():
    # These two country/currency changes are SYNTHETIC qualification input, not
    # a claim that the official RO/TRY example was published for Saudi Arabia.
    package = fixture("trendyol/order_v2_non_sa.json")["response"]["content"][0]
    package["orderCountryCode"] = "SA"
    package["currencyCode"] = "SAR"
    package["lines"][0]["currencyCode"] = "SAR"
    return package


def page(package=None, **changes):
    value = {"totalElements": 1, "totalPages": 1, "page": 0, "size": 50,
             "content": [constructed_sa_package() if package is None else package]}
    value.update(changes)
    return value


@pytest.mark.parametrize("module,kwargs", [
    (noon.NoonReadClient, {"warehouse_code": "SYN-WAREHOUSE-SA", "merchant_code": "STR-SYNTHETIC"}),
    (trendyol.TrendyolReadClient, {"seller_id": "99999999"}),
])
def test_default_and_network_transports_are_not_available(module, kwargs):
    with pytest.raises(TypeError):
        module(**kwargs)
    for transport in (None, object(), httpx.AsyncHTTPTransport()):
        with pytest.raises(ValueError, match="offline_mock_transport_required"):
            module(transport=transport, **kwargs)


@pytest.mark.parametrize("version", ["v0", "v2", "v3"])
def test_noon_unverified_api_versions_are_refused_before_request(version):
    replies = Replies()
    with pytest.raises(noon.ReadContractError, match="unsupported_api_version"):
        noon_client(replies, api_version=version)
    assert replies.requests == []


@pytest.mark.parametrize("kwargs", [
    {"storefront": "TR"}, {"storefront": "AE"}, {"storefront": "RO"},
    {"order_version": "v1"}, {"product_version": "v1"}, {"order_version": "v3"},
])
def test_trendyol_countries_and_deprecated_versions_are_not_accepted(kwargs):
    replies = Replies()
    with pytest.raises(trendyol.ReadContractError):
        trendyol_client(replies, **kwargs)
    assert replies.requests == []


@pytest.mark.asyncio
async def test_noon_public_schema_read_retains_native_item_identity_and_gaps():
    replies = Replies(noon_order())
    result = await noon_client(replies).get_fbpi_order("SYN-FBPI-1001")
    assert (result.fbpi_order_id, result.marketplace_order_id) == ("SYN-FBPI-1001", "SYN-NOON-1001")
    assert (result.country, result.currency, result.fulfillment_model) == ("SA", "SAR", "FBPI")
    assert result.items[0].marketplace_item_id == "SYN-MP-ITEM-1"
    assert result.items[0].partner_sku == "SYN-PARTNER-BLUE"
    assert result.items[0].delivered_invoice_price == Decimal("49.9")
    assert result.items[0].quantity is None and result.items[0].options is None
    assert result.canonical_event_supported is False
    assert "cumulative_lifecycle_quantities_unavailable" in result.gaps
    assert "order_update_sequence_unavailable" in result.gaps
    request = replies.requests[0]
    assert (request.method, request.url.path) == ("GET", "/fbpi/v1/fbpi-order/SYN-FBPI-1001/get")
    assert request.url.host == "noon.offline.invalid"
    assert not request.headers.get("authorization") and not request.headers.get("cookie")


@pytest.mark.asyncio
async def test_noon_list_is_a_fixed_read_post_with_opaque_cursor_and_unproven_completion():
    replies = Replies({"orders": [noon_order()], "next_token": "opaque+token/=="}, {"orders": [], "next_token": ""})
    client = noon_client(replies)
    first = await client.list_fbpi_order_page(created_after="2026-12-30T12:00:00Z", created_before="2026-12-30T13:00:00Z")
    second = await client.list_fbpi_order_page(next_token=first.next_token, created_after="2026-12-30T12:00:00Z", created_before="2026-12-30T13:00:00Z")
    assert len(first.orders) == 1
    assert first.next_token == "opaque+token/=="
    assert first.completion_proven is False and second.completion_proven is False
    assert "pagination_termination_unverified" in second.gaps
    assert json.loads(replies.requests[0].content) == json.loads(replies.requests[1].content)
    assert replies.requests[1].url.params["next_token"] == "opaque+token/=="
    assert all(request.method == "POST" and request.url.path == "/fbpi/v1/fbpi-orders/list" for request in replies.requests)


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("mp_code", "namshi_v2"), ("mp_country_code", "ae"), ("customer_country_code", "eg"),
    ("mp_country_code", {"unexpected": "sa"}), ("currency_code", "AED"), ("currency_code", None),
    ("merchant_code", "STR-OTHER-SYNTHETIC"), ("warehouse_code", "SYN-WAREHOUSE-FBN"),
])
async def test_noon_market_currency_and_account_scope_are_verified_from_response(field, value):
    payload = noon_order()
    payload[field] = value
    replies = Replies(payload)
    with pytest.raises(noon.ReadContractError):
        await noon_client(replies).get_fbpi_order("SYN-FBPI-1001")


@pytest.mark.asyncio
async def test_noon_missing_economics_and_unknown_status_do_not_become_zero_or_confirmed():
    payload = noon_order()
    del payload["items"][0]["delivered_invoice_price"]
    payload["items"][0]["mp_status"] = "FUTURE_STATUS"
    result = await noon_client(Replies(payload)).get_fbpi_order("SYN-FBPI-1001")
    assert result.items[0].delivered_invoice_price is None
    assert result.items[0].marketplace_status is None
    assert "delivered_invoice_price_unavailable" in result.gaps and "item_status_unproven" in result.gaps


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["missing_token", "same_token", "wrong_token_type", "oversize_page", "duplicate_order"])
async def test_noon_malformed_or_nonadvancing_pagination_cannot_report_completion(mutation):
    payload = {"orders": [], "next_token": "next"}
    if mutation == "missing_token":
        del payload["next_token"]
    elif mutation == "same_token":
        payload["next_token"] = "requested"
    elif mutation == "wrong_token_type":
        payload["next_token"] = 5
    elif mutation == "oversize_page":
        payload["orders"] = [noon_order()] * 51
    else:
        payload["orders"] = [noon_order(), noon_order()]
    with pytest.raises(noon.ReadContractError):
        await noon_client(Replies(payload)).list_fbpi_order_page(next_token="requested")


@pytest.mark.asyncio
async def test_fbn_is_not_claimed_from_fbpi_and_no_mutation_is_allowlisted():
    replies = Replies()
    client = noon_client(replies)
    with pytest.raises(noon.ReadContractError, match="fbn_read_contract_unverified"):
        await client.get_fbn_orders()
    for method, path in (("POST", "/fbpi/v1/shipment/create"), ("POST", "/identity/public/v1/api/login"), ("DELETE", "/fbpi/v1/fbpi-order/SYN-1/get")):
        with pytest.raises(noon.ReadContractError, match="operation_not_allowlisted"):
            await client._read(method, path)
    assert replies.requests == []


@pytest.mark.asyncio
async def test_noon_reversed_fractional_utc_window_is_refused_without_request():
    replies = Replies()
    with pytest.raises(noon.ReadContractError, match="invalid_date_window"):
        await noon_client(replies).list_fbpi_order_page(created_after="2026-12-30T12:00:00.1Z", created_before="2026-12-30T12:00:00Z")
    assert replies.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["wrong_order", "naive_created", "duplicate_item", "nonfinite_price", "invalid_status_type"])
async def test_noon_native_identity_time_items_and_price_are_not_inferred(mutation):
    payload = noon_order()
    if mutation == "wrong_order":
        payload["fbpi_order_nr"] = "SYN-OTHER-ORDER"
    elif mutation == "naive_created":
        payload["order_created_at"] = "2026-12-30T12:00:00"
    elif mutation == "duplicate_item":
        payload["items"].append(deepcopy(payload["items"][0]))
    elif mutation == "nonfinite_price":
        payload["items"][0]["delivered_invoice_price"] = "NaN"
    else:
        payload["items"][0]["mp_status"] = ["MP_ITEM_STATUS_CONFIRMED"]
    with pytest.raises(noon.ReadContractError):
        await noon_client(Replies(payload)).get_fbpi_order("SYN-FBPI-1001")


@pytest.mark.asyncio
async def test_trendyol_product_v2_published_shape_is_positive_without_false_market_proof():
    source = fixture("trendyol/product_status_v2.json")
    replies = Replies(source["response"])
    result = await trendyol_client(replies).get_product_status("SYN-BARCODE-BLUE")
    assert (result.approved, result.archived) == (True, False)
    assert result.listing_id == "synthetic-listing-blue" and result.content_id == 9510001
    assert result.requested_storefront == "SA"
    assert result.country_evidence == "request_context_only" and result.currency is None
    assert "response_market_not_attested" in result.gaps
    assert replies.requests[0].url.path == "/integration/product/sellers/99999999/product/SYN-BARCODE-BLUE"
    assert replies.requests[0].headers["storeFrontCode"] == "SA"
    assert not replies.requests[0].headers.get("authorization")


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("barcode", "SYN-OTHER-BARCODE"), ("approved", "true"), ("archived", 0), ("approvedDate", True)])
async def test_trendyol_product_status_identity_and_types_are_verified(field, value):
    payload = fixture("trendyol/product_status_v2.json")["response"]
    payload[field] = value
    with pytest.raises(trendyol.ReadContractError):
        await trendyol_client(Replies(payload)).get_product_status("SYN-BARCODE-BLUE")


@pytest.mark.asyncio
@pytest.mark.parametrize("name,method", [("order_v2_non_sa.json", "list"), ("order_stream_non_sa.json", "stream")])
async def test_current_published_non_sa_order_samples_are_never_relabelled_saudi(name, method):
    source = fixture("trendyol/" + name)
    body = source["response"]
    assert body["content"][0]["orderCountryCode"] == "RO"
    assert body["content"][0]["currencyCode"] == "TRY"
    client = trendyol_client(Replies(body))
    with pytest.raises(trendyol.ReadContractError, match="saudi_market_unqualified"):
        if method == "list":
            await client.list_order_packages(start_ms=START, end_ms=END)
        else:
            await client.stream_order_packages(start_ms=START, end_ms=END)


@pytest.mark.asyncio
async def test_constructed_sa_case_preserves_package_line_identity_and_missing_counter_gaps():
    replies = Replies(page())
    packages = await trendyol_client(replies).list_order_packages(start_ms=START, end_ms=END)
    assert len(packages) == 1
    package = packages[0]
    assert package.order_number == "SYN-TRENDYOL-ORDER-1" and package.package_id == 3330001
    assert package.lines[0].line_id == 4765001
    assert package.lines[0].quantity == 1
    assert package.lines[0].observed_options == (("productColor", "Green"), ("productSize", "One Size"))
    assert package.lines[0].variant_id is None
    assert package.lines[0].returned_quantity is None and package.lines[0].shipped_quantity is None
    assert package.canonical_event_supported is False
    assert "package_not_complete_order" in package.gaps
    assert replies.requests[0].url.path == "/integration/order/sellers/99999999/v2/orders"


@pytest.mark.asyncio
async def test_order_v2_pagination_retains_filters_and_distinct_packages_under_same_order():
    first = constructed_sa_package()
    second = deepcopy(first)
    second["shipmentPackageId"] = 3330002
    replies = Replies(page(first, totalElements=2, totalPages=2), page(second, totalElements=2, totalPages=2, page=1))
    packages = await trendyol_client(replies).list_order_packages(start_ms=START, end_ms=END)
    assert len(packages) == 2
    assert packages[0].order_number == packages[1].order_number
    assert packages[0].package_id != packages[1].package_id
    for request in replies.requests:
        assert request.url.params["startDate"] == str(START)
        assert request.url.params["endDate"] == str(END)
        assert request.headers["storeFrontCode"] == "SA"


@pytest.mark.asyncio
async def test_stream_uses_published_distinct_path_and_exact_opaque_cursor():
    first = constructed_sa_package()
    second = deepcopy(first)
    second["shipmentPackageId"] += 1
    replies = Replies({"hasMore": True, "nextCursor": "opaque+cursor/==", "size": 50, "content": [first]},
                      {"hasMore": False, "nextCursor": None, "size": 50, "content": [second]})
    packages = await trendyol_client(replies).stream_order_packages(start_ms=START, end_ms=END)
    assert len(packages) == 2
    assert "nextCursor" not in replies.requests[0].url.params
    assert replies.requests[1].url.params["nextCursor"] == "opaque+cursor/=="
    assert all(request.url.path == "/integration/order/sellers/99999999/orders/stream" for request in replies.requests)
    assert all(request.url.params["lastModifiedStartDate"] == str(START) for request in replies.requests)


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("orderCountryCode", "AE"), ("orderCountryCode", None), ("currencyCode", "TRY"),
    ("supplierId", 12345), ("lastModifiedDate", None), ("shipmentPackageId", True),
])
async def test_constructed_order_scope_and_evidence_gaps_fail_closed(field, value):
    item = constructed_sa_package()
    item[field] = value
    with pytest.raises(trendyol.ReadContractError):
        await trendyol_client(Replies(page(item))).list_order_packages(start_ms=START, end_ms=END)


@pytest.mark.asyncio
async def test_missing_line_money_and_options_remain_unknown_in_native_dto():
    item = constructed_sa_package()
    for field in ("lineUnitPrice", "currencyCode", "productColor", "productSize"):
        del item["lines"][0][field]
    result = (await trendyol_client(Replies(page(item))).list_order_packages(start_ms=START, end_ms=END))[0]
    assert result.lines[0].unit_price is None and result.lines[0].currency is None
    assert result.lines[0].observed_options == ()
    assert "line_options_unavailable" in result.gaps and "line_currency_unavailable" in result.gaps


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [
    {"hasMore": True, "nextCursor": None, "size": 50, "content": []},
    {"hasMore": "false", "nextCursor": None, "size": 50, "content": []},
    {"hasMore": False, "size": 201, "content": []},
])
async def test_invalid_stream_cursor_envelope_is_not_success(response):
    with pytest.raises(trendyol.ReadContractError):
        await trendyol_client(Replies(response)).stream_order_packages(start_ms=START, end_ms=END)


@pytest.mark.asyncio
async def test_stream_repeated_cursor_and_budget_exhaustion_are_explicit():
    more = {"hasMore": True, "nextCursor": "same-opaque-token", "size": 50, "content": []}
    with pytest.raises(trendyol.ReadContractError, match="repeated_cursor"):
        await trendyol_client(Replies(more, more)).stream_order_packages(start_ms=START, end_ms=END)
    with pytest.raises(trendyol.ReadContractError, match="budget_exhausted"):
        await trendyol_client(Replies(more)).stream_order_packages(start_ms=START, end_ms=END, max_pages=1)


@pytest.mark.asyncio
async def test_duplicated_packages_across_pages_cannot_claim_a_complete_order_set():
    item = constructed_sa_package()
    replies = Replies(page(item, totalElements=2, totalPages=2), page(item, totalElements=2, totalPages=2, page=1))
    with pytest.raises(trendyol.ReadContractError, match="duplicate_package"):
        await trendyol_client(replies).list_order_packages(start_ms=START, end_ms=END)


@pytest.mark.asyncio
async def test_unsupported_date_window_never_reaches_fake_transport():
    replies = Replies()
    with pytest.raises(trendyol.ReadContractError, match="invalid_date_window"):
        await trendyol_client(replies).list_order_packages(start_ms=START, end_ms=START + 15 * 86400000)
    assert replies.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [
    page(totalElements=10001), page(page=False), page(totalElements=2),
    page(size=201), page(content={"not": "a list"}),
])
async def test_order_v2_page_integrity_and_query_window_limits_are_enforced(response):
    with pytest.raises(trendyol.ReadContractError):
        await trendyol_client(Replies(response)).list_order_packages(start_ms=START, end_ms=END)


@pytest.mark.asyncio
async def test_no_trendyol_mutation_old_orders_or_unpinned_paths_are_allowlisted():
    replies = Replies()
    client = trendyol_client(replies)
    for method, path in (("POST", "/integration/product/sellers/99999999/v2/products"),
                         ("GET", "/integration/order/sellers/99999999/orders"),
                         ("GET", "/integration/order/sellers/99999999/v2/orders/stream"),
                         ("GET", "/integration/product/sellers/other/product/SYN-BARCODE")):
        with pytest.raises(trendyol.ReadContractError, match="not_allowlisted"):
            await client._read(method, path)
    assert replies.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["noon", "trendyol"])
@pytest.mark.parametrize("response,code", [
    (httpx.Response(429, json={"secret": "synthetic-sensitive"}), "rate_limited"),
    (httpx.Response(401, json={"secret": "synthetic-sensitive"}), "read_refused"),
    (httpx.Response(302, headers={"Location": "https://example.invalid/"}), "read_refused"),
    (httpx.Response(200, text="synthetic-sensitive"), "invalid_response"),
    (httpx.Response(200, content=b"{broken", headers={"Content-Type": "application/json"}), "invalid_json"),
])
async def test_provider_failures_are_sanitized_without_redirects_or_silent_retries(provider, response, code):
    replies = Replies(response)
    with pytest.raises(ValueError, match=code) as error:
        if provider == "noon":
            await noon_client(replies).get_fbpi_order("SYN-FBPI-1001")
        else:
            await trendyol_client(replies).get_product_status("SYN-BARCODE-BLUE")
    assert "sensitive" not in str(error.value)
    assert len(replies.requests) == 1


def test_every_fixture_has_public_provenance_and_preserves_qualification_limits():
    for file in FIXTURES.glob("noon/*.json"):
        data = json.loads(file.read_text(encoding="utf-8"))
        assert data["provenance"]["source_url"].startswith("https://noon-docs.noonpartners.dev/")
        assert "schema-derived" in data["provenance"]["fixture_kind"]
    for file in FIXTURES.glob("trendyol/*.json"):
        data = json.loads(file.read_text(encoding="utf-8"))
        assert data["provenance"]["source_url"].startswith("https://developers.trendyol.com/v3.0/")
        assert data["provenance"]["reviewed_on"] == "2026-12-30"
        assert "sanitization" in data["provenance"]
