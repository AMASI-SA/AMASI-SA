"""Offline boundary contracts for the explicitly synthetic KSA adapters."""
from copy import deepcopy
from datetime import datetime

import pytest

from marketplace_hub.adapters import noon, trendyol


@pytest.fixture(params=[noon, trendyol], ids=["noon_ksa", "trendyol_ksa"])
def adapter(request):
    return request.param


def normalized(adapter, payload=None):
    return adapter.normalize(
        payload if payload is not None else adapter.synthetic_payload(),
        seller_id="synthetic-seller-a", event_id="synthetic-event-1",
    )


def test_synthetic_fixture_reaches_canonical_order_and_options(adapter):
    result = normalized(adapter)
    assert result["channel"] == adapter.CHANNEL
    assert result["seller_id"] == "synthetic-seller-a"
    assert result["event_id"] == "synthetic-event-1"
    assert result["external_order_id"] == "SYN-ORDER-1001"
    assert result["currency"] == "SAR"
    assert result["fulfillment"] == "merchant"
    assert result["status"] == "confirmed"
    assert datetime.fromisoformat(result["occurred_at"]).utcoffset() is not None
    line = result["lines"][0]
    assert line["external_line_id"] == "SYN-LINE-1"
    assert line["quantity"] == 2
    assert line["variant_id"] == "SYN-VARIANT-BLUE"
    assert line["options"] == [{"name": "اللون", "value": "أزرق"}]
    assert line["unit_price"] == "49.90"


def test_fixtures_and_normalization_do_not_alias_mutable_input(adapter):
    first = adapter.synthetic_payload()
    expected = deepcopy(first)
    result = normalized(adapter, first)
    result["lines"][0]["options"][0]["value"] = "changed"
    assert first == expected
    first["order"]["lines"][0]["quantity"] = 999
    assert adapter.synthetic_payload() == expected


@pytest.mark.parametrize("price", [None, "0.00", "10.25"])
def test_unknown_money_stays_distinct_from_known_zero(adapter, price):
    payload = adapter.synthetic_payload()
    payload["order"]["lines"][0]["unit_price"] = price
    assert normalized(adapter, payload)["lines"][0]["unit_price"] == price


@pytest.mark.parametrize("price", ["NaN", "Infinity", "-1.00", "0.001", 10.25, True, ""])
def test_malformed_or_lossy_money_is_rejected(adapter, price):
    payload = adapter.synthetic_payload()
    payload["order"]["lines"][0]["unit_price"] = price
    with pytest.raises(ValueError):
        normalized(adapter, payload)


@pytest.mark.parametrize("quantity", [None, True, 1.5, "2", -1, 0, 100001])
def test_quantity_is_a_positive_bounded_integer(adapter, quantity):
    payload = adapter.synthetic_payload()
    payload["order"]["lines"][0]["quantity"] = quantity
    with pytest.raises(ValueError):
        normalized(adapter, payload)


@pytest.mark.parametrize("field,value", [("shipped_quantity", -1), ("shipped_quantity", True), ("shipped_quantity", 3), ("returned_quantity", 1), ("cancelled_quantity", 3)])
def test_invalid_fulfillment_counters_are_rejected(adapter, field, value):
    payload = adapter.synthetic_payload()
    payload["order"]["lines"][0][field] = value
    with pytest.raises(ValueError):
        normalized(adapter, payload)


@pytest.mark.parametrize("timestamp", [None, "2026-12-30", "2026-12-30T10:00:00", "not-a-time", 1798624800])
def test_missing_or_naive_timestamp_is_rejected(adapter, timestamp):
    payload = adapter.synthetic_payload()
    payload["order"]["updated_at"] = timestamp
    with pytest.raises(ValueError):
        normalized(adapter, payload)


@pytest.mark.parametrize("field,value", [("schema", "unknown"), ("synthetic", False), ("country_code", "TR"), ("country_code", "AE")])
def test_unverified_live_or_non_sa_payloads_are_rejected(adapter, field, value):
    payload = adapter.synthetic_payload()
    payload[field] = value
    with pytest.raises(ValueError):
        normalized(adapter, payload)


def test_missing_required_identity_is_not_fabricated(adapter):
    payload = adapter.synthetic_payload()
    del payload["order"]["lines"][0]["id"]
    with pytest.raises(ValueError):
        normalized(adapter, payload)


def test_duplicate_line_identity_is_not_collapsed(adapter):
    payload = adapter.synthetic_payload()
    payload["order"]["lines"].append(deepcopy(payload["order"]["lines"][0]))
    with pytest.raises(ValueError):
        normalized(adapter, payload)


def test_missing_status_is_explicitly_unknown(adapter):
    payload = adapter.synthetic_payload()
    del payload["order"]["status"]
    assert normalized(adapter, payload)["status"] == "unknown"
    payload["order"]["status"] = "future-provider-state"
    assert normalized(adapter, payload)["status"] == "unknown"


@pytest.mark.parametrize("scenario,status,counters", [
    ("split_shipment", "partially_shipped", (1, 0, 0)),
    ("partial_return", "partially_returned", (2, 0, 1)),
    ("cancelled", "cancelled", (0, 2, 0)),
])
def test_synthetic_lifecycle_scenarios_preserve_line_counters(adapter, scenario, status, counters):
    result = normalized(adapter, adapter.synthetic_payload(scenario))
    assert result["status"] == status
    line = result["lines"][0]
    assert tuple(line[key] for key in ("shipped_quantity", "cancelled_quantity", "returned_quantity")) == counters


def test_unknown_scenario_fails_instead_of_silently_changing_fixture(adapter):
    with pytest.raises(ValueError):
        adapter.synthetic_payload("unsupported")


def test_seller_account_identity_is_supplied_by_trusted_caller(adapter):
    payload = adapter.synthetic_payload()
    payload["seller_id"] = "untrusted-other-seller"
    assert normalized(adapter, payload)["seller_id"] == "synthetic-seller-a"


def test_trendyol_cannot_accept_a_noon_fixture():
    with pytest.raises(ValueError):
        trendyol.normalize(noon.synthetic_payload(), seller_id="synthetic-seller", event_id="synthetic-event")
