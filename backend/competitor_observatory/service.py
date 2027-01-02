"""Tenant-isolated competitor observations; never writes operational collections.

Only a separate worker performs public network collection. Web requests enqueue
durable jobs. A run's atomic accepted snapshot pointer is the authority: abandoned
attempt snapshots are never reportable, even after worker death or lease takeover.
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from .archive import fingerprint, preview_compatibility, snapshot_fingerprint
from .comparison import FILTERS, compare_products, filter_products, parse_time, validate_products
from .http_contract import MAX_PAGES
from .schedule import due_slot, next_slot, previous_day_slot, schedule_settings

PREFIX = "competitor_observatory_"
SOURCES, RUNS, SNAPSHOTS, FLAGS, ALERTS, IMPORTS = [PREFIX + name for name in (
    "sources", "runs", "snapshots", "flags", "alerts", "imports")]
LEASE_SECONDS = 1500
COLLECTION_TIMEOUT_SECONDS = 1200
MAX_SOURCES = 200
MAX_REPORT_ROWS = 5000
MAX_REPORT_OBSERVATIONS = 50000
MAX_HISTORY_SNAPSHOTS = 10000


class ObservatoryError(ValueError):
    def __init__(self, code, status_code=400):
        super().__init__(code)
        self.code, self.status_code = code, status_code


def _now():
    return datetime.now(timezone.utc)


def _stamp(value=None):
    return parse_time(value if value is not None else _now()).isoformat()


def _identity(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _clean(document):
    if document is None:
        return None
    result = {key: value for key, value in document.items() if key not in (
        "_id", "lease_token", "lock", "accepted_snapshots", "accepted_contents", "creation_write_token")
        and not key.startswith("remote_")}
    if "active" in result:
        result["enabled"] = result["active"]
    return result


def _tenant(user_id):
    if not isinstance(user_id, str) or not user_id.strip() or len(user_id) > 200:
        raise ObservatoryError("trusted_account_required", 403)
    return user_id


class ObservatoryService:
    def __init__(self, db, collector=None, config=None):
        self.db, self.collector = db, collector
        self.configuration_error = None
        try:
            if config is None:
                from .private_config import load_private_config
                config = load_private_config()
            if not isinstance(config, dict):
                raise ValueError("configuration_must_be_object")
            schedule_settings(config)
            self.config = config
        except Exception:
            # A broken private observation config must never prevent the main
            # application from importing its unrelated operational APIs. Do not
            # include exception text, file paths, or configuration values here.
            self.configuration_error = "observatory_configuration_unavailable"
            self.config = {"version": 1, "profiles": [], "timezone": "Asia/Riyadh", "schedule_times": []}
        self.initialized = False
        self._preview_queue = None

    def _require_configuration(self):
        if self.configuration_error:
            raise ObservatoryError(self.configuration_error, 503)

    async def initialize(self):
        self._require_configuration()
        if self.initialized:
            return
        await self.db[SOURCES].create_index([("user_id", 1), ("url", 1), ("sort", 1)], unique=True)
        await self.db[SOURCES].create_index([("user_id", 1), ("id", 1)], unique=True)
        # Legacy rows need no backfill. Every new destination write participates
        # in this atomic constraint, including edits whose IDs stay fixed.
        await self.db[SOURCES].create_index([("user_id", 1), ("destination_key", 1)], unique=True,
            partialFilterExpression={"destination_key": {"$type": "string"}})
        await self.db[RUNS].create_index([("status", 1), ("lease_until", 1), ("created_at", 1)])
        await self.db[RUNS].create_index([("user_id", 1), ("source_id", 1), ("definition_key", 1), ("status", 1)])
        await self.db[SNAPSHOTS].create_index([("user_id", 1), ("source_id", 1), ("captured_at", 1)])
        await self.db[FLAGS].create_index([("user_id", 1), ("source_id", 1), ("product_id", 1)], unique=True)
        await self.db[ALERTS].create_index([("user_id", 1), ("created_at", -1)])
        self.initialized = True

    async def _source(self, user_id, source_id):
        self._require_configuration()
        _tenant(user_id)
        if not isinstance(source_id, str):
            raise ObservatoryError("source_not_found", 404)
        row = await self.db[SOURCES].find_one({"user_id": user_id, "id": source_id})
        if row is None:
            raise ObservatoryError("source_not_found", 404)
        return row

    async def list_sources(self, user_id):
        await self.initialize()
        _tenant(user_id)
        rows = await self.db[SOURCES].find({"user_id": user_id}).sort("created_at", 1).to_list(MAX_SOURCES)
        settings = schedule_settings(self.config)
        return {"sources": [_clean(row) for row in rows],
                "configuration_error": self.configuration_error,
                "schedule": {**settings, "next_run_at": next_slot(self.config, _now())}}

    async def preview(self, user_id, url, *, request_key=None):
        self._require_configuration()
        _tenant(user_id)
        if not isinstance(url, str) or len(url) > 2048:
            raise ObservatoryError("invalid_source_url")
        if self.collector is not None and hasattr(self.collector, "preview_source"):
            previewer = self.collector.preview_source
        elif self.collector is None and self.config.get("preview_transport") == "mongo_queue":
            if self._preview_queue is None:
                from .preview_queue import PreviewQueue
                self._preview_queue = PreviewQueue(self.db)
            if request_key is None:
                return await self._preview_queue.preview(user_id, url, self.config)
            return await self._preview_queue.preview(user_id, url, self.config, request_key=request_key)
        else:
            from .preview import preview_in_worker
            previewer = preview_in_worker
        return await previewer(url, self.config)

    async def _write_source(self, owner, query, mutation, *, upsert=False):
        """Short native writes share the policy cutover's owner authority.

        The potentially long preview finishes before taking this lease. A
        delayed creator cannot acknowledge or leave an eligible source behind
        after its epoch has been replaced. Existing updates additionally CAS
        their revision, definition and epoch, so they cannot downgrade a fence.
        """
        from .remote_control import RemoteControl
        control = RemoteControl(self.db)
        state = await control.state(owner)
        if state is None:
            return await self.db[SOURCES].update_one(query, mutation, upsert=upsert)
        epoch, digest = self.config.get("_remote_config_epoch"), self.config.get("_runtime_config_sha256")
        identity = uuid4().hex
        ticket = await control.acquire(owner, credential_id="native-owner", kind="mutation",
            request_key=identity, candidate={"task_id": identity, "nonce": uuid4().hex,
                "attempt": 1, "deadline": _now() + timedelta(seconds=15)},
            config_epoch=epoch, configuration_sha256=digest)
        if ticket is None:
            raise ObservatoryError("observatory_worker_policy_busy_or_changed", 409)
        try:
            fields = mutation.setdefault("$set", {})
            fields.update({"remote_config_epoch": epoch, "remote_configuration_sha256": digest})
            if upsert:
                fields["creation_write_token"] = ticket["lease_token"]
            else:
                query = {**query, "remote_config_epoch": epoch, "remote_configuration_sha256": digest}
            updated = await self.db[SOURCES].update_one(query, mutation, upsert=upsert)
            proof = {key: ticket[key] for key in ("nonce", "attempt", "lease_token", "credential_id",
                                                    "config_epoch", "configuration_sha256")}
            current = await control.get_ticket(owner, ticket["task_id"], proof)
            if current is None or current["live"] is not True:
                if upsert:
                    # Delete only our unpublished insertion, never a corrected
                    # successor, accepted content or historical observation.
                    await self.db[SOURCES].delete_one({"user_id": owner, "id": fields["id"],
                        "creation_write_token": ticket["lease_token"], "remote_config_epoch": epoch,
                        "revision": fields["revision"], "accepted_snapshots": {"$exists": False},
                        "accepted_contents": {"$exists": False}})
                raise ObservatoryError("observatory_worker_policy_changed", 409)
            return updated
        finally:
            await control.release(owner, ticket)

    async def save_source(self, user_id, payload, source_id=None, *, preview_request_key=None):
        await self.initialize()
        _tenant(user_id)
        if not isinstance(payload, dict):
            raise ObservatoryError("invalid_source_payload")
        old = await self._source(user_id, source_id) if source_id else None
        active = payload.get("enabled", payload.get("active", (old or {}).get("active", True)))
        if not isinstance(active, bool):
            raise ObservatoryError("invalid_source_enabled")
        requested_url = payload.get("url", (old or {}).get("url"))
        # A pause/resume does not require public network access or change identity.
        if (old and requested_url == old["url"] and set(payload) & {"enabled", "active"}
                and set(payload) <= {"enabled", "active", "url"}):
            changed = await self._write_source(user_id, {"_id": old["_id"], "user_id": user_id,
                "revision": old.get("revision", 0), "definition_key": old["definition_key"]},
                {"$set": {"active": active, "updated_at": _stamp()}, "$inc": {"revision": 1}})
            if not changed.matched_count:
                raise ObservatoryError("source_changed_refresh_required", 409)
            return _clean(await self._source(user_id, source_id))
        preview = (await self.preview(user_id, requested_url) if preview_request_key is None else
                   await self.preview(user_id, requested_url, request_key=preview_request_key))
        if preview.get("supported") is not True:
            raise ObservatoryError("unsupported_source", 422)
        if preview.get("sort_verified") is not True or preview.get("sort") != "best_selling":
            raise ObservatoryError("best_selling_sort_not_verified", 422)
        from .safety import canonicalize_url, list_destination_variants
        url = canonicalize_url(preview.get("url") or requested_url)
        definition = {field: preview.get(field) for field in ("profile_id", "scope", "sort")}
        if "scope_kind" in preview or "source_values" in preview:
            scope_kind, source_values = preview.get("scope_kind"), preview.get("source_values")
            if (scope_kind not in {"global", "category"} or not isinstance(source_values, list)
                    or (scope_kind == "category" and not source_values) or len(source_values) > 20
                    or any(not isinstance(value, str) or not value or len(value) > 250 for value in source_values)):
                raise ObservatoryError("source_scope_unverified", 422)
            definition.update({"scope_kind": scope_kind, "source_values": source_values})
        variants = list_destination_variants(url, self.config)
        duplicates = await self.db[SOURCES].find({"user_id": user_id, "url": {"$in": variants},
                                                "sort": "best_selling"}).to_list(3)
        if len(duplicates) > 1:
            raise ObservatoryError("duplicate_source", 409)
        duplicate = duplicates[0] if duplicates else None
        if duplicate and duplicate["url"] != url:
            if any(duplicate.get(field) != value for field, value in definition.items()):
                raise ObservatoryError("source_scope_changed", 409)
            url = duplicate["url"]
        if duplicate and (old is None or duplicate["id"] != old["id"]):
            if old:
                raise ObservatoryError("duplicate_source", 409)
            return _clean(duplicate)
        definition["url"] = url
        definition_signature = fingerprint(definition)
        definition_changed = old is None or old.get("definition_signature", old.get("definition_key")) != definition_signature
        definition_key = (old["definition_key"] if old and not definition_changed else
                          _identity(definition_signature, uuid4().hex) if old else definition_signature)
        if old is None and await self.db[SOURCES].count_documents({"user_id": user_id}) >= MAX_SOURCES:
            raise ObservatoryError("source_limit_reached", 422)
        # A record keeps its identity when its URL changes. Destination uniqueness
        # is a separate write-time constraint, so an old URL can be added anew.
        source_id = old["id"] if old else uuid4().hex
        stamp = _stamp()
        fields = {"id": source_id, "user_id": user_id, "url": url,
                  "destination_key": _identity("source-destination", min(variants), "best_selling"),
                  "store_name": str(preview.get("store_name") or "")[:200],
                  "scope": str(preview.get("scope") or "")[:200],
                  "sort": "best_selling", "profile_id": preview.get("profile_id"),
                  "definition_key": definition_key, "definition_signature": definition_signature,
                  "active": active, "updated_at": stamp,
                  "revision": (old or {}).get("revision", 0) + 1}
        for field in ("scope_kind", "source_values"):
            if field in definition:
                fields[field] = definition[field]
        fields["definition_started_at"] = ((old or {}).get("definition_started_at", stamp)
            if old and old.get("definition_key") == definition_key else stamp)
        mutation = {"$set": fields}
        query = {"user_id": user_id, "id": source_id}
        if old:
            query.update({"revision": old.get("revision", 0), "definition_key": old["definition_key"]})
            if definition_changed:
                mutation["$unset"] = {field: "" for field in (
                    "last_success_at", "last_success_count", "last_success_snapshot_id", "last_success_definition_key",
                    "last_run_at", "last_run_status", "last_error")}
        else:
            query.update({"url": url, "revision": {"$exists": False}})
            mutation["$setOnInsert"] = {"_id": source_id, "created_at": stamp}
        try:
            updated = await self._write_source(user_id, query, mutation, upsert=old is None)
            if old and not updated.matched_count:
                raise ObservatoryError("source_changed_refresh_required", 409)
        except DuplicateKeyError:
            duplicate = await self.db[SOURCES].find_one({"user_id": user_id, "url": {"$in": variants}, "sort": "best_selling"})
            if duplicate is None:
                raise
            if old and duplicate["id"] != old["id"]:
                raise ObservatoryError("duplicate_source", 409)
            if duplicate["url"] != url and any(duplicate.get(field) != value for field, value in definition.items() if field != "url"):
                raise ObservatoryError("source_scope_changed", 409)
            return _clean(duplicate)
        return _clean(await self._source(user_id, source_id))

    async def queue_run(self, user_id, source_id, idempotency_key=None, *, slot=None, now=None):
        await self.initialize()
        source = await self._source(user_id, source_id)
        key = idempotency_key or uuid4().hex
        if not isinstance(key, str) or not key or len(key) > 200:
            raise ObservatoryError("invalid_idempotency_key")
        if slot is not None:
            slot = parse_time(slot).isoformat()
        identity = [user_id, source_id, source["definition_key"]]
        if "remote_config_epoch" in source:
            identity.extend(["https-policy", source["remote_config_epoch"], source.get("remote_configuration_sha256")])
        run_id = _identity(*identity, slot or key)
        record = {"_id": run_id, "id": run_id, "user_id": user_id, "source_id": source_id,
                  "definition_key": source["definition_key"], "sort": source["sort"],
                  "source_revision": source.get("revision", 0),
                  "slot": slot, "trigger": "scheduled" if slot else "manual", "status": "queued",
                  "created_at": _stamp(now), "attempts": 0}
        if "remote_config_epoch" in source:
            record["remote_config_epoch"] = source["remote_config_epoch"]
            record["remote_configuration_sha256"] = source.get("remote_configuration_sha256")
            record["remote_source_metadata"] = {key: source[key] for key in (
                "id", "url", "scope", "store_name", "profile_id", "sort", "definition_key") if key in source}
        try:
            await self.db[RUNS].update_one({"_id": run_id}, {"$setOnInsert": record}, upsert=True)
        except DuplicateKeyError:
            pass
        return _clean(await self.db[RUNS].find_one({"_id": run_id, "user_id": user_id}))

    async def enqueue_due(self, user_id, now=None):
        self._require_configuration()
        _tenant(user_id)
        current = parse_time(now if now is not None else _now())
        slot = due_slot(self.config, current)
        if not slot:
            return {"slot": None, "runs": []}
        rows = await self.db[SOURCES].find({"user_id": user_id, "active": True}).to_list(MAX_SOURCES)
        runs = [await self.queue_run(user_id, source["id"], slot=slot, now=current) for source in rows]
        return {"slot": slot, "runs": runs}

    async def list_runs(self, user_id, source_id=None, limit=100):
        self._require_configuration()
        _tenant(user_id)
        query = {"user_id": user_id}
        if source_id:
            await self._source(user_id, source_id)
            query["source_id"] = source_id
        rows = await self.db[RUNS].find(query).sort("created_at", -1).limit(min(max(int(limit), 1), 500)).to_list(500)
        for row in rows:
            if isinstance(row.get("remote_receipt"), dict):
                row.pop("evidence", None)
        eligible = {row["id"]: row for row in rows if row.get("status") == "succeeded"
                    and row.get("complete") is True and row.get("sort_verified") is True
                    and row.get("sort") == "best_selling" and isinstance(row.get("remote_receipt"), dict)
                    and row["remote_receipt"].get("status") == "accepted"}
        if eligible:
            # Read only a bounded summary of THIS run's observation. A duplicate
            # run can point to older accepted content, whose proof is not its own.
            projection = {key: 1 for key in ("id", "run_id", "source_id", "definition_key",
                "evidence.exhausted", "evidence.terminal_confirmed", "evidence.api_order_matches",
                "evidence.observation_facts.budgets.batch_count")}
            proofs = await self.db[SNAPSHOTS].find({"user_id": user_id, "run_id": {"$in": list(eligible)},
                "qualified": True, "complete": True, "sort_verified": True, "sort": "best_selling"}, projection).to_list(2 * len(eligible) + 1)
            by_run = {}
            if len(proofs) <= 2 * len(eligible):
                for proof in proofs:
                    row = eligible[proof["run_id"]]
                    if (proof.get("source_id") == row.get("source_id")
                            and proof.get("definition_key") == row.get("definition_key")
                            and (row.get("duplicate_observation") is True or proof.get("id") == row.get("snapshot_id"))):
                        by_run.setdefault(proof["run_id"], []).append(proof)
                for run_id, matches in by_run.items():
                    if len(matches) != 1:
                        continue
                    evidence = matches[0].get("evidence")
                    if not isinstance(evidence, dict) or any(evidence.get(key) is not True for key in (
                            "exhausted", "terminal_confirmed", "api_order_matches")):
                        continue
                    summary = {key: evidence[key] for key in ("exhausted", "terminal_confirmed", "api_order_matches")
                               if type(evidence.get(key)) is bool}
                    facts = evidence.get("observation_facts")
                    budgets = facts.get("budgets") if isinstance(facts, dict) else None
                    batches = budgets.get("batch_count") if isinstance(budgets, dict) else None
                    if type(batches) is int and 1 <= batches <= MAX_PAGES:
                        summary["batches"] = batches
                    eligible[run_id]["evidence"] = summary
        return {"runs": [_clean(row) for row in rows]}

    async def run_pending(self, user_id=None, limit=1, now=None):
        await self.initialize()
        if user_id is not None:
            _tenant(user_id)
        stamp = _stamp(now)
        query = {"$or": [{"status": "queued"}, {"status": "running", "lease_until": {"$lte": stamp}}]}
        if user_id is not None:
            query["user_id"] = user_id
        cap = min(max(int(limit), 1), 20)
        candidates = await self.db[RUNS].find(query).sort("created_at", 1).limit(cap * 5).to_list(cap * 5)
        results = []
        for row in candidates:
            result = await self.process_run(row["user_id"], row["id"], now=now)
            if result is not None:
                results.append(result)
            if len(results) >= cap:
                break
        return {"processed": len(results), "runs": results}

    async def process_run(self, user_id, run_id, now=None):
        await self.initialize()
        _tenant(user_id)
        from .remote_control import RemoteControl
        if await RemoteControl(self.db).state(user_id) is not None:
            raise ObservatoryError("observatory_https_worker_required", 409)
        current = parse_time(now if now is not None else _now())
        stamp = _stamp(current)
        token = uuid4().hex
        lease_until = _stamp(current + timedelta(seconds=LEASE_SECONDS))
        query = {"_id": run_id, "user_id": user_id, "$or": [
            {"status": "queued"}, {"status": "running", "lease_until": {"$lte": stamp}}]}
        run = await self.db[RUNS].find_one_and_update(query, {"$set": {
            "status": "running", "lease_token": token, "lease_until": lease_until, "started_at": stamp},
            "$inc": {"attempts": 1}}, return_document=ReturnDocument.AFTER)
        if run is None:
            return None
        source_state = await self.db[SOURCES].find_one({"user_id": user_id, "id": run["source_id"]})
        if source_state and source_state.get("active") is False and run.get("trigger") == "scheduled":
            await self.db[RUNS].update_one({"_id": run_id, "user_id": user_id, "lease_token": token}, {
                "$set": {"status": "skipped_paused", "finished_at": stamp},
                "$unset": {"lease_token": "", "lease_until": ""}})
            return _clean(await self.db[RUNS].find_one({"_id": run_id, "user_id": user_id}))
        accepted_id = (source_state or {}).get("accepted_snapshots", {}).get(run_id)
        if accepted_id:
            await self.db[RUNS].update_one({"_id": run_id, "user_id": user_id, "lease_token": token}, {
                "$set": {"status": "succeeded", "snapshot_id": accepted_id},
                "$unset": {"lease_token": "", "lease_until": ""}})
            return _clean(await self.db[RUNS].find_one({"_id": run_id, "user_id": user_id}))
        source_query = {"user_id": user_id, "id": run["source_id"], "definition_key": run["definition_key"],
                        "$or": [{"lock": {"$exists": False}}, {"lock.lease_until": {"$lte": stamp}}]}
        if run.get("trigger") == "scheduled":
            source_query["active"] = True
        source = await self.db[SOURCES].find_one_and_update(source_query, {"$set": {
            "lock": {"token": token, "run_id": run_id, "lease_until": lease_until}}},
            return_document=ReturnDocument.AFTER)
        if source is None:
            same_definition = await self.db[SOURCES].find_one({"user_id": user_id, "id": run["source_id"],
                                                               "definition_key": run["definition_key"]})
            await self.db[RUNS].update_one({"_id": run_id, "lease_token": token}, {"$set": {
                "status": "queued" if same_definition else "superseded"}, "$unset": {"lease_token": "", "lease_until": ""}})
            return None
        try:
            collector = self.collector
            if collector is None:
                from .collector import collect_source
                collector = collect_source
            elif hasattr(collector, "collect_source"):
                collector = collector.collect_source
            result = collector(_clean(source), self.config)
            if not inspect.isawaitable(result):
                raise TypeError("collector_must_be_async")
            result = await asyncio.wait_for(result, timeout=COLLECTION_TIMEOUT_SECONDS)
            if not isinstance(result, dict):
                raise ValueError("invalid_collector_result")
            code = self._quality_problem(result, source)
            captured = parse_time(now if now is not None else _now())
            snapshot_id = _identity(run_id, token)
            products = [{key: product.get(key) for key in (
                "product_id", "title", "url", "image_url", "rank", "price", "currency", "availability", "rating", "rating_count")}
                        for product in result.get("products", []) if isinstance(product, dict)]
            for product in products:
                if product.get("product_id") is not None:
                    product["product_id"] = str(product["product_id"])
            snapshot = {"_id": snapshot_id, "id": snapshot_id, "run_id": run_id, "user_id": user_id,
                        "source_id": source["id"], "definition_key": source["definition_key"],
                        "source_url": source["url"], "scope": source.get("scope"), "store_name": source.get("store_name"),
                        "sort": source["sort"], "captured_at": _stamp(captured), "slot": run.get("slot"),
                        "products": products, "product_count": len(products), "qualified": code is None,
                        "complete": result.get("complete") is True, "sort_verified": result.get("sort_verified") is True,
                        "evidence": result.get("evidence") or {}, "error_code": code}
            if code is None:
                snapshot["content_fingerprint"] = snapshot_fingerprint(snapshot)
            await self.db[SNAPSHOTS].insert_one(snapshot)
            end = _stamp(captured)
            # Only the current holder can publish this snapshot pointer. Reports
            # resolve accepted pointers rather than trusting standalone snapshots.
            authority = {"_id": run_id, "user_id": user_id, "lease_token": token, "status": "running",
                         "lease_until": {"$gt": end}}
            status = "quarantined" if code else "succeeded"
            updates = {"last_run_at": end, "last_run_status": status, "last_error": code}
            if code is None:
                updates.update({"last_success_at": end, "last_success_count": len(products),
                                "last_success_definition_key": source["definition_key"]})
            # Source lease and accepted snapshot pointer share one Mongo document.
            # This CAS is the linearization point, so a stale worker cannot publish
            # after a different run took over the list's lease.
            acceptance_query = {"user_id": user_id, "id": source["id"],
                "definition_key": source["definition_key"], "lock.token": token,
                "lock.lease_until": {"$gt": end}}
            accepted_id = snapshot_id
            if code is None:
                accepted_id, _ = await self._accept_content(acceptance_query, run_id, snapshot, updates)
                accepted = bool(accepted_id)
            else:
                accepted = (await self.db[SOURCES].update_one(acceptance_query, {"$set": updates})).modified_count > 0
            if not accepted:
                latest_source = await self.db[SOURCES].find_one({"user_id": user_id, "id": source["id"]})
                lost_status = "superseded" if (latest_source or {}).get("definition_key") != source["definition_key"] else "lease_lost"
                await self.db[RUNS].update_one({"_id": run_id, "user_id": user_id, "lease_token": token}, {
                    "$set": {"status": lost_status, "finished_at": end}, "$unset": {"lease_token": "", "lease_until": ""}})
                return {"id": run_id, "status": "lease_lost"}
            committed = await self.db[RUNS].update_one(authority, {"$set": {"status": status,
                "snapshot_id": accepted_id, "duplicate_observation": accepted_id != snapshot_id,
                "finished_at": end, "product_count": len(products),
                "complete": snapshot["complete"], "sort_verified": snapshot["sort_verified"],
                "error_code": code, "evidence": snapshot["evidence"]}, "$unset": {"lease_token": "", "lease_until": ""}})
            if not committed.modified_count:
                return {"id": run_id, "status": "lease_lost"}
            try:
                if code is not None or accepted_id == snapshot_id:
                    await self._record_alerts(user_id, source, run_id, status, code, snapshot)
            except Exception:
                await self.db[RUNS].update_one({"_id": run_id, "user_id": user_id},
                    {"$set": {"alert_generation_pending": True}})
            return _clean(await self.db[RUNS].find_one({"_id": run_id, "user_id": user_id}))
        except asyncio.CancelledError:
            # The durable lease is intentionally left recoverable after worker shutdown.
            raise
        except Exception as exc:
            latest_source = await self.db[SOURCES].find_one({"user_id": user_id, "id": source["id"]})
            accepted_id = (latest_source or {}).get("accepted_snapshots", {}).get(run_id)
            if accepted_id:
                await self.db[RUNS].update_one({"_id": run_id, "user_id": user_id}, {"$set": {
                    "status": "succeeded", "snapshot_id": accepted_id, "alert_generation_pending": True},
                    "$unset": {"lease_token": "", "lease_until": ""}})
                return _clean(await self.db[RUNS].find_one({"_id": run_id, "user_id": user_id}))
            # Exception text can contain URLs/headers; persist only stable safe codes.
            code = "collection_timeout" if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) else "collection_failed"
            finished = _stamp(now)
            committed = await self.db[RUNS].update_one({"_id": run_id, "user_id": user_id, "lease_token": token,
                "status": "running", "lease_until": {"$gt": finished}}, {"$set": {"status": "failed",
                "finished_at": finished, "error_code": code}, "$unset": {"lease_token": "", "lease_until": ""}})
            if committed.modified_count:
                await self.db[SOURCES].update_one({"user_id": user_id, "id": source["id"],
                    "definition_key": source["definition_key"], "lock.token": token},
                    {"$set": {"last_run_at": finished, "last_run_status": "failed", "last_error": code}})
                await self._record_alerts(user_id, source, run_id, "failed", code)
            return _clean(await self.db[RUNS].find_one({"_id": run_id, "user_id": user_id}))
        finally:
            await self.db[SOURCES].update_one({"user_id": user_id, "id": source["id"], "lock.token": token}, {"$unset": {"lock": ""}})

    def _quality_problem(self, result, source):
        if result.get("url") is not None:
            from .safety import canonicalize_url
            try:
                actual_url = canonicalize_url(result["url"])
                expected_url = canonicalize_url(source["url"])
            except (TypeError, ValueError):
                return "invalid_source_destination"
            if actual_url != expected_url:
                return "source_scope_changed"
        if result.get("complete") is not True:
            return "incomplete_collection"
        if result.get("sort_verified") is not True:
            return "sort_not_verified"
        if not isinstance(result.get("evidence"), dict) or result["evidence"].get("exhausted") is not True:
            return "missing_exhaustion_proof"
        issue = validate_products(result.get("products"))
        if issue:
            return issue
        old_count = source.get("last_success_count")
        if (source.get("last_success_definition_key") == source.get("definition_key")
                and isinstance(old_count, int) and old_count >= 100 and len(result["products"]) < old_count * .35):
            return "suspicious_product_count_drop"
        return None

    async def _record_alerts(self, user_id, source, run_id, status, code=None, snapshot=None):
        if status != "succeeded":
            categories = [{"type": "collection_failure", "error_code": code}]
        else:
            data = await self.report(user_id, source_id=source["id"], limit=MAX_REPORT_ROWS,
                                     current_at=(snapshot or {}).get("captured_at"))
            categories = [{"type": kind, "count": data["summary"][key]} for kind, key in (
                ("strong_risers", "strong_risers"), ("new_observations", "new"),
                ("returned_products", "returning"), ("price_changes", "price_changes"),
                ("availability_changes", "availability_changes"))]
            categories = [category for category in categories if category["count"]]
        for category in categories:
            alert_id = _identity(user_id, source["id"], run_id, category["type"])
            await self.db[ALERTS].update_one({"_id": alert_id}, {"$setOnInsert": {
                "_id": alert_id, "id": alert_id, "user_id": user_id, "source_id": source["id"],
                "definition_key": source["definition_key"], "scope": source.get("scope"),
                "run_id": run_id, "created_at": (snapshot or {}).get("captured_at") or _stamp(),
                "acknowledged": False, **category}}, upsert=True)

    async def _snapshot_metadata(self, user_id, source, *, include_all_definitions=False, definition_key=None):
        source = await self._source(user_id, source["id"])
        ids = list(set(source.get("accepted_snapshots", {}).values()))
        if len(ids) > MAX_HISTORY_SNAPSHOTS:
            raise ObservatoryError("history_window_requires_archival", 422)
        query = {"user_id": user_id, "source_id": source["id"], "_id": {"$in": ids}, "qualified": True}
        if not include_all_definitions:
            query.update({"definition_key": definition_key or source["definition_key"], "sort": source["sort"]})
        return await self.db[SNAPSHOTS].find(query, {"products": 0}).sort("captured_at", 1).to_list(MAX_HISTORY_SNAPSHOTS)

    async def _accept_content(self, query, run_id, snapshot, updates=None, *, session=None):
        """One source-document CAS covers observation content and its run pointer.

        An archive importer and a lease-owning collector may finish concurrently.
        Content pointers are immutable. At most one can add an observation; the
        other links to that accepted snapshot without producing another report.
        """
        content_key = snapshot["content_fingerprint"]
        options = {"session": session} if session is not None else {}
        path = "accepted_contents." + content_key
        for _ in range(2):
            state = await self.db[SOURCES].find_one(query, **options)
            if state is None:
                return None, False
            existing = state.get("accepted_contents", {}).get(content_key)
            chosen = existing or snapshot["id"]
            old_run = state.get("accepted_snapshots", {}).get(run_id)
            if old_run:
                return old_run, False
            fields = {**(updates or {}), "accepted_snapshots." + run_id: chosen, path: chosen}
            if updates and "last_success_at" in updates:
                fields["last_success_snapshot_id"] = chosen
            cas = {**query, path: existing if existing else {"$exists": False},
                   "accepted_snapshots." + run_id: {"$exists": False}}
            accepted = await self.db[SOURCES].update_one(cas, {"$set": fields}, **options)
            if accepted.modified_count:
                return chosen, existing is None
        return None, False

    async def _load_snapshot(self, user_id, metadata):
        return await self.db[SNAPSHOTS].find_one({"user_id": user_id, "_id": metadata["_id"]}) if metadata else None

    async def report(self, user_id, source_id=None, comparison="previous", baseline_at=None, current_at=None,
                     filter="all", store=None, limit=100, offset=0):
        await self.initialize()
        _tenant(user_id)
        if comparison not in ("previous", "yesterday_slot", "custom"):
            raise ObservatoryError("unsupported_comparison")
        if filter not in FILTERS:
            raise ObservatoryError("unsupported_report_filter")
        if comparison == "custom" and not baseline_at:
            raise ObservatoryError("baseline_timestamp_required")
        try:
            cutoff = parse_time(current_at) if current_at else _now()
            base_cutoff = parse_time(baseline_at) if baseline_at else None
        except (ValueError, TypeError):
            raise ObservatoryError("invalid_comparison_timestamp") from None
        if base_cutoff and base_cutoff >= cutoff:
            raise ObservatoryError("baseline_must_precede_current")
        sources = [await self._source(user_id, source_id)] if source_id else await self.db[SOURCES].find({"user_id": user_id}).to_list(MAX_SOURCES)
        if store:
            sources = [source for source in sources if store in (source.get("store_name"), source.get("profile_id"))]
        comparisons, rows = [], []
        for source in sources:
            selected_definition = source["definition_key"]
            if current_at and source.get("definition_started_at") and cutoff < parse_time(source["definition_started_at"]):
                historical = [row for row in await self._snapshot_metadata(user_id, source, include_all_definitions=True)
                              if parse_time(row["captured_at"]) <= cutoff]
                if historical:
                    selected_definition = historical[-1]["definition_key"]
            metadata = [row for row in await self._snapshot_metadata(user_id, source, definition_key=selected_definition)
                        if parse_time(row["captured_at"]) <= cutoff]
            current_meta = metadata[-1] if metadata else None
            prior_meta = metadata[:-1]
            baseline_meta, missing_reason = None, None
            if current_meta is not None:
                if comparison == "previous":
                    baseline_meta = prior_meta[-1] if prior_meta else None
                elif comparison == "custom":
                    candidates = [row for row in prior_meta if parse_time(row["captured_at"]) <= base_cutoff]
                    baseline_meta = candidates[-1] if candidates else None
                elif current_meta.get("slot"):
                    wanted_slot = previous_day_slot(current_meta["slot"])
                    baseline_meta = next((row for row in reversed(prior_meta) if row.get("slot") and
                                          parse_time(row["slot"]) == parse_time(wanted_slot)), None)
                    if baseline_meta is None:
                        missing_reason = "yesterday_slot_missing"
                else:
                    missing_reason = "current_capture_has_no_scheduled_slot"
            current = await self._load_snapshot(user_id, current_meta)
            baseline = await self._load_snapshot(user_id, baseline_meta)
            history = [await self._load_snapshot(user_id, row) for row in prior_meta[-2:]]
            flag_docs = await self.db[FLAGS].find({"user_id": user_id, "source_id": source["id"],
                "product_id": {"$in": [str(row["product_id"]) for row in (current or {}).get("products", [])]}}).to_list(10000)
            source_flags = {str(row["product_id"]): row for row in flag_docs if row["source_id"] == source["id"]}
            comparison_meta = {"source_id": source["id"], "mode": comparison,
                "definition_key": selected_definition, "current_series": selected_definition == source["definition_key"],
                "current_at": (current_meta or {}).get("captured_at"),
                "baseline_at": (baseline_meta or {}).get("captured_at"),
                "current_slot": (current_meta or {}).get("slot"), "baseline_slot": (baseline_meta or {}).get("slot"),
                "requested_baseline_at": _stamp(base_cutoff) if base_cutoff else None,
                "baseline_only": current_meta is not None and not prior_meta,
                "comparison_available": baseline_meta is not None, "missing_reason": missing_reason,
                "gap_hours": ((parse_time(current_meta["captured_at"]) - parse_time(baseline_meta["captured_at"])).total_seconds() / 3600
                              if current_meta and baseline_meta else None)}
            comparisons.append(comparison_meta)
            if current is None:
                continue
            source_rows = compare_products(current, baseline, history, source_flags)
            # A bounded aggregation of accepted history distinguishes first appearance
            # from a return, even when the product was absent for many captures.
            first_seen = {}
            if prior_meta:
                pipeline = [{"$match": {"user_id": user_id, "source_id": source["id"],
                    "_id": {"$in": [row["_id"] for row in prior_meta]}}},
                    {"$project": {"captured_at": 1, "identities": "$products.product_id"}},
                    {"$unwind": "$identities"},
                    {"$match": {"identities": {"$in": [row["product_id"] for row in source_rows]}}},
                    {"$group": {"_id": "$identities", "first_seen_at": {"$min": "$captured_at"}}}]
                first_seen = {str(item["_id"]): item["first_seen_at"] for item in await self.db[SNAPSHOTS].aggregate(pipeline).to_list(10000)}
            for row in source_rows:
                if baseline is None and prior_meta:
                    row["status"] = "uncompared"
                previous_appearance = first_seen.get(row["product_id"])
                if previous_appearance:
                    row["first_seen_at"] = previous_appearance
                    if row["status"] == "new":
                        row["status"], row["first_observed_in_list"] = "returning", False
                row.update({"source_id": source["id"], "store_name": current.get("store_name", source.get("store_name")),
                    "definition_key": selected_definition, "current_series": selected_definition == source["definition_key"],
                    "scope": current.get("scope", source.get("scope")), "captured_at": current["captured_at"],
                    "baseline_at": comparison_meta["baseline_at"], "comparison_available": comparison_meta["comparison_available"]})
            rows.extend(source_rows)
            if len(rows) > MAX_REPORT_OBSERVATIONS:
                raise ObservatoryError("report_requires_store_or_section_filter", 422)
        selected = filter_products(rows, filter)
        total = len(selected)
        limit, offset = min(max(int(limit), 1), MAX_REPORT_ROWS), max(int(offset), 0)
        summary = {"products": len(rows), "total": total, "rising": sum(row["status"] == "rising" for row in rows),
                   "falling": sum(row["status"] == "falling" for row in rows),
                   "new": sum(row["status"] == "new" for row in rows),
                   "returning": sum(row["status"] == "returning" for row in rows),
                   "strong_risers": sum(row["strong_riser"] for row in rows),
                   "price_changes": sum(row["price_delta"] is not None and row["price_delta"] != 0 for row in rows),
                   "availability_changes": sum(row["availability_changed"] for row in rows),
                   "baseline_only": bool(comparisons) and all(item["baseline_only"] for item in comparisons)}
        return {"products": selected[offset:offset + limit], "summary": summary, "total": total, "limit": limit,
                "offset": offset, "has_more": offset + limit < total, "comparisons": comparisons, "comparison": comparisons[0] if len(comparisons) == 1 else {
                    "mode": comparison, "independent_lists": True, "baseline_only": summary["baseline_only"]},
                "sources": [_clean(source) for source in sources], "generated_at": _stamp(),
                "warnings": ["rank_movement_is_not_sales", "absence_is_not_out_of_stock", "first_seen_is_not_new_to_market"]}

    async def product_history(self, user_id, source_id, product_id):
        source = await self._source(user_id, source_id)
        points, series = [], {}
        metadata = await self._snapshot_metadata(user_id, source, include_all_definitions=True)
        records = await self.db[SNAPSHOTS].find({"user_id": user_id,
            "_id": {"$in": [row["_id"] for row in metadata]}}, {"captured_at": 1, "slot": 1,
                "definition_key": 1, "source_url": 1, "scope": 1, "sort": 1,
                "products": {"$elemMatch": {"product_id": str(product_id)}}}).sort("captured_at", 1).to_list(MAX_HISTORY_SNAPSHOTS)
        for meta in records:
            product = meta.get("products", [None])[0]
            definition = meta["definition_key"]
            series.setdefault(definition, {"definition_key": definition, "source_url": meta.get("source_url"), "store_name": meta.get("store_name"),
                "scope": meta.get("scope"), "sort": meta.get("sort"), "first_at": meta["captured_at"],
                "last_at": meta["captured_at"], "snapshot_count": 0,
                "current_series": definition == source["definition_key"]})
            series[definition]["last_at"] = meta["captured_at"]
            series[definition]["snapshot_count"] += 1
            points.append({"captured_at": meta["captured_at"], "slot": meta.get("slot"),
                           "definition_key": definition, "current_series": definition == source["definition_key"],
                           "present": product is not None, **{field: (product or {}).get(field) for field in (
                               "rank", "price", "currency", "availability", "rating", "rating_count")}})
        return {"source_id": source_id, "product_id": str(product_id), "points": points,
                "series": list(series.values()), "definition_key": source["definition_key"]}

    async def set_flags(self, user_id, source_id, product_id, payload):
        await self._source(user_id, source_id)
        if not isinstance(product_id, str) or not product_id or len(product_id) > 200:
            raise ObservatoryError("invalid_product_identity")
        if not isinstance(payload, dict) or not payload or set(payload) - {"favorite", "candidate"}:
            raise ObservatoryError("invalid_product_flags")
        if any(not isinstance(value, bool) for value in payload.values()):
            raise ObservatoryError("invalid_product_flags")
        query = {"user_id": user_id, "source_id": source_id, "product_id": product_id}
        await self.db[FLAGS].update_one(query, {"$set": {**payload, "updated_at": _stamp()}, "$setOnInsert": query}, upsert=True)
        return _clean(await self.db[FLAGS].find_one(query))

    async def list_alerts(self, user_id):
        self._require_configuration()
        _tenant(user_id)
        rows = await self.db[ALERTS].find({"user_id": user_id}).sort("created_at", -1).limit(500).to_list(500)
        return {"alerts": [_clean(row) for row in rows]}

    async def acknowledge_alert(self, user_id, alert_id):
        self._require_configuration()
        _tenant(user_id)
        row = await self.db[ALERTS].find_one_and_update({"user_id": user_id, "id": alert_id},
            {"$set": {"acknowledged": True, "acknowledged_at": _stamp()}}, return_document=ReturnDocument.AFTER)
        if row is None:
            raise ObservatoryError("alert_not_found", 404)
        return _clean(row)

    async def preview_archive(self, user_id, payload):
        await self.initialize()
        _tenant(user_id)
        sources = {source["id"]: source for source in await self.db[SOURCES].find({"user_id": user_id}).to_list(MAX_SOURCES)}
        self._archive_source_hosts(sources)
        accepted_ids = [snapshot_id for source in sources.values() for snapshot_id in source.get("accepted_snapshots", {}).values()]
        existing = await self.db[SNAPSHOTS].find({"user_id": user_id, "_id": {"$in": accepted_ids}},
                                                {"archive_fingerprint": 1, "content_fingerprint": 1}).to_list(MAX_HISTORY_SNAPSHOTS)
        preview = preview_compatibility(payload, sources, [row.get("content_fingerprint") or row.get("archive_fingerprint") for row in existing])
        public = {key: value for key, value in preview.items() if key != "snapshots"}
        if preview["compatible"]:
            preview_id = _identity(user_id, preview["fingerprint"])
            await self.db[IMPORTS].update_one({"_id": preview_id}, {"$set": {"user_id": user_id,
                "id": preview_id, "fingerprint": preview["fingerprint"], "payload": payload,
                "previewed_at": _stamp()}}, upsert=True)
            public["preview_id"] = preview_id
            public["preview_token"] = preview_id
        return public

    async def import_archive(self, user_id, payload, confirmed_preview_id):
        self._require_configuration()
        _tenant(user_id)
        if isinstance(payload, dict) and payload.get("preview_token"):
            if payload["preview_token"] != confirmed_preview_id:
                raise ObservatoryError("matching_archive_preview_required", 409)
            stored = await self.db[IMPORTS].find_one({"user_id": user_id, "id": confirmed_preview_id})
            if stored is None:
                raise ObservatoryError("matching_archive_preview_required", 409)
            payload = stored["payload"]
        try:
            digest = fingerprint(payload)
        except (TypeError, ValueError):
            raise ObservatoryError("invalid_archive") from None
        preview = await self.db[IMPORTS].find_one({"user_id": user_id, "id": confirmed_preview_id, "fingerprint": digest})
        if preview is None:
            raise ObservatoryError("matching_archive_preview_required", 409)
        sources = {source["id"]: source for source in await self.db[SOURCES].find({"user_id": user_id}).to_list(MAX_SOURCES)}
        self._archive_source_hosts(sources)
        accepted_ids = [snapshot_id for source in sources.values() for snapshot_id in source.get("accepted_snapshots", {}).values()]
        existing = await self.db[SNAPSHOTS].find({"user_id": user_id, "_id": {"$in": accepted_ids}},
                                                {"archive_fingerprint": 1, "content_fingerprint": 1}).to_list(MAX_HISTORY_SNAPSHOTS)
        checked = preview_compatibility(payload, sources, [row.get("content_fingerprint") or row.get("archive_fingerprint") for row in existing])
        if not checked["compatible"]:
            raise ObservatoryError("archive_no_longer_compatible", 409)
        imported = 0
        concurrent_duplicates = 0
        for snapshot in checked["snapshots"]:
            run_id = _identity(user_id, "archive", snapshot["fingerprint"])
            snapshot_id = _identity(run_id, "snapshot")
            source = sources[snapshot["source_id"]]
            safe = {**snapshot, "id": snapshot_id, "user_id": user_id, "run_id": run_id,
                    "source_url": source["url"], "scope": source.get("scope"), "store_name": source.get("store_name"),
                    "qualified": True, "archive_fingerprint": snapshot["fingerprint"],
                    "content_fingerprint": snapshot["fingerprint"],
                    "product_count": len(snapshot["products"])}
            await self.db[SNAPSHOTS].update_one({"_id": snapshot_id}, {"$setOnInsert": safe}, upsert=True)
            accepted_id, is_new = await self._accept_content({"user_id": user_id, "id": source["id"],
                "definition_key": source["definition_key"]}, run_id, safe)
            if accepted_id is None:
                raise ObservatoryError("archive_no_longer_compatible", 409)
            await self.db[RUNS].update_one({"_id": run_id}, {"$setOnInsert": {
                "id": run_id, "user_id": user_id, "source_id": source["id"], "definition_key": source["definition_key"],
                "sort": source["sort"], "status": "succeeded", "trigger": "archive_import", "slot": snapshot.get("slot"),
                "snapshot_id": accepted_id, "duplicate_observation": not is_new,
                "created_at": _stamp(), "finished_at": _stamp(),
                "captured_at": snapshot["captured_at"], "product_count": len(snapshot["products"])}}, upsert=True)
            imported += int(is_new)
            concurrent_duplicates += int(not is_new)
        await self.db[IMPORTS].update_one({"user_id": user_id, "id": confirmed_preview_id},
            {"$set": {"imported_at": _stamp(), "imported_count": imported}})
        return {"imported_count": imported, "duplicate_count": checked["duplicate_count"] + concurrent_duplicates,
                "preview_id": confirmed_preview_id}

    def _archive_source_hosts(self, sources):
        profiles = {profile.get("id"): profile for profile in self.config.get("profiles", [])}
        for source in sources.values():
            source["_allowed_image_hosts"] = profiles.get(source.get("profile_id"), {}).get("allowed_hosts", [])
