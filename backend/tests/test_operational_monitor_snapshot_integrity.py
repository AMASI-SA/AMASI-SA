"""Selected snapshot pages must retain their generation and published content."""
import asyncio
from copy import deepcopy

import pytest

from operational_monitor_read_model import overview, section
from operational_monitor_projection_integrity import EMPTY_ITEMS_DIGEST, row_digest
from operational_monitor_snapshot_publisher import HEADERS, ITEMS, normalize

PROOF = {
    "owner_id": "snapshot-owner", "category": "orders",
    "source_complete": True, "effects_complete": True, "source_available": True,
    "source_digest": "a" * 64, "effects_digest": "b" * 64,
    "observed_at": "2026-12-15T12:00:00+00:00",
}
ROW = {
    "source_id": "order-1", "reference": "1", "status": "needs_review",
    "reason_code": "original_review", "reason_label": "Original review",
    "amount": "10.00", "currency": "SAR", "business_date": "2026-12-15",
}


def matches(row, query):
    return all(row.get(key) in value["$in"] if isinstance(value, dict)
               else row.get(key) == value for key, value in query.items())


def project(row, fields):
    if any(value == 1 for value in fields.values()):
        return {key: deepcopy(row[key]) for key, value in fields.items()
                if value == 1 and key in row}
    return {key: deepcopy(value) for key, value in row.items() if fields.get(key) != 0}


class Cursor:
    def __init__(self, rows):
        self.rows, self.offset, self.cap = rows, 0, 10000

    def sort(self, keys):
        for key, direction in reversed(keys):
            self.rows.sort(key=lambda row: row.get(key), reverse=direction < 0)
        return self

    def skip(self, count):
        self.offset = count
        return self

    def limit(self, count):
        self.cap = count
        return self

    async def to_list(self, count):
        self.last_read = (self.offset, self.cap, count)
        return self.rows[self.offset:self.offset + min(count, self.cap)]


class Collection:
    def __init__(self, rows):
        self.rows, self.calls = deepcopy(rows), []

    def find(self, query, fields):
        self.calls.append(("find", deepcopy(query), deepcopy(fields)))
        self.cursor = Cursor([project(row, fields) for row in self.rows if matches(row, query)])
        return self.cursor

    async def find_one(self, query, fields):
        self.calls.append(("find_one", deepcopy(query), deepcopy(fields)))
        return next((project(row, fields) for row in self.rows if matches(row, query)), None)


def saved(rows=(ROW,), proof=PROOF):
    data = normalize(proof, list(rows))
    return {HEADERS: Collection([data["header"]]), ITEMS: Collection(data["rows"])}


@pytest.mark.parametrize("field,value", [
    ("amount", "999.00"), ("reason_code", "changed_reason"),
    ("reason_label", "Changed reason"), ("status", "not_posted"),
    ("reference", "OTHER"), ("source_id", "other-source"),
    ("business_date", "2099-01-01"), ("sort_key", 999),
    ("_id", "changed-locator"), ("currency", "USD"),
    ("source_type", "changed-type"), ("expected_effect", "changed-effect"),
    ("recorded_effect_id", "changed-record"), ("case_id", "changed-case"),
    ("refund_reference", "changed-refund"), ("refund_scope", "full"),
    ("refund_source_type", "bank"), ("refund_source_id", "changed-bank"),
    ("refund_source_label", "changed-label"),
])
def test_changed_saved_row_cannot_retain_verified_page(field, value):
    db = saved()
    assert asyncio.run(section(db, PROOF["owner_id"], "orders"))["items"][0]["amount"] == "10.00"
    db[ITEMS].rows[0][field] = value
    before = deepcopy([db[HEADERS].rows, db[ITEMS].rows])
    page = asyncio.run(section(db, PROOF["owner_id"], "orders"))
    assert page["coverage"] == "invalid_projection"
    assert page["count"] is None and page["items"] == []
    assert [db[HEADERS].rows, db[ITEMS].rows] == before


def test_unbound_continuation_cannot_mix_saved_generations():
    rows = [ROW, {**ROW, "source_id": "order-2", "reference": "2"}]
    db = saved(rows)
    first = asyncio.run(section(db, PROOF["owner_id"], "orders", limit=1))
    replacement = normalize({**PROOF, "source_digest": "c" * 64}, [
        {**ROW, "source_id": "new-1", "reference": "new-1"},
        {**ROW, "source_id": "new-2", "reference": "new-2"},
    ])
    db[HEADERS].rows = [replacement["header"]]
    db[ITEMS].rows.extend(replacement["rows"])
    second = asyncio.run(section(db, PROOF["owner_id"], "orders", offset=1, limit=1))
    assert first["generation"] != replacement["header"]["generation"]
    assert second["coverage"] == "generation_required"
    assert second["count"] is None and second["items"] == []


def test_pinned_pages_retain_order_and_digest_manifest_is_private():
    rows = [{**ROW, "source_id": f"order-{n:03}", "reference": str(n)} for n in range(55)]
    db = saved(rows)
    first = asyncio.run(section(db, PROOF["owner_id"], "orders"))
    second = asyncio.run(section(db, PROOF["owner_id"], "orders", offset=25,
                                 expected_generation=first["generation"]))
    third = asyncio.run(section(db, PROOF["owner_id"], "orders", offset=50,
                                expected_generation=first["generation"]))
    assert [page["coverage"] for page in (first, second, third)] == ["complete"] * 3
    assert [page["next_offset"] for page in (first, second, third)] == [25, 50, None]
    assert [row["reference"] for page in (first, second, third) for row in page["items"]] == [
        str(n) for n in reversed(range(55))]
    assert "row_digests" not in repr(first) and "items_digest" not in repr(first)


