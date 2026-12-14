"""Mutable catalogue labels cannot invalidate an unchanged receipt responsibility."""
from copy import deepcopy

import pytest
from fastapi import HTTPException

from operational_balance_service import _apply_refreshed_party_names
from operational_balance_store import digest
from operational_driver_responsibility import (
    ERROR, checked, pending_for_review, register_pending,
)


def pending():
    state = {"owner_id": "owner", "status": "active", "started_at": "2026-11-01T00:00:00+00:00",
             "engine": {"obligations": {}, "issues": []}}
    delivered = "2026-11-03T12:00:00+00:00"
    delivery = {"schema": "operational_delivery_event_v1", "assignment_id": "assignment",
                "order_id": "order", "order_number": "1", "party_id": "driver",
                "party_type": "store_driver", "currency": "SAR", "delivered_at": delivered,
                "order_created_at": "2026-11-02T00:00:00+00:00"}
    common = {"user_id": "owner", "assignment_id": "assignment", "order_id": "order",
              "order_number": "1", "driver_id": "driver", "currency": "SAR",
              "payment_method": "bank_transfer", "amount": "200.00"}
    review = {**common, "id": "review", "status": "pending"}
    collection = {**common, "id": "collection", "cod_custody_amount": "0.00",
                  "amount_source": "unified_orders.remaining_amount", "collected_at": delivered}
    key, _ = register_pending(state, delivery, review, collection, event_id="delivery-event",
                              cutoff=state["started_at"], as_of=delivered)
    return state, key, delivery, review, collection


def test_refresh_and_rename_leave_original_responsibility_proof_valid_without_rewriting_it():
    state, key, delivery, review, collection = pending()
    original = deepcopy(state["engine"]["obligations"][key])
    for label in ("Original display name", "Updated display name"):
        _apply_refreshed_party_names(state, {"store_driver": {"driver": label}})
        row = state["engine"]["obligations"][key]
        before_read = deepcopy(state)
        assert checked(row, "owner") == original["responsibility_source"]
        assert pending_for_review(state, delivery, review, collection) == key
        assert state == before_read
        assert {k: v for k, v in row.items() if k != "name"} == original
        assert row["name"] == label


@pytest.mark.parametrize("field,value", [
    ("confirmed", "199.00"), ("original_amount", "199.00"), ("party_id", "other-driver"),
    ("order_id", "other-order"), ("currency", "USD"), ("direction", "payable"),
    ("expected", "1.00"), ("allocation_mode", "account"), ("responsibility_status", "released"),
    ("extra_financial_effect", "unproved"),
])
def test_display_name_compatibility_does_not_hide_financial_or_identity_changes(field, value):
    state, key, *_ = pending()
    row = state["engine"]["obligations"][key]
    row.update(name="Refreshed display name", **{field: value})
    with pytest.raises(HTTPException) as error:
        checked(row, "owner")
    assert error.value.detail["code"] == ERROR


def test_existing_full_row_seal_with_a_name_remains_valid_without_resealing():
    state, key, *_ = pending()
    row = state["engine"]["obligations"][key]
    row["name"] = "Previously sealed display name"
    row["responsibility_seal"] = digest({k: v for k, v in row.items() if k != "responsibility_seal"})
    original = deepcopy(row)
    assert checked(row, "owner") == original["responsibility_source"]
    assert row == original
