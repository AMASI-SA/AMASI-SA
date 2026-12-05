"""Consume local order changes up to a majority-committed diagnostic boundary.

Only source keys leave Mongo's stream. This is an order-input diagnostic, not
a partial financial snapshot. A boundary is an insert in a separate collection:
an empty change-stream batch alone is not proof of reaching the cutoff.
"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import uuid4

from bson import BSON
from pymongo import UpdateOne
from pymongo.errors import OperationFailure
from pymongo.write_concern import WriteConcern

BOUNDARIES = "operational_order_verify_boundaries_v1"
WORK = "operational_order_verify_changed_keys_v1"
ORDERS = "unified_orders"
TTL_DAYS = 7
EVENT_LIMIT = 100
WC = WriteConcern("majority", wtimeout=2000)


class RebuildRequired(Exception):
    """Private diagnostic control signal. No previous money or source is changed."""


async def ensure_indexes(db):
    await db[BOUNDARIES].create_index("expires_at", expireAfterSeconds=0)
    await db[WORK].create_index("expires_at", expireAfterSeconds=0)
    await db[WORK].create_index([("owner", 1), ("run", 1), ("_id", 1)])


def _now():
    return datetime.now(timezone.utc)


async def boundary(db, owner, verify):
    """Durably insert a point in oplog order without updating any business row."""
    name = uuid4().hex
    await verify()
    async with await db.client.start_session() as session:
        await db[BOUNDARIES].with_options(write_concern=WC).insert_one(
            {"_id": name, "owner": owner, "expires_at": _now() + timedelta(days=TTL_DAYS)},
            session=session)
        ts = session.operation_time
    return name, ts


async def initial_anchor(db, owner, verify):
    # Standalone/offline fixtures or restricted deployments can always use a
    # bounded primary scan. No credentials or new financial privilege is needed.
    hello = await db.command("hello")
    if not hello.get("setName") and hello.get("msg") != "isdbgrid":
        return None
    try:
        async with db.watch(_pipeline(owner), full_document="updateLookup",
                            batch_size=EVENT_LIMIT, max_await_time_ms=100) as stream:
            token = stream.resume_token
        if token is not None:
            return {"token": token}
        _, ts = await boundary(db, owner, verify)
        return {"at": ts} if ts is not None else None
    except OperationFailure as exc:
        if exc.code in (13, 20, 136, 260, 280, 286, 40573, 40615) or exc.has_error_label("NonResumableChangeStreamError"):
            return None
        raise


def _pipeline(owner):
    # No preimages needed. For deletes/replacements and ownership transfer the
    # old tenant can be unknowable; abandon delta rather than guess or expose
    # another account. Ordinary updates may have arrived through any local writer.
    return [
        # Keep this first, metadata-only predicate independently pushable ahead
        # of the postimage lookup. Other business collections are not inputs.
        {"$match": {"$or": [
            {"ns.coll": {"$in": [ORDERS, BOUNDARIES]}},
            {"operationType": {"$in": ["dropDatabase", "invalidate"]}},
            {"operationType": "rename", "to.coll": ORDERS},
        ]}},
        {"$match": {"$or": [
            {"ns.coll": BOUNDARIES, "operationType": "insert", "fullDocument.owner": owner},
            {"ns.coll": ORDERS, "$or": [
                {"operationType": {"$in": ["delete", "replace", "drop", "rename", "invalidate"]}},
                {"operationType": {"$in": ["insert", "update"]}, "fullDocument.user_id": owner},
                {"operationType": "update", "$or": [
                    {"fullDocument": None}, {"updateDescription.updatedFields.user_id": {"$exists": True}},
                    {"updateDescription.removedFields": "user_id"}]},
            ]},
            {"operationType": {"$in": ["dropDatabase", "invalidate"]}},
            {"operationType": "rename", "to.coll": ORDERS},
        ]}},
        {"$project": {"_id": 1, "op": "$operationType", "boundary": {"$cond": [{"$eq": ["$ns.coll", BOUNDARIES]}, "$documentKey._id", "$$REMOVE"]},
            "owned": {"$eq": ["$fullDocument.user_id", {"$literal": owner}]},
            "changed_owner": {"$or": [
                {"$ne": [{"$type": "$updateDescription.updatedFields.user_id"}, "missing"]},
                {"$in": ["user_id", {"$ifNull": ["$updateDescription.removedFields", []]}]},
            ]},
            # Foreign document keys never leave the server.
            "key": {"$cond": [{"$and": [{"$eq": ["$ns.coll", ORDERS]},
                                          {"$eq": ["$fullDocument.user_id", {"$literal": owner}]}]},
                              "$documentKey._id", "$$REMOVE"]},
        }},
    ]


def _resume(anchor):
    if isinstance(anchor, dict) and anchor.get("token") is not None:
        return {"resume_after": anchor["token"]}
    if isinstance(anchor, dict) and anchor.get("at") is not None:
        return {"start_at_operation_time": anchor["at"]}
    raise RebuildRequired


async def _collect(db, owner, row, verify):
    keys = {}
    anchor = row["anchor"]
    sealed = False
    try:
        async with db.watch(_pipeline(owner), full_document="updateLookup",
                            batch_size=EVENT_LIMIT, max_await_time_ms=100, **_resume(anchor)) as stream:
            for _ in range(EVENT_LIMIT):
                e = await stream.try_next()
                if e is None:
                    if not stream.alive:
                        raise RebuildRequired
                    if stream.resume_token is not None:
                        anchor = {"token": stream.resume_token}
                    break
                anchor = {"token": e["_id"]}  # never advance beyond the exact end event
                if "boundary" in e:
                    if e["boundary"] == row["end"]:
                        sealed = True
                        break
                    continue
                if (e["op"] not in ("insert", "update") or not e.get("owned")
                        or e.get("changed_owner") or "key" not in e):
                    raise RebuildRequired
                key = e["key"]
                # Hash includes BSON type and tenant/run. No order/customer
                # payload or payment information is copied to this queue.
                digest = sha256(BSON.encode({"owner": owner, "run": row["generation"], "k": key})).hexdigest()
                keys[digest] = key
    except OperationFailure as exc:
        if exc.code in (13, 20, 136, 260, 280, 286, 40573, 40615) or exc.has_error_label("NonResumableChangeStreamError"):
            raise RebuildRequired from None
        raise
    if keys:
        await verify()
        # Replaying a page after a failed or losing progress CAS is harmless.
        # All keys must be durable BEFORE progress can pass their oplog tokens.
        expiry = row["expires_at"]
        await db[WORK].with_options(write_concern=WC).bulk_write([
            UpdateOne({"_id": digest, "owner": owner, "run": row["generation"]},
                      {"$setOnInsert": {"source": key, "expires_at": expiry}}, upsert=True)
            for digest, key in keys.items()
        ])
    return {**row, "anchor": anchor, "phase": "verify" if sealed else "collect"}


async def next_batch(db, owner, current, verify, *, classify, fields, limit, categories):
    if current["status"] == "completed":
        end, _ = await boundary(db, owner, verify)
        row = {"generation": uuid4().hex, "step": 0, "end": end,
               "anchor": current["anchor"], "phase": "collect", "mode": "changes",
               "expires_at": _now() + timedelta(days=TTL_DAYS), "cursor": None,
               "checked": 0, "counts": dict.fromkeys(categories, 0)}
    else:
        row = current
    expires = row["expires_at"].replace(tzinfo=timezone.utc)
    # Leave one day before TTL cleanup; no late resumption over incomplete work.
    if _now() + timedelta(days=1) >= expires:
        raise RebuildRequired
    if row["phase"] == "collect":
        row = await _collect(db, owner, row, verify)
    counts, size, finished = dict.fromkeys(categories, 0), 0, False
    if row["phase"] == "verify":
        query = {"owner": owner, "run": row["generation"]}
        if row["cursor"] is not None:
            query["_id"] = {"$gt": row["cursor"]}
        work = await db[WORK].find(query, {"_id": 1, "source": 1}, max_time_ms=2000).sort(
            "_id", 1).limit(limit+1).to_list(limit+1)
        batch = work[:limit]
        if batch:
            keys = [item["source"] for item in batch]
            rows = await db[ORDERS].find(
                {"user_id": owner, "_id": {"$in": keys}}, fields, max_time_ms=2000
            ).limit(len(keys)+1).to_list(len(keys)+1)
            if len(rows) != len(keys) or any(r.get("user_id") != owner for r in rows):
                raise RebuildRequired
            counts = await classify(db[ORDERS], owner, rows)
            size = len(rows)
            row["cursor"] = batch[-1]["_id"]
        finished = len(work) <= limit
    return {**row, "_id": owner, "step": row["step"] + 1,
            "status": "completed" if finished else "pending",
            "checked": row["checked"] + size,
            "counts": {key: row["counts"][key] + counts[key] for key in categories},
            "last_batch": {"checked": size, "counts": counts}}
