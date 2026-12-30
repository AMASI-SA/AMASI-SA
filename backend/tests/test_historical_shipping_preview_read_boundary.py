"""A fee preview needs complete money evidence, not old write-only history."""
from copy import deepcopy

import httpx
import pytest
from fastapi import FastAPI, HTTPException

import operational_balance_archive as archive
from operational_balance_archive import AUDIT_PAGES, MARKER, content_key, manifest
from operational_balance_routes import make_operational_balance_router
from operational_balance_store import STATES
from test_operational_balance_historical_shipping_fee import consent, prepare
from test_operational_balance_delivery_cutover import NOW
from test_operational_balance_integration import run


class ReadOnlyPreviewDB:
    """Real Mongo collaborators; reject writes and historical archive expansion."""

    def __init__(self, db):
        self.db = db
        self.client = db.client

    def __getitem__(self, name):
        collection = self.db[name]

        class Collection:
            def __getattr__(self, operation):
                if operation in {"insert_one", "insert_many", "update_one", "update_many",
                                 "replace_one", "delete_one", "delete_many", "bulk_write",
                                 "find_one_and_update", "find_one_and_replace", "find_one_and_delete"}:
                    raise AssertionError("A public fee preview cannot write financial or source evidence")
                if name == AUDIT_PAGES and operation in {"find", "find_one", "aggregate"}:
                    raise AssertionError("A public fee preview expanded write-only audit history")
                return getattr(collection, operation)

        return Collection()

    def __getattr__(self, name):
        return self[name]


async def fee_request(db, action, payload):
    app = FastAPI()

    async def principal():
        return {"id": "owner"}

    app.include_router(make_operational_balance_router(db, principal), prefix="/api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://isolated") as client:
        return await client.post("/api/operational-balances/historical-shipping-fees/" + action, json=payload)


async def fee_preview(db):
    return await fee_request(db, "preview", {"order_number": "10"})


@pytest.mark.parametrize("kind", ["store_driver", "courier"])
def test_public_fee_preview_does_not_expand_archive_or_write_while_preserving_candidate(kind, monkeypatch):
    monkeypatch.setattr("operational_historical_shipping_service.now", lambda: NOW)

    async def scenario(db):
        await prepare(db, kind)
        ordinary = await fee_preview(db)
        assert ordinary.status_code == 200, ordinary.text
        expected = ordinary.json()
        assert expected["can_approve"] is True
        events = [{"action": "old_source_refresh", "source_id": "synthetic-history"}]
        key = content_key("owner", 0, events)
        await db[AUDIT_PAGES].insert_one({"_id": key, "owner_id": "owner", "start": 0, "events": events})
        await db[STATES].update_one({"_id": "owner"}, {"$set": {
            MARKER: manifest(1, [{"id": key, "count": 1}]), "engine.audit": {"tail": []},
            "requests": {"unrelated-old-receipt": {"result": {"retained": True}}},
            "audit": [{"action": "retained-old-operation"}],
        }})
        original = deepcopy(await db[STATES].find_one({"_id": "owner"}))
        page = deepcopy(await db[AUDIT_PAGES].find_one({"_id": key}))

        response = await fee_preview(ReadOnlyPreviewDB(db))

        assert response.status_code == 200, response.text
        assert response.json() == expected
        assert await db[STATES].find_one({"_id": "owner"}) == original
        assert await db[AUDIT_PAGES].find_one({"_id": key}) == page
        assert await db.general_ledger.count_documents({}) == 0

    run(scenario)


