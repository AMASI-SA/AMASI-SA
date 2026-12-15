"""The monitor reader is a safe, bounded view; it never posts or scans Salla."""
import asyncio
from copy import deepcopy

from operational_monitor_projection_integrity import (
    EMPTY_ITEMS_DIGEST, FIELDS, ROW_INTEGRITY_SCHEMA, fingerprint, row_digest,
)

from operational_monitor_read_model import (
    CATEGORIES, SCHEMA, overview, public_header, public_item, section,
)

GOOD = {
    "schema": SCHEMA, "category": "orders", "generation": "a" * 64,
    "coverage": "complete", "count": 2,
    "scanned_at": "2026-12-13T01:00:00+00:00",
    "row_integrity_schema": ROW_INTEGRITY_SCHEMA, "items_digest": "b" * 64,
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
        for key, direction in reversed(spec):
            self.rows.sort(key=lambda row: row.get(key), reverse=direction < 0)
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


def seal(headers, items):
    """Give existing reader fixtures the publisher's private page manifest."""
    header = headers.rows[0]
    owned = [row for row in items.rows if row.get("owner_id") == header["owner_id"]]
    header["row_integrity_schema"] = ROW_INTEGRITY_SCHEMA
    for position, row in enumerate(owned):
        row["sort_key"] = position
        row["_id"] = fingerprint(["monitor-row", header["generation"], position])
    content = [{key: row[key] for key in FIELDS if key in row} for row in owned]
    header["items_digest"] = fingerprint(["monitor-items-v1", content])
    header["row_digests"] = [row_digest(
        header["owner_id"], header["category"], header["generation"], i, row,
    ) for i, row in enumerate(owned)]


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
    headers = FakeCollection([{**GOOD, "owner_id": "owner", "count": 1}])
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
    seal(headers, items)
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


def test_monitor_has_full_25_category_registry_and_refund_account_statuses():
    required = {"orders", "order_payments", "returns", "refund_sources", "return_shipping",
                "suppliers", "supplier_payments", "inventory", "shipping", "drivers",
                "driver_receipts", "pos_receipts", "cash_receipts", "providers",
                "gateway_fees", "settlements", "commissions", "expenses", "advertising",
                "payroll", "custody", "bank_transfers", "taxes", "fx", "other"}
    assert set(CATEGORIES) == required
    assert len(CATEGORIES) == len(required) == 25
    item = public_item({
        "reference": "1234", "source_id": "1234", "status": "awaiting_account_source",
        "case_id": "refund1", "refund_reference": "SALLA-80",
        "refund_scope": "partial", "amount": "80.00",
        "refund_source_type": None, "refund_source_id": None,
        "customer_name": "DO-NOT-LEAK", "customer_phone": "DO-NOT-LEAK",
    })
    assert item["case_id"] == "refund1"
    assert item["refund_scope"] == "partial"
    assert item["amount"] == "80.00"
    assert "DO-NOT-LEAK" not in repr(item)
    assert public_item({"reference": "123", "source_id": "123",
                        "status": "awaiting_execution"}) is not None


def test_short_or_missing_saved_items_never_certify_a_healthy_generation():
    header = FakeCollection([{**GOOD, "owner_id": "owner", "count": 2}])
    items = FakeCollection([{
        "owner_id": "owner", "schema": SCHEMA, "category": "orders",
        "generation": GOOD["generation"], "reference": "order-1",
        "source_id": "1", "status": "not_posted",
    }])
    db = {"operational_accounting_monitor_headers_v1": header,
          "operational_accounting_monitor_items_v1": items}
    items.rows.append({**items.rows[0], "source_id": "2", "reference": "order-2"})
    seal(header, items)
    items.rows.pop()
    report = asyncio.run(section(db, "owner", "orders"))
    assert report["coverage"] == "invalid_projection"
    assert report["count"] is None
    assert report["items"] == []


def test_zero_header_with_phantom_item_does_not_say_no_missing_entries():
    header = FakeCollection([{**GOOD, "owner_id": "owner", "count": 0,
                              "items_digest": EMPTY_ITEMS_DIGEST, "row_digests": []}])
    items = FakeCollection([{
        "owner_id": "owner", "schema": SCHEMA, "category": "orders",
        "generation": GOOD["generation"], "reference": "phantom",
        "source_id": "1", "status": "not_posted",
    }])
    db = {"operational_accounting_monitor_headers_v1": header,
          "operational_accounting_monitor_items_v1": items}
    report = asyncio.run(section(db, "owner", "orders"))
    assert report["coverage"] == "invalid_projection"
    assert report["count"] is None


def test_page_count_and_lookahead_are_verified_for_each_offset():
    header = FakeCollection([{**GOOD, "owner_id": "owner", "count": 2}])
    items = FakeCollection([{
        "owner_id": "owner", "schema": SCHEMA, "category": "orders",
        "generation": GOOD["generation"], "reference": "order-"+str(i),
        "source_id": str(i), "status": "not_posted",
    } for i in range(2)])
    db = {"operational_accounting_monitor_headers_v1": header,
          "operational_accounting_monitor_items_v1": items}
    seal(header, items)
    page1 = asyncio.run(section(db, "owner", "orders", limit=1))
    assert len(page1["items"]) == 1 and page1["next_offset"] == 1
    page2 = asyncio.run(section(db, "owner", "orders", offset=1, limit=1,
                               expected_generation=GOOD["generation"]))
    assert len(page2["items"]) == 1 and page2["next_offset"] is None
    page3 = asyncio.run(section(db, "owner", "orders", offset=2, limit=1,
                               expected_generation=GOOD["generation"]))
    assert page3["items"] == [] and page3["count"] == 2


def test_partial_saved_generation_missing_one_observed_item_stays_unknown():
    header = FakeCollection([{**GOOD, "owner_id": "owner",
                              "coverage": "partial", "count": 2}])
    items = FakeCollection([{
        "owner_id": "owner", "schema": SCHEMA, "category": "orders",
        "generation": GOOD["generation"], "reference": "known-order",
        "source_id": "1", "status": "awaiting_account_source",
    }])
    db = {"operational_accounting_monitor_headers_v1": header,
          "operational_accounting_monitor_items_v1": items}
    items.rows.append({**items.rows[0], "source_id": "2", "reference": "other-order"})
    seal(header, items)
    items.rows.pop()
    report = asyncio.run(section(db, "owner", "orders"))
    assert report["coverage"] == "invalid_projection"
    assert report["count"] is None
