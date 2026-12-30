"""Synthetic rounding cases through the real builder and outgoing preflight."""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
import json

from integrations.qoyod_manual.send import (
    _build_invoice_payload,
    _preflight_qoyod_invoice_payload,
)


CENT = Decimal("0.01")


def _document_total(lines):
    """Independent decimal subtotal plus document VAT, using emitted JSON."""
    subtotal = Decimal("0")
    taxable = {}
    for line in lines:
        net = (
            Decimal(str(line["quantity"])) * Decimal(str(line["unit_price"]))
            - Decimal(str(line.get("discount", 0)))
        ).quantize(CENT, rounding=ROUND_HALF_UP)
        rate = Decimal(str(line["tax_percent"]))
        subtotal += net
        taxable[rate] = taxable.get(rate, Decimal("0")) + net
    tax = sum(
        (base * rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)
        for rate, base in taxable.items()
    )
    return (subtotal + tax).quantize(CENT, rounding=ROUND_HALF_UP)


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