def test_paged_preview_preserves_fee_evidence_without_expanding_historical_leaves(monkeypatch):
    import operational_balance_store as store
    from operational_historical_shipping_service import _preview
    from operational_state_pages import PAGED
    from test_operational_balance_overflow_roundtrip import noise

    monkeypatch.setattr("operational_historical_shipping_service.now", lambda: NOW)
    monkeypatch.setattr(store, "MAX_STATE_BYTES", 8_000)
    monkeypatch.setenv("OPERATIONAL_STATE_PAGES_WRITE_ENABLED", "true")

    async def scenario(db):
        await prepare(db, "store_driver")

        async def retain_history(state):
            state["engine"]["audit"] = [{"action": "old-refresh", "proof": "".join(noise(24))}]
            state["requests"]["old-receipt"] = {"result": {"proof": "".join(noise(24))}}

        await store.mutate(db, "owner", retain_history)
        head = await db[STATES].find_one({"_id": "owner"})
        assert {"engine.audit", "requests"} <= set(head[PAGED]["fields"])
        _, expected = await _preview(db, "owner", "owner", "10", NOW)
        assert expected["can_approve"] is True
        leaf = await db[AUDIT_PAGES].find_one({"owner_id": "owner", "path": "engine.audit",
                                               "kind": "state_leaf_v1"})
        assert leaf and leaf["_id"] != head[PAGED]["fields"]["engine.audit"]["id"]
        await db[AUDIT_PAGES].update_one({"_id": leaf["_id"]}, {"$set": {"data": b"unreadable history leaf"}})
        pages = await db[AUDIT_PAGES].find({"owner_id": "owner"}).to_list(None)

        response = await fee_preview(db)

        assert response.status_code == 200, response.text
        assert response.json() == expected
        assert await db[STATES].find_one({"_id": "owner"}) == head
        assert await db[AUDIT_PAGES].find({"owner_id": "owner"}).to_list(None) == pages
        with pytest.raises(HTTPException) as rejected:
            await store.read(db, "owner")
        assert rejected.value.status_code == 503
        assert await db.general_ledger.count_documents({}) == 0

    run(scenario)


def test_final_approval_still_reads_the_full_archive_and_rejects_missing_history(monkeypatch):
    monkeypatch.setattr("operational_historical_shipping_service.now", lambda: NOW)

    async def scenario(db):
        await prepare(db, "store_driver")
        events = [{"action": "old_source_refresh", "source_id": "synthetic-history"}]
        key = content_key("owner", 0, events)
        await db[STATES].update_one({"_id": "owner"}, {"$set": {
            MARKER: manifest(1, [{"id": key, "count": 1}]), "engine.audit": {"tail": []},
        }})
        original = deepcopy(await db[STATES].find_one({"_id": "owner"}))
        preview = await fee_preview(ReadOnlyPreviewDB(db))
        assert preview.status_code == 200, preview.text
        assert preview.json()["can_approve"] is True

        response = await fee_request(db, "approve", consent(preview.json()))

        assert response.status_code == 503, response.text
        assert response.json()["detail"]["code"] == "operational_audit_archive_invalid"
        assert await db[STATES].find_one({"_id": "owner"}) == original
        assert await db.general_ledger.count_documents({}) == 0

    run(scenario)


@pytest.mark.parametrize("damage", ["financial_packet", "audit_manifest"])
def test_public_fee_preview_still_rejects_corrupt_financial_packet_or_archive_metadata(damage, monkeypatch):
    monkeypatch.setattr("operational_historical_shipping_service.now", lambda: NOW)

    async def scenario(db):
        await prepare(db, "store_driver")
        state = await db[STATES].find_one({"_id": "owner"})
        if damage == "financial_packet":
            state["engine"]["facts"] = {"synthetic-source": {"amount": "15.00"}}
            state = archive.compact_financial_snapshot(state, 100_000)
            state[archive.SNAPSHOT]["sha256"] = "0" * 64
        else:
            key = content_key("owner", 0, [{"action": "old_source_refresh"}])
            state[MARKER] = manifest(2, [{"id": key, "count": 1}])
            state["engine"]["audit"] = {"tail": []}
        await db[STATES].replace_one({"_id": "owner"}, state)
        original = deepcopy(state)

        response = await fee_preview(ReadOnlyPreviewDB(db))

        assert response.status_code == 503, response.text
        assert response.json()["detail"]["code"] == "operational_financial_snapshot_invalid"
        assert await db[STATES].find_one({"_id": "owner"}) == original
        assert await db.general_ledger.count_documents({}) == 0

    run(scenario)
