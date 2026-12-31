"""Durable server-selected work for a separately supervised HTTPS collector.

Web replicas only admit, fence and commit small database transitions. They never
start a browser or retain a collection coroutine between requests. Publication
uses an actual Mongo transaction: writing the identity and owner-control fences
serializes revocation/policy cutover with the accepted source pointer and receipt.
There is deliberately no transaction, clock, database or local-worker fallback.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from .archive import snapshot_fingerprint
from .config_store import _json_bytes, load_runtime_configuration
from .http_contract import (COLLECTION_ERRORS, COLLECTION_MAX_BYTES, COLLECTION_TIMEOUT_SECONDS,
                            MAX_PAGES, MAX_PRODUCTS, PREVIEW_ERRORS, PREVIEW_MAX_BYTES)
from .preview_queue import PreviewQueue, SLOTS
from .remote_control import CONTROL, RemoteControl
from .result_validation import RemoteEvidenceError, validate_remote_result
from .service import ObservatoryError, ObservatoryService, RUNS, SNAPSHOTS, SOURCES, _identity, _stamp
from .service_auth import IDENTITIES


def _utc(value):
    if not isinstance(value, datetime):
        raise ObservatoryError("observatory_worker_task_invalid", 409)
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _live(field):
    return {"$and": [{"$eq": [{"$type": field}, "date"]}, {"$gt": [field, "$$NOW"]}]}


def _stale():
    return ObservatoryError("observatory_worker_task_stale", 409)


class RemoteJobs:
    def __init__(self, db):
        self.db, self.control, self.previews = db, RemoteControl(db), PreviewQueue(db)

    async def _service(self, principal):
        config = await load_runtime_configuration(self.db, principal.owner_id)
        if (not config or config.get("_remote_config_epoch") != principal.config_epoch
                or config.get("_runtime_config_sha256") != principal.configuration_sha256):
            raise _stale()
        service = ObservatoryService(self.db, config=config)
        await service.initialize()
        return service

    async def _envelope(self, principal, task_id, proof):
        if (proof.get("config_epoch") != principal.config_epoch
                or proof.get("configuration_sha256") != principal.configuration_sha256):
            raise _stale()
        envelope = await self.control.get_ticket(principal.owner_id, task_id,
            {**proof, "credential_id": principal.credential_id})
        if envelope is None or not isinstance(envelope.get("task"), dict):
            raise _stale()
        return envelope

    @staticmethod
    def _run_query(owner, ticket, *, live=True):
        query = {"_id": ticket["backend_id"], "user_id": owner, "remote_task_id": ticket["task_id"],
            "remote_attempt": ticket["attempt"], "remote_lease_token": ticket["lease_token"],
            "remote_config_epoch": ticket["config_epoch"],
            "remote_configuration_sha256": ticket["configuration_sha256"]}
        if live:
            query.update({"status": "running", "$expr": _live("$remote_lease_until")})
        return query

    @staticmethod
    def _source_query(owner, ticket, run):
        return {"user_id": owner, "id": ticket["source_id"], "definition_key": ticket["definition_key"],
            "revision": run["source_revision"], "remote_config_epoch": ticket["config_epoch"],
            "remote_configuration_sha256": ticket["configuration_sha256"],
            "lock.run_id": ticket["backend_id"], "lock.token": ticket["lease_token"],
            "lock.remote_attempt": ticket["attempt"], "$expr": _live("$lock.remote_lease_until")}

    async def claim(self, principal, kind, request_key):
        owner = principal.owner_id
        service = await self._service(principal)
        previous = await self.control.lookup_request(owner, principal.credential_id, kind, request_key,
            principal.config_epoch, principal.configuration_sha256)
        if previous:
            ticket = previous["ticket"]
            committed = previous.get("receipt") or await self._committed(owner, ticket)
            if committed:
                await self._after_commit(principal, ticket, committed)
                return None
            if not previous["live"]:
                raise _stale()
        else:
            if kind == "collection":
                # Slot and trigger times always come from the server's approved
                # owner configuration, never from the external process's clock.
                await service.enqueue_due(owner)
                await self._repair_pending(service, owner)
                row = await self._next_collection(principal)
            else:
                row = await self.previews.peek_remote(owner, service.config)
            if row is None:
                return None
            deadline = _utc(row["remote_deadline"] if kind == "collection" else row["deadline"])
            candidate = {"task_id": uuid4().hex, "backend_id": row["_id"],
                "nonce": row["remote_nonce"] if kind == "collection" else row["request_nonce"],
                "attempt": row.get("remote_attempt", 0) + 1, "deadline": deadline,
                "definition_key": row["definition_key"] if kind == "collection" else
                    _identity("preview", row["url"], principal.config_epoch, principal.configuration_sha256)}
            if kind == "collection":
                candidate["source_id"] = row["source_id"]
            ticket = await self.control.acquire(owner, credential_id=principal.credential_id, kind=kind,
                request_key=request_key, candidate=candidate, config_epoch=principal.config_epoch,
                configuration_sha256=principal.configuration_sha256)
            if ticket is None:
                return None
        if kind == "collection":
            # SAME-key retries share a ticket across replicas. Serialize their
            # raw run/source attachment with publication and revocation; a
            # losing CAS must never abandon another replica's successful attach.
            name, record = await self.control._record(owner, ticket)
            if name is None:
                raise _stale()
            recovered_receipt = None
            async def attach(session):
                nonlocal recovered_receipt
                recovered_receipt = await self._committed(owner, ticket, session=session)
                if recovered_receipt:
                    return None
                await self._publication_fence(principal, ticket, name, session)
                pair = await self._claim_collection(principal, ticket, session=session)
                if pair is None:
                    await self._abandon_collection(owner, ticket, session=session)
                return pair
            async with await self.db.client.start_session() as session:
                attached = await session.with_transaction(attach, read_concern=ReadConcern("snapshot"),
                                                          write_concern=WriteConcern("majority"))
            if recovered_receipt:
                await self._after_commit(principal, ticket, recovered_receipt)
                return None
            if attached is None:
                await self.control.release(owner, ticket)
                return None
            row, source = attached
            lease = _utc(row["remote_lease_until"])
        else:
            row = await self.db[SLOTS].find_one({"_id": ticket["backend_id"], "user_id": owner})
            attached = await self.previews.claim_remote(owner, row, ticket) if row else None
            if attached is None:
                await self.control.release(owner, ticket)
                return None
            row, permit = attached
            source, lease = {"url": row["url"], "definition_key": ticket["definition_key"]}, _utc(row["lease_until"])
        # Only a fixed metadata projection reaches the browser child. No owner
        # selector, history maps, credentials or interpreter settings are sent.
        fields = ("id", "url", "profile_id", "scope", "sort", "store_name", "definition_key", "revision",
                  "scope_kind", "source_values", "last_success_count", "last_success_definition_key")
        metadata = {key: source[key] for key in fields if key in source}
        task = {"version": 1, "id": ticket["task_id"], "kind": kind, "nonce": ticket["nonce"],
            "attempt": ticket["attempt"], "lease_token": ticket["lease_token"],
            "configuration_sha256": principal.configuration_sha256, "policy_ref": principal.policy_ref,
            "config_epoch": principal.config_epoch, "definition_key": ticket["definition_key"],
            "url": source["url"], "source": metadata, "lease_until": lease.isoformat(),
            "deadline": _utc(ticket["deadline"]).isoformat(), "limits": {"max_products": MAX_PRODUCTS,
                "max_pages": MAX_PAGES, "max_response_bytes": PREVIEW_MAX_BYTES if kind == "preview" else COLLECTION_MAX_BYTES}}
        # An immutable original descriptor makes lost claim-ACK recovery
        # possible. Heartbeats return renewal times separately.
        if previous and previous.get("task"):
            task = {**previous["task"], "lease_until": task["lease_until"]}
        elif not await self.control.bind_task(owner, ticket, task):
            raise _stale()
        return task

    async def _next_collection(self, principal):
        owner = principal.owner_id
        available = {"user_id": owner, "$or": [{"status": "queued"}, {"status": "running",
            "$expr": {"$lte": ["$remote_lease_until", "$$NOW"]}}]}
        rows = await self.db[RUNS].find(available).sort("created_at", 1).limit(20).to_list(20)
        for row in rows:
            run_id = row["_id"]
            source = await self.db[SOURCES].find_one({"user_id": owner, "id": row["source_id"],
                "definition_key": row["definition_key"], "revision": row.get("source_revision"),
                "remote_config_epoch": principal.config_epoch,
                "remote_configuration_sha256": principal.configuration_sha256,
                **({"active": True} if row.get("trigger") == "scheduled" else {})})
            if (not source or row.get("remote_config_epoch") != principal.config_epoch
                    or row.get("remote_configuration_sha256") != principal.configuration_sha256):
                await self.db[RUNS].update_one({"_id": row["_id"], **available},
                    {"$set": {"status": "superseded", "finished_at": _stamp()}})
                continue
            if await self.db[SOURCES].find_one({"user_id": owner, "id": source["id"], "$or": [
                {"lock": {"$exists": False}}, {"$expr": {"$and": [
                    {"$eq": [{"$type": "$lock.remote_lease_until"}, "date"]},
                    {"$lte": ["$lock.remote_lease_until", "$$NOW"]}]}}]}, {"_id": 1}) is None:
                continue
            # Original intention/deadline is durable BEFORE reserving authority.
            # A web process crash cannot grant a fresh 1200-second budget.
            await self.db[RUNS].update_one({"_id": row["_id"], "user_id": owner,
                "remote_deadline": {"$exists": False}}, [{"$set": {
                    "remote_deadline": {"$add": ["$$NOW", COLLECTION_TIMEOUT_SECONDS * 1000]},
                    "remote_nonce": {"$literal": uuid4().hex}}}])
            row = await self.db[RUNS].find_one({"_id": row["_id"], **available,
                                               "$expr": _live("$remote_deadline")})
            if row:
                return row
            await self._expire_collection(owner, run_id)
        return None

    async def _expire_collection(self, owner, run_id):
        # A vanished worker cannot submit its own failure. Preserve a durable
        # server-side timeout event, without inventing a worker result/receipt.
        return await self.db[RUNS].find_one_and_update({"_id": run_id, "user_id": owner,
            "remote_receipt": {"$exists": False}, "$or": [{"status": "queued"}, {"status": "running",
                "$expr": {"$lte": ["$remote_lease_until", "$$NOW"]}}],
            "$expr": {"$and": [{"$eq": [{"$type": "$remote_deadline"}, "date"]},
                                   {"$lte": ["$remote_deadline", "$$NOW"]}]}},
            {"$set": {"status": "failed", "error_code": "collection_timeout", "finished_at": _stamp(),
                "remote_timeout": True, "remote_alert_needed": True, "alert_generation_pending": True}},
            return_document=ReturnDocument.AFTER)

    async def _claim_collection(self, principal, ticket, *, session=None):
        owner = principal.owner_id
        options = {"session": session} if session is not None else {}
        own = self._run_query(owner, ticket)
        run = await self.db[RUNS].find_one(own, **options)
        if run is None:
            run = await self.db[RUNS].find_one_and_update({"_id": ticket["backend_id"], "user_id": owner,
                "definition_key": ticket["definition_key"], "remote_nonce": ticket["nonce"],
                "remote_config_epoch": ticket["config_epoch"],
                "remote_configuration_sha256": ticket["configuration_sha256"],
                "remote_attempt": {"$in": [None, ticket["attempt"] - 1]},
                "$or": [{"status": "queued"}, {"status": "running", "$expr": {
                    "$lte": ["$remote_lease_until", "$$NOW"]}}],
                "$expr": {"$and": [_live("$remote_deadline"),
                    {"$gt": [{"$literal": ticket["lease_until"]}, "$$NOW"]}]}},
                {"$set": {"status": "running", "remote_task_id": ticket["task_id"],
                    "remote_attempt": ticket["attempt"], "remote_lease_token": ticket["lease_token"],
                    "remote_lease_until": ticket["lease_until"], "lease_token": ticket["lease_token"],
                    "lease_until": _stamp(ticket["lease_until"]), "started_at": _stamp()},
                 "$inc": {"attempts": 1}, "$unset": {"remote_submission_hash": "", "remote_submission_at": "",
                                                       "remote_source_claimed": ""}},
                return_document=ReturnDocument.AFTER, **options)
            if run is None:
                run = await self.db[RUNS].find_one(own, **options)
        if run is None:
            return None
        source_query = {"user_id": owner, "id": ticket["source_id"], "definition_key": ticket["definition_key"],
            "revision": run["source_revision"], "remote_config_epoch": ticket["config_epoch"],
            "remote_configuration_sha256": ticket["configuration_sha256"]}
        if run.get("trigger") == "scheduled":
            source_query["active"] = True
        source = await self.db[SOURCES].find_one({**source_query, "lock.token": ticket["lease_token"],
            "lock.run_id": ticket["backend_id"], "lock.remote_attempt": ticket["attempt"],
            "$expr": _live("$lock.remote_lease_until")}, **options)
        if source is None:
            # A partial heartbeat can leave the run/control live after the
            # source lease expired. Reattachment is not a renewal: that exact
            # attempt must be fenced before a different attempt can collect.
            if run.get("remote_source_claimed") or await self.db[SOURCES].find_one({**source_query,
                "lock.token": ticket["lease_token"], "lock.remote_attempt": ticket["attempt"]}, {"_id": 1}, **options):
                return None
            source = await self.db[SOURCES].find_one_and_update({**source_query, "$or": [
                {"lock": {"$exists": False}}, {"$expr": {"$and": [
                    {"$eq": [{"$type": "$lock.remote_lease_until"}, "date"]},
                    {"$lte": ["$lock.remote_lease_until", "$$NOW"]}]}}],
                "$expr": {"$gt": [{"$literal": ticket["lease_until"]}, "$$NOW"]}},
                {"$set": {"lock": {"token": ticket["lease_token"], "run_id": ticket["backend_id"],
                    "remote_attempt": ticket["attempt"], "remote_lease_until": ticket["lease_until"],
                    "lease_until": _stamp(ticket["lease_until"])}}}, return_document=ReturnDocument.AFTER, **options)
            if source is None:
                source = await self.db[SOURCES].find_one(self._source_query(owner, ticket, run), **options)
        if source is None:
            return None
        marked = await self.db[RUNS].update_one(own, {"$set": {"remote_source_claimed": True}}, **options)
        return (run, source) if marked.matched_count else None

    async def _abandon_collection(self, owner, ticket, *, session=None):
        options = {"session": session} if session is not None else {}
        changed = await self.db[RUNS].update_one({**self._run_query(owner, ticket, live=False),
            "status": "running", "remote_receipt": {"$exists": False}}, {
                "$set": {"status": "queued"}, "$unset": {"remote_lease_until": "", "lease_until": "", "lease_token": ""}}, **options)
        if changed.matched_count:
            await self.db[SOURCES].update_one({"user_id": owner, "id": ticket["source_id"],
                "lock.token": ticket["lease_token"], "lock.remote_attempt": ticket["attempt"]},
                {"$unset": {"lock": ""}}, **options)

    async def _committed(self, owner, ticket, *, session=None):
        if ticket["kind"] == "preview":
            row = await self.previews.read_committed_remote(owner, ticket, session=session)
            return row.get("receipt") if row else None
        options = {"session": session} if session is not None else {}
        row = await self.db[RUNS].find_one(self._run_query(owner, ticket, live=False), **options)
        return row.get("remote_receipt") if row else None

    async def heartbeat(self, principal, task_id, proof):
        envelope = await self._envelope(principal, task_id, proof)
        if not envelope["live"] or envelope.get("receipt"):
            raise _stale()
        ticket = await self.control.renew(principal.owner_id, envelope["ticket"])
        if ticket is None:
            raise _stale()
        if ticket["kind"] == "preview":
            row = await self.db[SLOTS].find_one({"_id": ticket["backend_id"], "user_id": principal.owner_id})
            pair = await self.previews.claim_remote(principal.owner_id, row, ticket) if row else None
            if pair is None or not await self.previews.renew_remote(*pair, ticket):
                raise _stale()
            row = await self.db[SLOTS].find_one({"_id": ticket["backend_id"], "user_id": principal.owner_id})
            lease = _utc(row["lease_until"])
        else:
            # Never revive an expired execution; monotonic max prevents an
            # out-of-order heartbeat response from shortening a current lease.
            run = await self.db[RUNS].find_one_and_update(self._run_query(principal.owner_id, ticket),
                [{"$set": {"remote_lease_until": {"$max": ["$remote_lease_until", {"$literal": ticket["lease_until"]}]},
                           "lease_until": {"$literal": _stamp(ticket["lease_until"])}}}],
                return_document=ReturnDocument.AFTER)
            if run is None:
                raise _stale()
            source = await self.db[SOURCES].find_one_and_update(self._source_query(principal.owner_id, ticket, run),
                [{"$set": {"lock.remote_lease_until": {"$max": ["$lock.remote_lease_until",
                    {"$literal": ticket["lease_until"]}]}, "lock.lease_until": {"$literal": _stamp(ticket["lease_until"])}}}],
                return_document=ReturnDocument.AFTER)
            if source is None:
                raise _stale()
            lease = min(_utc(run["remote_lease_until"]), _utc(source["lock"]["remote_lease_until"]))
        return {"lease_until": lease.isoformat(), "deadline": _utc(ticket["deadline"]).isoformat()}

    async def _publication_fence(self, principal, ticket, name, session):
        identity = await self.db[IDENTITIES].update_one({"owner_id": principal.owner_id,
            "credential_id": principal.credential_id, "active": True, "revoked_at": None,
            "policy_ref": principal.policy_ref, "config_epoch": principal.config_epoch,
            "configuration_sha256": principal.configuration_sha256, "$expr": _live("$expires_at")},
            {"$inc": {"publication_revision": 1}}, session=session)
        if not identity.matched_count:
            raise _stale()
        query = self.control._live_query(principal.owner_id, name, ticket)
        current = await self.db[CONTROL].update_one(query, {"$inc": {"publication_revision": 1}}, session=session)
        if not current.matched_count:
            raise _stale()

    async def complete(self, principal, task_id, proof, payload):
        envelope = await self._envelope(principal, task_id, proof)
        ticket, owner = envelope["ticket"], principal.owner_id
        kind = ticket["kind"]
        allowed = PREVIEW_ERRORS if kind == "preview" else COLLECTION_ERRORS
        error = payload.get("error_code")
        if (set(payload) not in ({"result"}, {"error_code"})
                or "result" in payload and not isinstance(payload["result"], dict)
                or "error_code" in payload and (not isinstance(error, str) or error not in allowed)):
            raise ObservatoryError("observatory_worker_result_invalid", 422)
        encoded = _json_bytes(payload)
        maximum = PREVIEW_MAX_BYTES if kind == "preview" else COLLECTION_MAX_BYTES
        if len(encoded) > maximum + 64:
            raise ObservatoryError("observatory_worker_result_too_large", 413)
        import hashlib
        digest = hashlib.sha256(encoded).hexdigest()
        committed = envelope.get("receipt")
        if not committed:
            committed = await self._committed(owner, ticket)
        if committed:
            if committed.get("result_sha256") != digest:
                raise ObservatoryError("observatory_worker_result_conflict", 409)
            await self._after_commit(principal, ticket, committed)
            return committed
        if not envelope["live"]:
            raise _stale()
        service = await self._service(principal)
        normalized, code = None, error
        if "result" in payload:
            try:
                normalized = validate_remote_result(kind, payload["result"], envelope["task"]["source"], service.config)
                if kind == "collection":
                    code = service._quality_problem(normalized, envelope["task"]["source"])
            except RemoteEvidenceError as exc:
                code = exc.code
        receipt = {"status": "failed" if error else "rejected" if code else "accepted",
            "receipt_id": _identity("https-receipt", task_id, digest), "task_id": task_id, "result_sha256": digest}
        if code:
            receipt["reason_code"] = code
        name, record = await self.control._record(owner, ticket)
        if name is None:
            raise _stale()
        if kind == "collection":
            staged = await self.db[RUNS].find_one_and_update({**self._run_query(owner, ticket), "$or": [
                {"remote_submission_hash": {"$exists": False}}, {"remote_submission_hash": digest}]},
                [{"$set": {"remote_submission_hash": {"$literal": digest},
                    "remote_submission_at": {"$ifNull": ["$remote_submission_at", "$$NOW"]}}}],
                return_document=ReturnDocument.AFTER)
            if staged is None:
                already = await self._committed(owner, ticket)
                if already and already.get("result_sha256") == digest:
                    await self._after_commit(principal, ticket, already)
                    return already
                raise ObservatoryError("observatory_worker_result_conflict_or_stale", 409)
        else:
            staged = None

        async def publish(session):
            # Two replicas may have admitted the same immutable submission
            # before either transaction commits. Transaction retry must return
            # that receipt, even after the first replica released its lease.
            already = await self._committed(owner, ticket, session=session)
            if already:
                if already.get("result_sha256") != digest:
                    raise ObservatoryError("observatory_worker_result_conflict", 409)
                return already
            await self._publication_fence(principal, ticket, name, session)
            if kind == "preview":
                row = await self.db[SLOTS].find_one({"_id": ticket["backend_id"], "user_id": owner}, session=session)
                if row is None:
                    raise _stale()
                # claim_remote has no write here: the exact owned permit is
                # identified by the attached slot, inside this transaction.
                from .preview_queue import WORKERS
                permit = await self.db[WORKERS].find_one({"_id": row.get("permit_id"), "user_id": owner,
                    "lease_token": row.get("permit_token")}, session=session)
                if not permit or not await self.previews.publish_remote(row, permit, ticket,
                    result=normalized, code=("preview_worker_invalid_response" if code and not error else error),
                    result_sha256=digest, receipt=receipt, session=session):
                    raise _stale()
            else:
                await self._commit_collection(service, owner, ticket, staged, normalized, code, receipt, session)
            return receipt

        async with await self.db.client.start_session() as session:
            committed = await session.with_transaction(publish, read_concern=ReadConcern("snapshot"),
                                                       write_concern=WriteConcern("majority"))
        await self._after_commit(principal, ticket, committed)
        return committed

    async def _commit_collection(self, service, owner, ticket, staged, result, code, receipt, session):
        query = {**self._run_query(owner, ticket), "remote_submission_hash": receipt["result_sha256"]}
        run = await self.db[RUNS].find_one(query, session=session)
        if run is None:
            raise _stale()
        source_query = self._source_query(owner, ticket, run)
        source = await self.db[SOURCES].find_one(source_query, session=session)
        if source is None:
            raise _stale()
        stamp = _stamp(_utc(run["remote_submission_at"]))
        status = "failed" if receipt["status"] == "failed" else "quarantined" if code else "succeeded"
        updates = {"last_run_at": stamp, "last_run_status": status, "last_error": code}
        snapshot, accepted_id = None, None
        if receipt["status"] != "failed":
            products = (result or {}).get("products", [])
            snapshot_id = _identity(run["id"], ticket["lease_token"])
            snapshot = {"_id": snapshot_id, "id": snapshot_id, "user_id": owner, "run_id": run["id"],
                "source_id": source["id"], "definition_key": source["definition_key"], "source_url": source["url"],
                "scope": source.get("scope"), "store_name": source.get("store_name"), "sort": source["sort"],
                "captured_at": stamp, "slot": run.get("slot"), "products": products, "product_count": len(products),
                "qualified": code is None, "complete": (result or {}).get("complete") is True,
                "sort_verified": (result or {}).get("sort_verified") is True,
                "evidence": (result or {}).get("evidence", {}), "error_code": code}
            if code is None:
                snapshot["content_fingerprint"] = snapshot_fingerprint(snapshot)
            await self.db[SNAPSHOTS].update_one({"_id": snapshot_id, "user_id": owner},
                                              {"$setOnInsert": snapshot}, upsert=True, session=session)
            if code is None:
                updates.update({"last_success_at": stamp, "last_success_count": len(products),
                                "last_success_definition_key": source["definition_key"]})
                accepted_id, _ = await service._accept_content(source_query, run["id"], snapshot, updates, session=session)
                if not accepted_id:
                    raise _stale()
        if code:
            if not (await self.db[SOURCES].update_one(source_query, {"$set": updates}, session=session)).matched_count:
                raise _stale()
        ended = await self.db[RUNS].update_one(query, {"$set": {"status": status,
            "snapshot_id": accepted_id or (snapshot or {}).get("id"), "finished_at": stamp,
            "product_count": (snapshot or {}).get("product_count", 0), "complete": (snapshot or {}).get("complete", False),
            "sort_verified": (snapshot or {}).get("sort_verified", False), "error_code": code,
            "remote_receipt": receipt, "remote_alert_needed": bool(code or accepted_id == (snapshot or {}).get("id")),
            "alert_generation_pending": True, "duplicate_observation": bool(accepted_id and snapshot and accepted_id != snapshot["id"])},
            "$unset": {"lease_token": "", "lease_until": ""}}, session=session)
        if not ended.matched_count:
            raise _stale()
        await self.db[SOURCES].update_one({"user_id": owner, "id": source["id"],
            "lock.token": ticket["lease_token"], "lock.remote_attempt": ticket["attempt"]},
            {"$unset": {"lock": ""}}, session=session)

    async def _after_commit(self, principal, ticket, receipt):
        # The receipt is already durable. Failure here must not convert an
        # accepted publication into a fresh browser execution on transport retry.
        try:
            if ticket["kind"] == "preview":
                await self.previews.finish_remote_execution(principal.owner_id, ticket)
            else:
                service = await self._service(principal)
                await self._repair_alerts(service, principal.owner_id, ticket["backend_id"])
            await self.control.release(principal.owner_id, ticket, receipt=receipt)
        except Exception:
            pass

    async def _repair_pending(self, service, owner):
        rows = await self.db[RUNS].find({"user_id": owner, "alert_generation_pending": True,
            "$or": [{"remote_receipt": {"$exists": True}}, {"remote_timeout": True}]}).limit(20).to_list(20)
        for row in rows:
            await self._repair_alerts(service, owner, row["id"])

    async def _repair_alerts(self, service, owner, run_id):
        row = await self.db[RUNS].find_one({"_id": run_id, "user_id": owner,
            "$or": [{"remote_receipt": {"$exists": True}}, {"remote_timeout": True}]})
        if not row or not row.get("alert_generation_pending"):
            return
        if row.get("remote_alert_needed"):
            source = await self.db[SOURCES].find_one({"user_id": owner, "id": row["source_id"]})
            snapshot = await self.db[SNAPSHOTS].find_one({"user_id": owner, "_id": row.get("snapshot_id")})
            if source:
                metadata = dict(row.get("remote_source_metadata") or {})
                if snapshot:
                    metadata.update({key: snapshot[key] for key in ("scope", "store_name", "sort")
                                     if snapshot.get(key) is not None})
                    if snapshot.get("source_url") is not None:
                        metadata["url"] = snapshot["source_url"]
                frozen_source = {**source, **metadata, "id": row["source_id"], "definition_key": row["definition_key"]}
                alert_context = snapshot or {"captured_at": row.get("finished_at")}
                await service._record_alerts(owner, frozen_source, run_id, row["status"], row.get("error_code"), alert_context)
        guard = {"remote_receipt": row["remote_receipt"]} if "remote_receipt" in row else {"remote_timeout": True}
        await self.db[RUNS].update_one({"_id": run_id, "user_id": owner, **guard},
                                     {"$set": {"alert_generation_pending": False}})
