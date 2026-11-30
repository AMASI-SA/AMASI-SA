"""Growing financial state must remain lossless across the existing storage guards."""
import asyncio
from copy import deepcopy
from random import Random

import pytest
from bson import BSON, Decimal128
from pymongo.errors import DuplicateKeyError

import operational_balance_archive as archive
from operational_balance_store import initial


class Collection:
    def __init__(self):
        self.rows = {}

    def with_options(self, **kwargs):
        return self

    async def insert_one(self, row):
        if row["_id"] in self.rows:
            raise DuplicateKeyError("already staged")
        self.rows[row["_id"]] = deepcopy(row)

    async def find_one(self, query, *args, **kwargs):
        row = self.rows.get(query.get("_id"))
        return deepcopy(row) if row and all(row.get(k) == v for k, v in query.items()) else None


class Database:
    def __init__(self):
        self.collections = {}

    def __getitem__(self, name):
        return self.collections.setdefault(name, Collection())


def noise(count, size=1024):
    rng = Random(710)
    return [rng.randbytes(size).hex() for _ in range(count)]


@pytest.mark.parametrize("growing", ["requests", "movements", "audit", "facts", "issues", "audit_event"])
def test_overflow_can_be_staged_and_read_without_losing_financial_history(monkeypatch, growing):
    # Small guards exercise the real overflow branches without a huge test fixture.
    monkeypatch.setattr(archive, "MAX_SNAPSHOT_BSON", 24_000)
    monkeypatch.setattr(archive, "MAX_ISSUE_BSON", 24_000)
    state = initial("owner")
    state.update(status="active", revision=9, started_at="2026-11-01T00:00:00+00:00")
    state["engine"] = {"audit": [], "facts": {"known": {"amount": "0.01"}}}
    state["openings"] = {"bank": {"amount": Decimal128("9007199254740993.01")}}
    payloads = noise(24)
    if growing == "requests":
        state["requests"] = {str(i): {"hash": str(i), "result": {"id": str(i), "proof": text}}
                             for i, text in enumerate(payloads)}
    elif growing in {"movements", "audit"}:
        state[growing] = [{"id": str(i), "amount": "0.01", "proof": text}
                          for i, text in enumerate(payloads)]
    elif growing == "facts":
        state["engine"]["facts"] = {str(i): {"amount": "0.01", "proof": text}
                                       for i, text in enumerate(payloads)}
    elif growing == "issues":
        state["engine"]["issues"] = [{"code": "source_conflict", "proof": text} for text in payloads]
    else:
        state["engine"]["audit"] = [{"id": "large-event", "action": "review", "proof": "".join(payloads)}]
    untouched = deepcopy(state)
    stored, pages = archive.prepare("owner", initial("owner"), initial("owner"), state, 8_000)
    assert len(BSON.encode(stored)) <= 8_000
    assert pages, "Overflow must use immutable pages instead of raising the owner-head limit"

    async def scenario():
        db = Database()
        await archive.stage_pages(db, pages)
        # Interrupted/repeated staging must be idempotent.
        await archive.stage_pages(db, pages)
        assert await archive.unpack(db, "owner", stored) == untouched
        with pytest.raises(archive.ArchiveError):
            await archive.unpack(db, "foreign-owner", stored)

    asyncio.run(scenario())
    assert state == untouched
