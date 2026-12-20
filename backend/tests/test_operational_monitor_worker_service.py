"""Default-off service, owner revocation and monitor-only write boundaries."""
import asyncio

import pytest
import operational_monitor_worker_service as service
from operational_monitor_snapshot_publisher import HEADERS, ITEMS, SCHEMA


def enabled(monkeypatch):
    monkeypatch.setenv("MEZAN_MONITOR_SAVED_SCAN_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MONITOR_SAVED_SCAN_OWNER_ID", "owner-one")


@pytest.mark.parametrize("flag,owner", [
    ("", "owner-one"), ("false", "owner-one"), ("1", "owner-one"),
    ("true", ""), ("true", " owner-one"), ("true", "owner-one "),
    ("true", "owner\nother"), ("true", "x" * 201),
])
def test_incomplete_configuration_cannot_choose_an_owner(monkeypatch, flag, owner):
    monkeypatch.setenv("MEZAN_MONITOR_SAVED_SCAN_ENABLED", flag)
    monkeypatch.setenv("MEZAN_MONITOR_SAVED_SCAN_OWNER_ID", owner)
    assert service.configured_owner() is None


class Cursor:
    def __init__(self, collection):
        self.collection = collection

    def sort(self, *args):
        return self

    def limit(self, *args):
        return self

    async def to_list(self, length):
        self.collection.reads += 1
        if self.collection.after_read:
            self.collection.after_read()
        return [{"private_source": "must-not-escape-after-revocation"}]


class Collection:
    def __init__(self, actor=None):
        self.actor = actor
        self.reads = 0
        self.writes = []
        self.after_read = None

    def find(self, *args, **kwargs):
        return Cursor(self)

    async def find_one(self, *args, **kwargs):
        self.reads += 1
        return self.actor

    async def insert_one(self, *args, **kwargs):
        self.writes.append(("insert", args, kwargs))

    async def update_one(self, *args, **kwargs):
        self.writes.append(("update", args, kwargs))

    async def replace_one(self, *args, **kwargs):
        self.writes.append(("replace", args, kwargs))


class Database(dict):
    def __missing__(self, key):
        self[key] = Collection()
        return self[key]


def actor(**changes):
    return {"id": "owner-one", "role": "owner", "is_active": True, **changes}


@pytest.mark.parametrize("record", [
    None, actor(role="staff"), actor(id="another-owner"), actor(disabled=True),
    actor(is_active=False), actor(deleted_at="2026-12-15"),
])
def test_actual_owner_must_remain_active(record):
    db = Database(users=Collection(record))
    with pytest.raises(PermissionError):
        asyncio.run(service.authorize_owner(db, "owner-one"))


def test_actual_owner_can_be_rechecked_without_exporting_private_profile():
    db = Database(users=Collection({**actor(), "email": "private@example.invalid"}))
    assert asyncio.run(service.authorize_owner(db, "owner-one")) is None


def test_disabled_cycle_performs_no_database_work(monkeypatch):
    monkeypatch.delenv("MEZAN_MONITOR_SAVED_SCAN_ENABLED", raising=False)
    db = Database()
    result = asyncio.run(service.run_cycle(db))
    assert not db
    assert result["source_reads_performed"] is False


def test_web_process_never_launches_monitor(monkeypatch):
    enabled(monkeypatch)
    monkeypatch.delenv("MEZAN_BACKGROUND_WORKER_PROCESS", raising=False)
    assert service.start_worker(Database()) is None


def test_worker_start_requires_complete_configuration(monkeypatch):
    monkeypatch.setenv("MEZAN_BACKGROUND_WORKER_PROCESS", "1")
    monkeypatch.setenv("MEZAN_MONITOR_SAVED_SCAN_ENABLED", "true")
    monkeypatch.delenv("MEZAN_MONITOR_SAVED_SCAN_OWNER_ID", raising=False)
    assert service.start_worker(Database()) is None


def scoped(db, revoked):
    async def authorize():
        if revoked[0]:
            raise PermissionError("owner scope revoked")
    return service.ScopedDatabase(db, "owner-one", authorize, authorize)


