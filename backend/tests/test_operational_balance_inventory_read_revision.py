"""Inventory reports cannot mistake a concurrent storage change for no history."""
from copy import deepcopy

import pytest
from fastapi import HTTPException

import operational_balance_archive as archive
import operational_balance_store as store
from operational_state_pages import PAGED
from test_operational_balance_overflow_roundtrip import noise
from test_web_extra_pages import fixture, resource
from web_extra_pages import _stock_rows


class ReportDatabase:
    """Schedule one competing commit around the real in-memory aggregation."""
    def __init__(self, raw, change=None, when="before"):
        self.raw, self.change, self.when = raw, change, when
        self.state_reads, self.aggregations = [], []

    def __getitem__(self, name):
        if name == archive.AUDIT_PAGES:
            raise AssertionError("An inline revision fence must not hydrate history")
        if name != store.STATES:
            return self.raw[name]
        database, collection = self, self.raw[name]

        class StateCollection:
            async def find_one(self, query, projection=None, **kwargs):
                database.state_reads.append((deepcopy(query), deepcopy(projection)))
                return await collection.find_one(query, projection, **kwargs)

            def aggregate(self, pipeline):
                database.aggregations.append(deepcopy(pipeline))

                class Cursor:
                    async def to_list(self, length):
                        if database.change is not None and database.when == "before":
                            await database.change()
                        rows = await collection.aggregate(pipeline).to_list(length)
                        if database.change is not None and database.when == "after":
                            await database.change()
                        return rows

                return Cursor()

        return StateCollection()

    def __getattr__(self, name):
        return self[name]


async def setup_report(*, revision=True, absent=False, permitted=True):
    db, _, client = await fixture([("extra.inventory_purchases", "read")],
        [resource("supplier", "supplier", "own")] if permitted else [])
    await client.aclose()
    state = store.initial("owner")
    state["revision"] = 7
    if not revision:
        state.pop("revision")
    state["inventory_purchases"] = [
        {"id": str(index), "supplier_id": "supplier", "actor_id": "staff",
         "invoice_number": "own-" + str(index), "gross": "12.00", "note": text,
         "recorded_at": f"2026-11-{index + 1:02d}"}
        for index, text in enumerate(noise(10))
    ] + [
        {"id": "private", "supplier_id": "supplier", "actor_id": "peer", "invoice_number": "PRIVATE"},
        {"id": "hidden", "supplier_id": "hidden", "actor_id": "staff", "invoice_number": "HIDDEN"},
    ]
    if not absent:
        await db[store.STATES].insert_one(deepcopy(state))
    await db[store.STATES].insert_one({"_id": "other", "owner_id": "other", "revision": 7,
        "inventory_purchases": [{"supplier_id": "supplier", "actor_id": "staff", "invoice_number": "OTHER"}]})
    return db, state, await db.users.find_one({"id": "staff"})


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("change_kind", ["convert", "advance", "remove", "remove_revision"])
async def test_inline_inventory_rejects_concurrent_state_change(monkeypatch, when, change_kind):
    monkeypatch.setenv("OPERATIONAL_STATE_PAGES_WRITE_ENABLED", "true")
    raw, before, actor = await setup_report()
    converted = None
    if change_kind == "convert":
        after = {**before, "revision": before["revision"] + 1}
        converted, documents = archive.prepare("owner", before, before, after, 8000)
        assert "inventory_purchases" in converted[PAGED]["fields"]
        for document in documents:
            await raw[archive.AUDIT_PAGES].insert_one(document)

    async def change():
        if change_kind == "convert":
            await raw[store.STATES].replace_one({"_id": "owner"}, converted)
        elif change_kind == "advance":
            await raw[store.STATES].update_one({"_id": "owner"}, {"$inc": {"revision": 1}})
        elif change_kind == "remove":
            await raw[store.STATES].delete_one({"_id": "owner"})
        else:
            await raw[store.STATES].update_one({"_id": "owner"}, {"$unset": {"revision": ""}})

    db = ReportDatabase(raw, change, when)
    with pytest.raises(HTTPException) as rejected:
        await _stock_rows(db, "owner", actor, "extra.inventory_purchases", 1)
    assert rejected.value.status_code == 409
    assert rejected.value.detail == {"code": "operational_concurrent_change"}
    assert all(set(projection) <= {"_id", "revision"}
               for _, projection in db.state_reads[1:])


@pytest.mark.asyncio
@pytest.mark.parametrize("revision", [True, False])
async def test_stable_inline_inventory_keeps_scope_and_pagination(revision):
    raw, before, actor = await setup_report(revision=revision)
    db = ReportDatabase(raw)
    first = await _stock_rows(db, "owner", actor, "extra.inventory_purchases", 1)
    second = await _stock_rows(db, "owner", actor, "extra.inventory_purchases", 2)
    assert first["has_more"] is True and second["has_more"] is False
    assert [row["invoice_number"] for row in first["rows"] + second["rows"]] == [
        "own-" + str(index) for index in reversed(range(10))]
    assert all(set(row) <= {"invoice_number", "supplier_name", "invoice_date", "gross", "currency"}
               for row in first["rows"] + second["rows"])
    assert await raw[store.STATES].find_one({"_id": "owner"}) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("absent,permitted", [(True, True), (False, False)])
async def test_inventory_without_state_or_scope_is_empty(absent, permitted):
    raw, _, actor = await setup_report(absent=absent, permitted=permitted)
    result = await _stock_rows(ReportDatabase(raw), "owner", actor, "extra.inventory_purchases", 1)
    assert result["rows"] == []
    assert result["has_more"] is False