def test_pinned_continuation_rejects_replaced_header_before_reading_rows():
    db = saved([ROW, {**ROW, "source_id": "order-2"}])
    first = asyncio.run(section(db, PROOF["owner_id"], "orders", limit=1))
    replacement = normalize({**PROOF, "source_digest": "c" * 64}, [ROW])
    db[HEADERS].rows = [replacement["header"]]
    db[ITEMS].calls.clear()
    for offset in (0, 1):
        page = asyncio.run(section(db, PROOF["owner_id"], "orders", offset=offset,
                                   expected_generation=first["generation"]))
        assert page["coverage"] == "generation_changed"
        assert page["items"] == [] and page["count"] is None and page["next_offset"] is None
    assert not db[ITEMS].calls


@pytest.mark.parametrize("value", [None, (), [], ["x" * 64], ["a" * 64, "b" * 64], [False]])
def test_missing_or_malformed_row_manifest_is_unknown(value):
    db = saved()
    db[HEADERS].rows[0]["row_digests"] = value
    page = asyncio.run(section(db, PROOF["owner_id"], "orders"))
    assert page["coverage"] == "invalid_projection"
    assert page["count"] is None and page["items"] == []
    assert not db[ITEMS].calls


@pytest.mark.parametrize("rows", [[], [ROW]])
@pytest.mark.parametrize("field", ["row_integrity_schema", "items_digest"])
def test_legacy_headers_never_certify_empty_or_complete(rows, field):
    db = saved(rows)
    del db[HEADERS].rows[0][field]
    page = asyncio.run(section(db, PROOF["owner_id"], "orders"))
    assert page["coverage"] == "invalid_projection" and page["count"] is None
    assert page["items"] == [] and not db[ITEMS].calls
    headers = asyncio.run(overview(db, PROOF["owner_id"]))
    category = next(row for row in headers["categories"] if row["category"] == "orders")
    assert category["coverage"] == "invalid_projection" and category["count"] is None


def test_empty_generation_requires_the_actual_empty_content_seal():
    db = saved([])
    assert db[HEADERS].rows[0]["items_digest"] == EMPTY_ITEMS_DIGEST
    page = asyncio.run(section(db, PROOF["owner_id"], "orders"))
    assert page["coverage"] == "complete" and page["count"] == 0
    db[HEADERS].rows[0]["items_digest"] = "f" * 64
    assert asyncio.run(section(db, PROOF["owner_id"], "orders"))["coverage"] == "invalid_projection"


def test_maximum_generation_reads_only_one_page_and_lookahead():
    db = saved([{**ROW, "source_id": f"row-{n:04}"} for n in range(2000)])
    headers = asyncio.run(overview(db, PROOF["owner_id"]))
    assert headers["categories"][0]["count"] == 2000
    assert not db[ITEMS].calls
    assert "row_digests" not in db[HEADERS].calls[-1][2]
    page = asyncio.run(section(db, PROOF["owner_id"], "orders"))
    assert len(page["items"]) == 25 and page["next_offset"] == 25
    assert db[ITEMS].cursor.last_read == (0, 26, 26)
    assert len(db[ITEMS].calls) == 1
    assert db[ITEMS].calls[0][1]["owner_id"] == PROOF["owner_id"]
    assert "customer_name" not in db[ITEMS].calls[0][2]


def test_changed_lookahead_or_missing_middle_row_cannot_fake_valid_first_page():
    rows = [{**ROW, "source_id": f"row-{n:02}"} for n in range(30)]
    db = saved(rows)
    db[ITEMS].rows[4]["amount"] = "0.00"  # descending row 26, outside displayed 25
    assert asyncio.run(section(db, PROOF["owner_id"], "orders"))["coverage"] == "invalid_projection"
    db = saved(rows)
    del db[ITEMS].rows[24]
    assert asyncio.run(section(db, PROOF["owner_id"], "orders"))["coverage"] == "invalid_projection"


@pytest.mark.parametrize("change", [
    {"owner": "other-owner"}, {"category": "returns"},
    {"generation": "c" * 64}, {"position": 1},
])
def test_row_seal_cannot_be_reused_for_another_identity_or_position(change):
    binding = {"owner": PROOF["owner_id"], "category": "orders",
               "generation": "a" * 64, "position": 0}
    original = row_digest(**binding, row=ROW)
    assert row_digest(**{**binding, **change}, row=ROW) != original


@pytest.mark.parametrize("value", [False, "bad", "A" * 64, "a" * 63, "a" * 64 + "\n"])
def test_invalid_generation_is_rejected_before_database_access(value):
    db = saved()
    with pytest.raises(ValueError, match="invalid monitoring generation"):
        asyncio.run(section(db, PROOF["owner_id"], "orders", expected_generation=value))
    assert not db[HEADERS].calls and not db[ITEMS].calls
