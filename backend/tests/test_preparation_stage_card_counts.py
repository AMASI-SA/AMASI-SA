"""Read-only stage badge semantics and identity scope."""
from unittest.mock import AsyncMock

import pytest

import preparation_stage_card_counts as cards


@pytest.mark.asyncio
async def test_card_counts_are_unique_and_share_employee_scope(monkeypatch):
    calls = []
    async def progress(db, *, user_id, employee_id):
        calls.append(("progress", user_id, employee_id))
        return {"remaining": 20}
    async def waiting(db, owner, employee):
        calls.append(("waiting", owner, employee))
        return {"w1", "w1", "w2"}
    async def received(db, owner, employee):
        calls.append(("received", owner, employee))
        return {"r1", "r2", "r3"}
    monkeypatch.setattr(cards, "progress_count", progress)
    monkeypatch.setattr(cards, "_waiting_ids", waiting)
    monkeypatch.setattr(cards, "_received_ids", received)
    result = await cards.progress_stage_card_counts(None, user_id="owner", employee_id="khaled")
    assert result == {"ok": True, "read_only": True, "employee_id": "khaled",
                      "remaining": 20, "waiting_for_supplier": 2,
                      "received_from_supplier": 3}
    assert calls == [("progress", "owner", "khaled"), ("waiting", "owner", "khaled"),
                     ("received", "owner", "khaled")]


@pytest.mark.asyncio
async def test_waiting_matches_exact_eligibility_and_no_product_hydration(monkeypatch):
    class Cursor:
        def __init__(self):
            self.done = False
        def batch_size(self, n):
            assert n == cards.CHUNK
            return self
        async def to_list(self, size):
            assert size == cards.CHUNK
            if self.done:
                return []
            self.done = True
            return [{"piece_id": "p1", "order_number": "o1"},
                    {"piece_id": "p2", "order_number": "o2"}]
        async def close(self):
            pass
    class Pieces:
        def find(self, query, projection):
            assert query == {"user_id": "owner", "responsible_employee_id": "e"}
            assert "image_b64" not in projection and "product_name" not in projection
            return Cursor()
    class DB:
        def __getitem__(self, name):
            assert name == cards.PIECES
            return Pieces()
    monkeypatch.setattr(cards, "_waiting_query",
                        lambda owner, employee: {"user_id": owner, "responsible_employee_id": employee})
    monkeypatch.setattr(cards, "piece_is_available_for_supplier_dispatch", lambda row: True)
    async def annotate(db, *, user_id, pieces):
        assert user_id == "owner"
        return [{**row, "waiting_review_eligible": row["piece_id"] == "p1"} for row in pieces]
    monkeypatch.setattr(cards, "annotate_waiting_pieces", annotate)
    assert await cards._waiting_ids(DB(), "owner", "e") == {"p1"}


def test_received_stage_requires_committed_receipt_and_excludes_every_exit():
    from preparation_received_stage import received_candidate
    base = {"piece_id": "p", "order_number": "o", "status": "received",
            "supplier_dispatch_status": "received", "received_at": "2026-11-27T10:00:00Z"}
    assert received_candidate(base)
    assert received_candidate({**base, "status": "in_progress", "supplier_dispatch_status": "partial_received",
        "received_at": None, "supplier_receiving_history": [{"invoice_id": "invoice", "received_at": base["received_at"]}]})
    for change in (
        {"received_at": None}, {"assembly_status": "ready"}, {"assembly_ready_at": "date"},
        {"preparation_receipt_status": "received"}, {"preparation_received_at": "date"},
        {"status": "ready_for_assembly"}, {"status": "cancelled"}, {"status": "shipped"},
        {"branch_handoff_at": "date"}, {"branch_handoff_status": "received_by_branch"},
        {"preparation_employee_custody_status": "handed_to_branch"}, {"virtual_kind": "operational"},
        {"assignment_status": "unassigned_after_rejection"}, {"experiment_archived_at": "date"},
    ):
        assert not received_candidate({**base, **change}), change


