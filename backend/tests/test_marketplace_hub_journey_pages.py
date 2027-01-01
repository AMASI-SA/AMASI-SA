"""Overlapping native snapshots must not multiply quantities or listed money."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from marketplace_hub.contract import CHANNELS, ContractError
from marketplace_hub.journey import prepare_journey

SELLER = "synthetic-pages-seller"


def binding(channel, *, seller=SELLER, sku="SYN-PAGES-SKU", color="blue"):
    return {"channel": channel, "seller_id": seller, "seller_sku": sku,
            "variant_id": f"SYN-PAGES-VARIANT-{color}", "listing_id": f"SYN-PAGES-LISTING-{color}",
            "options": [{"name": "color", "value": color}, {"name": "size", "value": "large"}],
            "mezan_product_id": f"SYN-PAGES-PRODUCT-{sku}", "mezan_variant_id": f"SYN-PAGES-INTERNAL-{color}",
            "components": [{"component_sku": f"SYN-PAGES-{color.upper()}", "units": 1}]}


def line(channel, *, line_id="SYN-PAGES-LINE", sku="SYN-PAGES-SKU", color="blue", quantity=2, shipped=0, cancelled=0):
    match = binding(channel, sku=sku, color=color)
    return {"external_line_id": line_id, "seller_sku": sku, "quantity": quantity,
            "shipped_quantity": shipped, "cancelled_quantity": cancelled, "returned_quantity": 0,
            "unit_price": "12.00", **{key: deepcopy(match[key]) for key in ("variant_id", "listing_id", "options")}}


def order(channel, *, order_id="SYN-PAGES-ORDER", package_id=None, status="confirmed", lines=None):
    return {"external_order_id": order_id, "package_id": package_id, "status": status,
            "currency": "SAR", "occurred_at": "2026-12-29T12:00:00Z", "fulfillment": "merchant",
            "lines": deepcopy(lines) if lines is not None else [line(channel)]}


def page(channel, records):
    return {"channel": channel, "source_version": "synthetic-pages-public-dto-seam",
            "country_evidence": "synthetic_saudi_fixture", "complete": None,
            "observed_at": "2026-12-30T12:00:00Z", "gaps": ["synthetic_source_not_authorization"],
            "records": deepcopy(records)}


def metadata(records, *, revision=1):
    unique = {(row["external_order_id"], row.get("package_id")): row for row in records}
    return {"synthetic": True, "records": [{
        "external_order_id": key[0], "package_id": key[1],
        "event_id": f"synthetic-pages-{key[0]}-{key[1]}-r{revision}", "synthetic_revision": revision,
        "fields": {}, "lines": [],
    } for key in unique]}


def prepare(channel, records, *, seller=SELLER, revision=1, mappings=None):
    return prepare_journey(channel, seller, page(channel, records),
        mappings or [binding(channel, seller=seller), binding(channel, seller=seller, color="red")],
        synthetic_enrichment=metadata(records, revision=revision),
        approved_context={"approved": True, "synthetic": True, "channel": channel, "seller_id": seller,
            "shipping_quote": {"amount": "2.00", "currency": "SAR"},
            "settlement_policy": {"commission": "1.00", "tax": "0.50", "other_fees": "0.25", "product_cost": "5.00", "currency": "SAR"}})


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("price_representation", ["12", "12.0", "12.0000"])
def test_overlapping_pages_count_two_units_and_twenty_four_once(channel, price_representation):
    first = page(channel, [order(channel)])
    second = deepcopy(first)
    second["observed_at"] = "2026-12-31T12:00:00Z"
    second["records"][0]["lines"][0]["unit_price"] = price_representation
    second["records"][0]["lines"][0]["options"].reverse()
    before = deepcopy([first, second])
    result = prepare(channel, first["records"] + second["records"])
    assert len(result["orders"]) == len(result["allocator_requests"]) == 1
    assert result["summary"]["units"] == 2
    assert result["summary"]["listed_gross"] == "24.00"
    assert result["summary"]["duplicate_records"] == 1
    assert result["summary"]["unknown_orders"] == result["summary"]["held_orders"] == 0
    assert result["allocator_requests"][0]["demands"] == [{"component_sku": "SYN-PAGES-BLUE", "required_units": 2}]
    assert result["orders"][0]["impact"]["settlement"]["gross_listed"] == "24.00"
    assert [first, second] == before


@pytest.mark.parametrize("channel", CHANNELS)
def test_reordered_lines_options_and_repeated_identical_line_are_not_added(channel):
    lines = [line(channel, quantity=1), line(channel, line_id="SYN-PAGES-SECOND", quantity=1)]
    first = order(channel, lines=lines)
    second = deepcopy(first)
    second["lines"].reverse()
    for row in second["lines"]:
        row["options"].reverse()
    second["lines"].append(deepcopy(second["lines"][0]))
    result = prepare(channel, [first, second])
    assert len(result["orders"]) == 1
    assert len(result["orders"][0]["effective_order"]["lines"]) == 2
    assert result["summary"]["units"] == 2 and result["summary"]["listed_gross"] == "24.00"
    assert result["allocator_requests"][0]["demands"][0]["required_units"] == 2


@pytest.mark.parametrize("channel", CHANNELS)
def test_partially_shipped_overlap_preserves_full_listed_total_and_only_open_demand(channel):
    native = order(channel, status="partially_shipped", lines=[line(channel, shipped=1)])
    result = prepare(channel, [native, deepcopy(native)])
    assert result["orders"][0]["match_status"] == "matched"
    assert result["summary"]["units"] == 2 and result["summary"]["listed_gross"] == "24.00"
    assert result["allocator_requests"][0]["demands"] == [{"component_sku": "SYN-PAGES-BLUE", "required_units": 1}]


@pytest.mark.parametrize("defect", ["quantity", "unknown_options", "duplicate_line_conflict"])
def test_conflicting_identity_holds_only_that_order_and_emits_explicit_held_revision(defect):
    channel = "amazon_sa"
    first = order(channel)
    other = deepcopy(first)
    if defect == "quantity":
        other["lines"][0]["quantity"] = 3
    elif defect == "unknown_options":
        other["lines"][0]["options"] = None
    else:
        conflicting_line = deepcopy(other["lines"][0])
        conflicting_line["unit_price"] = "13.00"
        other["lines"].append(conflicting_line)
    good = order(channel, order_id="SYN-PAGES-INDEPENDENT", lines=[line(channel, color="red")])
    result = prepare(channel, [first, other, good], revision=2)
    by_order = {row["external_order_id"]: row for row in result["orders"]}
    held = by_order[first["external_order_id"]]
    assert held["match_status"] == "held" and "native_identity_conflict" in held["hold_reasons"]
    assert by_order[good["external_order_id"]]["match_status"] == "matched"
    requests = {row["external_order_id"]: row for row in result["allocator_requests"]}
    assert requests[first["external_order_id"]]["match_status"] == "held"
    assert requests[first["external_order_id"]]["synthetic_revision"] == 2
    assert requests[first["external_order_id"]]["demands"] == []
    assert requests[good["external_order_id"]]["demands"] == [{"component_sku": "SYN-PAGES-RED", "required_units": 2}]
    assert result["summary"]["units"] is result["summary"]["listed_gross"] is None
    assert result["summary"]["known_units_subtotal"] == 2
    assert result["summary"]["known_listed_gross_subtotal"] == "24.00"
    assert result["summary"]["unknown_orders"] == result["summary"]["held_orders"] == 1
    reversed_result = prepare(channel, [good, other, first], revision=2)
    assert {row["external_order_id"]: row for row in reversed_result["allocator_requests"]} == requests
    assert held["provenance"]["field_sources"]["review_required"] == "journey_identity_conflict"


def test_price_normalization_cannot_round_away_distinct_native_evidence():
    first = order("amazon_sa")
    second = deepcopy(first)
    second["lines"][0]["unit_price"] = "12.004"
    result = prepare("amazon_sa", [first, second])
    assert result["orders"][0]["match_status"] == "held"
    assert result["summary"]["units"] is result["summary"]["listed_gross"] is None
    assert result["allocator_requests"][0]["demands"] == []


@pytest.mark.parametrize("missing", ["unit_price", "currency", "quantity"])
def test_unproved_money_or_quantity_remains_unknown_in_summary(missing):
    native = order("amazon_sa")
    target = native if missing == "currency" else native["lines"][0]
    target[missing] = None
    result = prepare("amazon_sa", [native])
    assert result["summary"]["listed_gross"] is None
    assert result["summary"]["unknown_orders"] == 1
    assert result["native_gaps"] == ["synthetic_source_not_authorization"]


def test_absent_order_evidence_does_not_publish_known_zero_totals_or_counts():
    result = prepare("amazon_sa", [])
    assert result["summary"]["order_count"] == 0
    for key in ("units", "listed_gross", "known_units_subtotal", "known_listed_gross_subtotal", "unknown_orders", "held_orders"):
        assert result["summary"][key] is None


@pytest.mark.parametrize("second_page_start", [0, 25])
def test_two_full_fifty_record_pages_are_bounded_and_deduplicated_before_totals(second_page_start):
    first = [order("amazon_sa", order_id=f"SYN-PAGES-BOUNDED-{index:03}") for index in range(50)]
    second = [order("amazon_sa", order_id=f"SYN-PAGES-BOUNDED-{index:03}") for index in range(second_page_start, second_page_start + 50)]
    result = prepare("amazon_sa", first + second)
    expected_orders = 50 + second_page_start
    assert result["summary"]["order_count"] == len(result["allocator_requests"]) == expected_orders
    assert result["summary"]["duplicate_records"] == 50 - second_page_start
    assert result["summary"]["units"] == 2 * expected_orders
    assert result["summary"]["listed_gross"] == ("1200.00" if second_page_start == 0 else "1800.00")


def test_two_full_pages_with_fifty_unknown_prices_do_not_create_zero_gross():
    first = [order("amazon_sa", order_id=f"SYN-PAGES-UNKNOWN-{index:03}") for index in range(50)]
    for row in first:
        row["lines"][0]["unit_price"] = None
    result = prepare("amazon_sa", first + deepcopy(first))
    assert result["summary"]["order_count"] == result["summary"]["duplicate_records"] == 50
    assert result["summary"]["units"] == 100
    assert result["summary"]["listed_gross"] is result["summary"]["known_listed_gross_subtotal"] is None
    assert result["summary"]["unknown_orders"] == 50


def test_proved_zero_price_is_known_and_distinct_from_missing_price():
    native = order("amazon_sa")
    native["lines"][0]["unit_price"] = "0.00"
    result = prepare("amazon_sa", [native])
    assert result["summary"]["listed_gross"] == result["summary"]["known_listed_gross_subtotal"] == "0.00"
    assert result["summary"]["unknown_orders"] == 0


def test_two_hundred_one_raw_records_are_rejected_before_unbounded_aggregation():
    native = order("amazon_sa")
    with pytest.raises(ContractError, match="journey_native_records_invalid"):
        prepare("amazon_sa", [deepcopy(native) for _ in range(201)])
