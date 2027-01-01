"""Disposable per-order native charge proof from an ordinary completed report.

No canonical state reload, balance calculation, provider, queue or index API.
The pure builder uses the already unpacked report state and the existing fee
reducer. Publication requires the committed ordinary job and native finance
export. Readers pin that generation and verify bounded Merkle inclusion proofs.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
import time

from bson import BSON
from pymongo import UpdateOne

MODELS = "operational_order_charge_models_v1"
PAGES = "operational_order_charge_pages_v1"
SCHEMA = "native-order-charge-export-v1"
MAX_ORDERS = 20000
MAX_PAGE_BYTES = 16 * 1024
MAX_PAYLOAD_BYTES = 14 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
MAX_SELECTED = 100
MAX_CPU_SECONDS = 1.5
MAX_FACTS = 200000
MAX_EVENTS = 100000
MAX_ISSUE_WORK = 1000000
HEADER = {"_id": 1, "owner_id": 1, "revision": 1, "status": 1, "started_at": 1, "engine.as_of": 1}
MODEL_FIELDS = {"_id": 1, "owner_id": 1, "schema": 1, "source": 1, "generation": 1,
    "producer_release_id": 1, "producer_source_sha": 1, "started_at": 1, "job_id": 1,
    "page_count": 1, "total_bytes": 1, "root_sha256": 1, "unavailable_rows": 1}
FINANCE_FIELDS = {"_id": 1, "owner_id": 1, "schema": 1, "ready_revision": 1,
    "producer_release_id": 1, "producer_source_sha": 1, "native_report_generation": 1,
    "native_export_basis": 1}
FROZEN_FIELDS = ("id", "party_type", "cost", "fee_currency", "component_mode", "delivered_at")
DELIVERY_FIELDS = ("schema", "order_id", "order_number", "order_created_at", "delivered_at", "party_id", "party_type")
CLAIM_FIELDS = ("id", "kind", "party_type", "party_id", "currency", "direction", "confirmed", "expected", "incomplete")


class ExportUnavailable(ValueError):
    pass


def _gap(code):
    raise ExportUnavailable(code)


def _when(value):
    try:
        if isinstance(value, datetime):
            return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


def _text(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value)
    return text if 0 < len(text) <= 180 and text == text.strip() and not any(ord(c) < 32 for c in text) else None


def _json(value):
    if isinstance(value, datetime):
        return _when(value).isoformat()
    if isinstance(value, dict):
        return {str(key): _json(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    _gap("native_charge_export_value_invalid")


def _encoded(value):
    try:
        value = _json(value)
        return value, json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    except (ValueError, TypeError, OverflowError):
        _gap("native_charge_export_value_invalid")


def _bytes(value):
    return _encoded(value)[1]


def _hash(value):
    return sha256(_bytes(value)).hexdigest()


def page_id(owner, generation, order_id):
    return _hash([owner, generation, order_id])


def _source(value, owner):
    if (not isinstance(value, dict) or value.get("_id", owner) != owner or value.get("owner_id", owner) != owner
            or type(value.get("revision")) is not int or value["revision"] < 0 or value.get("status") != "active"):
        return None
    as_of = (value.get("engine") or {}).get("as_of") if "engine" in value else value.get("as_of")
    if not _when(value.get("started_at")) or not _when(as_of):
        return None
    return {"revision": value["revision"], "status": "active", "started_at": _json(value["started_at"]), "as_of": _json(as_of)}


def _same(left, right, owner):
    a, b = _source(left, owner), _source(right, owner)
    return bool(a and b and a["revision"] == b["revision"] and
        all(_when(a[field]) == _when(b[field]) for field in ("started_at", "as_of")))


def _release(value):
    return bool(isinstance(value, dict) and re.fullmatch(r"rg5-[a-f0-9]{64}", str(value.get("release_id")))
        and re.fullmatch(r"[a-f0-9]{40}", str(value.get("source_git_sha"))))


@dataclass
class ChargeCapture:
    owner: str
    source: dict
    release: dict
    generation: str
    started_at: datetime
    job_id: str
    state: dict
    report: dict


@dataclass(frozen=True)
class BuiltExport:
    manifest: dict
    pages: tuple[dict, ...]


def capture_source(state, report, *, owner, source, release, generation, started_at, job_id):
    """O(1) capture of the already loaded native state, without DB or grants."""
    try:
        if (not _text(owner) or not isinstance(state, dict) or state.get("_id") != owner or state.get("owner_id") != owner
                or not isinstance(report, dict) or report.get("status") != "active" or not isinstance(source, dict)
                or set(source) != {"revision", "status", "started_at", "as_of"} or not _same(state, source, owner)
                or not _when(started_at) or not _release(release)
                or not isinstance(generation, str) or not re.fullmatch(r"[a-f0-9]{32}", generation)
                or not isinstance(job_id, str) or not re.fullmatch(r"[a-f0-9]{64}", job_id)
                or _when(report.get("as_of")) != _when(source.get("as_of"))
                or _when(report.get("started_at")) != _when(source.get("started_at"))):
            return None
        return ChargeCapture(owner, deepcopy(source), dict(release), generation, _when(started_at), job_id, state, report)
    except (TypeError, ValueError, AttributeError):
        return None


def _binding(capture):
    if (capture.state.get("_id") != capture.owner or capture.state.get("owner_id") != capture.owner
            or not _same(capture.state, capture.source, capture.owner) or capture.report.get("status") != "active"
            or _when(capture.report.get("as_of")) != _when(capture.source.get("as_of"))
            or _when(capture.report.get("started_at")) != _when(capture.source.get("started_at"))):
        _gap("native_charge_export_source_changed")


def _pick(value, fields):
    return {field: deepcopy(value[field]) for field in fields if field in value} if isinstance(value, dict) else None


def _payload(state, oid, number, issues, fee):
    engine = state["engine"]
    facts, obligations = engine.get("facts") or {}, engine.get("obligations") or {}
    keys = ["shipping:" + oid, "shipping_fee:" + oid, "delivery_event:" + oid,
        *("shipping:" + oid + ":" + kind for kind in ("base_shipping", "cod_fixed_commission", "cod_commission"))]
    projected = {}
    for key in keys:
        if key not in facts:
            continue
        fields = DELIVERY_FIELDS if key.startswith("delivery_event:") else FROZEN_FIELDS if key == "shipping:" + oid else ("cost", "currency")
        projected[key] = _pick(facts[key], fields)
    native_order = ((engine.get("provider_fee_inputs") or {}).get("orders") or {}).get(oid)
    return {"order_id": oid, "order_number": number,
        "order_version": (engine.get("order_versions") or {}).get(oid),
        "native_order": _pick(native_order, ("order_number", "created_at", "updated_at")),
        "shipping_facts": projected,
        "shipping_obligations": {key: _pick(obligations[key], CLAIM_FIELDS) for key in keys if key in obligations},
        "issues": issues, "payment_entry": deepcopy(fee)}


def build_capture(capture):
    """Project native proof once; never truncate a row into apparent authority."""
    if not isinstance(capture, ChargeCapture):
        _gap("native_charge_export_not_captured")
    _binding(capture)
    started = time.thread_time()
    def check():
        from operational_financial_activity_runtime import preparation_checkpoint
        preparation_checkpoint()
        if time.thread_time() - started > MAX_CPU_SECONDS:
            _gap("native_charge_export_cpu_capacity")
    state, owner = capture.state, capture.owner
    engine = state.get("engine") or {}
    facts, orders = engine.get("facts") or {}, (engine.get("provider_fee_inputs") or {}).get("orders") or {}
    issues = engine.get("issues") or []
    inputs = engine.get("provider_fee_inputs") or {}
    accepted = (state.get("provider_statement_reconciliation") or {}).get("events") or {}
    proved, frozen = inputs.get("statement_payment_events") or {}, inputs.get("statement_events") or []
    if (not all(isinstance(value, dict) for value in (facts, orders, accepted, proved)) or not isinstance(frozen, list)
            or not isinstance(issues, list) or len(facts) > MAX_FACTS or len(orders) > MAX_ORDERS
            or any(len(value) > MAX_EVENTS for value in (accepted, proved, frozen))):
        _gap("native_charge_export_source_capacity")
    identities = {str(key): _text(value.get("order_number")) for key, value in orders.items() if isinstance(value, dict)}
    for position, (key, value) in enumerate(facts.items()):
        if position % 128 == 0:
            check()
        if isinstance(key, str) and key.startswith("delivery_event:") and isinstance(value, dict):
            oid, number = key.removeprefix("delivery_event:"), _text(value.get("order_number"))
            if oid in identities and identities[oid] != number:
                identities[oid] = None
            else:
                identities[oid] = number
    if len(identities) > MAX_ORDERS:
        _gap("native_charge_export_order_capacity")
    by_number = {}
    for oid, number in identities.items():
        if number:
            by_number.setdefault(number, []).append(oid)
    issue_index = {}
    for position, issue in enumerate(issues):
        if position % 128 == 0:
            check()
        if isinstance(issue, dict):
            identity = str(issue.get("order_id") or issue.get("source_id") or "")
            issue_index.setdefault(identity, []).append(_pick(issue, ("code", "order_id", "source_id")))
    candidates = {str(event.get("order_id")) for value in (accepted.values(), proved.values(), frozen)
        for event in value if isinstance(event, dict)}
    fee_numbers = {identities[oid] for oid in candidates if identities.get(oid)}
    fees = {}
    if fee_numbers:
        if any(not isinstance(state.get(key, []), list) or len(state.get(key, [])) > MAX_EVENTS for key in ("movements", "customer_returns")):
            _gap("native_charge_export_fee_work_capacity")
        check()
        from dashboard_operational_statement_fees import _IssueWorkCapacity, build_operational_statement_fee_index
        try:
            fees = build_operational_statement_fee_index(owner, state, fee_numbers, accepted_as_of=capture.started_at,
                issue_work_limit=MAX_ISSUE_WORK, issue_checkpoint=check)
        except _IssueWorkCapacity:
            _gap("native_charge_export_fee_work_capacity")
        check()
    pages, unavailable = [], {}
    for oid, number in sorted(identities.items()):
        check()
        payload_bytes = None
        if not _text(oid) or not number or len(by_number.get(number, [])) != 1:
            payload = {"order_id": oid, "order_number": number, "unavailable": "native_charge_export_order_identity_ambiguous"}
        else:
            relevant = [*issue_index.get(oid, []), *issue_index.get("shipping:" + oid, [])]
            payload = _payload(state, oid, number, relevant, fees.get(number))
            payload, payload_bytes = _encoded(payload)
            if len(payload_bytes) > MAX_PAYLOAD_BYTES:
                payload = {"order_id": oid, "order_number": number, "unavailable": "native_charge_export_order_capacity"}
                payload_bytes = None
        if payload_bytes is None:
            payload, payload_bytes = _encoded(payload)
        if payload.get("unavailable"):
            code = payload["unavailable"]
            unavailable[code] = unavailable.get(code, 0) + 1
        identity = page_id(owner, capture.generation, oid)
        pages.append({"_id": identity, "owner_id": owner, "schema": SCHEMA, "generation": capture.generation,
            "order_id": oid, "payload": payload, "content_sha256": sha256(payload_bytes).hexdigest()})
    levels = [[sha256(_bytes([page["_id"], page["content_sha256"]])).digest() for page in pages]]
    while levels[-1] and len(levels[-1]) > 1:
        check()
        level = levels[-1]
        levels.append([sha256(level[index] + level[min(index + 1, len(level) - 1)]).digest() for index in range(0, len(level), 2)])
    total = 0
    for position, page in enumerate(pages):
        index, proof = position, []
        for level in levels[:-1]:
            proof.append(level[min(index ^ 1, len(level) - 1)])
            index //= 2
        page.update(leaf_index=position, proof=proof)
        size = len(BSON.encode(page))
        total += size
        if size > MAX_PAGE_BYTES or total > MAX_TOTAL_BYTES:
            _gap("native_charge_export_page_capacity")
        check()
    check()
    _binding(capture)
    manifest = {"_id": owner, "owner_id": owner, "schema": SCHEMA, "source": _json(capture.source),
        "generation": capture.generation, "producer_release_id": capture.release["release_id"],
        "producer_source_sha": capture.release["source_git_sha"], "started_at": capture.started_at,
        "job_id": capture.job_id, "page_count": len(pages), "total_bytes": total,
        "root_sha256": levels[-1][0].hex() if pages else sha256(b"").hexdigest(), "unavailable_rows": unavailable}
    return BuiltExport(manifest, tuple(pages))


def mini_state(payload, owner, source):
    """Internal fragment for existing current-order binding reducers only."""
    oid = payload["order_id"]
    return {"_id": owner, "owner_id": owner, "revision": source["revision"], "status": source["status"],
        "started_at": source["started_at"], "engine": {"as_of": source["as_of"],
            "order_versions": {oid: payload.get("order_version")}, "facts": deepcopy(payload.get("shipping_facts") or {}),
            "obligations": deepcopy(payload.get("shipping_obligations") or {}), "issues": deepcopy(payload.get("issues") or []),
            "provider_fee_inputs": {"orders": {oid: deepcopy(payload.get("native_order") or {})}}}}


def _finance_matches(row, capture):
    import operational_finance_read_model as model
    return bool(row and row.get("owner_id") == capture.owner and row.get("schema") == model.SCHEMA
        and type(row.get("ready_revision")) is int and row["ready_revision"] == capture.source["revision"]
        and row.get("producer_release_id") == capture.release["release_id"]
        and row.get("producer_source_sha") == capture.release["source_git_sha"]
        and row.get("native_report_generation") == capture.generation
        and row.get("native_export_basis") == "completed_canonical_native_report")


async def _guard(db, capture, principal, *, session=None):
    _binding(capture)
    await guard_completed_native_report(db, capture, principal, session=session)


async def guard_completed_native_report(db, capture, principal, *, session=None):
    """One native context fence for proof and fixed-enum outcome publication.

    Outcome metadata has no retained state/proof authority. Its context must
    still match the actual ready native job, current source and finance G.
    The proof publisher additionally calls _binding before this shared fence.
    """
    from mezan_mcp import finance_read as reads
    import operational_finance_read_model as model
    import demand_read_store as store
    if not model.enabled() or not reads.enabled():
        _gap("native_charge_export_disabled")
    if reads.release_identity() != capture.release:
        _gap("native_charge_export_release_changed")
    if await reads.authorize(db, principal, deadline=time.monotonic() + 2) != capture.owner:
        _gap("native_charge_export_owner_changed")
    source = await db[reads.STATES].find_one({"_id": capture.owner, "owner_id": capture.owner}, HEADER, session=session, max_time_ms=1000)
    if not _same(source, capture.source, capture.owner):
        _gap("native_charge_export_source_changed")
    ready = await db[model.COLLECTION].find_one({"_id": capture.owner, "owner_id": capture.owner}, FINANCE_FIELDS, session=session, max_time_ms=1000)
    if not _finance_matches(ready, capture):
        _gap("native_charge_export_native_report_not_current")
    job = await db[store.JOBS].find_one({"_id": capture.job_id, "owner_id": capture.owner, "actor_id": capture.owner,
        "generation": capture.generation, "status": "ready"}, {"spec": 1, "started_at": 1}, session=session, max_time_ms=1000)
    spec = job.get("spec") if job else None
    if (not isinstance(spec, dict) or spec.get("family") not in {"operational_report", "operational_position"}
            or spec.get("owner_id") != capture.owner or spec.get("actor_id") != capture.owner
            or not _same(spec.get("source_revision"), capture.source, capture.owner)
            or _when(job.get("started_at")) != capture.started_at or store.projection_key(spec) != capture.job_id):
        _gap("native_charge_export_ordinary_job_not_ready")


async def publish_capture(db, capture, *, principal):
    """Optional derived-cache write after successful native publication only."""
    if not isinstance(capture, ChargeCapture):
        return "not_captured"
    try:
        async with asyncio.timeout(8):
            await _guard(db, capture, principal)
            from operational_financial_activity_runtime import prepare_in_thread
            built = await prepare_in_thread(build_capture, capture)
            async def publish(session):
                await _guard(db, capture, principal, session=session)
                previous = await db[MODELS].find_one({"_id": capture.owner, "owner_id": capture.owner}, MODEL_FIELDS, session=session)
                if previous and previous.get("generation") == capture.generation:
                    if previous.get("root_sha256") != built.manifest["root_sha256"]:
                        _gap("native_charge_export_generation_conflict")
                    return "current"
                if previous and (_when(previous.get("started_at")) or capture.started_at) > capture.started_at:
                    return "newer_generation"
                for offset in range(0, len(built.pages), 100):
                    batch = built.pages[offset:offset + 100]
                    await db[PAGES].bulk_write([UpdateOne({"_id": page["_id"], "owner_id": capture.owner,
                        "content_sha256": page["content_sha256"]}, {"$setOnInsert": page}, upsert=True)
                        for page in batch], ordered=True, session=session)
                # Do not let the callback snapshot hide an intervening source,
                # role, job, native export generation or release revocation.
                await _guard(db, capture, principal)
                await db[MODELS].replace_one({"_id": capture.owner, "owner_id": capture.owner}, built.manifest, upsert=True, session=session)
                if previous and previous.get("generation") != capture.generation:
                    await db[PAGES].delete_many({"owner_id": capture.owner, "generation": previous["generation"]}, session=session)
                return "updated"
            from mezan_ai_team_runtime import transaction
            return await transaction(db, publish)
    except ExportUnavailable as error:
        return str(error)
    except asyncio.CancelledError:
        raise
    except Exception:
        # An optional derived export must not fail the already ready native job.
        return "native_charge_export_unavailable"


def _verify_page(page, manifest, owner, oid):
    identity = page_id(owner, manifest["generation"], oid)
    payload = page.get("payload")
    if (page.get("_id") != identity or page.get("owner_id") != owner or page.get("generation") != manifest["generation"]
            or page.get("schema") != SCHEMA or page.get("order_id") != oid or not isinstance(payload, dict)
            or payload.get("order_id") != oid or _hash(payload) != page.get("content_sha256")
            or len(BSON.encode(page)) > MAX_PAGE_BYTES):
        _gap("native_charge_export_page_invalid")
    index, count, proof = page.get("leaf_index"), manifest.get("page_count"), page.get("proof")
    if (type(index) is not int or type(count) is not int or not 0 <= index < count <= MAX_ORDERS
            or not isinstance(proof, list) or len(proof) != (count - 1).bit_length()):
        _gap("native_charge_export_page_invalid")
    digest = sha256(_bytes([identity, page["content_sha256"]])).digest()
    for sibling in proof:
        if not isinstance(sibling, bytes) or len(sibling) != 32:
            _gap("native_charge_export_page_invalid")
        digest = sha256(sibling + digest if index % 2 else digest + sibling).digest()
        index //= 2
    if digest.hex() != manifest.get("root_sha256"):
        _gap("native_charge_export_page_invalid")
    return payload


async def read_selected(budget, owner, order_ids, *, source, release):
    """Use the native child's existing budgets; never build/refresh on a miss."""
    if (not isinstance(order_ids, (list, tuple)) or len(order_ids) > MAX_SELECTED
            or any(_text(oid) != oid for oid in order_ids) or len(set(order_ids)) != len(order_ids)):
        raise ValueError("native_charge_export_selected_ids_invalid")
    if not _release(release) or _source(source, owner) is None:
        _gap("native_charge_export_verified_source_required")
    manifest = await budget.one(MODELS, {"_id": owner, "owner_id": owner}, MODEL_FIELDS, preflight=False)
    if (not manifest or manifest.get("schema") != SCHEMA or not _same(manifest.get("source"), source, owner)
            or manifest.get("producer_release_id") != release.get("release_id")
            or manifest.get("producer_source_sha") != release.get("source_git_sha")
            or not re.fullmatch(r"[a-f0-9]{32}", str(manifest.get("generation")))
            or not re.fullmatch(r"[a-f0-9]{64}", str(manifest.get("root_sha256")))
            or type(manifest.get("page_count")) is not int or not 0 <= manifest["page_count"] <= MAX_ORDERS
            or type(manifest.get("total_bytes")) is not int or not 0 <= manifest["total_bytes"] <= MAX_TOTAL_BYTES
            or not _when(manifest.get("started_at")) or not re.fullmatch(r"[a-f0-9]{64}", str(manifest.get("job_id")))):
        _gap("native_charge_export_not_current")
    import operational_finance_read_model as model
    proof = await budget.one(model.COLLECTION, {"_id": owner, "owner_id": owner}, FINANCE_FIELDS, preflight=False)
    binding = ChargeCapture(owner, manifest["source"], release, manifest["generation"], _when(manifest["started_at"]), manifest["job_id"], {}, {})
    if not _finance_matches(proof, binding):
        _gap("native_charge_export_native_report_not_current")
    rows = await budget.rows_for(PAGES, {"owner_id": owner, "generation": manifest["generation"],
        "_id": {"$in": [page_id(owner, manifest["generation"], oid) for oid in order_ids]}}, limit=len(order_ids)) if order_ids else []
    by_id = {}
    for row in rows:
        oid = row.get("order_id")
        if oid not in order_ids or oid in by_id:
            _gap("native_charge_export_page_invalid")
        by_id[oid] = _verify_page(row, manifest, owner, oid)
    return {"rows": by_id, "source_revision": manifest["source"], "generation": manifest["generation"],
        "missing_order_ids": [oid for oid in order_ids if oid not in by_id], "source": SCHEMA}
