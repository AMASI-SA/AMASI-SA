"""Synthetic rounding cases through the real builder and outgoing preflight."""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
import json

import pytest

from integrations.qoyod_manual.send import (
    _build_invoice_payload,
    _preflight_qoyod_invoice_payload,
    ManualSendRefused,
)


CENT = Decimal("0.01")


def _document_total(lines):
    """Independent decimal subtotal plus document VAT, using emitted JSON."""
    subtotal = Decimal("0")
    tax = Decimal("0")
    for line in lines:
        net = (
            Decimal(str(line["quantity"])) * Decimal(str(line["unit_price"]))
            - Decimal(str(line.get("discount", 0)))
        )
        rate = Decimal(str(line["tax_percent"]))
        subtotal += net
        tax += net * rate / 100
    return (
        subtotal.quantize(CENT, rounding=ROUND_HALF_UP)
        + tax.quantize(CENT, rounding=ROUND_HALF_UP)
    )


def _canon():
    return {
        "order_number": "900009201",
        "order_id": "900009201",
        "currency": "SAR",
        "total_amount": 6.92,
        "shipping_amount": 0,
        "cod_fee_amount": 0,
        "items": [
            {"sku": "synthetic-a", "name": "A", "quantity": 5,
             "unit_price": 1, "total": 5.77},
            {"sku": "synthetic-b", "name": "B", "quantity": 1,
             "unit_price": 1, "total": 1.15},
        ],
    }


def test_lrm_chooses_representable_two_cent_adjustment_before_wire_preflight():
    canon = _canon()
    original = deepcopy(canon)
    payload, expected, _ = _build_invoice_payload(
        canon=canon,
        contact_id=1,
        line_resolutions={"synthetic-a": 101, "synthetic-b": 102},
        settings={"qoyod_tax_percent": 15},
        send_date_iso="2026-12-01",
    )
    assert expected == 6.92

    result = _preflight_qoyod_invoice_payload(
        payload, salla_total=6.92, prepaid_products=2,
    )
    outgoing = json.loads(json.dumps(payload))["invoice"]["line_items"]

    assert _document_total(outgoing) == Decimal("6.92")
    assert result["qoyod_predicted_total"] == 6.92
    assert result["difference"] == 0
    assert [line["product_id"] for line in outgoing] == [101, 102]
    assert [line["quantity"] for line in outgoing] == [5, 1]
    assert all(line["tax_percent"] == 15 for line in outgoing)
    for line in outgoing:
        for field in ("unit_price", "discount"):
            amount = Decimal(str(line[field]))
            assert amount >= 0
            assert amount == amount.quantize(CENT)
    assert canon == original


@pytest.mark.parametrize("line_total", ["5.73", "5.74", "5.76", "5.77"])
def test_both_residual_directions_reach_the_real_wire_tolerance(line_total):
    canon = _canon()
    canon["items"][0]["total"] = float(line_total)
    target = Decimal(line_total) + Decimal("1.15")
    canon["total_amount"] = float(target)
    payload, _, _ = _build_invoice_payload(
        canon=canon, contact_id=1,
        line_resolutions={"synthetic-a": 101, "synthetic-b": 102},
        settings={"qoyod_tax_percent": 15}, send_date_iso="2026-12-01",
    )
    result = _preflight_qoyod_invoice_payload(
        payload, salla_total=float(target), prepaid_products=2,
    )
    outgoing = json.loads(json.dumps(payload))["invoice"]["line_items"]
    actual = _document_total(outgoing)
    assert abs(actual - target) <= CENT
    assert Decimal(str(result["qoyod_predicted_total"])) == actual
    assert Decimal(str(result["difference"])) == actual - target


def test_wire_repair_preserves_free_gift_and_separate_shipping():
    canon = _canon()
    canon["items"].append({
        "sku": "synthetic-gift", "name": "Gift", "quantity": 2,
        "unit_price": 0, "total": 0,
    })
    canon["shipping_amount"] = 2.30
    canon["total_amount"] = 9.22
    original = deepcopy(canon)
    payload, _, _ = _build_invoice_payload(
        canon=canon, contact_id=1,
        line_resolutions={
            "synthetic-a": 101, "synthetic-b": 102, "synthetic-gift": 103,
        },
        settings={"qoyod_tax_percent": 15, "default_shipping_product_id": 901},
        send_date_iso="2026-12-01",
    )
    non_products_before = deepcopy(payload["invoice"]["line_items"][2:])
    _preflight_qoyod_invoice_payload(payload, salla_total=9.22, prepaid_products=3)
    outgoing = json.loads(json.dumps(payload))["invoice"]["line_items"]
    assert _document_total(outgoing) == Decimal("9.22")
    assert len(outgoing) == 4
    assert [line["product_id"] for line in outgoing] == [101, 102, 103, 901]
    assert [line["quantity"] for line in outgoing] == [5, 1, 2, 1]
    assert outgoing[2:] == non_products_before
    assert outgoing[2]["unit_price"] == outgoing[2]["discount"] == 0
    assert outgoing[3]["unit_price"] == 2.30
    assert outgoing[3]["discount"] == 0.30
    assert all(line["tax_percent"] == 15 for line in outgoing)
    assert canon == original


@pytest.mark.parametrize("target, predicted", [
    ("114.99", "115.00"), ("115.01", "115.00"),
    ("114.98", "114.99"), ("114.97", None), ("115.02", None),
])
def test_wire_preflight_keeps_the_inclusive_one_halalah_boundary(target, predicted):
    payload = {"invoice": {"line_items": [{
        "product_id": 101, "quantity": 1, "unit_price": 100,
        "discount": 0, "tax_percent": 15,
    }]}}
    if predicted is not None:
        result = _preflight_qoyod_invoice_payload(payload, salla_total=float(target))
        difference = Decimal(predicted) - Decimal(target)
        assert abs(difference) <= CENT
        assert Decimal(str(result["difference"])) == difference
        assert _document_total(payload["invoice"]["line_items"]) == Decimal(predicted)
    else:
        with pytest.raises(ManualSendRefused) as caught:
            _preflight_qoyod_invoice_payload(payload, salla_total=float(target))
        assert caught.value.code == "qoyod_preflight_total_mismatch"
        assert abs(Decimal(str(caught.value.extra["difference"]))) > CENT