@pytest.mark.parametrize("method,args", [
    ("insert_one", ({"owner_id": "owner-one"},)),
    ("update_one", ({"owner_id": "owner-one"}, {"$set": {"balance": 0}})),
    ("replace_one", ({"owner_id": "owner-one"}, {"owner_id": "owner-one"})),
])
def test_financial_collections_cannot_be_written(method, args):
    db = Database()
    boundary = scoped(db, [False])
    with pytest.raises(PermissionError):
        asyncio.run(getattr(boundary["general_ledger"], method)(*args))
    assert not db["general_ledger"].writes


def test_revocation_during_source_read_discards_private_result():
    revoked = [False]
    db = Database()
    db["financial_movements"].after_read = lambda: revoked.__setitem__(0, True)
    boundary = scoped(db, revoked)
    with pytest.raises(PermissionError):
        asyncio.run(boundary["financial_movements"].find({}).limit(1).to_list(1))
    assert not db["financial_movements"].writes


@pytest.mark.parametrize("owner", ["foreign-owner", None])
def test_monitor_writes_cannot_cross_owner(owner):
    db = Database()
    boundary = scoped(db, [False])
    with pytest.raises(PermissionError):
        asyncio.run(boundary[HEADERS].insert_one(
            {"owner_id": owner, "schema": SCHEMA, "category": "expenses"}))
    assert not db[HEADERS].writes


def test_revoked_owner_cannot_publish_a_prepared_header():
    db = Database()
    boundary = scoped(db, [True])
    with pytest.raises(PermissionError):
        asyncio.run(boundary[HEADERS].insert_one(
            {"owner_id": "owner-one", "schema": SCHEMA, "category": "expenses"}))
    assert not db[HEADERS].writes


def test_monitor_staging_only_accepts_idempotent_owner_bound_items():
    db = Database()
    boundary = scoped(db, [False])
    row = {"_id": "row", "owner_id": "owner-one", "schema": SCHEMA,
           "category": "expenses", "generation": "g"}
    query = {k: row[k] for k in ("_id", "owner_id", "generation")}
    asyncio.run(boundary[ITEMS].update_one(query, {"$setOnInsert": row}, upsert=True))
    assert len(db[ITEMS].writes) == 1
    with pytest.raises(PermissionError):
        asyncio.run(boundary[ITEMS].update_one(query, {"$set": row}, upsert=True))
    assert len(db[ITEMS].writes) == 1


def test_unregistered_database_methods_are_not_available_to_scanners():
    db = Database()
    boundary = scoped(db, [False])
    with pytest.raises(PermissionError):
        boundary["general_ledger"].delete_many({})


def test_snapshot_reads_keep_client_and_session_capabilities_restricted():
    from types import SimpleNamespace
    class Context:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
    class Session(Context):
        def start_transaction(self, **kwargs):
            assert kwargs["read_concern"].level == "snapshot"
            return Context()
    class Client:
        async def start_session(self):
            return Session()
    class Source(Collection):
        async def find_one(self, query, **kwargs):
            assert isinstance(kwargs["session"], Session)
            return {"saved": True}
    db = Database(financial_movements=Source())
    db.client = Client()
    boundary = scoped(db, [False])
    async def scenario():
        with pytest.raises(PermissionError):
            boundary.client.drop_database("source")
        async with await boundary.client.start_session() as session:
            with pytest.raises(PermissionError):
                session.start_transaction()
            with pytest.raises(PermissionError):
                session.commit_transaction()
            async with session.start_transaction(read_concern=SimpleNamespace(level="snapshot")):
                assert await boundary["financial_movements"].find_one({}, session=session) == {"saved": True}
                cursor = boundary["financial_movements"].find({}, session=session)
                with pytest.raises(PermissionError):
                    await scoped(db, [False])["financial_movements"].find_one({}, session=session)
                with pytest.raises(PermissionError):
                    await boundary["financial_movements"].update_one({}, {"$set": {"balance": 0}}, session=session)
                with pytest.raises(PermissionError):
                    await boundary[HEADERS].insert_one({"owner_id": "owner-one", "schema": SCHEMA}, session=session)
        with pytest.raises(PermissionError):
            await boundary["financial_movements"].find_one({}, session=session)
        with pytest.raises(PermissionError):
            await cursor.to_list(1)
    asyncio.run(scenario())


