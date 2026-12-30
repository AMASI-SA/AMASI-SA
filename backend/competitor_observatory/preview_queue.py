"""Bounded owner-scoped preview mailboxes for explicitly launched workers.

Each owner has two fixed slots. Two fixed global permits bound current worker
leases across processes. Results are published atomically on the owned permit
and retained until the original consumer copies them or its deadline expires.
This fences stale results; it does not claim an absolute physical browser count
under arbitrary network partitions. The existing child bridge owns cleanup.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
from urllib.parse import parse_qsl, urlsplit
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from .config_store import _canonical_configuration, configuration_fingerprint, load_runtime_configuration
from .preview import PreviewWorkerError, _preview_profile
from .safety import canonicalize_url

SLOTS = "competitor_observatory_preview_slots"
WORKERS = "competitor_observatory_preview_workers"
SLOT_COUNT = 2
REQUEST_TIMEOUT_SECONDS = 210
WORKER_LEASE_SECONDS = 20
MAX_RESPONSE_BYTES = 2_000_000
POLL_SECONDS = .05
MAX_POLL_SECONDS = .5
WORKER_POLL_SECONDS = 1
_ERROR_CODES = frozenset({
    "preview_worker_busy", "preview_worker_not_configured", "preview_worker_configuration_too_large",
    "preview_worker_unavailable", "preview_worker_timeout", "preview_worker_response_too_large",
    "preview_worker_invalid_response", "preview_configuration_changed", "preview_configuration_unavailable",
    "preview_request_expired", "preview_account_not_allowed", "preview_unsupported_source",
})


def _now():
    return datetime.now(timezone.utc)


def _utc(value):
    if not isinstance(value, datetime):
        raise ValueError("invalid_preview_timestamp")
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _owner(owner):
    if not isinstance(owner, str) or not owner.strip() or len(owner) > 200:
        raise PreviewWorkerError("preview_account_not_allowed")
    return owner


def _slot_id(owner, index):
    return "preview-v1:" + hashlib.sha256(_owner(owner).encode()).hexdigest() + ":" + str(index)


def _unsupported():
    return {"supported": False, "sort_verified": False, "sample": [], "suggested_sources": [],
            "error_code": "unsupported_source"}


def _approved_url(url, config):
    canonical = canonicalize_url(url)
    values = [v for k, v in parse_qsl(urlsplit(canonical).query, keep_blank_values=True)
              if k in {"sort", "sort_by", "sortBy"}]
    if len(values) > 1 or any(v != "bestSell" for v in values) or _preview_profile(canonical, config) is None:
        return None
    # DNS/public-address validation and pinning remain authoritative inside the
    # browser child, exactly as in the local preview transport.
    return canonical


def _error_code(exc):
    code = getattr(exc, "code", None)
    return code if isinstance(code, str) and code in _ERROR_CODES else "preview_worker_unavailable"


def _response_json(result):
    try:
        if not isinstance(result, dict) or not isinstance(result.get("supported"), bool):
            raise ValueError
        encoded = json.dumps(result, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > MAX_RESPONSE_BYTES:
            raise PreviewWorkerError("preview_worker_response_too_large")
        return encoded
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise PreviewWorkerError("preview_worker_invalid_response") from None


class PreviewQueue:
    def __init__(self, db):
        self.db = db
        self.initialized = False

    async def initialize(self):
        if not self.initialized:
            await self.db[SLOTS].create_index([("user_id", 1), ("state", 1), ("deadline", 1)])
            self.initialized = True

    async def _configuration_matches(self, owner, digest):
        try:
            config = await load_runtime_configuration(self.db, owner)
            return config is not None and config["_runtime_config_sha256"] == digest
        except ValueError:
            return False

    async def _ensure_slots(self, owner):
        for index in range(SLOT_COUNT):
            key = _slot_id(owner, index)
            try:
                await self.db[SLOTS].update_one({"_id": key, "user_id": owner}, {"$setOnInsert": {
                    "_id": key, "user_id": owner, "slot": index, "state": "idle", "deadline": _now()}}, upsert=True)
            except DuplicateKeyError:
                # A concurrent request may have created the same fixed slot.
                pass

    async def preview(self, owner_id, url, config):
        owner = _owner(owner_id)
        canonical = canonicalize_url(url)
        try:
            canonical = _approved_url(canonical, config)
            if canonical is None:
                return _unsupported()
            return await asyncio.wait_for(self._request(owner, canonical, config),
                                          timeout=min(210, REQUEST_TIMEOUT_SECONDS))
        except PreviewWorkerError:
            raise
        except asyncio.TimeoutError:
            raise PreviewWorkerError("preview_worker_timeout") from None
        except Exception:
            raise PreviewWorkerError("preview_worker_unavailable") from None

    async def _request(self, owner, url, config):
        digest = configuration_fingerprint(config)
        if config.get("_runtime_config_sha256", digest) != digest or not await self._configuration_matches(owner, digest):
            raise PreviewWorkerError("preview_configuration_changed")
        await self.initialize()
        await self._ensure_slots(owner)
        nonce, claimed = uuid4().hex, None
        now = _now()
        deadline = now + timedelta(seconds=min(210, REQUEST_TIMEOUT_SECONDS))
        try:
            for index in range(SLOT_COUNT):
                claimed = await self.db[SLOTS].find_one_and_update({"_id": _slot_id(owner, index),
                    "user_id": owner, "$or": [{"state": "idle"}, {"deadline": {"$lte": now}}]}, {
                    "$set": {"state": "queued", "request_nonce": nonce, "url": url,
                             "config_sha256": digest, "created_at": now, "deadline": deadline},
                    "$unset": {key: "" for key in ("worker_token", "lease_until", "permit_id", "permit_token")}},
                    return_document=ReturnDocument.AFTER)
                if claimed is not None:
                    break
            if claimed is None:
                raise PreviewWorkerError("preview_worker_busy")
            delay = POLL_SECONDS
            while _now() < deadline:
                row = await self.db[SLOTS].find_one({"_id": claimed["_id"], "user_id": owner, "request_nonce": nonce})
                if row is None or row.get("config_sha256") != digest:
                    raise PreviewWorkerError("preview_request_expired")
                if row.get("permit_id") and row.get("permit_token"):
                    permit = await self.db[WORKERS].find_one({"_id": row["permit_id"], "user_id": owner,
                        "request_nonce": nonce, "lease_token": row["permit_token"]})
                    if permit and permit.get("state") in {"ready", "failed"}:
                        if not await self._configuration_matches(owner, digest):
                            raise PreviewWorkerError("preview_configuration_changed")
                        if _utc(permit["deadline"]) <= _now() or permit.get("config_sha256") != digest:
                            raise PreviewWorkerError("preview_request_expired")
                        if permit["state"] == "failed":
                            code = permit.get("error_code")
                            raise PreviewWorkerError(code if code in _ERROR_CODES else "preview_worker_unavailable")
                        raw = permit.get("response_json")
                        if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_RESPONSE_BYTES:
                            raise PreviewWorkerError("preview_worker_invalid_response")
                        result = json.loads(raw)
                        _response_json(result)
                        return result
                await asyncio.sleep(min(delay, max(0, (deadline - _now()).total_seconds())))
                delay = min(delay * 1.5, MAX_POLL_SECONDS)
            raise PreviewWorkerError("preview_worker_timeout")
        finally:
            if claimed is not None:
                try:
                    await asyncio.wait_for(self._release_request(owner, claimed["_id"], nonce), timeout=2)
                except Exception:
                    # The fixed deadline fences this request if storage is down.
                    pass

    async def _release_request(self, owner, slot_id, nonce):
        previous = await self.db[SLOTS].find_one_and_update(
            {"_id": slot_id, "user_id": owner, "request_nonce": nonce},
            {"$set": {"state": "idle", "deadline": _now()}, "$unset": {key: "" for key in (
                "request_nonce", "url", "config_sha256", "created_at", "worker_token", "lease_until", "permit_id", "permit_token")}},
            return_document=ReturnDocument.BEFORE)
        if previous and previous.get("permit_id"):
            await self._release_permit(previous["permit_id"], owner, nonce, previous.get("permit_token"))

    async def _ensure_permits(self):
        # Called only by the explicitly launched worker, never web initialization.
        for index in range(SLOT_COUNT):
            try:
                await self.db[WORKERS].update_one({"_id": "preview-worker:" + str(index)}, {
                    "$setOnInsert": {"state": "idle", "lease_until": _now()}}, upsert=True)
            except DuplicateKeyError:
                pass

    async def _release_permit(self, permit_id, owner, nonce, token, *, running_only=False):
        await self.db[WORKERS].update_one({"_id": permit_id, "user_id": owner,
            "request_nonce": nonce, "lease_token": token, **({"state": "running"} if running_only else {})},
            {"$set": {"state": "idle", "lease_until": _now()},
            "$unset": {key: "" for key in ("user_id", "request_nonce", "lease_token", "slot_id", "deadline",
                "config_sha256", "response_json", "error_code")}})

    async def _claim_pending(self, accounts):
        for owner in accounts:
            for index in range(SLOT_COUNT):
                now = _now()
                available = {"$or": [{"state": "queued"}, {"state": "running", "lease_until": {"$lte": now}}],
                             "deadline": {"$gt": now}}
                row = await self.db[SLOTS].find_one({"_id": _slot_id(owner, index), "user_id": owner, **available})
                if row is None:
                    continue
                if row["state"] == "running" and row.get("permit_id") and row.get("permit_token"):
                    finished = await self.db[WORKERS].find_one({"_id": row["permit_id"], "user_id": owner,
                        "request_nonce": row["request_nonce"], "lease_token": row["permit_token"],
                        "state": {"$in": ["ready", "failed"]}, "deadline": {"$gt": now}})
                    if finished:
                        # Recover a worker crash after the atomic result write;
                        # the result remains reserved for its original consumer.
                        await self.db[SLOTS].update_one({"_id": row["_id"], "user_id": owner,
                            "request_nonce": row["request_nonce"], "worker_token": row["worker_token"],
                            "permit_token": row["permit_token"], "state": "running"},
                            {"$set": {"state": finished["state"]}})
                        continue
                deadline = _utc(row["deadline"])
                if (deadline - _utc(row["created_at"])).total_seconds() > 210:
                    continue
                lease = min(now + timedelta(seconds=WORKER_LEASE_SECONDS), deadline)
                for permit_index in range(SLOT_COUNT):
                    permit_id, permit_token = "preview-worker:" + str(permit_index), uuid4().hex
                    permit = await self.db[WORKERS].find_one_and_update({"_id": permit_id,
                        "$or": [{"state": "idle"}, {"lease_until": {"$lte": now}}]}, {
                        "$set": {"state": "running", "user_id": owner, "request_nonce": row["request_nonce"],
                            "lease_token": permit_token, "slot_id": row["_id"], "lease_until": lease,
                            "deadline": deadline, "config_sha256": row["config_sha256"]},
                        "$unset": {"response_json": "", "error_code": ""}}, return_document=ReturnDocument.AFTER)
                    if permit is None:
                        continue
                    worker_token = uuid4().hex
                    claimed = await self.db[SLOTS].find_one_and_update({"_id": row["_id"], "user_id": owner,
                        "request_nonce": row["request_nonce"], **available}, {"$set": {"state": "running",
                            "worker_token": worker_token, "lease_until": lease,
                            "permit_id": permit_id, "permit_token": permit_token}}, return_document=ReturnDocument.AFTER)
                    if claimed is not None:
                        return claimed, permit
                    await self._release_permit(permit_id, owner, row["request_nonce"], permit_token)
                return None
        return None

    def _permit_query(self, row, permit):
        return {"_id": permit["_id"], "user_id": row["user_id"], "request_nonce": row["request_nonce"],
                "lease_token": permit["lease_token"], "slot_id": row["_id"], "config_sha256": row["config_sha256"],
                "state": "running", "lease_until": {"$gt": _now()}, "deadline": {"$gt": _now()}}

    def _worker_query(self, row):
        return {"_id": row["_id"], "user_id": row["user_id"], "request_nonce": row["request_nonce"],
                "worker_token": row["worker_token"], "permit_token": row["permit_token"],
                "permit_id": row["permit_id"],
                "state": "running", "deadline": {"$gt": _now()}, "lease_until": {"$gt": _now()}}

    async def _renew(self, row, permit):
        lease = min(_now() + timedelta(seconds=WORKER_LEASE_SECONDS), _utc(row["deadline"]))
        current = await self.db[WORKERS].update_one(self._permit_query(row, permit), {"$set": {"lease_until": lease}})
        if not current.matched_count:
            return False
        updated = await self.db[SLOTS].update_one(self._worker_query(row), {"$set": {"lease_until": lease}})
        return bool(updated.matched_count)

    async def _publish(self, row, permit, result=None, code=None):
        if await self.db[SLOTS].find_one(self._worker_query(row)) is None:
            return False
        fields = {"state": "failed" if code else "ready", "lease_until": _utc(row["deadline"])}
        fields.update({"error_code": code} if code else {"response_json": _response_json(result)})
        # The result CAS and global-permit fencing are the SAME atomic write.
        # A reclaimed permit can never receive an old worker's response.
        current = await self.db[WORKERS].update_one(self._permit_query(row, permit), {"$set": fields})
        if not current.matched_count:
            return False
        try:
            await self.db[SLOTS].update_one(self._worker_query(row), {"$set": {"state": fields["state"]}})
        except Exception:
            # The permit already contains the durable fenced result. Consumers
            # read it even if this optional bookkeeping write was not received.
            pass
        return True

    async def _execute(self, row, permit, config, digest):
        child, published = None, False
        try:
            if row["user_id"] not in config.get("user_ids", []):
                raise PreviewWorkerError("preview_account_not_allowed")
            if (configuration_fingerprint(config) != digest or row.get("config_sha256") != digest
                    or not await self._configuration_matches(row["user_id"], digest)):
                raise PreviewWorkerError("preview_configuration_changed")
            canonical = _canonical_configuration(config)
            if _approved_url(row.get("url"), canonical) != row.get("url"):
                raise PreviewWorkerError("preview_unsupported_source")
            from .preview import preview_in_worker
            child = asyncio.create_task(preview_in_worker(row["url"], canonical))
            while not child.done():
                remaining = (_utc(row["deadline"]) - _now()).total_seconds()
                if remaining <= 0:
                    raise PreviewWorkerError("preview_worker_timeout")
                await asyncio.wait({child}, timeout=min(WORKER_POLL_SECONDS, remaining))
                if not await self._renew(row, permit):
                    return {"status": "stale"}
            result = await child
            if (configuration_fingerprint(config) != digest or row["user_id"] not in config.get("user_ids", [])
                    or not await self._configuration_matches(row["user_id"], digest)):
                raise PreviewWorkerError("preview_configuration_changed")
            published = await self._publish(row, permit, result=result)
            return {"status": "ready" if published else "stale"}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            code = _error_code(exc)
            try:
                published = await self._publish(row, permit, code=code)
            except Exception:
                published = False
            return {"status": "failed" if published else "stale", "error_code": code}
        finally:
            if child is not None and not child.done():
                child.cancel()
                try:
                    await child
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
            if not published:
                try:
                    # Publication can commit even if its acknowledgement is
                    # lost. Only abandon running work; preserve ready/failed
                    # outcomes for their original consumer and crash recovery.
                    await self._release_permit(permit["_id"], row["user_id"], row["request_nonce"],
                                               permit["lease_token"], running_only=True)
                except Exception:
                    pass

    async def run_pending(self, accounts, config, limit=2):
        claims, tasks = [], []
        try:
            allowed = config.get("user_ids") if isinstance(config, dict) else None
            if (not isinstance(accounts, list) or len(accounts) > 200 or not isinstance(allowed, list)
                    or any(_owner(owner) not in allowed for owner in accounts)):
                raise PreviewWorkerError("preview_account_not_allowed")
            digest = configuration_fingerprint(config)
            limit = min(SLOT_COUNT, max(0, int(limit)))
            if not accounts or not limit:
                return {"processed": 0, "previews": []}
            await self.initialize()
            await self._ensure_permits()
            for _ in range(limit):
                claim = await self._claim_pending(list(dict.fromkeys(accounts)))
                if claim is None:
                    break
                claims.append(claim)
                tasks.append(asyncio.create_task(self._execute(*claim, config, digest)))
            results = await asyncio.gather(*tasks)
            return {"processed": len(claims), "previews": results}
        except asyncio.CancelledError:
            raise
        except PreviewWorkerError:
            raise
        except Exception:
            raise PreviewWorkerError("preview_worker_unavailable") from None
        finally:
            for task in tasks:
                if not task.done() and not task.cancelling():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            for row, permit in claims:
                try:
                    await self._release_permit(permit["_id"], row["user_id"], row["request_nonce"],
                                               permit["lease_token"], running_only=True)
                except Exception:
                    pass
