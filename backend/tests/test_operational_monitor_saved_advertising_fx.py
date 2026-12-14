"""Synthetic, local-only tests for saved advertising USD/SAR FX snapshots.

The original liabilities source owns values, not this read-only monitor.
Tests do not access banking, online rates, Salla or the general ledger.
"""
import asyncio

import pytest

from operational_monitor_saved_advertising_fx import (
    CATEGORY, COLLECTION, SOURCE_KIND, FIELDS, MAX_ROWS,
    prepared_saved_advertising_fx_reviews,
    collect_saved_advertising_fx_reviews,
)
from operational_monitor_partial_candidate_bridge import candidate_proof

OWNER = "owner-test"
LIABILITY = "ad-liability-1"


def bill(**change):
    row = {
        "user_id": OWNER, "id": LIABILITY, "kind": SOURCE_KIND,
        "original_currency": "USD", "original_amount": 1000.00,
        "exchange_rate_used": 3.7544, "sar_amount": 3754.40,
        "expected_amount": 3840.75,
        "bank_commission_pct_used": 2.3,
        "bank_commission_amount": 86.35,
        "counterparty_name": "PRIVATE_PROVIDER_ACCOUNT",
        "bank_account": "PRIVATE_BANK_ACCOUNT",
        "customer_name": "PRIVATE_CUSTOMER",
    }
    row.update(change)
    return row


def project(rows=None, owner=OWNER):
    return prepared_saved_advertising_fx_reviews(
        [bill()] if rows is None else rows, owner_id=owner
    )


def test_original_usd_rate_snapshot_is_not_compared_against_todays_rate():
    out = project()
    assert out["category"] == CATEGORY
    assert out["coverage"] == "partial" and out["count"] is None
    assert out["observed_count"] == 0 and out["findings"] == []
    assert out["financial_posting_performed"] is False
    assert out["source_reads_performed"] is True


def test_native_sar_bill_requires_zero_fx_rate_and_no_conversion():
    out = project([bill(
        original_currency="SAR", original_amount=5000.0,
        sar_amount=5000.0, exchange_rate_used=0.0,
    )])
    assert out["findings"] == [] and out["count"] is None


def test_rounded_dollar_conversion_one_cent_tolerance_is_not_missing_journal():
    out = project([bill(sar_amount=3754.41)])
    assert out["findings"] == [] and out["count"] is None


def test_mismatched_usd_to_sar_snapshot_is_a_review_not_a_finance_write():
    out = project([bill(sar_amount=3720.00)])
    row = out["findings"][0]
    assert row["status"] == "needs_review"
    assert row["reason_code"] == "advertising_fx_saved_sar_amount_discrepancy"
    assert row["source_id"].startswith("advertising-fx:")
    assert "amount" not in row and "expected_effect" not in row
    assert out["financial_posting_performed"] is False


def test_native_sar_bill_with_unexpected_rate_does_not_create_fx_entry():
    row = project([bill(
        original_currency="SAR", original_amount=500.0,
        sar_amount=500.0, exchange_rate_used=3.7544,
    )])["findings"][0]
    assert row["status"] == "needs_review"
    assert row["reason_code"] == "advertising_sar_bill_unexpected_fx_rate"


@pytest.mark.parametrize("rate", [0.0, "0", -2.0])
def test_usd_bill_without_positive_historical_rate_is_unavailable(rate):
    out = project([bill(exchange_rate_used=rate)])
    assert out["findings"][0]["status"] == "source_unavailable"


@pytest.mark.parametrize("broken", [
    {"original_amount": None},
    {"original_currency": None},
    {"original_currency": "JPY"},
    {"exchange_rate_used": None},
    {"exchange_rate_used": True},
    {"sar_amount": None},
    {"original_amount": float("nan")},
    {"original_amount": -100.00},
    {"exchange_rate_used": float("inf")},
    {"sar_amount": -10},
    {"exchange_rate_used": 200.0},
])
def test_incomplete_or_legacy_fx_snapshots_never_become_zero_source(broken):
    out = project([bill(**broken)])
    item = out["findings"][0]
    assert item["status"] == "source_unavailable"
    assert item["reason_code"] == "advertising_fx_original_snapshot_unavailable"


