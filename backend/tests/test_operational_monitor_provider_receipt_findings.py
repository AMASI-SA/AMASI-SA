"""Provider receipt exceptions become partial, review-only monitor rows."""
from copy import deepcopy

import pytest

from operational_monitor_provider_receipt_findings import project_one_provider_receipt
from operational_monitor_snapshot_publisher import normalize

OWNER = "owner"
RECEIPT = "voucher-10000"
STAMP = "2026-12-14T10:00:00+03:00"


def proof(**other):
    base = dict(owner_id=OWNER, category="settlements", observed_at=STAMP,
                source_complete=False, effects_complete=False, source_available=True,
                source_digest="a" * 64, effects_digest="b" * 64)
    return dict(base, **other)


def result(status="posted", **other):
    row = dict(enabled=True, status=status, receipt_recorded=True,
               provider="tamara", amount="9500.00", currency="SAR",
               statement_verified=True if status in ("posted", "linked") else None,
               journal_verified=True if status == "posted" else None,
               financial_posting_performed=False, count=None)
    row.update(other)
    return row


def project(row, **kwargs):
    return project_one_provider_receipt(owner_id=OWNER, receipt_id=RECEIPT,
                                        readback=row, **kwargs)


@pytest.mark.parametrize("status", ["posted", "waiting_statement", "recorded_on_account"])
def test_verified_receipt_states_are_not_false_missing_journal_findings(status):
    item = project(result(status))
    assert item["findings"] == [] and item["observed_count"] == 0
    assert item["coverage"] == "partial" and item["count"] is None
    assert item["source_reads_performed"] is False and item["financial_posting_performed"] is False


def test_linked_receipt_is_only_pending_settlement_not_missing_financial_journal():
    item = project(result("linked"))
    assert item["findings"][0]["status"] == "pending_settlement"
    assert item["findings"][0]["reason_code"] == "accountant_receipt_settlement_not_posted"
    assert item["findings"][0]["amount"] == "9500.00"


@pytest.mark.parametrize("row", [
    result("posted", journal_verified=None),
    result("posted", journal_verified=False),
    result("posted", statement_verified=None),
    result("linked", statement_verified=None),
])
def test_saved_posted_or_linked_marker_without_verified_evidence_stays_open(row):
    finding = project(row)["findings"][0]
    assert finding["status"] == "needs_review"
    assert finding["reason_code"] == "provider_receipt_state_unverified"
    assert finding["amount"] == "9500.00"


@pytest.mark.parametrize("reason", [
    "posted_receipt_journal_evidence_absent", "receipt_duplicate",
    "account_receipt_native_overlap", "receipt_journal_reversed",
    "receipt_journal_leg_conflict",
])
def test_verified_review_preserves_original_bank_amount_and_reason(reason):
    readback = result("needs_review", reason_code=reason, customer_phone="PRIVATE-1234",
                      bank_message="PRIVATE-BANK-MESSAGE", bank_account_id="PRIVATE-BANK-ID")
    before = deepcopy(readback)
    item = project(readback)
    assert readback == before
    assert item["coverage"] == "partial" and item["observed_count"] == 1
    row = item["findings"][0]
    assert row["status"] == "needs_review" and row["reason_code"] == reason
    assert row["amount"] == "9500.00" and row["currency"] == "SAR"
    assert "PRIVATE" not in repr(item)
    assert row["source_id"].startswith("provider-bank-receipt:")
    assert len(row["source_id"]) < 180
    # Output can be stored under the existing settlement monitor schema,
    # but the adapter NEVER claims complete source/effect enumeration.
    snap = normalize(proof(), item["findings"])
    assert snap["header"]["coverage"] == "partial"
    assert snap["header"]["count"] == 1
    assert snap["rows"][0]["status"] == "needs_review"


def test_unknown_source_remains_unavailable_and_not_a_missing_receipt():
    item = project(result("source_unavailable", receipt_recorded=None,
                          provider=None, amount=None, currency=None))
    row = item["findings"][0]
    assert row["status"] == "source_unavailable"
    assert "amount" not in row and "currency" not in row
    assert item["count"] is None


def test_disabled_reader_never_creates_a_certified_zero():
    item = project(dict(enabled=False))
    assert item["coverage"] == "unavailable" and item["observed_count"] is None
    assert item["count"] is None and item["findings"] == []


@pytest.mark.parametrize("bad", [
    result("not_posted"), result("posted", receipt_recorded=None),
    result("posted", receipt_recorded=False), result("unrecognized"),
])
def test_unexpected_or_unproved_status_cannot_certify_posting_or_missing(bad):
    row = project(bad)["findings"][0]
    assert row["status"] == "needs_review"
    assert row["reason_code"] == "provider_receipt_state_unverified"


@pytest.mark.parametrize("bad", [
    result("needs_review", amount="-1.00"), result("needs_review", amount="1.001"),
    result("needs_review", amount="inf"), result("needs_review", amount="0.00"),
    result("needs_review", currency="USD"), result("needs_review", provider="unknown"),
    result("needs_review", receipt_recorded=None),
])
def test_unproved_amount_and_currency_are_omitted_from_findings(bad):
    row = project(bad)["findings"][0]
    assert row["status"] == "needs_review"
    assert "amount" not in row and "currency" not in row


def test_untrusted_reason_code_never_becomes_an_unbounded_display_string():
    bad = result("needs_review", reason_code="<PRIVATE>\n" + "x" * 3000)
    row = project(bad)["findings"][0]
    assert row["reason_code"] == "provider_receipt_evidence_unverified"
    assert "PRIVATE" not in repr(row)


def test_same_owner_receipt_identity_stable_and_other_owner_separate():
    original = project(result("needs_review", reason_code="receipt_duplicate"))["findings"][0]
    second = project_one_provider_receipt(owner_id="other-owner", receipt_id=RECEIPT,
                                          readback=result("needs_review", reason_code="receipt_duplicate"))["findings"][0]
    assert original["source_id"] != second["source_id"]
    assert original["source_id"] == project(result("needs_review", reason_code="receipt_duplicate"))["findings"][0]["source_id"]


@pytest.mark.parametrize("owner,receipt", [("owner", ""), ("", "voucher-10000"),
                                           ("owner", " x "), ("owner", "x" * 161)])
def test_invalid_owner_and_receipt_scope_rejected(owner, receipt):
    with pytest.raises(ValueError):
        project_one_provider_receipt(owner_id=owner, receipt_id=receipt, readback=result())
