"""First partial capture: keep financial identity, original date and gross due."""
from copy import deepcopy
from datetime import date
import pytest

from operational_payment_direct_provider import InitialCaptureHold, apply_first_provider_capture
from operational_payment_native_partial_proof import validate_native_partial, REASON
from operational_provider_capture_batches import build_batch
from operational_provider_transaction_evidence import VERSION
from test_operational_payment_direct_provider import normalized, state, STAMP
from test_operational_balance_provider_forecast_direct import forecast


def partial():
    payment = normalized(amount="100.00")
    payment["paid_observation"] = {"amount": "100.00", "source": "canonical_salla_order", "is_capture": False}
    return payment


def post(s, p, *, enabled=True, forecast_allowed=True):
    return apply_first_provider_capture(s, order_id="order1", order_number="10001",
        normalized=p, as_of=STAMP, allow_zero_forecast=forecast_allowed, allow_native_partial=enabled)


@pytest.mark.parametrize("scanned", [False, True])
def test_first_partial_books_only_proved_amount_and_replays(scanned):
    s, p = forecast() if scanned else (state(), normalized())
    p.update(captures=partial()["captures"], paid_observation=partial()["paid_observation"])
    before = deepcopy(s)
    result = post(s, p)
    assert result["status"] == "posted"
    key = "provider:order1"
    row = s["engine"]["obligations"][key]
    assert row["confirmed"] == "100.00"
    from decimal import Decimal
    assert Decimal(row["expected"]) == Decimal(row["projection"]["expected_receivable"]) - Decimal("100.00")
    assert s["engine"]["facts"]["capture:native1"]["amount"] == "100.00"
    assert s["openings"] == before["openings"] and s["movements"] == before["movements"]
    assert s["engine"]["as_of"] == before["engine"]["as_of"]
    saved = deepcopy(s)
    assert post(s, p)["status"] == "already_posted"
    assert s == saved


@pytest.mark.parametrize("block", ["disabled", "missing_observation", "split", "existing_capture"])
def test_partial_does_not_relax_other_financial_gates(block):
    s, p = state(), partial()
    if block == "missing_observation":
        p.pop("paid_observation")
    elif block == "split":
        p["split"] = {"proof": "ambiguous"}
    elif block == "existing_capture":
        post(s, p)
        p["captures"] = [{"id": "second", "amount": "150.00", "captured_at": p["captures"][0]["captured_at"]}]
        p["paid_observation"]["amount"] = "150.00"
    before = deepcopy(s)
    with pytest.raises(InitialCaptureHold):
        post(s, p, enabled=block != "disabled")
    assert s == before


def evidence():
    p = partial()
    cap = p["captures"][0]
    raw = {"id": "order1", "reference_id": "10001", "created_at": p["order_created_at"],
           "currency": "SAR", "total": {"amount": "300.00", "currency": "SAR"},
           "payment": {"method": "tabby", "status": "paid", "reference": cap["id"],
                       "paid_at": cap["captured_at"], "paid_amount": "100.00"},
           "status": "in_progress"}
    # Fixture isolates the independent batch comparison. Source-current
    # admission has its own tests and is mocked only in this unit suite.
    source = {"user_id": "merchant1", "order_number": "10001", "order_id": "order1",
              "raw_by_source": {"salla_direct": raw}}
    ev = {"schema": VERSION, "provider_order_id": "order1", "provider": "tabby",
          "transaction_id": "tx1", "reference": cap["id"], "status": "paid",
          "paid_at": cap["captured_at"], "currency": "SAR", "amount": "100.00"}
    batch = build_batch([{"transaction_id": "tx1", "fingerprint": "proof1",
                          "native_transaction_evidence": ev}],
                        owner="merchant1", order_number="10001", provider_order_id="order1")
    return source, batch, p


@pytest.mark.parametrize("block", ["valid", "tampered", "wrong_owner", "pending", "wrong_amount", "second_tx"])
def test_native_batch_independently_corroborates_only_one_exact_partial(monkeypatch, block):
    monkeypatch.setattr("operational_payment_native_partial_proof.provider_order_page_current", lambda *a, **k: True)
    source, batch, p = evidence()
    rows = [batch]
    if block == "tampered":
        batch["native_transaction_batch"]["digest"] = "invalid"
    elif block == "wrong_owner":
        batch["user_id"] = "other"
    elif block == "pending":
        source["salla_provider_capture_pending"] = "acquiring"
    elif block == "wrong_amount":
        p["captures"][0]["amount"] = "101.00"
    elif block == "second_tx":
        ev = deepcopy(batch["native_transaction_batch"]["rows"][0]["native_transaction_evidence"][0])
        ev["transaction_id"] = "tx2"
        rows.append(build_batch([{"transaction_id": "tx2", "fingerprint": "proof2",
                                  "native_transaction_evidence": ev}],
                                owner="merchant1", order_number="10001", provider_order_id="order1"))
    args = dict(owner="merchant1", order_id="order1", order_number="10001", normalized=p, as_of=STAMP)
    if block == "valid":
        assert validate_native_partial(source, rows, **args)
    else:
        with pytest.raises(InitialCaptureHold, match=REASON):
            validate_native_partial(source, rows, **args)
