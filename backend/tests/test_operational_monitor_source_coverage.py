"""Safety contract for review-only accounting monitor source coverage."""
import pytest

from operational_monitor_read_model import CATEGORIES
from operational_monitor_saved_worker import CATEGORIES as SAVED_CATEGORIES
from operational_monitor_partial_candidate_bridge import ALLOWED_CANDIDATES
from operational_monitor_source_coverage import coverage_contract


UNCONNECTED = frozenset({
    "supplier_payments", "inventory", "pos_receipts", "providers",
    "gateway_fees", "commissions", "expenses", "advertising", "payroll",
    "custody", "taxes", "fx", "other",
})


def test_declared_monitor_taxonomy_has_exact_25_categories_without_duplicates():
    assert len(CATEGORIES) == 25
    assert len(set(CATEGORIES)) == 25
    assert len(SAVED_CATEGORIES) == 12
    assert frozenset(SAVED_CATEGORIES) == ALLOWED_CANDIDATES
    assert frozenset(CATEGORIES) - frozenset(SAVED_CATEGORIES) == UNCONNECTED


def test_read_only_contract_never_claims_complete_or_missing_zero():
    report = coverage_contract()
    assert report["category_count"] == 25
    assert report["saved_adapter_declared_count"] == 12
    assert report["no_saved_adapter_count"] == 13
    assert report["certified_missing_count"] is None
    assert report["source_reads_performed"] is False
    assert report["financial_posting_performed"] is False
    assert report["production_activation_authorized"] is False
    assert len(report["categories"]) == 25
    assert len({row["category"] for row in report["categories"]}) == 25
    for row in report["categories"]:
        assert row["certified_missing_count"] is None
        assert row["original_source_complete"] is False
        assert row["live_source_verified"] is False
        assert row["posting_effect_inventory_verified"] is False
        assert row["source_reads_performed"] is False
        assert row["financial_posting_performed"] is False
        assert row["saved_adapter_declared"] is (row["category"] not in UNCONNECTED)


def test_all_13_missing_categories_stay_explicitly_unconnected():
    rows = {row["category"]: row for row in coverage_contract()["categories"]}
    for category in UNCONNECTED:
        assert rows[category]["saved_adapter_declared"] is False
        assert rows[category]["adapter_contract"] == "no_saved_source_adapter"


def test_declared_adapter_does_not_certify_original_source():
    rows = {row["category"]: row for row in coverage_contract()["categories"]}
    for category in SAVED_CATEGORIES:
        assert rows[category]["adapter_contract"] == "declared_partial_saved_source_only"
        assert rows[category]["live_source_verified"] is False
        assert rows[category]["original_source_complete"] is False


@pytest.mark.parametrize("bad_taxonomy,bad_worker,bad_allowed", [
    (("orders", "orders"), ("orders",), frozenset({"orders"})),
    (("orders",), ("other",), frozenset({"other"})),
    (("orders",), ("orders", "orders"), frozenset({"orders"})),
    (("orders",), ("orders",), frozenset({"other"})),
    ((), (), frozenset()),
    (("orders",), ("orders",), ["orders", "orders"]),
])
def test_drift_or_duplicate_adapter_contract_is_rejected(
    bad_taxonomy, bad_worker, bad_allowed
):
    with pytest.raises(ValueError):
        coverage_contract(
            taxonomy=bad_taxonomy,
            saved_adapters=bad_worker,
            allowed=bad_allowed,
        )


def test_no_db_or_source_is_passed_to_inventory():
    # This function has no DB or owner input and cannot invoke the worker:
    # it reports ONLY the static code declarations.
    report = coverage_contract(
        taxonomy=("orders", "advertising"),
        saved_adapters=("orders",),
        allowed=frozenset({"orders"}),
    )
    assert report["saved_adapter_declared_count"] == 1
    assert report["no_saved_adapter_count"] == 1
    assert report["categories"][1]["adapter_contract"] == "no_saved_source_adapter"
    assert report["source_reads_performed"] is False
