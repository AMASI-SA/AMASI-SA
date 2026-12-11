"""The order detail's fully paid provider balance is the payment authority."""
from copy import deepcopy

import pytest

from operational_provider_capture_batches import PENDING_FIELD
from operational_provider_transaction_evidence import normalize_operational_payment
from operational_provider_transaction_evidence import load_transaction_rows
from operational_payment_evidence import _instant
from operational_balance_engine import reconcile
from operational_provider_dates import verified_original_obligation
from order_engine.mapper import map_salla_order
from test_operational_balance_native_payment_evidence import native
from test_operational_balance_sources import NOW, START, order


def paid_source(method="tamara_installment"):
    source = order(**native(method))
    raw = source["raw_by_source"]["salla_direct"]
    raw["updated_at"] = NOW
    raw["payment_methods"][0].pop("transaction_reference")
    source.update(order_id="100", salla_order_id="100", order_status="بإنتظار المراجعة")
    return source, raw


def normalize(source, raw, rows=()):
    return normalize_operational_payment(raw, "SAR", raw["total"], raw["created_at"], NOW,
        owner="owner", order_number="10", provider_order_id="100", rows=rows, source=source)


@pytest.mark.parametrize("method", ["tamara_installment", "tabby_installment", "mada", "credit_card", "emkan_installment", "paypal"])
def test_page_paid_needs_neither_transaction_reference_nor_gateway_timestamp(method):
    source, raw = paid_source(method)
    dto = map_salla_order(raw)
    assert dto.payment.source_balance.paid == "300.00"
    assert dto.payment.source_balance.remaining == "0.00"
    original = deepcopy(source)
    payment, issues = normalize(source, raw)
    assert issues == []
    assert payment["order_page_balance"]["recognition_basis"] == "order_page_paid_v1"
    assert payment["order_page_balance"]["paid"] == "300.00"
    assert not payment.get("captures")
    assert "transaction_reference" not in payment["order_page_balance"]
    assert source == original


def test_prior_capture_retry_marker_and_unrelated_transaction_rows_cannot_override_paid_page():
    source, raw = paid_source()
    source[PENDING_FIELD] = {"status": "pending", "reason": "capture_timestamp_missing"}
    payment, issues = normalize(source, raw, rows=[{"native_transaction_batch": "irrelevant malformed history"}])
    assert issues == []
    assert payment["order_page_balance"]["recognition_basis"] == "order_page_paid_v1"


@pytest.mark.parametrize("amounts", [("150.00", "150.00"), ("100.00", "200.00")])
def test_optional_repeated_gateway_reference_never_vetoes_the_paid_page(amounts):
    source, raw = paid_source()
    template = raw["payment_methods"][0]
    raw["payment_methods"] = [{**template, "amount": amount, "transaction_reference": "optional-repeat"}
                              for amount in amounts]
    dto = map_salla_order(raw)
    assert dto.payment.source_balance.paid == "300.00"
    payment, issues = normalize(source, raw)
    assert not issues and payment["order_page_balance"]["paid"] == "300.00"
    assert not payment.get("captures")


@pytest.mark.parametrize("source_version", [NOW, "2026-10-06T12:00:00Z"])
def test_fulfillment_pending_uses_the_same_current_source_gate_as_order_details(source_version):
    source, raw = paid_source()
    source["g47_salla_snapshot"] = {"component_pending": True, "source_updated_at": source_version}
    payment, issues = normalize(source, raw)
    assert issues == []
    assert payment["order_page_balance"]["recognition_basis"] == "order_page_paid_v1"


@pytest.mark.parametrize("paid,due,status", [("0.00", "300.00", "under_review"),
    ("150.00", "150.00", "under_review"), ("300.00", "0.00", "awaiting_payment")])
def test_unpaid_partial_or_waiting_orders_do_not_become_fully_paid(paid, due, status):
    source, raw = paid_source()
    raw["status"] = {"slug": status}
    raw["payment_methods"][0]["amount"] = paid
    for action in raw["payment_actions"].values():
        action["paid_amount"] = {"amount": paid, "currency": "SAR"}
    raw["payment_actions"]["remaining_action"]["remaining_amount"] = due
    payment, _ = normalize(source, raw)
    assert not payment or payment.get("order_page_balance", {}).get("recognition_basis") != "order_page_paid_v1"


def active():
    return {"owner_id": "owner", "status": "active", "started_at": START,
            "openings": {}, "movements": [], "requests": {}}


@pytest.mark.parametrize("paid_at,day,basis", [
    (None, "2026-10-06", "order_creation_date"),
    ("2026-10-06T22:30:00+00:00", "2026-10-07", "native_payment_date"),
])
def test_full_payment_posts_once_on_payment_or_order_date_and_keeps_order_date(paid_at, day, basis):
    source, raw = paid_source()
    if paid_at:
        raw["payment"] = {"method": "tamara_installment", "paid_at": paid_at}
    payment, issues = normalize(source, raw)
    assert not issues
    observed = {"id": "100", "order_number": "10", "currency": "SAR", "payment": payment,
                "created_at": raw["created_at"], "updated_at": NOW}
    result = reconcile(active(), {"orders": [observed]}, NOW)
    row = result["engine"]["obligations"]["provider:100"]
    assert (row["confirmed"], row["business_date"], row["business_date_basis"]) == ("300.00", day, basis)
    assert row["order_created_at"] == raw["created_at"]
    assert not any(key.startswith("capture:") for key in result["engine"]["facts"])
    assert not result["movements"] and not result["openings"]
    replay = reconcile(result, {"orders": [observed]}, "2026-10-08T12:00:00Z")
    assert replay["engine"]["obligations"] == result["engine"]["obligations"]
    assert replay["engine"]["facts"] == result["engine"]["facts"]
    assert verified_original_obligation(result, observed, "provider:100", row, NOW)


def test_fully_paid_page_does_not_require_additional_historical_capture_review(monkeypatch):
    source, raw = paid_source()
    payment, _ = normalize(source, raw)
    original = active()
    original["engine"] = {"as_of": NOW, "facts": {}, "obligations": {}}
    def forbidden(*args, **kwargs):
        raise AssertionError("No extra payment verification after Order Details says fully paid")
    monkeypatch.setattr("operational_order_page_payment.late_payment_blocks", forbidden)
    observed = {"id": "100", "order_number": "10", "currency": "SAR", "payment": payment,
                "created_at": raw["created_at"], "updated_at": NOW}
    result = reconcile(original, {"orders": [observed]}, NOW)
    assert result["engine"]["obligations"]["provider:100"]["confirmed"] == "300.00"


@pytest.mark.asyncio
async def test_fully_paid_page_requires_no_extra_transaction_collection_read():
    _, raw = paid_source()
    class NoExtraReads:
        def __getitem__(self, name):
            raise AssertionError("Fully paid Order Details needs no extra read: " + name)
    actual = await load_transaction_rows(NoExtraReads(), "owner", [raw], _instant(START), _instant(NOW),
                                         to_instant=_instant, max_rows=20000)
    assert not actual
