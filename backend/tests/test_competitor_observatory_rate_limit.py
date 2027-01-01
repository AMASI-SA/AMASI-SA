"""Rate-limit refusal remains distinct from incomplete or accepted captures."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json

import pytest

from competitor_observatory.collector import NetworkEvidence
from competitor_observatory.https_worker import _transport_result
from competitor_observatory.provider_limits import retry_after_seconds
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
