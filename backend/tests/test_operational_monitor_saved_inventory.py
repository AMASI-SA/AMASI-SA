"""Synthetic-only combination of two independent partial receiving monitors."""
import asyncio

import pytest

import operational_monitor_saved_inventory as combo


def row(source_id):
    return {
        "source_id": source_id, "reference": source_id,
        "source_type": "saved_receipt", "status": "needs_review",
        "reason_code": "receipt_review", "reason_label": "للمراجعة",
    }


def partial(ids):
    return {
        "category": "inventory", "coverage": "partial", "count": None,
        "observed_count": len(ids), "findings": [row(i) for i in ids],
        "source_reads_performed": True, "financial_posting_performed": False,
        "provenance": "synthetic_only",
    }


def test_two_sources_are_distinct_not_certified_missing_gl():
    out = combo.combine_saved_inventory_receiving(
        partial(["stock-receiving:a"]),
        partial(["supplier-piece:b"]),
    )
    assert out["category"] == "inventory"
    assert out["coverage"] == "partial" and out["count"] is None
    assert out["observed_count"] == 2
    assert out["financial_posting_performed"] is False
    assert {r["source_id"] for r in out["findings"]} == {
        "stock-receiving:a", "supplier-piece:b",
    }
    assert out["provenance"].endswith("not_full_inventory")


def test_no_results_stays_partial_not_claimed_zero():
    out = combo.combine_saved_inventory_receiving(partial([]), partial([]))
    assert out["observed_count"] == 0 and out["count"] is None


@pytest.mark.parametrize("invalid", [
    {"coverage": "complete"},
    {"category": "orders"},
    {"count": 0},
    {"financial_posting_performed": True},
    {"source_reads_performed": False},
    {"observed_count": 5},
    {"findings": "not-a-list"},
])
def test_invalid_source_evidence_fails_closed(invalid):
    second = {**partial(["supplier-piece:b"]), **invalid}
    with pytest.raises(ValueError):
        combo.combine_saved_inventory_receiving(partial([]), second)


def test_duplicate_original_source_ids_not_counted_twice():
    with pytest.raises(ValueError, match="duplicated"):
        combo.combine_saved_inventory_receiving(partial(["same"]), partial(["same"]))


def test_failure_in_second_source_never_publishes_partial_first_source(monkeypatch):
    events = []
    async def first(_db, _owner):
        events.append("internal")
        return partial(["stock-receiving:a"])
    async def second(_db, _owner):
        events.append("customer")
        raise ValueError("customer_source_unavailable")
    monkeypatch.setattr(combo, "collect_saved_stock_receiving_candidates", first)
    monkeypatch.setattr(combo, "collect_customer_supplier_receipt_reviews", second)
    with pytest.raises(ValueError):
        asyncio.run(combo.collect_saved_inventory_receiving_candidates({}, "owner"))
    assert events == ["internal", "customer"]


def test_collector_runs_two_read_only_sources_in_sequence(monkeypatch):
    events = []
    async def first(_db, owner):
        events.append(("internal", owner))
        return partial(["stock-receiving:a"])
    async def second(_db, owner):
        events.append(("customer", owner))
        return partial(["supplier-piece:b"])
    monkeypatch.setattr(combo, "collect_saved_stock_receiving_candidates", first)
    monkeypatch.setattr(combo, "collect_customer_supplier_receipt_reviews", second)
    out = asyncio.run(combo.collect_saved_inventory_receiving_candidates({}, "owner"))
    assert out["observed_count"] == 2
    assert events == [("internal", "owner"), ("customer", "owner")]
    assert out["financial_posting_performed"] is False


def test_combined_source_spans_more_than_one_old_page_without_losing_cases():
    first = partial([f"internal:{i}" for i in range(1000)])
    second = partial([f"customer:{i}" for i in range(501)])
    assert combo.combine_saved_inventory_receiving(first, second)["observed_count"] == 1501


def test_combined_source_over_segmented_inventory_bound_rejected(monkeypatch):
    monkeypatch.setattr(combo, "MAX_FINDINGS", 3)
    with pytest.raises(ValueError, match="over limit"):
        combo.combine_saved_inventory_receiving(partial(["a","b"]), partial(["c","d"]))
