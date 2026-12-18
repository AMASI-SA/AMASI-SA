"""Native read service compatibility never opens financial write capabilities."""
import asyncio
import pytest
from operational_monitor_worker_service import ScopedDatabase
from operational_monitor_snapshot_publisher import ITEMS, SCHEMA, fingerprint


class Cursor:
    def __init__(self, on_read):
        self.on_read = on_read
        self.used = False
    def __aiter__(self):
        return self
    async def __anext__(self):
        if self.used:
            raise StopAsyncIteration
        self.used = True
        self.on_read()
        return {"saved": True}


class Collection:
    def __init__(self, on_read=lambda: None):
        self.on_read = on_read
        self.aggregations = []
    def aggregate(self, pipeline, **kwargs):
        self.aggregations.append(pipeline)
        return Cursor(self.on_read)
    async def find_one(self, *args, **kwargs):
        self.on_read()
        return {"saved": True}
    async def insert_one(self, *args, **kwargs):
        pytest.fail("financial write reached raw database")


def boundary(collection, revoked):
    async def authorize():
        if revoked[0]:
            raise PermissionError("revoked")
    return ScopedDatabase({"bnpl_settings": collection, "payment_transactions": collection},
                          "owner", authorize, authorize)


def test_native_attribute_reads_still_use_guarded_collection():
    scoped = boundary(Collection(), [False])
    assert asyncio.run(scoped.bnpl_settings.find_one({"user_id": "owner"})) == {"saved": True}
    with pytest.raises(PermissionError):
        asyncio.run(scoped.bnpl_settings.insert_one({"owner_id": "owner"}))
    with pytest.raises(AttributeError):
        scoped.drop_database


@pytest.mark.parametrize("pipeline", [
    [{"$out": "general_ledger"}], [{"$merge": "general_ledger"}],
    [{"$lookup": {"from": "users"}}], [{"$unionWith": "users"}],
    [{"$project": {"x": {"$function": {"body": "evil"}}}}],
    [{"$group": {"x": {"$accumulator": {"init": "evil"}}}}],
    [{"$match": {"$where": "evil"}}],
])
def test_aggregation_cannot_write_join_or_execute_code(pipeline):
    collection = Collection()
    scoped = boundary(collection, [False])
    with pytest.raises(PermissionError):
        scoped.payment_transactions.aggregate(pipeline)
    assert not collection.aggregations


@pytest.mark.parametrize("revoke", [False, True])
def test_native_aggregation_checks_owner_after_each_cursor_read(revoke):
    revoked = [False]
    collection = Collection(lambda: revoked.__setitem__(0, revoke))
    scoped = boundary(collection, revoked)
    async def scenario():
        return [r async for r in scoped.payment_transactions.aggregate([
            {"$match": {"user_id": "owner"}}, {"$group": {"_id": None, "total": {"$sum": "$amount"}}},
        ])]
    if revoke:
        with pytest.raises(PermissionError):
            asyncio.run(scenario())
    else:
        assert asyncio.run(scenario()) == [{"saved": True}]


@pytest.mark.parametrize("corrupt",["financial_collection","foreign_owner","mutable_id","mixed_generation","oversize"])
def test_batched_staging_cannot_expand_monitor_write_scope(corrupt):
    class Raw:
        async def bulk_write(self,*args,**kwargs):pytest.fail("invalid batch reached raw database")
    generation="a"*64
    row={"_id":fingerprint(["monitor-row",generation,0]),"owner_id":"owner","schema":SCHEMA,
         "category":"orders","generation":generation,"sort_key":0}
    rows=[dict(row)];name=ITEMS
    if corrupt=="financial_collection":name="general_ledger"
    elif corrupt=="foreign_owner":rows[0]["owner_id"]="other"
    elif corrupt=="mutable_id":rows[0]["_id"]="arbitrary"
    elif corrupt=="mixed_generation":rows.append({**row,"generation":"b"*64})
    else:rows=rows*2001
    async def authorized():pass
    scoped=ScopedDatabase({name:Raw()},"owner",authorized,authorized)
    with pytest.raises(PermissionError):asyncio.run(scoped[name].stage_monitor_items(rows))


def test_batch_is_set_on_insert_only_and_revocation_prevents_header_publication(monkeypatch):
    # The focused suite deliberately has no Mongo driver dependency. This
    # constructor spy tests the driver boundary; original-stage execution and
    # real-Mongo service tests exercise the actual PyMongo write model.
    import sys,types
    class UpdateOne:
        def __init__(self,query,update,*,upsert):
            self.query,self.update,self.upsert=query,update,upsert
    monkeypatch.setitem(sys.modules,"pymongo",types.SimpleNamespace(UpdateOne=UpdateOne))
    calls=[];revoked=[False]
    class Raw:
        async def bulk_write(self,operations,*,ordered):
            assert ordered is False
            assert all(set(op.update)=={"$setOnInsert"} and op.upsert
                       and set(op.query)=={"_id","owner_id","generation"} for op in operations)
            calls.append(len(operations));revoked[0]=True
    async def authorized():
        if revoked[0]:raise PermissionError("revoked after stage")
    scoped=ScopedDatabase({ITEMS:Raw()},"owner",authorized,authorized)
    generation="a"*64
    rows=[{"_id":fingerprint(["monitor-row",generation,i]),"owner_id":"owner","schema":SCHEMA,
           "category":"orders","generation":generation,"sort_key":i} for i in range(20)]
    with pytest.raises(PermissionError):asyncio.run(scoped[ITEMS].stage_monitor_items(rows))
    assert calls==[20]