def test_snapshot_session_rechecks_owner_before_entering_transaction():
    class Session:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        def start_transaction(self, **kwargs):
            raise AssertionError("revoked owner entered a snapshot transaction")
    class Client:
        async def start_session(self):
            return Session()
    from types import SimpleNamespace
    db, revoked = Database(), [False]
    db.client = Client()
    boundary = scoped(db, revoked)
    async def scenario():
        async with await boundary.client.start_session() as session:
            revoked[0] = True
            with pytest.raises(PermissionError):
                async with session.start_transaction(read_concern=SimpleNamespace(level="snapshot")):
                    pytest.fail("revoked owner entered the transaction")
    asyncio.run(scenario())

def test_dedicated_process_starts_a_named_cancellable_task(monkeypatch):
    enabled(monkeypatch)
    monkeypatch.setenv("MEZAN_BACKGROUND_WORKER_PROCESS", "1")
    async def scenario():
        db = Database()
        task = service.start_worker(db)
        assert task.get_name() == "operational-monitor-saved"
        await asyncio.sleep(0)
        assert not db
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert task.cancelled()
    asyncio.run(scenario())


def test_existing_background_jobs_are_unchanged_apart_from_the_opt_in_hook():
    import ast
    import json
    from hashlib import sha256
    from pathlib import Path
    def canonical(node):
        if isinstance(node, ast.AST):
            # Empty type_params was added in Python3.12; preserve nonempty
            # generic declarations while comparing Python3.11 and3.13.
            return [type(node).__name__, [
                (name, canonical(value)) for name, value in ast.iter_fields(node)
                if name != "type_params" or value
            ]]
        if isinstance(node, list):
            return [canonical(value) for value in node]
        return node
    tree = ast.parse(Path(service.__file__).with_name("background_worker_runtime.py").read_text())
    start = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
                 and n.name == "start_tasks")
    body = next(n for n in start.body if isinstance(n, ast.Try)).body
    # The separately owner-controlled WhatsApp sender is an explicit new
    # hook. Verify its exact shape, then keep the original frozen digest for
    # every pre-existing job and the monitor hook below.
    outreach_indexes = [i for i, n in enumerate(body) if isinstance(n, ast.ImportFrom)
                        and n.module == "whatsapp_outreach.worker"]
    assert len(outreach_indexes) == 1
    outreach_expected = ast.parse(
        "from whatsapp_outreach.worker import run as whatsapp_outreach\n"
        "tasks.append(asyncio.create_task(whatsapp_outreach(db), name='whatsapp-template-outreach'))\n").body
    outreach_index = outreach_indexes[0]
    assert [ast.dump(n) for n in body[outreach_index:outreach_index+2]] == [ast.dump(n) for n in outreach_expected]
    del body[outreach_index:outreach_index+2]
    indexes = [i for i, n in enumerate(body) if isinstance(n, ast.ImportFrom)
               and n.module == "operational_monitor_worker_service"]
    assert len(indexes) == 1
    expected = ast.parse(
        "from operational_monitor_worker_service import start_worker as saved_monitor\n"
        "monitor_task = saved_monitor(db)\n"
        "if monitor_task is not None:\n"
        "    tasks.append(monitor_task)\n").body
    index = indexes[0]
    assert [ast.dump(n) for n in body[index:index+3]] == [ast.dump(n) for n in expected]
    del body[index:index+3]
    assert sha256(json.dumps(canonical(tree), separators=(",", ":")).encode()).hexdigest() == (
        "7d2c11c400f03868da608ec638e1fe0a9c3b3004a026cbb580449f4ca0781db5")

def test_interrupted_cycle_does_not_claim_that_no_source_read_happened(monkeypatch):
    enabled(monkeypatch)
    db = Database(users=Collection(actor()))
    finished = []
    async def claimed(*args):
        return True
    async def finish(_db, _owner, _token, result):
        finished.append(result)
        return True
    async def interrupted(guarded, **kwargs):
        await guarded["financial_movements"].find_one({"user_id": "owner-one"})
        raise RuntimeError("PRIVATE SOURCE ERROR")
    import operational_monitor_saved_worker as worker
    monkeypatch.setattr(service, "_claim", claimed)
    monkeypatch.setattr(service, "_finish", finish)
    monkeypatch.setattr(worker, "run_saved_monitor_cycle", interrupted)
    result = asyncio.run(service.run_cycle(db))
    assert db["financial_movements"].reads == 1
    assert result["status"] == "cycle_unavailable"
    assert result["source_reads_performed"] is None
    assert finished[0]["source_reads_performed"] is None
    assert "PRIVATE" not in repr(result)
