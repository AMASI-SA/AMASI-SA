"""The monitor reader is a safe, bounded view; it never posts or scans Salla."""
import asyncio

from operational_monitor_read_model import (
    CATEGORIES, SCHEMA, overview, public_header, public_item, section,
)

GOOD = {
    "schema": SCHEMA, "category": "orders", "generation": "a" * 64,
    "coverage": "complete", "count": 2,
    "scanned_at": "2026-12-13T01:00:00+00:00",
}


def test_unknown_projection_is_not_zero():
    row = public_header(None, "orders")
    assert row["coverage"] == "not_connected"
    assert row["count"] is None
    assert row["generation"] is None
    assert public_header({**GOOD, "generation": "invalid"}, "orders")["count"] is None


def test_partial_scan_never_claims_full_missing_count():
    row = public_header({**GOOD, "coverage": "partial"}, "orders")
    assert row["count"] is None
    assert row["observed_count"] == 2
    assert row["coverage"] == "partial"


def test_monitor_item_retains_approval_distinction_and_excludes_pii():
    row = public_item({
        "reference": "R-123", "source_id": "order:123", "source_type": "POS",
        "status": "awaiting_approval", "customer_phone": "DO-NOT-LEAK",
        "customer_name": "DO-NOT-LEAK", "reason_code": "driver_receipt_not_approved",
    })
    assert row["status"] == "awaiting_approval"
    assert "phone" not in repr(row).lower()
    assert "DO-NOT-LEAK" not in repr(row)
    assert public_item({"reference": "R-1", "source_id": "1", "status": "unknown"}) is None


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows
        self.offset = 0
        self.page_limit = 99999

    def limit(self, n):
        self.page_limit = n
        return self

    def sort(self, spec):
        return self

    def skip(self, n):
        self.offset = n
        return self

    async def to_list(self, n):
        return self.rows[self.offset:self.offset + min(n, self.page_limit)]


class FakeCollection:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def find(self, query, projection):
        self.calls.append(("find", query))
        return FakeCursor([r for r in self.rows if r.get("owner_id") == query.get("owner_id")
                           and r.get("schema") == query.get("schema")
                           and (not isinstance(query.get("category"), str)
                                or r.get("category") == query["category"])
                           and (not isinstance(query.get("generation"), str)
                                or r.get("generation") == query["generation"])])

    async def find_one(self, query, projection):
        self.calls.append(("find_one", query))
        return next((r for r in self.rows if all(r.get(k) == v for k, v in query.items())), None)


def test_monitor_overview_reads_saved_metadata_only_and_owner_scoped():
    headers = FakeCollection([{**GOOD, "owner_id": "a"},
                              {**GOOD, "owner_id": "b", "count": 999}])
    class DB(dict):
        def __getitem__(self, key):
            assert "operational_accounting_monitor_headers_v1" == key
            return headers
    value = asyncio.run(overview(DB(), "a"))
    assert len(value["categories"]) == len(CATEGORIES)
    assert value["categories"][0]["count"] == 2
    assert value["categories"][1]["count"] is None
    assert value["source_reads_performed"] is False
    assert value["financial_posting_performed"] is False
    assert headers.calls[0][1]["owner_id"] == "a"


def test_section_reads_only_own_generation_and_preserves_pending_approval():
    headers = FakeCollection([{**GOOD, "owner_id": "owner"}])
    items = FakeCollection([
        {"owner_id": "owner", "schema": SCHEMA, "category": "orders",
         "generation": GOOD["generation"], "reference": "order-1",
         "source_id": "1", "status": "awaiting_approval"},
        {"owner_id": "other", "schema": SCHEMA, "category": "orders",
         "generation": GOOD["generation"], "reference": "private",
         "source_id": "2", "status": "not_posted"},
    ])
    db = {
        "operational_accounting_monitor_headers_v1": headers,
        "operational_accounting_monitor_items_v1": items,
    }
    page = asyncio.run(section(db, "owner", "orders"))
    assert len(page["items"]) == 1
    assert page["items"][0]["status"] == "awaiting_approval"
    assert items.calls[0][1]["owner_id"] == "owner"
    assert items.calls[0][1]["generation"] == GOOD["generation"]


def test_unknown_source_never_fetches_ledger_or_returns_empty_as_certified():
    headers = FakeCollection([])
    class DB(dict):
        def __getitem__(self, key):
            assert key == "operational_accounting_monitor_headers_v1"
            return headers
    page = asyncio.run(section(DB(), "owner", "shipping"))
    assert page["coverage"] == "not_connected"
    assert page["count"] is None
    assert page["items"] == []
    assert page["next_offset"] is None
