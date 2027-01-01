"""Synthetic-only Amazon.sa normalization contract; never calls Amazon."""
from copy import deepcopy

import pytest

from marketplace_hub.adapters.amazon import normalize, synthetic_payload


def normal(payload=None):
    return normalize(payload or synthetic_payload(), seller_id="synthetic-seller-a", event_id="synthetic-event-a")


def test_synthetic_current_orders_response_keeps_line_identity_and_options():
    event = normal()
    assert event["channel"] == "amazon_sa"
    assert event["seller_id"] == "synthetic-seller-a"
    assert event["external_order_id"] == "SYN-AMZ-ORDER-1"
    assert event["event_id"] == "synthetic-event-a"
    assert event["occurred_at"] == "2026-12-30T12:00:00+00:00"
    assert event["status"] == "confirmed"
    assert event["currency"] == "SAR"
    assert event["fulfillment"] == "merchant"
    assert event["lines"] == [{
        "external_line_id": "SYN-AMZ-LINE-1", "seller_sku": "SYN-AMZ-BLUE",
        "variant_id": None, "listing_id": None, "title": "منتج اصطناعي أزرق",
        "quantity": 2, "shipped_quantity": 0, "cancelled_quantity": 0,
        "returned_quantity": 0, "unit_price": "57.50",
        "options": [{"name": "اللون", "value": "أزرق"}],
    }]


@pytest.mark.parametrize("scenario,status,shipped,cancelled", [
    ("baseline", "confirmed", 0, 0),
    ("split_shipment", "partially_shipped", 1, 0),
    ("shipped", "shipped", 2, 0),
    ("cancelled", "cancelled", 0, 2),
])
def test_fulfillment_scenarios_keep_cumulative_line_quantities(scenario, status, shipped, cancelled):
    event = normal(synthetic_payload(scenario))
    assert event["status"] == status
    assert event["lines"][0]["shipped_quantity"] == shipped
    assert event["lines"][0]["cancelled_quantity"] == cancelled


def test_platform_fulfillment_stays_distinct_from_merchant_stock():
    payload = synthetic_payload()
    payload["response"]["order"]["fulfillment"]["fulfilledBy"] = "AMAZON"
    assert normal(payload)["fulfillment"] == "platform"


@pytest.mark.parametrize("status", [None, "FUTURE_STATUS"])
def test_unknown_status_is_not_reclassified_as_a_valid_operational_state(status):
    payload = synthetic_payload()
    payload["response"]["order"]["fulfillment"]["fulfillmentStatus"] = status
    assert normal(payload)["status"] == "unknown"


def test_absent_price_remains_unknown_and_does_not_become_zero():
    payload = synthetic_payload()
    del payload["response"]["order"]["orderItems"][0]["product"]["price"]
    assert normal(payload)["lines"][0]["unit_price"] is None


def test_no_variant_or_named_option_is_guessed_from_title_or_asin():
    payload = synthetic_payload()
    payload["synthetic_evidence"]["options"]["SYN-AMZ-LINE-1"] = []
    line = normal(payload)["lines"][0]
    assert line["options"] == []
    assert line["variant_id"] is None
    assert line["listing_id"] is None


@pytest.mark.parametrize("timestamp", ["2026-12-30T12:00:00", "invalid", None])
def test_invalid_or_naive_source_clock_is_rejected(timestamp):
    payload = synthetic_payload()
    payload["response"]["order"]["lastUpdatedTime"] = timestamp
    with pytest.raises(ValueError):
        normal(payload)


@pytest.mark.parametrize("quantity", [-1, 0, True, 1.5, "2"])
def test_ordered_quantity_is_a_positive_integer(quantity):
    payload = synthetic_payload()
    payload["response"]["order"]["orderItems"][0]["quantityOrdered"] = quantity
    with pytest.raises(ValueError):
        normal(payload)


@pytest.mark.parametrize("quantity", [-1, True, 1.5, "1", 3])
def test_fulfilled_quantity_cannot_exceed_ordered_or_change_type(quantity):
    payload = synthetic_payload()
    payload["response"]["order"]["orderItems"][0]["fulfillment"]["quantityFulfilled"] = quantity
    with pytest.raises(ValueError):
        normal(payload)


def test_missing_fulfillment_count_is_not_defaulted_to_zero():
    payload = synthetic_payload()
    del payload["response"]["order"]["orderItems"][0]["fulfillment"]["quantityFulfilled"]
    with pytest.raises(ValueError):
        normal(payload)


@pytest.mark.parametrize("amount", ["NaN", "Infinity", "-0.01", True, 57.5])
def test_nonfinite_negative_or_binary_float_money_is_rejected(amount):
    payload = synthetic_payload()
    payload["response"]["order"]["orderItems"][0]["product"]["price"]["unitPrice"]["amount"] = amount
    with pytest.raises(ValueError):
        normal(payload)


def test_currency_conflict_is_not_treated_as_sar():
    payload = synthetic_payload()
    payload["response"]["order"]["orderItems"][0]["product"]["price"]["unitPrice"]["currencyCode"] = "USD"
    with pytest.raises(ValueError):
        normal(payload)


def test_other_amazon_marketplace_is_not_accepted_as_saudi():
    payload = synthetic_payload()
    payload["response"]["order"]["salesChannel"]["marketplaceId"] = "A2VIGQ35RCS4UG"
    with pytest.raises(ValueError):
        normal(payload)


def test_plain_api_response_cannot_silently_become_simulation_evidence():
    with pytest.raises(ValueError):
        normal(synthetic_payload()["response"])


def test_missing_return_evidence_is_not_claimed_to_mean_zero_returns():
    payload = synthetic_payload()
    del payload["synthetic_evidence"]["returned_quantities"]["SYN-AMZ-LINE-1"]
    with pytest.raises(ValueError):
        normal(payload)


def test_cancellation_request_is_not_an_executed_cancellation():
    payload = synthetic_payload()
    payload["response"]["order"]["orderItems"][0]["cancellation"] = {
        "cancellationRequest": {"isBuyerRequestedCancel": True},
    }
    event = normal(payload)
    assert event["status"] == "confirmed"
    assert event["lines"][0]["cancelled_quantity"] == 0


def test_duplicate_lines_are_rejected_instead_of_losing_one():
    payload = synthetic_payload()
    payload["response"]["order"]["orderItems"].append(deepcopy(payload["response"]["order"]["orderItems"][0]))
    with pytest.raises(ValueError):
        normal(payload)


def test_normalization_and_fixture_factory_do_not_mutate_inputs_or_share_state():
    payload = synthetic_payload()
    before = deepcopy(payload)
    event = normal(payload)
    event["lines"][0]["options"][0]["value"] = "changed"
    assert payload == before
    assert synthetic_payload() == before


def test_partial_return_is_not_fabricated_as_an_amazon_fulfillment_status():
    with pytest.raises(ValueError):
        synthetic_payload("partial_return")
