"""Bounded owner-scoped preview mailboxes for explicitly launched workers.

Each owner has two fixed slots. Two fixed global permits bound current worker
leases across processes. Results are published atomically on the owned permit
and retained until the original consumer copies them or its deadline expires.
Keyed logical requests additionally use sixteen fixed TTL response buckets per
owner, so transport retries share one job without retaining active worker slots.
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

from .config_store import _canonical_configuration, _runtime_configuration, _runtime_revision, load_runtime_configuration
from .preview import PreviewWorkerError, _preview_profile
from .safety import canonicalize_url

SLOTS = "competitor_observatory_preview_slots"
WORKERS = "competitor_observatory_preview_workers"
REPLAYS = "competitor_observatory_preview_replays"
SLOT_COUNT = 2
REPLAY_CAPACITY = 16
REPLAY_RETENTION_SECONDS = 60
REQUEST_TIMEOUT_SECONDS = 210
WORKER_LEASE_SECONDS = 20
MAX_RESPONSE_BYTES = 2_000_000
POLL_SECONDS = .05
MAX_POLL_SECONDS = .5
WORKER_POLL_SECONDS = 1
_PRIVATE_EXECUTION_FIELDS = frozenset({
    "selectors", "browser_channel", "max_retained_cards", "dom_retention_limit", "max_seconds",
    "batch_timeout_seconds", "max_batches", "max_products", "max_requests", "load_images",
    "_private_probe_dir", "user_ids", "interpreter", "worker_python", "credentials",
})
_ERROR_CODES = frozenset({
    "preview_worker_busy", "preview_worker_not_configured", "preview_worker_configuration_too_large",
    "preview_worker_unavailable", "preview_worker_timeout", "preview_worker_response_too_large",
    "preview_worker_invalid_response", "preview_configuration_changed", "preview_configuration_unavailable",
    "preview_request_expired", "preview_account_not_allowed", "preview_unsupported_source",
    "preview_request_key_conflict", "invalid_preview_request_key",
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


def _replay_ids(owner):
    prefix = "preview-replay-v1:" + hashlib.sha256(_owner(owner).encode()).hexdigest() + ":"
    return [prefix + str(index) for index in range(REPLAY_CAPACITY)]


def _request_key_hash(key):
    if (not isinstance(key, str) or not key or len(key) > 160 or key.strip() != key
            or any(ord(c) < 33 or ord(c) == 127 for c in key)):
        raise PreviewWorkerError("invalid_preview_request_key", 422)
    return hashlib.sha256(key.encode()).hexdigest()


def _revision(config):
    try:
        return _runtime_revision(config)
    except ValueError:
        raise PreviewWorkerError("preview_configuration_changed") from None


def _private_revision(config):
    # A worker derives its authority from its actual private configuration,
    # never from revision assertions carried by a web policy or queue document.
    return _runtime_configuration(config)["_runtime_config_sha256"]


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
        def public(value):
            if isinstance(value, dict):
                return {k: public(v) for k, v in value.items() if k not in _PRIVATE_EXECUTION_FIELDS}
            if isinstance(value, list):
                return [public(v) for v in value]
            return value
        return json.dumps(public(json.loads(encoded)), ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise PreviewWorkerError("preview_worker_invalid_response") from None


class PreviewQueue:
    def __init__(self, db):
        self.db = db
        self.initialized = False

    async def initialize(self):
        if not self.initialized:
            await self.db[SLOTS].create_index([("user_id", 1), ("state", 1), ("deadline", 1)])
            await self.db[SLOTS].create_index([("user_id", 1), ("request_nonce", 1)], unique=True,
                partialFilterExpression={"request_nonce": {"$type": "string"}})
            await self.db[SLOTS].create_index("expires_at", expireAfterSeconds=0)
            await self.db[REPLAYS].create_index([("user_id", 1), ("request_key_hash", 1)], unique=True)
            await self.db[REPLAYS].create_index("expires_at", expireAfterSeconds=0)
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
                    "_id": key, "user_id": owner, "slot": index, "state": "idle", "deadline": _now(),
                    "request_nonce": "idle:" + key}}, upsert=True)
            except DuplicateKeyError:
                # A concurrent request may have created the same fixed slot.
                pass

    async def preview(self, owner_id, url, config, *, request_key=None):
        owner = _owner(owner_id)
        canonical = canonicalize_url(url)
        try:
            if request_key is not None:
                return await asyncio.wait_for(self._keyed_request(owner, canonical, config, _request_key_hash(request_key)),
                                              timeout=min(210, REQUEST_TIMEOUT_SECONDS))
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
        digest = _revision(config)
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
                             "config_sha256": digest, "created_at": now, "deadline": deadline,
                             "expires_at": deadline + timedelta(seconds=REPLAY_RETENTION_SECONDS)},
                    "$unset": {key: "" for key in ("worker_token", "lease_until", "permit_id", "permit_token", "replay_id")}},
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
                        return json.loads(_response_json(result))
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
            {"$set": {"state": "idle", "deadline": _now(), "request_nonce": "idle:" + slot_id}, "$unset": {key: "" for key in (
                "url", "config_sha256", "created_at", "worker_token", "lease_until", "permit_id", "permit_token", "replay_id")}},
            return_document=ReturnDocument.BEFORE)
        if previous and previous.get("permit_id"):
            await self._release_permit(previous["permit_id"], owner, nonce, previous.get("permit_token"))

    async def _ensure_permits(self):
        # Called only by the explicitly launched worker, never web initialization.
        await self.db[WORKERS].create_index("expires_at", expireAfterSeconds=0)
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
                "config_sha256", "response_json", "error_code", "completed_at", "expires_at")}})

    async def _reserve_replay(self, owner, key_hash, url, digest):
        ids = _replay_ids(owner)
        lookup = {"_id": {"$in": ids}, "user_id": owner, "request_key_hash": key_hash}
        now = _now()

        def existing(row):
            if row is None or _utc(row["expires_at"]) <= now:
                return None
            if row.get("url") != url:
                raise PreviewWorkerError("preview_request_key_conflict", 409)
            if row.get("config_sha256") != digest:
                raise PreviewWorkerError("preview_configuration_changed")
            return row

        found = existing(await self.db[REPLAYS].find_one(lookup))
        if found:
            return found
        nonce = uuid4().hex
        deadline = now + timedelta(seconds=min(210, REQUEST_TIMEOUT_SECONDS))
        for key in ids:
            try:
                return await self.db[REPLAYS].find_one_and_update(
                    {"_id": key, "user_id": owner, "expires_at": {"$lte": now}}, {"$set": {
                        "request_key_hash": key_hash, "request_nonce": nonce, "url": url,
                        "config_sha256": digest, "state": "pending", "created_at": now, "deadline": deadline,
                        "expires_at": deadline + timedelta(seconds=REPLAY_RETENTION_SECONDS)},
                        "$unset": {"response_json": "", "error_code": "", "completed_at": ""}},
                    upsert=True, return_document=ReturnDocument.AFTER)
            except DuplicateKeyError:
                found = existing(await self.db[REPLAYS].find_one(lookup))
                if found:
                    return found
        raise PreviewWorkerError("preview_worker_busy")

    def _replay_query(self, owner, replay):
        return {"_id": replay["_id"], "user_id": owner, "request_nonce": replay["request_nonce"]}

    async def _cache_outcome(self, owner, replay, outcome):
        state = outcome["state"]
        completed = min(_utc(outcome.get("completed_at", _now())), _utc(replay["deadline"]))
        fields = {"state": state, "completed_at": completed,
                  "expires_at": completed + timedelta(seconds=REPLAY_RETENTION_SECONDS)}
        if state == "ready":
            raw = outcome.get("response_json")
            if not isinstance(raw, str) or len(raw.encode()) > MAX_RESPONSE_BYTES:
                raise PreviewWorkerError("preview_worker_invalid_response")
            fields["response_json"] = _response_json(json.loads(raw))
        else:
            code = outcome.get("error_code")
            fields["error_code"] = code if isinstance(code, str) and code in _ERROR_CODES else "preview_worker_unavailable"
        query = self._replay_query(owner, replay)
        try:
            saved = await self.db[REPLAYS].find_one_and_update({**query, "state": "pending"},
                {"$set": fields}, return_document=ReturnDocument.AFTER)
        except Exception:
            saved = await self.db[REPLAYS].find_one(query)
            if saved is None or saved.get("state") not in {"ready", "failed"}:
                raise
        return saved or await self.db[REPLAYS].find_one(query)

    async def _shared_slot(self, owner, replay):
        ids = [_slot_id(owner, i) for i in range(SLOT_COUNT)]
        lookup = {"_id": {"$in": ids}, "user_id": owner, "request_nonce": replay["request_nonce"]}
        found = await self.db[SLOTS].find_one(lookup)
        if found:
            return found
        if _utc(replay["deadline"]) <= _now():
            return None
        current = await self.db[REPLAYS].find_one(self._replay_query(owner, replay))
        if current is None or current.get("state") != "pending":
            return None
        now = _now()
        for key in ids:
            try:
                found = await self.db[SLOTS].find_one_and_update({"_id": key, "user_id": owner,
                    "$or": [{"state": "idle"}, {"deadline": {"$lte": now}}]}, {"$set": {
                        "state": "queued", "request_nonce": replay["request_nonce"], "url": replay["url"],
                        "config_sha256": replay["config_sha256"], "created_at": replay["created_at"],
                        "deadline": replay["deadline"], "expires_at": replay["expires_at"], "replay_id": replay["_id"]},
                    "$unset": {key: "" for key in ("worker_token", "lease_until", "permit_id", "permit_token")}},
                    return_document=ReturnDocument.AFTER)
                if found:
                    return found
            except DuplicateKeyError:
                found = await self.db[SLOTS].find_one(lookup)
                if found:
                    return found
        raise PreviewWorkerError("preview_worker_busy")

    async def _reconcile_replay(self, row, permit=None):
        if not row.get("replay_id"):
            return None
        owner = row["user_id"]
        replay = await self.db[REPLAYS].find_one({"_id": row["replay_id"], "user_id": owner,
                                                "request_nonce": row["request_nonce"]})
        if replay is None:
            return None
        if replay.get("state") == "pending" and row.get("permit_id"):
            outcome = await self.db[WORKERS].find_one({"_id": row["permit_id"], "user_id": owner,
                "request_nonce": row["request_nonce"], "lease_token": row["permit_token"],
                "config_sha256": row["config_sha256"], "state": {"$in": ["ready", "failed"]}})
            if outcome:
                replay = await self._cache_outcome(owner, replay, outcome)
        if replay and replay.get("state") in {"ready", "failed"}:
            await self._release_request(owner, row["_id"], row["request_nonce"])
        return replay

    async def _keyed_request(self, owner, url, config, key_hash):
        digest = _revision(config)
        if not await self._configuration_matches(owner, digest):
            raise PreviewWorkerError("preview_configuration_changed")
        await self.initialize()
        replay = await self._reserve_replay(owner, key_hash, url, digest)
        await self._ensure_slots(owner)
        delay = POLL_SECONDS
        while True:
            row = await self.db[REPLAYS].find_one(self._replay_query(owner, replay))
            if row is None or _utc(row["expires_at"]) <= _now():
                raise PreviewWorkerError("preview_request_expired")
            if row.get("state") in {"ready", "failed"}:
                if not await self._configuration_matches(owner, digest):
                    raise PreviewWorkerError("preview_configuration_changed")
                # Durable replay output outlives/replaces the active slot. A
                # cancelled HTTP waiter never cancels this keyed logical job.
                ids = [_slot_id(owner, i) for i in range(SLOT_COUNT)]
                active = await self.db[SLOTS].find_one({"_id": {"$in": ids}, "user_id": owner,
                                                       "request_nonce": row["request_nonce"]})
                if active:
                    await self._release_request(owner, active["_id"], row["request_nonce"])
                if row["state"] == "failed":
                    code = row.get("error_code")
                    raise PreviewWorkerError(code if code in _ERROR_CODES else "preview_worker_unavailable")
                raw = row.get("response_json")
                if not isinstance(raw, str) or len(raw.encode()) > MAX_RESPONSE_BYTES:
                    raise PreviewWorkerError("preview_worker_invalid_response")
                result = json.loads(raw)
                return json.loads(_response_json(result))
            if _approved_url(url, config) is None:
                await self._cache_outcome(owner, row, {"state": "ready", "response_json": _response_json(_unsupported()),
                                                       "completed_at": _utc(row["created_at"])})
                continue
            try:
                slot = await self._shared_slot(owner, row)
            except PreviewWorkerError as exc:
                await self._cache_outcome(owner, row, {"state": "failed", "error_code": _error_code(exc)})
                continue
            if slot:
                await self._reconcile_replay(slot)
            current = await self.db[REPLAYS].find_one(self._replay_query(owner, replay))
            if current and current.get("state") in {"ready", "failed"}:
                continue
            if _utc(row["deadline"]) <= _now():
                await self._cache_outcome(owner, row, {"state": "failed", "error_code": "preview_worker_timeout",
                                                       "completed_at": _utc(row["deadline"])})
                if slot:
                    await self._release_request(owner, slot["_id"], slot["request_nonce"])
                continue
            await asyncio.sleep(min(delay, max(0, (_utc(row["deadline"]) - _now()).total_seconds())))
            delay = min(MAX_POLL_SECONDS, delay * 1.5)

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
                        if row.get("replay_id"):
                            await self._reconcile_replay(row)
                            continue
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
                            "deadline": deadline, "expires_at": deadline + timedelta(seconds=REPLAY_RETENTION_SECONDS),
                            "config_sha256": row["config_sha256"]},
                        "$unset": {"response_json": "", "error_code": "", "completed_at": ""}}, return_document=ReturnDocument.AFTER)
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
        completed = _now()
        retention = min(completed, _utc(row["deadline"])) + timedelta(seconds=REPLAY_RETENTION_SECONDS)
        fields = {"state": "failed" if code else "ready", "completed_at": completed,
                  "lease_until": retention if row.get("replay_id") else _utc(row["deadline"]),
                  "expires_at": retention if row.get("replay_id") else _utc(row["deadline"]) + timedelta(seconds=REPLAY_RETENTION_SECONDS)}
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
            if row.get("replay_id"):
                replay = await self.db[REPLAYS].find_one({"_id": row["replay_id"], "user_id": row["user_id"],
                                                         "request_nonce": row["request_nonce"]})
                if replay is None or replay.get("state") != "pending":
                    await self._release_request(row["user_id"], row["_id"], row["request_nonce"])
                    return {"status": "stale"}
                if (replay.get("url") != row.get("url") or replay.get("config_sha256") != row.get("config_sha256")
                        or _utc(replay["deadline"]) != _utc(row["deadline"])):
                    raise PreviewWorkerError("preview_configuration_changed")
            if (_private_revision(config) != digest or row.get("config_sha256") != digest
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
            if (_private_revision(config) != digest or row["user_id"] not in config.get("user_ids", [])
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
            if row.get("replay_id"):
                try:
                    await self._reconcile_replay(row, permit)
                except Exception:
                    # The atomic permit keeps the result until it can be copied
                    # to replay storage, or its fixed retention deadline expires.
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
            digest = _private_revision(config)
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
