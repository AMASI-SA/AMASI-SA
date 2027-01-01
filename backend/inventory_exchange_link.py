"""Bind an existing exchange register case to an existing source order.

This immutable metadata never creates an order, reserves/consumes stock, marks
a parcel shipped, confirms a return, or posts an accounting operation.  Both
physical directions remain owned by their original native authorities.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import os
import re
from typing import Any
from uuid import UUID

from bson import BSON
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from pymongo import ASCENDING
from pymongo.errors import DuplicateKeyError
from pymongo.read_concern import ReadConcern

from inventory_write_gate import root_db, writes_paused
from operational_atomic import operational_owner
from operational_balance_store import digest

LINKS = "mezan_inventory_exchange_links_v1"
FLAG = "MEZAN_INVENTORY_EXCHANGE_LINK_ENABLED"
PROFILE = "inventory_exchange_link"
SCHEMA = 1
LIMIT = 100
MAX_CASES = 1000
MAX_BYTES = 8 * 1024 * 1024
HEX = re.compile(r"[0-9a-f]{64}\Z")
CODE = re.compile(r"[a-z][a-z0-9_]{0,95}\Z")


class LinkLine(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    original_item_id: str = Field(min_length=1, max_length=256)
    source_line_id: str = Field(min_length=1, max_length=256)
    quantity: int = Field(gt=0, le=100000)


class LinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    request_id: str = Field(min_length=36, max_length=36)
    expected_session_scope: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_case_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    replacement_order_number: str = Field(min_length=1, max_length=256)
    expected_source_revision: int = Field(ge=1)
    lines: list[LinkLine] = Field(min_length=1, max_length=LIMIT)
    return_case_id: str | None = Field(default=None, min_length=1, max_length=256)


def enabled() -> bool:
    return os.environ.get(FLAG, "").strip().lower() in {"1", "true"}


def _fail(code: str, status: int = 409) -> None:
    raise HTTPException(status, detail={"code": code})


def _identity(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        _fail("exchange_source_identity_required")
    text = str(value).strip()
    if not text or len(text) > 256:
        _fail("exchange_source_identity_required")
    return text


def _quantity(value: Any) -> int:
    try:
        quantity = Decimal(str(value))
        if (isinstance(value, bool) or not quantity.is_finite() or not 0 < quantity <= 100000
                or quantity != quantity.to_integral_value()):
            raise ValueError
        return int(quantity)
    except (InvalidOperation, ValueError, TypeError):
        _fail("exchange_source_quantity_required")


def _time(value: Any) -> datetime:
    try:
        result = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if result.tzinfo is None:
            raise ValueError
        return result.astimezone(timezone.utc)
    except (ValueError, TypeError):
        _fail("exchange_source_time_required")


async def actor_scope(db: Any, user: dict) -> tuple[dict, str]:
    from accounting_write_control import fresh_actor
    from accounting_module_contract import require_owner
    actor = await fresh_actor(db, user)
    require_owner(actor)
    if actor.get("role") != "owner" or actor.get("_session_client") == "employee_app":
        _fail("inventory_exchange_owner_required", 403)
    return actor, _identity(actor["id"])


async def ensure_indexes(db: Any) -> None:
    if not enabled():
        return
    await db[LINKS].create_index([("user_id", ASCENDING), ("case_id", ASCENDING)],
        unique=True, name="uq_inventory_exchange_case_v1")
    await db[LINKS].create_index([("user_id", ASCENDING), ("replacement_order_number", ASCENDING)],
        unique=True, name="uq_inventory_exchange_replacement_v1")
    await db[LINKS].create_index([("user_id", ASCENDING), ("replacement_order_id", ASCENDING)],
        unique=True, name="uq_inventory_exchange_replacement_source_v1")
    await db[LINKS].create_index([("user_id", ASCENDING), ("request_id", ASCENDING)],
        unique=True, name="uq_inventory_exchange_request_v1")


async def _one(collection: Any, query: dict) -> dict:
    rows = await collection.find(query).to_list(2)
    if len(rows) != 1:
        _fail("exchange_source_missing_or_ambiguous", 404 if not rows else 409)
    return rows[0]


async def _case(db: Any, owner: str, case_id: str) -> tuple[dict, str]:
    from operational_state_pages import format_projection, storage_fields, hydrate_view
    projection = {"_id": 1, "owner_id": 1, "revision": 1, "status": 1, "customer_exchanges": 1}
    stored = await db["operational_balance_states_v1"].find_one(
        {"_id": owner, "owner_id": owner}, format_projection(projection))
    if not stored:
        _fail("exchange_case_not_found", 404)
    paths = storage_fields(owner, stored)
    if (paths.get("customer_exchanges") or {}).get("size", 0) > MAX_BYTES or len(BSON.encode(stored)) > MAX_BYTES:
        _fail("exchange_case_scope_limit")
    restored = await hydrate_view(db, owner, stored, projection=projection)
    cases = restored.get("customer_exchanges") or []
    if not isinstance(cases, list) or len(cases) > MAX_CASES:
        _fail("exchange_case_scope_limit")
    matches = [case for case in cases if isinstance(case, dict) and case.get("id") == case_id]
    if len(matches) != 1:
        _fail("exchange_case_not_found", 404 if not matches else 409)
    case = matches[0]
    items = case.get("items")
    if (not isinstance(items, list) or not 0 < len(items) <= LIMIT
            or any(not isinstance(item, dict) for item in items)
            or len({_identity(item.get("id")) for item in items}) != len(items)):
        _fail("exchange_case_items_unresolved")
    immutable = {"id": _identity(case["id"]), "order_id": _identity(case.get("order_id")),
        "order_number": _identity(case.get("order_number")), "created_at": case.get("created_at"),
        "actor_id": _identity(case.get("actor_id")), "items": [
            {"id": _identity(item.get("id")), "product_id": _identity(item.get("product_id")),
             "quantity": _quantity(item.get("quantity"))} for item in items]}
    _time(immutable["created_at"])
    # These are immutable register facts. Purchases/contributions/shipping
    # estimates are separate financial state and never become stock authority.
    return immutable, digest(immutable)


def _source_items(raw: dict) -> dict[str, dict]:
    items = raw.get("items")
    if not isinstance(items, list) or not 0 < len(items) <= LIMIT:
        _fail("exchange_source_items_required")
    indexed = {}
    for item in items:
        if not isinstance(item, dict):
            _fail("exchange_source_items_required")
        key = _identity(item.get("id") or item.get("item_id") or item.get("order_item_id"))
        if key in indexed:
            _fail("exchange_source_line_ambiguous")
        product = item.get("product") if isinstance(item.get("product"), dict) else {}
        variant = item.get("variant") if isinstance(item.get("variant"), dict) else {}
        product_id = _identity(item.get("parent_product_id") or product.get("parent_id")
            or item.get("product_id") or product.get("id"))
        variant_id = variant.get("id") or item.get("variant_id") or item.get("product_sku_id") or product.get("variant_id")
        indexed[key] = {"source_line_id": key, "quantity": _quantity(item.get("quantity")),
            "product_id": product_id, "variant_id": _identity(variant_id) if variant_id is not None else None}
    return indexed


async def _source(db: Any, owner: str, number: str) -> tuple[dict, dict, dict]:
    source = await _one(db["unified_orders"], {"user_id": owner, "order_number": number})
    raw = (source.get("raw_by_source") or {}).get("salla_direct") or {}
    if (not isinstance(raw, dict) or _identity(raw.get("reference_id") or raw.get("order_number")) != number
            or not raw.get("id")):
        _fail("exchange_canonical_source_required")
    return source, raw, _source_items(raw)


async def _original(db: Any, owner: str, case: dict) -> None:
    _, raw, items = await _source(db, owner, case["order_number"])
    if _identity(raw["id"]) != case["order_id"]:
        _fail("exchange_original_order_changed")
    for selected in case["items"]:
        source = items.get(selected["id"])
        if (not source or source["product_id"] != selected["product_id"]
                or selected["quantity"] > source["quantity"]):
            _fail("exchange_original_items_changed")


async def _prospective(db: Any, owner: str, source: dict, raw: dict) -> bool:
    from inventory_order_intake import enabled as intake_enabled
    if not enabled() or not intake_enabled():
        return False
    if writes_paused(await db["mz2_atomic_owners"].find_one({"_id": owner})):
        return False
    watermark = source.get("g47_salla_snapshot") or {}
    job = source.get("inventory_order_intake") or {}
    if (type(watermark.get("revision")) is not int or watermark["revision"] < 1
            or watermark.get("cancelled") or watermark.get("requires_authoritative_refresh")
            or job.get("version") != 1 or job.get("source_revision") != watermark["revision"]):
        return False
    settings = await db["settings"].find_one({"user_id": owner}) or {}
    cutoff = (settings.get("g47_inventory") or {}).get("pending_review_reservations_starts_at")
    if not cutoff:
        return False
    date = raw.get("date")
    created = (date.get("created") if isinstance(date, dict) else date) or raw.get("created_at")
    return _time(created) >= _time(cutoff)


async def _return_case(db: Any, owner: str, case: dict, return_case_id: str | None) -> dict | None:
    if return_case_id is None:
        return None
    result = await _one(db["return_cases"], {"user_id": owner, "id": return_case_id})
    if (result.get("order_number") != case["order_number"] or result.get("status") in {"draft", "cancelled", "rejected"}
            or (result.get("approval") or {}).get("selected_option") not in {"return_replace", "keep_replace"}):
        _fail("exchange_return_context_unresolved")
    selected = {}
    prefix = "salla:" + case["order_number"] + ":"
    for line in result.get("selected_items") or []:
        if not isinstance(line, dict):
            _fail("exchange_return_context_unresolved")
        identity = _identity(line.get("order_item_id"))
        key = identity[len(prefix):] if identity.startswith(prefix) else identity
        if key in selected:
            _fail("exchange_return_context_unresolved")
        selected[key] = _quantity(line.get("quantity_return"))
    if any(selected.get(item["id"]) != item["quantity"] for item in case["items"]):
        _fail("exchange_return_context_unresolved")
    return result


def public_link(link: dict) -> dict:
    return {key: deepcopy(value) for key, value in link.items() if key not in {"_id", "user_id", "request_hash"}}


async def bind_replacement(db: Any, user: dict, case_id: str, request: LinkRequest) -> dict:
    root = root_db(db)
    actor, owner = await actor_scope(root, user)
    case_id = _identity(case_id)
    try:
        if str(UUID(request.request_id)) != request.request_id:
            raise ValueError
    except ValueError:
        _fail("exchange_request_id_invalid", 422)
    if request.expected_session_scope != digest([owner, actor["id"]]):
        _fail("exchange_session_changed", 403)
    request_hash = digest({"case_id": case_id, **request.model_dump(mode="json")})
    # Release-keyed global startup may have run while this feature was OFF.
    # Only an authenticated enabled POST prepares this metadata-only DDL;
    # neither GET nor disabled/unauthorized requests creates an index.
    from inventory_order_intake import enabled as intake_enabled
    if enabled() and intake_enabled():
        try:
            await ensure_indexes(root)
        except DuplicateKeyError:
            _fail("exchange_link_identity_reconciliation_required")

    async def bind(scoped):
        fresh, current_owner = await actor_scope(scoped, user)
        if current_owner != owner or fresh["id"] != actor["id"] or request.expected_session_scope != digest([owner, fresh["id"]]):
            _fail("exchange_session_changed", 403)
        previous_request = await scoped[LINKS].find_one({"user_id": owner, "request_id": request.request_id})
        if previous_request:
            if previous_request.get("request_hash") != request_hash:
                _fail("exchange_request_replay_conflict")
            return {"schema_version": SCHEMA, "linked": True, "duplicate": True, "link": public_link(previous_request)}
        case, revision = await _case(scoped, owner, case_id)
        if revision != request.expected_case_revision:
            _fail("exchange_case_revision_changed")
        if await scoped[LINKS].find_one({"user_id": owner, "case_id": case_id}):
            _fail("exchange_case_already_linked")
        await _original(scoped, owner, case)
        if request.replacement_order_number == case["order_number"]:
            _fail("exchange_original_cannot_be_replacement")
        source, raw, items = await _source(scoped, owner, request.replacement_order_number)
        if _identity(raw["id"]) == case["order_id"]:
            _fail("exchange_original_cannot_be_replacement")
        if (source.get("g47_salla_snapshot") or {}).get("revision") != request.expected_source_revision:
            _fail("exchange_source_revision_changed")
        if not await _prospective(scoped, owner, source, raw):
            _fail("exchange_prospective_intake_required")
        if await scoped[LINKS].find_one({"user_id": owner, "$or": [
                {"replacement_order_number": request.replacement_order_number},
                {"replacement_order_id": _identity(raw["id"])}]}):
            _fail("exchange_replacement_already_linked")
        await _return_case(scoped, owner, case, request.return_case_id)
        requested = {line.source_line_id: line for line in request.lines}
        if len(requested) != len(request.lines) or set(requested) != set(items):
            _fail("exchange_replacement_lines_mismatch")
        original = {item["id"]: item for item in case["items"]}
        quantities = {key: 0 for key in original}
        lines = []
        for key, declared in requested.items():
            if declared.original_item_id not in original or declared.quantity != items[key]["quantity"]:
                _fail("exchange_replacement_quantity_mismatch")
            quantities[declared.original_item_id] += declared.quantity
            lines.append({**declared.model_dump(), "order_item_id": f"salla:{request.replacement_order_number}:{key}",
                "product_id": items[key]["product_id"], "variant_id": items[key]["variant_id"]})
        if any(quantities[key] != item["quantity"] for key, item in original.items()):
            _fail("exchange_unit_mapping_requires_explicit_split")
        link_id = digest(["inventory_exchange_link_v1", owner, case_id])
        link = {"_id": link_id, "id": link_id, "user_id": owner, "schema_version": SCHEMA,
            "case_id": case_id, "case_revision": revision, "original_order_id": case["order_id"],
            "original_order_number": case["order_number"], "replacement_order_id": _identity(raw["id"]),
            "replacement_order_number": request.replacement_order_number,
            "source_revision": request.expected_source_revision,
            "source_updated_at": _time((source.get("g47_salla_snapshot") or {}).get("source_updated_at")).isoformat(),
            "lines": sorted(lines, key=lambda line: line["source_line_id"]), "return_case_id": request.return_case_id,
            "request_id": request.request_id, "request_hash": request_hash, "linked_by": owner,
            "linked_at": datetime.now(timezone.utc).isoformat(), "effect": "metadata_only"}
        await scoped[LINKS].insert_one(link)
        return {"schema_version": SCHEMA, "linked": True, "duplicate": False, "link": public_link(link)}

    try:
        return await operational_owner(root, owner, bind, profile=PROFILE)
    except HTTPException as exc:
        # All explicit domain rejections precede the sole metadata insert.
        # Recheck this request's durable receipt outside the aborted session.
        receipt = await root[LINKS].with_options(read_concern=ReadConcern("majority")).find_one(
            {"user_id": owner, "request_id": request.request_id}, {"_id": 1})
        if receipt is None and isinstance(exc.detail, dict):
            exc.detail = {**exc.detail, "not_applied": True}
        raise


async def _inbound(db: Any, owner: str, case: dict, link: dict | None) -> dict:
    result = {"state": "no_linked_return_case", "return_case_id": None,
              "inspection_status": None, "restocked_quantity": None}
    if not link or not link.get("return_case_id"):
        return result
    try:
        returned = await _return_case(db, owner, case, link["return_case_id"])
    except HTTPException:
        return {**result, "state": "return_evidence_requires_review", "return_case_id": link["return_case_id"],
                "restocked_quantity": None}
    result.update(return_case_id=returned["id"], inspection_status=returned.get("status"))
    if (returned.get("approval") or {}).get("selected_option") == "keep_replace":
        return {**result, "state": "customer_keeps_item"}
    events = await db["warehouse_location_events"].find({"user_id": owner,
        "event_type": "customer_return_restock", "case_id": returned["id"]}).to_list(501)
    if len(events) > 500:
        _fail("exchange_return_history_limit")
    from customer_return_restock import matches
    amount = 0
    for event in events:
        prefix = "salla:" + case["order_number"] + ":"
        item = str(event.get("order_item_id") or "")
        item = item[len(prefix):] if item.startswith(prefix) else item
        if item not in {line["id"] for line in case["items"]}:
            continue
        holds = await db["mezan_inventory_reservations_v2"].find({"user_id": owner,
            "order_number": case["order_number"], "id": event.get("reservation_id")}).to_list(2)
        index = event.get("allocation_index")
        try:
            proven = len(holds) == 1 and type(index) is int and index >= 0 and matches(event, holds[0], index)
        except (IndexError, KeyError, HTTPException):
            proven = False
        if not proven:
            return {**result, "state": "return_evidence_requires_review", "restocked_quantity": None}
        amount += event["quantity"]
    return {**result, "state": "restocked" if amount else "inspected" if returned.get("inspection") else "awaiting_inspection",
            "restocked_quantity": amount}


async def _outbound(db: Any, owner: str, link: dict | None) -> dict:
    empty = {"state": "not_linked", "order_number": None, "reserved_quantity": 0,
             "issued_quantity": 0, "shortages": [], "exceptions": []}
    if not link:
        return empty
    number = link["replacement_order_number"]
    try:
        source, raw, items = await _source(db, owner, number)
    except HTTPException:
        return {**empty, "state": "awaiting_source_reconciliation", "order_number": number,
                "reserved_quantity": None, "issued_quantity": None,
                "exceptions": [{"code": "exchange_canonical_source_required"}]}
    rows = await db["mezan_inventory_reservations_v2"].find({"user_id": owner, "order_number": number}).to_list(LIMIT + 1)
    units = await db["mezan_component_consumption_units_v1"].find({"user_id": owner, "order_id": number}).to_list(10001)
    if len(rows) > LIMIT or len(units) > 10000:
        _fail("exchange_inventory_scope_limit")
    units = [unit for unit in units if unit.get("resource_demands") or unit.get("bundle_leaves") or unit.get("prebuilt")]
    decision = await db["mezan_fulfillment_decisions_v2"].find_one({"user_id": owner, "order_number": number}) or {}
    summary = decision.get("inventory_commitment_summary") or decision.get("inventory_source_fence") or {}
    watermark = source.get("g47_salla_snapshot") or {}
    source_current = (type(watermark.get("revision")) is int
        and summary.get("source_revision") == watermark["revision"]
        and not watermark.get("requires_authoritative_refresh") and not watermark.get("cancelled")
        and all(row.get("source_revision") == watermark["revision"]
                for row in rows if row.get("status") == "active"))
    reserved = sum(Decimal(str(row.get("reserved_quantity", row.get("quantity", 0) if row.get("status") == "active" else 0))) for row in rows)
    issued = sum(Decimal(str(row.get("issued_quantity", row.get("quantity", 0) if row.get("status") == "consumed" else 0))) for row in rows)
    changed = set(items) != {line["source_line_id"] for line in link["lines"]} or any(
        items.get(line["source_line_id"]) != {key: line[key] for key in ("source_line_id", "quantity", "product_id", "variant_id")}
        for line in link["lines"])
    shortages = summary.get("shortages") or []
    exceptions = summary.get("exceptions") or []
    state = ("source_changed" if changed else "awaiting_source_reconciliation" if not source_current
             else "requires_reconciliation" if shortages or exceptions
             else "issued" if issued and not reserved else "reserved" if reserved else "not_reserved")
    component_reserved = sum(unit.get("state") == "reserved" and bool(unit.get("allocations")) for unit in units)
    component_consumed = sum(unit.get("state") == "consumed" for unit in units)
    if units and source_current and not changed and not shortages and not exceptions:
        state = "components_reserved" if component_reserved else "components_consumed" if component_consumed else state
    return {**empty, "state": state, "order_number": number,
        "reserved_quantity": None if units or not source_current else float(reserved),
        "issued_quantity": None if units or not source_current else float(issued),
        "component_reserved_units": component_reserved, "component_consumed_units": component_consumed,
        "source_revision": (source.get("g47_salla_snapshot") or {}).get("revision"),
        "linked_source_revision": link["source_revision"], "shortages": shortages[:LIMIT], "exceptions": exceptions[:LIMIT]}


class _ReadCollection:
    def __init__(self, collection, session):
        self.collection, self.session = collection, session

    def find(self, *args, **kwargs):
        return self.collection.find(*args, session=self.session, **kwargs)

    async def find_one(self, *args, **kwargs):
        return await self.collection.find_one(*args, session=self.session, **kwargs)


class _ReadDatabase:
    def __init__(self, db, session):
        self.db, self.session = db, session

    def __getitem__(self, name):
        return _ReadCollection(self.db[name], self.session)

    def __getattr__(self, name):
        return self[name]


async def context(db: Any, user: dict, case_id: str, replacement_order_number: str | None = None) -> dict:
    root = root_db(db)
    actor, owner = await actor_scope(root, user)
    case_id = _identity(case_id)
    async with await root.client.start_session() as session:
        async with session.start_transaction(read_concern=ReadConcern("snapshot")):
            reads = _ReadDatabase(root, session)
            case, revision = await _case(reads, owner, case_id)
            link = await reads[LINKS].find_one({"user_id": owner, "case_id": case_id})
            candidate = None
            can_bind = False
            if replacement_order_number:
                number = _identity(replacement_order_number)
                source, raw, items = await _source(reads, owner, number)
                can_bind = await _prospective(reads, owner, source, raw)
                existing_binding = await reads[LINKS].find_one({"user_id": owner, "$or": [
                    {"replacement_order_number": number}, {"replacement_order_id": _identity(raw["id"])}]})
                can_bind = can_bind and existing_binding is None
                candidate = {"order_number": number,
                    "source_revision": (source.get("g47_salla_snapshot") or {}).get("revision"),
                    "items": [{**item, "matching_original_item_ids": [row["id"] for row in case["items"]]}
                              for item in items.values()]}
            result = {"schema_version": SCHEMA, "read_only": True, "enabled": enabled(),
                "session_scope": digest([owner, actor["id"]]), "capabilities": {"view": True, "bind": can_bind and link is None},
                "case_revision": revision, "case": {"case_id": case["id"], "original_order_number": case["order_number"],
                    "items": [{"original_item_id": item["id"], "quantity": item["quantity"], "product_id": item["product_id"]}
                              for item in case["items"]]}, "candidate": candidate,
                "mapping_limits": {"one_original_item_per_source_line": True,
                    "requires_equal_case_units": True, "supports_many_to_many": False},
                "link": public_link(link) if link else None,
                "inbound": await _inbound(reads, owner, case, link), "outbound": await _outbound(reads, owner, link)}
    fresh, fresh_owner = await actor_scope(root, user)
    if fresh_owner != owner or fresh["id"] != actor["id"]:
        _fail("exchange_session_changed", 403)
    return result
