"""Native read service compatibility never opens financial write capabilities."""
import asyncio
import pytest
from operational_monitor_worker_service import ScopedDatabase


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
