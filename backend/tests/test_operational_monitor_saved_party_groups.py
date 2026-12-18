"""Party counts describe distinct saved documents, never missing journals."""
import asyncio
from copy import deepcopy

import pytest

from operational_monitor_projection_integrity import fingerprint
from operational_monitor_snapshot_publisher import HEADERS, ITEMS, normalize
from tests.test_operational_monitor_read_model import FakeCollection


def note(document, reason="amount", party="supplier-a", **extra):
    return {
        "reference": "INV-" + document, "source_id": document + ":" + reason,
        "source_type": "approved_supplier_receiving_invoice", "status": "needs_review",
        "reason_code": reason, "reason_label": "مراجعة " + reason,
        "monitor_document_kind": "invoice", "monitor_document_key": fingerprint(["invoice", document]),
        "monitor_party_kind": "supplier", "monitor_party_key": fingerprint(["supplier", party]),
        "monitor_party_name": party, **extra,
    }


def saved(rows, category="suppliers"):
    prepared = normalize({
        "owner_id": "owner", "category": category, "observed_at": "2026-12-19T00:00:00Z",
        "source_complete": False, "effects_complete": False, "source_available": True,
        "source_digest": "a" * 64, "effects_digest": "b" * 64,
    }, rows)
    return {HEADERS: FakeCollection([prepared["header"]]), ITEMS: FakeCollection(prepared["rows"])}


def read(db, category="suppliers", **kwargs):
    from operational_monitor_party_groups import saved_party_groups
    return asyncio.run(saved_party_groups(db, "owner", category, **kwargs))


def test_all_documents_are_counted_once_per_party_with_all_reasons_in_drilldown():
    rows = [note(str(i)) for i in range(78)]
    rows += [note("0", "tax"), note("paypal-1", party="supplier-b")]
    db = saved(rows)
    before = deepcopy(db[ITEMS].rows)
    result = read(db)
    assert result["coverage"] == "partial" and result["count"] is None
    assert result["document_count"] == 79 and result["note_count"] == 80
    groups = {g["name"]: g for g in result["parties"]}
    assert groups["supplier-a"]["document_count"] == 78
    assert groups["supplier-b"]["document_count"] == 1
    detail = read(db, party_key=groups["supplier-a"]["key"], expected_generation=result["generation"])
    assert detail["selected_party"]["document_count"] == 78
    assert len(detail["documents"]) == 25 and detail["next_offset"] == 25
    second = read(db, party_key=groups["supplier-a"]["key"], offset=25,
                  expected_generation=result["generation"])
    assert not ({d["key"] for d in detail["documents"]} & {d["key"] for d in second["documents"]})
    first_id = fingerprint(["invoice", "0"])
    all_notes = []
    for offset in (0, 25, 50, 75):
        page = read(db, party_key=groups["supplier-a"]["key"], offset=offset,
                    expected_generation=result["generation"])
        all_notes += [n for d in page["documents"] if d["key"] == first_id for n in d["notes"]]
    assert {n["reason_code"] for n in all_notes} == {"amount", "tax"}
    assert db[ITEMS].rows == before and set(db) == {HEADERS, ITEMS}


def test_unattributed_source_incidents_never_become_an_order_or_a_party():
    db = saved([note("1"), {"reference": "source-case", "source_id": "unknown",
                           "status": "needs_review", "reason_code": "canonical_salla_source_missing"}])
    result = read(db)
    assert result["document_count"] == 1 and result["unattributed_note_count"] == 1
    assert len(result["parties"]) == 1
    detail = read(db, party_key="unattributed", expected_generation=result["generation"])
    assert detail["documents"][0]["kind"] == "source_case"
    assert detail["documents"][0]["notes"][0]["reference"] == "source-case"
    assert detail["selected_party"]["document_count"] is None


@pytest.mark.parametrize("corrupt", ["last_note", "party", "document", "missing", "extra"])
def test_entire_saved_inventory_is_verified_before_any_party_count(corrupt):
    db = saved([note(str(i)) for i in range(90)])
    if corrupt == "last_note": db[ITEMS].rows[-1]["reason_label"] = "changed"
    elif corrupt == "party": db[ITEMS].rows[-1]["monitor_party_name"] = "forged"
    elif corrupt == "document": db[ITEMS].rows[-1]["monitor_document_key"] = "f" * 64
    elif corrupt == "missing": db[ITEMS].rows.pop()
    else: db[ITEMS].rows.append(deepcopy(db[ITEMS].rows[-1]))
    result = read(db)
    assert result["coverage"] == "invalid_projection"
    assert result["document_count"] is None and result["parties"] == []


def test_generation_change_and_invalid_metadata_fail_closed():
    db = saved([note("1")])
    assert read(db, offset=25)["coverage"] == "generation_required"
    assert read(db, expected_generation="e" * 64)["coverage"] == "generation_changed"
    assert read(saved([note("1", monitor_party_key="invalid")]))["coverage"] == "invalid_projection"
    original = db[HEADERS].find_one
    calls = 0
    async def changing(query, projection):
        nonlocal calls
        calls += 1
        value = deepcopy(await original(query, projection))
        if calls > 1: value["generation"] = "e" * 64
        return value
    db[HEADERS].find_one = changing
    result = read(db)
    assert result["coverage"] == "generation_changed" and not result["parties"]


def test_legacy_rows_on_every_monitor_page_remain_explicit_source_cases():
    from operational_monitor_read_model import CATEGORIES
    for category in CATEGORIES:
        result = read(saved([{"reference": "legacy", "source_id": "legacy",
                              "status": "needs_review", "reason_code": "source"}], category), category)
        assert result["unattributed_note_count"] == 1 and result["document_count"] == 0
        assert result["financial_posting_performed"] is False
        assert result["source_reads_performed"] is False


def test_segmented_inventory_counts_every_document_and_rejects_corrupt_late_segment():
    from tests.test_operational_monitor_segmented_projection import candidate, database, publish
    from operational_monitor_party_groups import saved_party_groups
    async def scenario():
        db = database()
        value = candidate(4507)
        value["findings"] = [note(str(i)) for i in range(4507)]
        result = await publish(db, value)
        overview = await saved_party_groups(db, "owner", "orders")
        assert overview["generation"] == result["generation"]
        assert overview["document_count"] == 4507 and overview["parties"][0]["document_count"] == 4507
        segment = next(r for r in db[HEADERS].rows.values() if r.get("ordinal") == 2)
        segment["row_digests"][0] = "e" * 64
        broken = await saved_party_groups(db, "owner", "orders")
        assert broken["coverage"] == "invalid_projection" and broken["document_count"] is None
    asyncio.run(scenario())
