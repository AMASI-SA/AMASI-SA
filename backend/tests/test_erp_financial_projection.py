"""Synthetic immutable approval projection; no source/business writes."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from erp_order_source.financial_projection import describe_manual_receipt


OWNER = "synthetic-financial-owner-2457"
STAMP = "2026-12-15T21:00:00.000000+00:00"
POLICY = "employee_manual_receipt_approval_v1"
PRIVATE = "SYNTHETIC_PRIVATE_RECEIPT_TOKEN_2457"


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), default=str).encode()).hexdigest()


def decision(**snapshot_changes):
    snapshot = {"id": "review-2457", "user_id": OWNER, "assignment_id": "assignment-2457",
                "driver_id": "driver-2457", "order_id": "60001", "order_number": "60002",
                "amount": "115.00", "currency": "SAR", "payment_method": "bank_transfer",
                "bank_account_id": "bank-2457", "revision": 1, "status": "pending",
                "submitted_at": "2026-12-15T20:58:00+00:00", "receipt_reference": PRIVATE,
                "receipt_url": "https://synthetic.invalid/" + PRIVATE,
                "driver_name_snapshot": PRIVATE, "review_note": PRIVATE}
    snapshot.update(snapshot_changes)
    identity = digest([OWNER, POLICY, snapshot.get("id") or snapshot["assignment_id"],
                       snapshot.get("revision", 1)])
    row = {"_id": identity, "user_id": OWNER, "kind": "decision", "decision": "approved",
           "approval_policy": POLICY, "actor_id": "employee-2457", "at": STAMP,
           "note": PRIVATE, "review_snapshot": snapshot, "fact": None, "posting_status": "queued",
           "result": {"decision": "approved", "state": "manually_approved", "financial_source": "manual",
                      "event_id": identity, "review_id": snapshot.get("id")}}
    row["seal"] = digest({key: value for key, value in row.items() if key not in
                          {"_id", "seal", "fact", "posting_status", "posting_note", "posting_result", "posted_at"}})
    return row


def test_approved_receipt_exports_original_financial_identity_before_worker_posts():
    row = decision()
    before = deepcopy(row)
    result = describe_manual_receipt(row, owner_id=OWNER)
    assert result["status"] == "documentary"
    event = result["document"]
    assert event["kind"] == "collection"
    assert event["source_record_id"] == row["_id"]
    assert event["revision"] == row["seal"]
    assert event["amount"] == "115.00" and event["currency"] == "SAR"
    assert event["approved_at"] == STAMP and event["executed_at"] is None
    assert event["time_basis"] == "approval"
    assert event["order"] == {"id": "60001", "number": "60002"}
    assert event["party"] == {"type": "store_driver", "id": "driver-2457"}
    assert event["destination"] == {"type": "bank", "id": "bank-2457"}
    assert event["basis"]["policy"] == POLICY
    assert event["basis"]["kind"] == "employee_manual_attestation"
    assert PRIVATE not in json.dumps(result)
    assert row == before


@pytest.mark.parametrize("posting_status", ["queued", "pending_accounting", "posted", "future_worker_status"])
def test_later_worker_metadata_never_changes_approved_event_or_revision(posting_status):
    row = decision()
    expected = describe_manual_receipt(row, owner_id=OWNER)
    row.update(posting_status=posting_status, fact={"unknown": PRIVATE}, posted_at=STAMP,
               posting_result={"private": PRIVATE}, posting_note=PRIVATE)
    assert describe_manual_receipt(row, owner_id=OWNER) == expected


@pytest.mark.parametrize("changes,code", [
    ({"amount": "-1.00"}, "amount_invalid"),
    ({"amount": True}, "amount_invalid"),
    ({"amount": "0.001"}, "amount_invalid"),
    ({"amount": "NaN"}, "amount_invalid"),
    ({"currency": "USD"}, "currency_unsupported"),
    ({"bank_account_id": None}, "destination_missing"),
    ({"driver_id": None}, "party_missing"),
    ({"order_id": None}, "order_identity_missing"),
    ({"payment_method": "card_terminal"}, "payment_method_unsupported"),
])
def test_missing_financial_evidence_is_a_fixed_per_event_diagnostic(changes, code):
    row = decision(**changes)
    result = describe_manual_receipt(row, owner_id=OWNER)
    assert result == {"status": "diagnostic", "source_record_id": row["_id"], "code": code}
    assert PRIVATE not in json.dumps(result)


@pytest.mark.parametrize("field,value", [
    ("amount", "116.00"), ("bank_account_id", "different-bank"),
    ("order_id", "other-order"), ("driver_id", "other-driver"),
])
def test_changed_sealed_financial_snapshot_is_rejected(field, value):
    row = decision()
    row["review_snapshot"][field] = value
    assert describe_manual_receipt(row, owner_id=OWNER)["code"] == "decision_invalid"


def test_foreign_owner_and_forged_original_id_are_never_accepted():
    row = decision()
    assert describe_manual_receipt(row, owner_id="foreign-owner")["code"] == "scope_invalid"
    row["_id"] = "f" * 64
    assert describe_manual_receipt(row, owner_id=OWNER)["code"] == "decision_identity_invalid"


def test_missing_or_changed_optional_contact_and_receipt_metadata_is_not_an_eligibility_gate():
    # The signed approval snapshot remains the source. No current customer or
    # receipt file lookup is needed to recover its approved amount/destination.
    row = decision(driver_name_snapshot=None, receipt_reference=None, receipt_url=None, review_note=None)
    assert describe_manual_receipt(row, owner_id=OWNER)["status"] == "documentary"


def test_absent_display_order_number_uses_the_proven_original_order_id():
    result = describe_manual_receipt(decision(order_number=None), owner_id=OWNER)
    assert result["status"] == "documentary"
    assert result["document"]["order"] == {"id": "60001", "number": "60001"}


def test_original_approval_is_documentary_until_transfer_identity_and_ar_semantics_are_proved():
    from erp_order_source.financial_projection import project_manual_receipt
    row = decision()
    result = project_manual_receipt(row, owner_id=OWNER)
    assert result == {"status": "diagnostic", "source_record_id": row["_id"], "code": "transfer_identity_unproven"}
    assert PRIVATE not in json.dumps(result)
    assert describe_manual_receipt(row, owner_id=OWNER)["document"]["party_role"] == "receipt_responsible_driver"
