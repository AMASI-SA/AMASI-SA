"""Same-cycle scheduled Salla progress. No financial writes or historical replay.

Only exact locally revalidated completed source/status receipts may be reused.
Persist unresolved references before provider work so retries cannot drop them.
The existing shared sync lease owns every mutation of the bounded progress row.
"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import re

from bson import BSON
from bson.errors import InvalidDocument

FIELD = "order_resume_v1"
STATE = "salla_scheduled_reconciliation"
LIMIT = 500
_HEX = re.compile(r"[0-9a-f]{64}")
PROJECTION = {
    "_id": 0, "user_id": 1, "order_number": 1, "raw_by_source.salla_direct": 1,
    "g47_salla_snapshot": 1, "salla_webhook_received_at": 1,
    "last_salla_direct_status_source_updated_at": 1, "order_status_slug": 1,
}


class ProgressLeaseLost(RuntimeError):
    pass


class ProgressLimit(ValueError):
    pass


def _text(value):
    return isinstance(value, str) and bool(value) and len(value) <= 256 and value == value.strip()


def _key(reference):
    if not _text(reference):
        raise ValueError("scheduled_progress_reference_invalid")
    return sha256(reference.encode()).hexdigest()


def _hash(value):
    return sha256(BSON.encode({"value": value})).hexdigest()


def _stamp(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _receipt_valid(key, row):
    return (type(row) is dict and set(row) == {
        "reference", "identity", "revision", "source_clock", "raw_hash", "source_hash", "discovery_hash"}
        and _text(row["reference"]) and _key(row["reference"]) == key
        and _text(row["identity"]) and type(row["revision"]) is int and row["revision"] > 0
        and _stamp(row["source_clock"]) is not None
        and all(isinstance(row[k], str) and _HEX.fullmatch(row[k])
                for k in ("raw_hash", "source_hash", "discovery_hash")))


def _pending_valid(key, row):
    return (type(row) is dict and set(row) == {"reference", "identity"}
            and _text(row["reference"]) and _key(row["reference"]) == key
            and (row["identity"] is None or _text(row["identity"])))


class ScheduledOrderProgress:
    def __init__(self, db, owner, selector, data, start, end):
        self.db, self.owner, self.selector = db, owner, selector
        self.start, self.end = start, end
        self.receipts = dict(data["receipts"])
        self.pending = dict(data["pending"])

    async def _update(self, sets, unsets=()):
        update = {}
        if sets:
            update["$set"] = sets
        if unsets:
            update["$unset"] = {name: "" for name in unsets}
        changed = await self.db[STATE].update_one(self.selector, update)
        if changed.matched_count != 1:
            raise ProgressLeaseLost("scheduled_progress_lease_lost")

    async def _proof(self, reference):
        from fulfillment_v2_routes import component_provider_version
        rows = await self.db.unified_orders.find(
            {"user_id": self.owner, "order_number": reference}, PROJECTION).limit(2).to_list(2)
        if len(rows) != 1:
            return None
        row = rows[0]
        raw = (row.get("raw_by_source") or {}).get("salla_direct")
        water = row.get("g47_salla_snapshot") or {}
        if (row.get("user_id") != self.owner or row.get("order_number") != reference
                or not isinstance(raw, dict) or not isinstance(water, dict)
                or str(raw.get("reference_id") or raw.get("order_number") or "") != reference
                or water.get("component_pending") is not False or water.get("requires_authoritative_refresh")
                or type(water.get("revision")) is not int or water["revision"] <= 0):
            return None
        identity = str(raw.get("id") or "")
        version = component_provider_version(raw)
        stamp = _stamp(version)
        if (not _text(identity) or not stamp or not self.start <= stamp <= self.end
                or water.get("source_updated_at") != version):
            return None
        try:
            return {"reference": reference, "identity": identity,
                    "revision": water["revision"], "source_clock": version,
                    "raw_hash": _hash(raw), "source_hash": _hash(row)}
        except (InvalidDocument, ValueError, TypeError, OverflowError):
            return None

    def saved_for(self, reference):
        return self.receipts.get(_key(reference))

    async def match(self, reference, identity, changed, discovery_row, prior_receipt=None):
        """Reuse a completed receipt only after rediscovery of the SAME light row."""
        key = _key(reference)
        saved = self.receipts.get(key) if prior_receipt is None else prior_receipt
        if (not _receipt_valid(key, saved) or saved["identity"] != identity
                or changed is not None and _stamp(saved["source_clock"]) != changed):
            return None
        try:
            if _hash(discovery_row) != saved["discovery_hash"]:
                return None
        except (InvalidDocument, ValueError, TypeError, OverflowError):
            return None
        if await self._proof(reference) != {k: v for k, v in saved.items() if k != "discovery_hash"}:
            return None
        if key in self.pending:
            if self.pending[key]["identity"] not in (None, identity):
                return None
            # A targeted request admitted the reference before its provider GET.
            # The old receipt is restored only after both provider and local proof.
            await self._update({f"{FIELD}.receipts.{key}": saved},
                               (f"{FIELD}.pending.{key}",))
            self.receipts[key] = saved
            self.pending.pop(key, None)
        return identity

    async def admit(self, reference, identity=None):
        key = _key(reference)
        if identity is not None and not _text(identity):
            raise ValueError("scheduled_progress_identity_invalid")
        previous = self.pending.get(key)
        if previous is not None:
            if previous["identity"] is not None and identity is not None and previous["identity"] != identity:
                raise ValueError("scheduled_progress_identity_conflict")
            identity = identity or previous["identity"]
        if key not in self.pending and key not in self.receipts and len(self.pending) + len(self.receipts) >= LIMIT:
            raise ProgressLimit("scheduled_progress_capacity")
        entry = {"reference": reference, "identity": identity}
        if previous == entry and key not in self.receipts:
            return
        await self._update({f"{FIELD}.pending.{key}": entry},
                           (f"{FIELD}.receipts.{key}",))
        self.pending[key] = entry
        self.receipts.pop(key, None)

    async def clear(self, reference):
        key = _key(reference)
        if key not in self.pending:
            return
        await self._update({}, (f"{FIELD}.pending.{key}",))
        self.pending.pop(key, None)

    async def complete(self, reference, identity, result, completion, discovery_row):
        key = _key(reference)
        if (key not in self.pending or not isinstance(completion, dict)
                or completion.get("no_qoyod_send") is not True
                or not _text(completion.get("trace_id"))):
            return False
        expected = result.get("doc") or {}
        raw = (expected.get("raw_by_source") or {}).get("salla_direct")
        revision = result.get("snapshot_revision", (expected.get("g47_salla_snapshot") or {}).get("revision"))
        proof = await self._proof(reference)
        if (not proof or proof["identity"] != identity or proof["revision"] != revision
                or expected.get("user_id") != self.owner or expected.get("order_number") != reference
                or not isinstance(raw, dict)):
            return False
        try:
            if proof["raw_hash"] != _hash(raw):
                return False
            proof["discovery_hash"] = _hash(discovery_row)
        except (InvalidDocument, ValueError, TypeError, OverflowError):
            return False
        await self._update({f"{FIELD}.receipts.{key}": proof},
                           (f"{FIELD}.pending.{key}",))
        self.receipts[key] = proof
        self.pending.pop(key, None)
        return True

    def pending_references(self):
        return [row["reference"] for row in self.pending.values()]


async def start_progress(db, owner, selector, previous, slot, start, end):
    if (not _text(owner) or selector.get("_id") != owner or selector.get("attempt_slot") != slot
            or not _text(selector.get("lease_token")) or start.tzinfo is None or end.tzinfo is None
            or end - start != timedelta(hours=24)):
        raise ValueError("scheduled_progress_scope_invalid")
    header = {"version": 1, "slot": slot, "start": start.isoformat(), "end": end.isoformat()}
    if previous is None or isinstance(previous, dict) and previous.get("slot") != slot:
        data = {**header, "receipts": {}, "pending": {}}
    else:
        data = previous
        if (type(data) is not dict or set(data) != set(header) | {"receipts", "pending"}
                or any(data[k] != v for k, v in header.items())
                or type(data["receipts"]) is not dict or type(data["pending"]) is not dict
                or len(data["receipts"]) + len(data["pending"]) > LIMIT
                or set(data["receipts"]) & set(data["pending"])
                or any(not _receipt_valid(k, v) for k, v in data["receipts"].items())
                or any(not _pending_valid(k, v) for k, v in data["pending"].items())):
            raise ValueError("scheduled_progress_invalid")
    # Scope every write to the exact admitted same-day worker token.
    changed = await db[STATE].update_one(selector, {"$set": {FIELD: data}})
    if changed.matched_count != 1:
        raise ProgressLeaseLost("scheduled_progress_lease_lost")
    return ScheduledOrderProgress(db, owner, selector, data, start, end)
