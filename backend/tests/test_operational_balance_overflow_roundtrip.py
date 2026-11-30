"""Growing financial state must remain lossless across the existing storage guards."""
import asyncio
from copy import deepcopy
from random import Random

import pytest
from bson import BSON, Decimal128
from pymongo.errors import DuplicateKeyError

import operational_balance_archive as archive
from operational_balance_store import initial


@pytest.fixture(autouse=True)
def enable_reviewed_page_writes(monkeypatch):
    monkeypatch.setenv("OPERATIONAL_STATE_PAGES_WRITE_ENABLED", "true")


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


def paged_fixture():
    state = initial("owner")
    state["engine"] = {"audit": [], "facts": {str(i): {"proof": p} for i, p in enumerate(noise(24))}}
    return state, archive.prepare("owner", initial("owner"), initial("owner"), state, 8_000)


@pytest.mark.parametrize("damage", ["missing", "bytes", "foreign", "offset", "manifest", "marker"])
def test_incomplete_or_foreign_pages_never_turn_into_empty_financial_values(damage):
    from operational_state_pages import PAGED
    state, (stored, pages) = paged_fixture()
    assert all(len(BSON.encode(row)) <= 8_000 for row in pages)

    async def scenario():
        db = Database()
        await archive.stage_pages(db, pages)
        leaves = [row for row in pages if row.get("kind") == "state_leaf_v1"]
        row = db[archive.AUDIT_PAGES].rows[leaves[0]["_id"]]
        if damage == "missing": del db[archive.AUDIT_PAGES].rows[row["_id"]]
        elif damage == "bytes": row["data"] = b"damaged"
        elif damage == "foreign": row["owner_id"] = "other"
        elif damage == "offset": row["offset"] += 1
        elif damage == "manifest": stored[PAGED]["fields"]["engine.facts"]["size"] += 1
        else: stored["engine"]["facts"] = {}
        with pytest.raises(archive.ArchiveError):
            await archive.unpack(db, "owner", stored)

    asyncio.run(scenario())


def test_a_competing_stager_cannot_replace_different_immutable_bytes():
    _, (_, pages) = paged_fixture()

    async def scenario():
        db = Database()
        await archive.stage_pages(db, pages)
        row = next(iter(db[archive.AUDIT_PAGES].rows.values()))
        row["data"] = b"different"
        with pytest.raises(archive.ArchiveError):
            await archive.stage_pages(db, pages)

    asyncio.run(scenario())


def test_old_snapshot_reader_rejects_the_new_representation_instead_of_showing_zero():
    _, (stored, _) = paged_fixture()
    with pytest.raises(archive.ArchiveError):
        archive.unpack_financial_snapshot(stored)


def test_new_conversion_waits_for_explicit_activation_after_read_support(monkeypatch):
    monkeypatch.delenv("OPERATIONAL_STATE_PAGES_WRITE_ENABLED", raising=False)
    state = initial("owner")
    state["requests"] = {"large": {"proof": "".join(noise(24))}}
    before = deepcopy(state)
    with pytest.raises(archive.CapacityError):
        archive.prepare("owner", initial("owner"), initial("owner"), state, 8_000)
    assert state == before


def test_existing_paged_states_stay_readable_and_writable_when_new_adoption_is_off(monkeypatch):
    state, (stored, pages) = paged_fixture()
    monkeypatch.setenv("OPERATIONAL_STATE_PAGES_WRITE_ENABLED", "false")
    changed = deepcopy(state)
    changed["audit"].append({"id": "next", "action": "retain"})
    packed, following = archive.prepare("owner", stored, state, changed, 8_000)
    async def scenario():
        db = Database()
        await archive.stage_pages(db, pages + following)
        assert await archive.unpack(db, "owner", packed) == changed
    asyncio.run(scenario())


def test_paged_updates_retain_immutable_engine_history_even_when_it_stays_inline():
    state, _ = paged_fixture()
    state['engine']['audit'] = [{'id': 'previous', 'action': 'retain'}]
    stored, _ = archive.prepare('owner', initial('owner'), initial('owner'), state, 8000)
    from operational_state_pages import PAGED
    assert 'engine.audit' not in stored[PAGED]['fields']
    changed = deepcopy(state)
    changed['engine']['audit'][0]['action'] = 'rewritten'
    with pytest.raises(archive.ArchiveError):
        archive.prepare('owner', stored, state, changed, 8000)
    changed = deepcopy(state)
    changed['audit'].append({'id': 'new', 'action': 'retain'})
    _, pages = archive.prepare('owner', stored, state, changed, 8000)
    assert pages == []  # The committed, unchanged financial tree is reused.


@pytest.mark.parametrize("case", ["receipt_only", "foreign", "unsealed"])
def test_review_storage_capability_does_not_grant_foreign_or_receipt_financial_writes(case):
    from fastapi import HTTPException
    from operational_driver_review_store import ReviewDatabase
    _, (_, pages) = paged_fixture()
    row = deepcopy(pages[0])
    class NoDatabaseIO:
        def __getitem__(self, name):
            pytest.fail("Invalid storage authority must be rejected before database access")
    operation = "receipt_resubmission" if case == "receipt_only" else "review"
    if case == "foreign": row["owner_id"] = "foreign"
    if case == "unsealed": row["_id"] = "0" * 64
    scoped = ReviewDatabase(NoDatabaseIO(), None, "owner", operation=operation)
    async def scenario():
        with pytest.raises(HTTPException) as rejected:
            await scoped.stage_storage_pages([row])
        assert rejected.value.detail["code"] == "operational_driver_review_capability_denied"
    asyncio.run(scenario())
