"""Official public read-example structure over an in-memory transport only."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest

from marketplace_hub.reads.amazon import (
    FakeAmazonTransport, FixtureReply, ReadError, MAX_RESPONSE_BYTES,
    parse_get_order, read_order, to_staging_event,
)


FIXTURES = Path(__file__).parent / "fixtures" / "marketplace_hub" / "amazon"


def fixture(saudi=False):
    name = "get_order_saudi_synthetic_derivative.json" if saudi else "get_order_public_example_sanitized.json"
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def transport(body=None, status=200, **kwargs):
    return FakeAmazonTransport([FixtureReply.from_json(status, body if body is not None else fixture())], **kwargs)


def context():
    return {"synthetic": True, "lines": {
        "SYN-PUBLIC-AMAZON-LINE-1": {"cancelled_quantity": 0, "returned_quantity": 0,
            "options": [], "variant_id": None, "listing_id": None},
    }}


def test_sanitized_fixture_hash_and_structural_provenance_are_pinned():
    provenance = json.loads((FIXTURES / "PROVENANCE.json").read_text(encoding="utf-8"))
    assert provenance["source_commit"] == "10eac466f123c27de317e8a60c206f631ac779a6"
    assert provenance["source_example_canonical_sha256"] == "fd91d0f9779a4eb122156db90817d98be1ee222282f9d8507be38c32330ec58c"
    assert provenance["source_marketplace_id"] == "A1F83G8C2ARO7P"
    assert provenance["source_currency"] == "GBP"
    assert provenance["public_example_is_saudi"] is False
    for name, record in provenance["files"].items():
        assert sha256((FIXTURES / name).read_bytes()).hexdigest() == record["sha256"]
    assert set(fixture()["order"]) == {
        "orderId", "createdTime", "lastUpdatedTime", "salesChannel", "fulfillment", "proceeds", "orderItems",
    }
    assert fixture()["order"]["orderId"].startswith("SYN-")
    assert "buyer" not in fixture()["order"] and "recipient" not in fixture()["order"]


def test_published_example_runs_from_fake_get_to_native_dto_without_becoming_saudi_evidence():
    fake = transport()
    result = read_order(fake, order_id="SYN-PUBLIC-AMAZON-ORDER-1")
    assert fake.requests == [{"method": "GET", "path": "/orders/2026-01-01/orders/SYN-PUBLIC-AMAZON-ORDER-1",
        "query": (("includedData", "FULFILLMENT,PROCEEDS,CANCELLATION"),)}]
    assert result["api_version"] == "2026-01-01"
    assert result["provider"] == "amazon_sp_api" and result["target_channel"] == "amazon_sa"
    assert "channel" not in result
    assert result["marketplace_id"] == "A1F83G8C2ARO7P"
    assert result["saudi_marketplace"] is False
    assert result["currency"] == "GBP"
    assert result["status"] == "shipped" and result["fulfillment"] == "merchant"
    line = result["lines"][0]
    assert line["quantity"] == line["shipped_quantity"] == 3
    assert line["unit_price"] == "29.99"
    assert line["cancelled_quantity"] is line["returned_quantity"] is line["options"] is None
    assert line["variant_id"] is line["listing_id"] is None
    assert result["offline_fixture"] is True and result["live_evidence"] is False


def test_published_uk_example_cannot_be_enriched_into_saudi_staging():
    native = read_order(transport(), order_id="SYN-PUBLIC-AMAZON-ORDER-1")
    with pytest.raises(ReadError, match="saudi_scope_unproven"):
        to_staging_event(native, seller_id="synthetic-seller", event_id="synthetic-read", synthetic_context=context())


def test_separately_labelled_synthetic_saudi_derivative_can_be_explicitly_enriched_for_staging():
    native = read_order(transport(fixture(True)), order_id="SYN-PUBLIC-AMAZON-ORDER-1")
    before = deepcopy(native)
    result = to_staging_event(native, seller_id="synthetic-seller", event_id="synthetic-read", synthetic_context=context())
    assert result["event"]["currency"] == "SAR"
    assert result["event"]["channel"] == "amazon_sa"
    assert result["event"]["lines"][0]["shipped_quantity"] == 3
    assert result["event"]["lines"][0]["returned_quantity"] == 0
    assert result["synthetic"] is True and result["live_evidence"] is False
    assert "lines.0.returned_quantity" in result["synthetic_fields"]
    assert "lines.0.options" in result["synthetic_fields"]
    assert native == before


@pytest.mark.parametrize("missing", ["cancelled_quantity", "returned_quantity", "options", "variant_id", "listing_id"])
def test_staging_bridge_cannot_silently_fill_unknown_native_fields(missing):
    native = parse_get_order(fixture(True))
    evidence = context()
    del evidence["lines"]["SYN-PUBLIC-AMAZON-LINE-1"][missing]
    with pytest.raises(ReadError, match="synthetic_context_incomplete"):
        to_staging_event(native, seller_id="synthetic-seller", event_id="synthetic-read", synthetic_context=evidence)


def test_staging_requires_explicit_synthetic_marker_and_exact_line_scope():
    native = parse_get_order(fixture(True))
    for evidence in ({"lines": context()["lines"]}, {"synthetic": True, "lines": {}}):
        with pytest.raises(ReadError):
            to_staging_event(native, seller_id="synthetic-seller", event_id="synthetic-read", synthetic_context=evidence)


def test_unknown_counters_and_price_remain_unknown_in_native_read():
    body = fixture()
    del body["order"]["proceeds"]
    del body["order"]["orderItems"][0]["fulfillment"]
    del body["order"]["orderItems"][0]["product"]["price"]
    native = parse_get_order(body)
    assert native["currency"] is None
    assert native["lines"][0]["unit_price"] is None
    assert native["lines"][0]["shipped_quantity"] is None
    assert "lines.0.shipped_quantity" in native["gaps"]
    assert "currency" in native["gaps"]


def test_missing_native_shipment_evidence_blocks_canonical_event_even_with_synthetic_return_context():
    body = fixture(True)
    del body["order"]["orderItems"][0]["fulfillment"]
    with pytest.raises(ReadError, match="native_required_field_unknown"):
        to_staging_event(parse_get_order(body), seller_id="synthetic-seller", event_id="synthetic-read", synthetic_context=context())


@pytest.mark.parametrize("state", [None, "FUTURE_STATE"])
def test_unknown_source_status_stays_unknown(state):
    body = fixture()
    body["order"]["fulfillment"]["fulfillmentStatus"] = state
    native = parse_get_order(body)
    assert native["status"] == "unknown" and native["source_status"] == state


def test_cancellation_request_or_execution_does_not_invent_cancelled_units():
    body = fixture()
    body["order"]["orderItems"][0]["cancellation"] = {"cancellationRequest": {"requester": "BUYER"},
        "cancellationExecution": {"cancelledBy": "MERCHANT"}}
    assert parse_get_order(body)["lines"][0]["cancelled_quantity"] is None


@pytest.mark.parametrize("status,code,retryable", [(401,"authorization_unproven",False), (403,"authorization_unproven",False),
    (404,"order_not_found",False), (429,"rate_limited",True), (500,"provider_unavailable",True), (503,"provider_unavailable",True)])
def test_provider_failures_are_fixed_codes_and_have_no_implicit_retry(status,code,retryable):
    fake = transport({"private": "this body must never escape"}, status=status)
    with pytest.raises(ReadError) as caught:
        read_order(fake, order_id="SYN-PUBLIC-AMAZON-ORDER-1")
    assert str(caught.value) == code
    assert caught.value.retryable is retryable
    assert len(fake.requests) == 1


def test_transport_budget_is_bounded_and_has_no_default_or_substitutable_network_client():
    fake = FakeAmazonTransport([FixtureReply.from_json(200, fixture())], max_requests=1)
    read_order(fake, order_id="SYN-PUBLIC-AMAZON-ORDER-1")
    with pytest.raises(ReadError, match="fixture_request_budget"):
        read_order(fake, order_id="SYN-PUBLIC-AMAZON-ORDER-1")
    for real_or_missing in (None, object()):
        with pytest.raises(ReadError, match="fake_transport_required"):
            read_order(real_or_missing, order_id="SYN-PUBLIC-AMAZON-ORDER-1")


@pytest.mark.parametrize("method,path", [("POST","/orders/2026-01-01/orders/ORDER/cancellation"),
    ("PATCH","/listings/2021-08-01/items"), ("GET","https://example.invalid"), ("GET","/orders/v0/orders/ORDER")])
def test_operation_method_path_allowlist_blocks_unsupported_reads_and_all_writes(method,path):
    fake = transport()
    with pytest.raises(ReadError, match="operation_not_supported"):
        fake.send(method=method, path=path, query=())
    assert fake.requests == []


@pytest.mark.parametrize("order_id", ["../private", "ORDER?x=y", "https://example.invalid", "ORDER/child", "", "X"*201])
def test_identifiers_cannot_change_request_path_or_budget(order_id):
    fake = transport()
    with pytest.raises(ReadError, match="invalid_order_id"):
        read_order(fake, order_id=order_id)
    assert fake.requests == []


def test_response_identity_must_match_requested_order():
    with pytest.raises(ReadError, match="response_order_mismatch"):
        read_order(transport(), order_id="OTHER-SYNTHETIC-ORDER")


@pytest.mark.parametrize("body,content_type,code", [(b"<html>bad</html>","text/html","response_content_type"),
    (b"{bad}","application/json","invalid_json"), (b'{"order":{},"order":{}}',"application/json","invalid_json"),
    (b"x"*(MAX_RESPONSE_BYTES+1),"application/json","response_size_limit")],
    ids=["html", "malformed-json", "duplicate-json-keys", "oversized-response"])
def test_malformed_or_unbounded_responses_fail_closed(body,content_type,code):
    fake = FakeAmazonTransport([FixtureReply(200, body, content_type)])
    with pytest.raises(ReadError, match=code):
        read_order(fake, order_id="SYN-PUBLIC-AMAZON-ORDER-1")


@pytest.mark.parametrize("quantity", [True, -1, 0, "3", 1.5])
def test_native_quantity_validation_is_strict(quantity):
    body = fixture()
    body["order"]["orderItems"][0]["quantityOrdered"] = quantity
    with pytest.raises(ReadError, match="invalid_quantity"):
        parse_get_order(body)


def test_native_duplicate_lines_and_currency_conflicts_are_not_hidden():
    body = fixture()
    body["order"]["orderItems"].append(deepcopy(body["order"]["orderItems"][0]))
    with pytest.raises(ReadError, match="duplicate_line"):
        parse_get_order(body)
    body = fixture()
    body["order"]["orderItems"][0]["product"]["price"]["unitPrice"]["currencyCode"] = "SAR"
    with pytest.raises(ReadError, match="currency_conflict"):
        parse_get_order(body)


def test_unknown_product_identity_is_kept_unknown_instead_of_guessing_from_title():
    body = fixture()
    del body["order"]["orderItems"][0]["product"]["sellerSku"]
    native = parse_get_order(body)
    assert native["lines"][0]["seller_sku"] is None
    assert native["lines"][0]["variant_id"] is None
    assert "lines.0.seller_sku" in native["gaps"]


def test_injected_network_like_subclass_is_refused_before_it_can_run():
    class OtherClient(FakeAmazonTransport):
        def send(self, **kwargs):
            raise AssertionError("a substitutable transport must not execute")
    fake = OtherClient([])
    with pytest.raises(ReadError, match="fake_transport_required"):
        read_order(fake, order_id="SYN-PUBLIC-AMAZON-ORDER-1")


def test_fake_read_does_not_open_a_socket(monkeypatch):
    import socket
    def unexpected_network(*args, **kwargs):
        pytest.fail("fixture read attempted a network connection")
    monkeypatch.setattr(socket, "create_connection", unexpected_network)
    monkeypatch.setattr(socket.socket, "connect", unexpected_network)
    result = read_order(transport(), order_id="SYN-PUBLIC-AMAZON-ORDER-1")
    assert result["live_evidence"] is False


@pytest.mark.parametrize("timestamp", [None, "2026-12-30T12:00:00", "not-a-clock"])
def test_native_source_clock_requires_an_aware_timestamp(timestamp):
    body = fixture()
    body["order"]["lastUpdatedTime"] = timestamp
    with pytest.raises(ReadError, match="invalid_timestamp"):
        parse_get_order(body)


@pytest.mark.parametrize("status", [True, [], "200"])
def test_malformed_status_codes_fail_with_a_fixed_error(status):
    fake = FakeAmazonTransport([FixtureReply(status, b"{}")])
    with pytest.raises(ReadError, match="unexpected_read_status"):
        read_order(fake, order_id="SYN-PUBLIC-AMAZON-ORDER-1")
