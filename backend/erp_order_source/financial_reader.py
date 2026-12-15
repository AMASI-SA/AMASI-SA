"""Bounded indexed financial decision reads. No index creation or business I/O writes."""
import asyncio
from datetime import timezone

from . import financial_wire as wire
from .financial_projection import POLICY, SOURCE_NAMESPACE


MAX_IMMUTABLE_BYTES = 65536
DISCOVERY_INDEX_NAME = "erp_manual_receipt_approval_source_v1"
# Definition is provided for isolated Mongo CI / a separately authorized future
# schema change. This module never calls create_index/ensure_indexes.
DISCOVERY_INDEX_KEYS = [("user_id", 1), ("approval_policy", 1), ("at", 1), ("_id", 1)]
IMMUTABLE_PROJECTION = {key: 1 for key in
    ("_id", "user_id", "kind", "decision", "approval_policy", "actor_id", "at", "note", "review_snapshot", "result", "seal")}


def bounded_pipeline(query, *, limit, after=None):
    pipeline = [{"$match": query}]
    if after is not None:
        pipeline.append({"$sort": {"at": 1, "_id": 1}})
    pipeline.extend([
        {"$limit": limit},
        {"$project": IMMUTABLE_PROJECTION},
        {"$project": {"_id": 1, "at": 1, "source": {"$cond": [
            {"$lte": [{"$bsonSize": "$$ROOT"}, MAX_IMMUTABLE_BYTES]}, "$$ROOT", None]}}},
    ])
    return pipeline


def window_query(owner_id, window, after=None):
    begin, end = (wire.instant(window[key]).astimezone(timezone.utc) for key in ("from", "to"))
    # The existing writer emits ISO's auto precision: whole-second and
    # microsecond UTC forms both represent valid original approvals.
    lower = min(window["from"], begin.isoformat())
    upper = max(window["to"], end.isoformat())
    query = {"user_id": owner_id, "approval_policy": POLICY, "at": {"$gte": lower, "$lte": upper},
             "_id": {"$type": "string", "$regex": "^[a-f0-9]{64}$"}}
    if after:
        query["$or"] = [{"at": {"$gt": after["at"]}}, {"at": after["at"], "_id": {"$gt": after["id"]}}]
    return query


class MongoFinancialEventReader:
    def __init__(self, db):
        self._db = db

    async def by_ids(self, owner_id, identities):
        # _id equality/$in is independent of the optional discovery index.
        query = {"user_id": owner_id, "_id": {"$in": identities}}
        return await self._db[SOURCE_NAMESPACE].aggregate(
            bounded_pipeline(query, limit=len(identities)), hint="_id_", maxTimeMS=1500,
            allowDiskUse=False).to_list(length=len(identities))

    async def discovery_index_ready(self):
        # Motor/PyMongo index_information accepts session/comment only. Index
        # metadata is finite (Mongo's per-collection index limit); bound the
        # await without passing an unsupported server option to this API.
        info = await asyncio.wait_for(self._db[SOURCE_NAMESPACE].index_information(), timeout=1.5)
        index = info.get(DISCOVERY_INDEX_NAME)
        return (type(index) is dict and list(index.get("key", [])) == DISCOVERY_INDEX_KEYS
            and not index.get("sparse") and not index.get("partialFilterExpression")
            and not index.get("hidden") and "expireAfterSeconds" not in index
            and (not index.get("collation") or index["collation"].get("locale") == "simple"))

    async def window(self, owner_id, selection, after):
        query = window_query(owner_id, selection["window"], after)
        count = selection["limit"] + 1
        # Passing a non-None sort sentinel orders the first page too.
        return await self._db[SOURCE_NAMESPACE].aggregate(
            bounded_pipeline(query, limit=count, after=after or {}), hint=DISCOVERY_INDEX_NAME,
            maxTimeMS=1500, allowDiskUse=False).to_list(length=count)
