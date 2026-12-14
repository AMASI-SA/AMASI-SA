"""Real Mezan original operational-bank seal parity, no financial write.

The isolated synthetic and Mongo tests validate a document made with the
monitor's digest; these tests also compare with the ACTUAL existing
operational_driver_bank_statements.seal implementation. The only output is
a read-only review candidate.
"""
from copy import deepcopy

from operational_driver_bank_statements import seal
from operational_monitor_saved_bank_receipts import (
    EXCLUDE_SEAL, _digest, prepared_saved_bank_receipt_reviews,
)


def bank():
    return {
        "_id":"operational-bank-movement:"+"a"*64,
        "id":"operational-bank-movement:"+"a"*64,
        "user_id":"owner",
        "source":"operational_driver_bank_statement",
        "financial_source":"operational",
        "bank_account_id":"bank-1",
        "bank_identity_source":"mz2_financial_accounts",
        "bank_identity_version":2,
        "started_at":"2026-12-01T00:00:00+03:00",
        "file_id":"operational-bank-file:"+"b"*64,
        "file_hash":"c"*64, "row_no":1, "row_hash":"d"*64,
        "movement_date":"2026-12-12",
        "amount":"70.00","currency":"SAR","direction":"in",
        "reference":"PROTECTED-BANK-REF", "description":"PROTECTED-ACCOUNT-HOLDER",
        "explicit_provider":None,"suggested_provider":None,
        "status":"unclassified",
    }


def saved():
    return {"_id":"owner","owner_id":"owner","status":"active",
            "started_at":"2026-12-01T00:00:00+03:00"}


def test_original_courier_bank_seal_is_identical_to_monitor_recomputed_fingerprint():
    row=bank()
    original=seal(row)
    monitoring=_digest({k:v for k,v in row.items() if k not in EXCLUDE_SEAL})
    assert original==monitoring
    row["seal"]=original
    before=deepcopy(row)
    scan=prepared_saved_bank_receipt_reviews(saved(),[row],owner_id="owner")
    assert scan["category"]=="bank_transfers"
    assert scan["observed_count"]==1
    assert scan["coverage"]=="partial"
    assert scan["count"] is None
    assert scan["findings"][0]["amount"]=="70.00"
    assert "PROTECTED-BANK-REF" not in repr(scan)
    assert "PROTECTED-ACCOUNT-HOLDER" not in repr(scan)
    assert row==before


def test_existing_original_bank_seal_ignores_status_but_monitor_never_repeats_consumed_receipt():
    row=bank()
    original=seal(row)
    row["status"]="consumed"
    assert seal(row)==original
    row["seal"]=original
    try:
        prepared_saved_bank_receipt_reviews(saved(),[row],owner_id="owner")
    except ValueError as error:
        assert "scope" in str(error)
    else:
        raise AssertionError("consumed saved bank receipt cannot be pending again")


def test_saved_bank_amount_changed_after_original_seal_cannot_still_be_valid():
    row=bank()
    row["seal"]=seal(row)
    row["amount"]="99.00"
    try:
        prepared_saved_bank_receipt_reviews(saved(),[row],owner_id="owner")
    except ValueError as error:
        assert "seal" in str(error)
    else:
        raise AssertionError("tampered bank amount cannot pass original seal")