def test_payment_or_bank_commission_fields_do_not_change_fx_classification():
    # A later bank-fee, payment or bill edit does not authorize recomputing
    # the original locked USD conversion with a new market rate.
    out = project([bill(
        expected_amount=100,
        bank_commission_amount=100,
        bank_commission_pct_used=9.9,
    )])
    assert out["observed_count"] == 0 and out["count"] is None


def test_absent_foreign_bills_is_unknown_not_a_certified_empty_gl():
    out = project(rows=[])
    assert out["observed_count"] == 0 and out["count"] is None
    assert out["coverage"] == "partial"


def test_private_provider_bank_customer_and_currency_amounts_do_not_leak():
    out = project([bill(sar_amount=3720.0)])
    text = repr(out)
    for secret in ("PRIVATE_PROVIDER_ACCOUNT", "PRIVATE_BANK_ACCOUNT",
                   "PRIVATE_CUSTOMER", "3754.4", "3720", "3840.75",
                   "1000", LIABILITY):
        assert secret not in text


@pytest.mark.parametrize("broken", [
    {"user_id": "another-owner"},
    {"kind": "salary"},
    {"id": ""},
    {"id": "unsafe\nidentifier"},
])
def test_wrong_owner_or_non_ad_source_is_rejected(broken):
    with pytest.raises(ValueError):
        project([bill(**broken)])


def test_duplicate_liability_identity_is_rejected():
    with pytest.raises(ValueError):
        project([bill(), bill()])


def test_unbounded_saved_fx_source_fails_closed():
    with pytest.raises(ValueError, match="scope"):
        project([bill(id=f"bill-{i}") for i in range(MAX_ROWS + 1)])


def test_rejected_owner_cannot_scan_saved_fx_source():
    for owner in ("", " ", None, "x" * 257):
        with pytest.raises(ValueError):
            project(rows=[], owner=owner)


def test_candidate_bridge_never_certifies_fx_or_accounting_effect():
    report = project([bill(sar_amount=3720.00)])
    proof, rows = candidate_proof(
        OWNER, report, observed_at="2026-12-14T14:00:00+00:00",
    )
    assert proof["category"] == CATEGORY
    assert proof["source_complete"] is False
    assert proof["effects_complete"] is False
    assert "bank_account" not in rows[0]
    assert "expected_amount" not in rows[0]


class Cursor:
    def __init__(self, docs):
        self.docs = docs
        self.sort_keys = self.limit_count = None
    def sort(self, keys):
        self.sort_keys = keys
        return self
    def limit(self, count):
        self.limit_count = count
        return self
    async def to_list(self, count):
        assert count == self.limit_count
        return self.docs[:count]


class Collection:
    def __init__(self, docs):
        self.docs = docs
        self.query = self.fields = self.timeout = self.cursor = None
    def find(self, query, fields, *, max_time_ms):
        self.query, self.fields, self.timeout = query, fields, max_time_ms
        self.cursor = Cursor(self.docs)
        return self.cursor


class DB:
    def __init__(self, docs):
        self.collection = Collection(docs)
        self.names = []
    def __getitem__(self, name):
        self.names.append(name)
        assert name == COLLECTION
        return self.collection


def test_collector_bounded_owner_bound_metadata_only_and_read_only():
    db = DB([bill(sar_amount=3720.00)])
    out = asyncio.run(collect_saved_advertising_fx_reviews(db, OWNER))
    assert out["category"] == CATEGORY and out["observed_count"] == 1
    assert out["financial_posting_performed"] is False
    assert db.names == [COLLECTION]
    assert db.collection.query == {"user_id": OWNER, "kind": SOURCE_KIND}
    assert db.collection.fields == FIELDS
    assert db.collection.timeout == 1500
    assert db.collection.cursor.sort_keys == [("id", 1)]
    assert db.collection.cursor.limit_count == MAX_ROWS + 1
    for field in ("expected_amount", "bank_account", "customer_name",
                  "bank_commission_amount", "counterparty_name"):
        assert field not in FIELDS


def test_collector_truncated_source_fails_instead_of_showing_zero():
    db = DB([bill(id=f"bill-{i}") for i in range(MAX_ROWS + 1)])
    with pytest.raises(ValueError, match="truncated"):
        asyncio.run(collect_saved_advertising_fx_reviews(db, OWNER))


def test_bad_owner_rejected_before_database_read():
    db = DB([bill()])
    with pytest.raises(ValueError):
        asyncio.run(collect_saved_advertising_fx_reviews(db, " "))
    assert db.names == []
