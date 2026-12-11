"""Only dedicated authentication metadata may be written by this endpoint."""
import asyncio
from datetime import timedelta
import hashlib

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError


NONCES = "erp_order_source_nonces"
RATES = "erp_order_source_rates"
RETAIN_SECONDS = 661
WINDOW_SECONDS = 60
MAX_REQUESTS_PER_WINDOW = 6


class MetadataUnavailable(ValueError):
    pass


class NonceReplay(ValueError):
    pass


class SourceRateLimited(ValueError):
    pass


class MongoSourceMetadata:
    """Shared Mongo uniqueness and atomic increments, never process-local claims."""

    def __init__(self, db):
        self._nonces = db[NONCES]
        self._rates = db[RATES]
        self._ready = False
        self._index_lock = asyncio.Lock()

    async def _indexes(self):
        if self._ready:
            return
        async with self._index_lock:
            if self._ready:
                return
            await self._nonces.create_index("expires_at", expireAfterSeconds=0,
                                            name="erp_source_nonce_expiry_v1")
            await self._rates.create_index("expires_at", expireAfterSeconds=0,
                                           name="erp_source_rate_expiry_v1")
            self._ready = True

    async def admit(self, *, nonce_id, key_id, owner_id, now):
        try:
            await self._indexes()
            try:
                result = await self._nonces.insert_one({
                    "_id": nonce_id, "expires_at": now + timedelta(seconds=RETAIN_SECONDS),
                })
            except DuplicateKeyError:
                raise NonceReplay("erp_source_replay") from None
            if result.acknowledged is not True:
                raise MetadataUnavailable("erp_source_metadata_unavailable")
            bucket = int(now.timestamp()) // WINDOW_SECONDS
            identity = hashlib.sha256((key_id + "\n" + owner_id).encode("utf-8")).hexdigest()
            query = {"_id": identity + ":" + str(bucket)}
            update = {"$inc": {"count": 1}, "$setOnInsert": {
                "expires_at": now + timedelta(seconds=RETAIN_SECONDS),
            }}
            try:
                row = await self._rates.find_one_and_update(
                    query, update, upsert=True, return_document=ReturnDocument.AFTER)
            except DuplicateKeyError:
                # Concurrent first insertion may lose the unique _id race.
                # Increment the winner atomically; never repeat the nonce claim.
                row = await self._rates.find_one_and_update(
                    query, {"$inc": {"count": 1}}, upsert=False,
                    return_document=ReturnDocument.AFTER)
            if type(row) is not dict or type(row.get("count")) is not int or row["count"] < 1:
                raise MetadataUnavailable("erp_source_metadata_unavailable")
            if row["count"] > MAX_REQUESTS_PER_WINDOW:
                raise SourceRateLimited("erp_source_rate_limited")
        except (NonceReplay, SourceRateLimited):
            raise
        except Exception:
            raise MetadataUnavailable("erp_source_metadata_unavailable") from None