@pytest.mark.asyncio
async def test_actual_mongo_received_badge_matches_both_workspace_paths_without_history_mutation(monkeypatch):
    import os
    from uuid import uuid4
    from motor.motor_asyncio import AsyncIOMotorClient
    import preparation_supplier_dispatch as dispatch
    from preparation_received_stage import annotate_received_stage, received_candidate

    uri = os.environ.get("TEST_PROGRESS_MONGO_URI")
    if not uri:
        pytest.skip("No isolated test Mongo configured")
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=2000)
    db = client["stage_card_parity_" + uuid4().hex]
    owner, employee = "merchant-1", "khaled"
    base = {"user_id": owner, "responsible_employee_id": employee,
            "experiment_archived_at": None, "status": "received",
            "supplier_dispatch_status": "received", "branch_handoff_at": None,
            "received_at": "2026-11-27T10:00:00Z", "order_number": "1001",
            "order_item_id": "item-1", "unit_index": 1, "product_name": "Synthetic"}
    variants = [
        {"piece_id": "r1"},
        {"piece_id": "r2", "status": "in_progress", "supplier_dispatch_status": "partial_received",
         "received_at": None, "supplier_receiving_history": [{"invoice_id": "i2", "received_at": base["received_at"]}],
         "experiment_archived_at": "", "order_number": "1002"},
        {"piece_id": "no-proof", "received_at": None},
        {"piece_id": "sent", "status": "assigned", "supplier_dispatch_status": "sent", "received_at": None},
        {"piece_id": "ready", "assembly_status": "ready"},
        {"piece_id": "ready-time", "assembly_ready_at": base["received_at"]},
        {"piece_id": "handed", "branch_handoff_at": base["received_at"]},
        {"piece_id": "branch-legacy", "preparation_receipt_status": "received"},
        {"piece_id": "cancelled", "status": "cancelled"},
        {"piece_id": "archived", "experiment_archived_at": base["received_at"]},
        {"piece_id": "shipped-order", "order_number": "1003"},
        {"piece_id": "completed-order", "order_number": "1004"},
        {"piece_id": "cancelled-order", "order_number": "1005"},
        {"piece_id": "unknown-order", "order_number": "1006"},
        {"piece_id": "refunded-order", "order_number": "1007"},
        {"piece_id": "local-completed", "order_number": "1008"},
        {"piece_id": "unproved-source", "order_number": "1009"},
        {"piece_id": "stale-root", "order_number": "1010"},
        {"piece_id": "foreign-employee", "responsible_employee_id": "other"},
        {"piece_id": "foreign-tenant", "user_id": "other"},
    ]
    def source(number, status, provider=None):
        return {"user_id": owner, "order_number": number, "order_status": status,
                "raw_by_source": {"salla_direct": {"id": number, "reference_id": number,
                    "status": {"slug": provider or status, "name": provider or status}}}}
    try:
        await db["unified_orders"].insert_many([
            source("1001", "in_progress"), source("1002", "reviewed"),
            source("1003", "delivering"), source("1004", "completed"),
            source("1005", "cancelled"), source("1007", "refunded"),
            source("1008", "in_progress"), source("1009", "unknown"),
            source("1010", "in_progress", "completed"),
            {**source("1006", "in_progress"), "user_id": "other"},
        ])
        await db["order_review_workflows"].insert_one(
            {"user_id": owner, "order_number": "1008", "stage": "completed"})
        # 105 legitimate receipt files: a previous 100-file detail cap must
        # not make the current-stage list disagree with its exact count.
        variants.extend({"piece_id": "extra-" + str(i), "order_number": "1001"} for i in range(103))
        await db[cards.PIECES].insert_many([{**base, **v, "batch_id": "batch-" + v["piece_id"],
            "file_number": "PF-" + v["piece_id"]} for v in variants])
        before = await db[cards.PIECES].find({}).sort("piece_id", 1).to_list(None)
        counted = await cards._received_ids(db, owner, employee)
        expected = {"r1", "r2"} | {"extra-" + str(i) for i in range(103)}
        assert counted == expected
        # Exercise actual workspace projection; keep only the unrelated waiting
        # order hydration outside this focused contract.
        async def waiting(db, *, user_id, pieces):
            return pieces
        monkeypatch.setattr(dispatch, "annotate_waiting_pieces", waiting)
        for surface in ("my_products", "monitoring"):
            detail = await dispatch._employee_workspace(db, user_id=owner, employee_id=employee,
                limit=100, piece_grain=True, received_only=True)
            rows = [product for file in detail["files"] for product in file["products"]]
            assert {row["piece_id"] for row in rows} == counted, surface
            assert all(row["supplier_received_quantity"] == 1 for row in rows)
            assert detail["summary"]["supplier_received_pieces_awaiting_handoff"] == len(rows) == 105
            assert detail["summary"]["supplier_received_orders_awaiting_handoff"] == 2
            assert detail["received_stage_contract_version"] == 1
        raw = await db[cards.PIECES].find({"user_id": owner, "responsible_employee_id": employee},
                                        {"_id": 0}).to_list(None)
        annotated = await annotate_received_stage(db, owner, raw)
        assert {row["piece_id"] for row in dispatch._piece_products(annotated)
                if row["supplier_received_quantity"] > 0} == counted
        assert await db[cards.PIECES].find({}).sort("piece_id", 1).to_list(None) == before
        # Actual stage transition invalidates BOTH reads on the next request.
        await db[cards.PIECES].update_one({"piece_id": "r1"}, {"$set": {"assembly_status": "ready"}})
        assert await cards._received_ids(db, owner, employee) == expected - {"r1"}
        await db["unified_orders"].update_one({"user_id": owner, "order_number": "1001"},
            {"$set": {"order_status": "completed", "raw_by_source.salla_direct.status": "completed"}})
        assert await cards._received_ids(db, owner, employee) == {"r2"}
    finally:
        await client.drop_database(db.name)
        client.close()
