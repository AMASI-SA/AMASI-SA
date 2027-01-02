"""Rate-limit refusal remains distinct from incomplete or accepted captures."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import sys
from types import ModuleType, SimpleNamespace

import pytest

from competitor_observatory.collector import NetworkEvidence
from competitor_observatory.https_worker import _transport_result
from competitor_observatory.provider_limits import observed_rate_limit, retry_after_seconds
from competitor_observatory.result_validation import RemoteEvidenceError, validate_remote_result


CONFIG = {"version": 1, "profiles": [{"id": "fixture", "host": "shop.example",
    "store_name": "Synthetic", "allowed_hosts": ["shop.example"],
    "list_paths": ["/most-Sales-products", "/category/[a-z]+"]}]}
SOURCE = {"url": "https://shop.example/most-Sales-products", "profile_id": "fixture",
          "sort": "best_selling", "scope_kind": "global", "source_values": []}
SCOPE = hashlib.sha256(json.dumps([]).encode()).hexdigest()


def limited_capture():
    return {"url": SOURCE["url"], "products": [], "complete": False, "sort_verified": False,
        "evidence": {"observation_facts": {"version": 1,
            "binding": {"source": "product.index.sales", "source_values": [], "sort": "", "selected_sort": ""},
            "errors": [{"kind": "list_http_error", "source": "sales", "sort": None,
                        "scope_key": SCOPE, "status": 429}],
            "malformed_cards": 0, "pending_requests": 0, "end_reason": "batch_failed"}}}


def rejection(result, source=SOURCE):
    with pytest.raises(RemoteEvidenceError) as error:
        validate_remote_result("collection", result, source, CONFIG)
    return error.value.code


def test_observed_429_facts_are_reported_as_rate_limited_without_acceptance():
    result = limited_capture()
    original = deepcopy(result)
    assert rejection(result) == "remote_provider_rate_limited"
    assert result == original


def test_429_survives_transport_redaction_without_headers_or_arbitrary_text():
    result = limited_capture()
    error = result["evidence"]["observation_facts"]["errors"][0]
    error.update(retry_after_seconds=9999, headers={"authorization": "private-marker"}, message="private-marker")
    transferred = _transport_result(result)
    assert rejection(transferred) == "remote_provider_rate_limited"
    assert transferred["evidence"]["observation_facts"]["errors"][0]["retry_after_seconds"] == 9999
    assert "private-marker" not in json.dumps(transferred)


def test_navigation_refusal_is_rejected_as_rate_limited_without_inventing_dom_facts():
    result = {"url": SOURCE["url"], "products": [], "evidence": {"provider_refusal": {
        "kind": "navigation_http_error", "status": 429, "retry_after_seconds": 3600,
        "headers": {"authorization": "private-marker"}}}}
    transferred = _transport_result(result)
    assert "observation_facts" not in transferred["evidence"]
    assert rejection(transferred) == "remote_provider_rate_limited"
    assert "private-marker" not in json.dumps(transferred)
    limited, delay = observed_rate_limit(transferred)
    assert limited and delay == 3600
    transferred["url"] = "https://shop.example/category/other"
    assert rejection(transferred) != "remote_provider_rate_limited"


@pytest.mark.parametrize("change", ["other_scope", "other_source", "wrong_destination", "bool_status", "pending"])
def test_unbound_or_malformed_errors_cannot_be_labeled_as_this_source_rate_limit(change):
    result = limited_capture()
    facts = result["evidence"]["observation_facts"]
    if change == "other_scope":
        facts["errors"][0]["scope_key"] = "a" * 64
    elif change == "other_source":
        facts["errors"][0]["source"] = "categories"
    elif change == "wrong_destination":
        result["url"] = "https://shop.example/category/other"
    elif change == "bool_status":
        facts["errors"][0]["status"] = True
    else:
        facts["pending_requests"] = 1
    assert rejection(result) != "remote_provider_rate_limited"


@pytest.mark.parametrize("status", [403, 404, 500, 503])
def test_other_http_errors_retain_incomplete_capture_classification(status):
    result = limited_capture()
    result["evidence"]["observation_facts"]["errors"][0]["status"] = status
    assert rejection(result) == "remote_capture_incomplete"


class LimitedResponse:
    url = "https://shop.example/products?source=sales"
    status = 429
    request = type("Request", (), {"resource_type": "fetch"})()

    async def all_headers(self):
        return {"retry-after": "3600", "authorization": "must-not-be-copied"}


def test_network_evidence_retains_only_normalized_wait_directive_without_retrying():
    network = NetworkEvidence()
    asyncio.run(network.observe(LimitedResponse()))
    assert network.failed and network.responses == []
    assert network.errors == [{"kind": "list_http_error", "source": "sales", "sort": None,
        "scope_key": SCOPE, "status": 429, "retry_after_seconds": 3600}]


@pytest.mark.parametrize("value,expected", [("0", 0), (" 120\t", 120), ("9999", 9999),
    (str(2 ** 64), 2 ** 64), ("Wed, 01 Jan 2031 12:00:03 GMT", 3),
    ("Wed, 01 Jan 2031 11:59:00 GMT", 0)])
def test_wait_directives_are_not_shortened(value, expected):
    assert retry_after_seconds(value, now=datetime(2031, 1, 1, 12, tzinfo=timezone.utc)) == expected


@pytest.mark.parametrize("value", [None, True, [], "", "-1", "1.5", "NaN", "١٢٠", "1e3", "9" * 129])
def test_unsupported_directives_are_not_guessed(value):
    assert retry_after_seconds(value) is None


@pytest.mark.parametrize("error", [None, [], {"kind": "unsafe-text"},
    {"kind": "list_http_error", "status": 429, "source": [], "scope_key": SCOPE}])
def test_transport_keeps_unknown_error_payloads_private(error):
    result = limited_capture()
    result["evidence"]["observation_facts"]["errors"] = [error]
    assert _transport_result(result)["evidence"]["observation_facts"]["errors"] == [{"kind": "list_failure"}]


@pytest.mark.asyncio
async def test_document_429_stops_browser_without_loading_or_inventing_product_proof(monkeypatch):
    from competitor_observatory import collector
    calls = []
    class Page:
        url = SOURCE["url"]
        def on(self, *args):
            pass
        async def goto(self, *args, **kwargs):
            calls.append("navigate")
            return LimitedResponse()
        def locator(self, *args):
            raise AssertionError("429 must not start DOM collection")
    class Context:
        async def route_web_socket(self, *args):
            pass
        async def route(self, *args):
            pass
        async def new_page(self):
            return Page()
    class Browser:
        async def new_context(self, **kwargs):
            return Context()
        async def close(self):
            calls.append("close")
    async def launch(**kwargs):
        return Browser()
    class Runtime:
        async def __aenter__(self):
            return SimpleNamespace(chromium=SimpleNamespace(launch=launch))
        async def __aexit__(self, *args):
            pass
    module = ModuleType("playwright.async_api")
    module.async_playwright = Runtime
    monkeypatch.setitem(sys.modules, "playwright.async_api", module)
    async def resolve(hosts):
        return {host: ["93.184.216.34"] for host in hosts}
    monkeypatch.setattr(collector, "resolve_public_hosts", resolve)
    result = await collector.preview_source(SOURCE["url"], CONFIG)
    assert calls == ["navigate", "close"]
    assert not result["supported"] and not result["sort_verified"] and result["sample"] == []
    assert "observation_facts" not in result["evidence"]
    assert result["evidence"]["provider_refusal"] == {
        "kind": "navigation_http_error", "status": 429, "retry_after_seconds": 3600}
