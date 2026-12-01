"""New full capture after an unpaid order forecast: no new money identity."""
from copy import deepcopy
import pytest

from operational_payment_direct_provider import InitialCaptureHold, apply_first_provider_capture
from operational_provider_fees import provider_projection
from test_operational_payment_direct_provider import normalized, state, STAMP


def forecast():
    s = state()
    payment = normalized()
    payment["order_created_at"] = "2026-11-24T20:40:00+03:00"
    engine = s["engine"]
    from datetime import date
    p = provider_projection(payment, engine["provider_fee_inputs"]["policies"], date(2026, 11, 24))
    p["confirmed_receivable"] = "0.00"
    engine["provider_reports"]["provider:order1"] = deepcopy(p)
    engine["obligations"]["provider:order1"] = {
        "id": "provider:order1", "kind": "provider", "party_type": "provider", "party_id": "tabby",
        "currency": "SAR", "direction": "receivable", "expected": p["expected_receivable"],
        "confirmed": "0.00", "business_date": "2026-11-24", "projection": deepcopy(p)}
    engine["order_versions"]["order1"] = "2026-11-24T20:45:00+03:00"
    return s, payment


def post(s, payment, *, enabled=True):
    return apply_first_provider_capture(s, order_id="order1", order_number="10001",
                                        normalized=payment, as_of=STAMP, allow_zero_forecast=enabled)


def test_unpaid_forecast_posts_once_without_changing_opening_or_bank():
    s, payment = forecast()
    before = deepcopy(s)
    assert post(s, payment)["status"] == "posted"
    assert s["engine"]["obligations"]["provider:order1"]["confirmed"] == "300.00"
    assert s["engine"]["obligations"]["provider:order1"]["expected"] == "0.00"
    assert s["engine"]["facts"]["capture:native1"]["amount"] == "300.00"
    assert s["openings"] == before["openings"] and s["movements"] == before["movements"]
    assert s["engine"]["as_of"] == before["engine"]["as_of"]
    saved = deepcopy(s)
    assert post(s, payment)["status"] == "already_posted"
    assert s == saved


def test_default_existing_rejection_is_preserved():
    s, payment = forecast()
    before = deepcopy(s)
    with pytest.raises(InitialCaptureHold):
        post(s, payment, enabled=False)
    assert s == before


@pytest.mark.parametrize("conflict", ["confirmed", "report", "gross", "split", "suffix", "manual",
                                      "prior_movement", "old_capture", "version", "allocated", "refund"])
def test_forecast_admission_never_reinterprets_prior_money(conflict):
    s, payment = forecast()
    engine = s["engine"]
    key = "provider:order1"
    if conflict == "confirmed":
        engine["obligations"][key]["confirmed"] = "1.00"
    elif conflict == "report":
        engine["provider_reports"][key]["confirmed_receivable"] = "1.00"
    elif conflict == "gross":
        payment["gross"] = payment["captures"][0]["amount"] = "301.00"
    elif conflict == "split":
        engine["facts"]["provider_split:order1"] = {"order_id": "order1"}
    elif conflict == "suffix":
        engine["obligations"][key + ":tamara"] = {"confirmed": "20.00"}
    elif conflict == "manual":
        s["customer_collections"] = [{"order_id": "order1", "status": "confirmed",
                                      "destination_type": "bank", "amount": "1.00"}]
    elif conflict == "prior_movement":
        s["movements"] = [{"order_id": "order1", "amount": "1.00"}]
    elif conflict == "old_capture":
        payment["captures"][0]["captured_at"] = "2026-11-24T20:49:00+03:00"
    elif conflict == "version":
        engine["order_versions"]["order1"] = "2026-11-24T21:00:00+03:00"
    elif conflict == "allocated":
        s["movements"] = [{"allocations": [{"obligation_id": key, "amount": "1.00"}]}]
    else:
        payment["refunds"] = [{"id": "ref", "amount": "1.00"}]
    before = deepcopy(s)
    with pytest.raises(InitialCaptureHold):
        post(s, payment)
    assert s == before
