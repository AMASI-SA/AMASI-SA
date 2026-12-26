"""Bounded native historical cost proof, without refresh/posting capabilities.

Inputs are server-loaded owner orders, never MCP-supplied financial facts.
The existing statement and sealed-journal reducers remain the authorities.
Large indivisible legacy packets return a gap rather than raising read limits.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import re
import time

from bson import BSON
from fastapi import HTTPException
from pymongo.errors import PyMongoError

from operational_balance_store import STATES
from operational_balance_archive import AUDIT_PAGES, SNAPSHOT, ISSUES, ArchiveError
from operational_state_pages import PAGED
from operational_order_charge_export import MODELS as CHARGE_MODELS, PAGES as CHARGE_PAGES, MAX_PAGE_BYTES as CHARGE_PAGE_BYTES
from operational_finance_read_model import COLLECTION as FINANCE_MODELS, SCHEMA as FINANCE_SCHEMA

SHIPPING_EVENTS = "mz2_shipping_native_events_v2"
SHIPPING_EVIDENCE = "mz2_courier_delivery_evidence_v1"
LEGACY_SHIPPING_EVENTS = "mz2_shipping_accounting_events"
SETTLEMENT_FILES = "settlement_files"
SETTLEMENT_ENTRIES = "settlement_entries"
MAX_ORDERS = 100
MAX_BYTES = 4 * 1024 * 1024
MAX_STATE_BYTES = 2 * 1024 * 1024
MAX_ROWS = 4000
MAX_READS = 160
MAX_SECONDS = 8
HEADER = {"_id": 1, "owner_id": 1, "revision": 1, "status": 1, "started_at": 1, "engine.as_of": 1}
STATE_PATHS = ("engine.facts", "engine.obligations", "engine.provider_fee_inputs", "engine.order_versions",
               "engine.issues", "provider_statement_reconciliation", "movements", "customer_returns")
# Physical V2 journal access is performed exclusively by accounting_ledger_v2
# through the read-only adapter below, retaining its original hash/audit checks.
from accounting_ledger_v2 import GROUPS_COLLECTION, GENERAL_LEDGER_COLLECTION, AUDIT_COLLECTION, AccountingLedgerV2Error
COLLECTIONS = frozenset({STATES, AUDIT_PAGES, SHIPPING_EVENTS, SHIPPING_EVIDENCE, LEGACY_SHIPPING_EVENTS, SETTLEMENT_FILES, SETTLEMENT_ENTRIES,
                         GROUPS_COLLECTION, GENERAL_LEDGER_COLLECTION, AUDIT_COLLECTION, CHARGE_MODELS, CHARGE_PAGES, FINANCE_MODELS})
OWNER_COLLECTIONS = frozenset({STATES, AUDIT_PAGES, CHARGE_MODELS, CHARGE_PAGES, FINANCE_MODELS})
OWNER_SINGLETONS = frozenset({STATES, CHARGE_MODELS, FINANCE_MODELS})
EVENT_PROJECTION = {"_id": 1, "user_id": 1, "kind": 1, "party_type": 1, "party_id": 1,
                    "order_number": 1, "evidence_id": 1, "rate": 1, "costs": 1,
                    "txn_group_id": 1, "created_at": 1}
LEGACY_PROJECTION = {"_id": 1, "user_id": 1, "kind": 1, "status": 1, "facts.order_number": 1, "txn_group_id": 1}
IMPORT_AMOUNTS = ("actual_gross_amount", "actual_payment_fee", "actual_payment_vat", "actual_net_amount",
                  "actual_refund_amount", "actual_partial_refund_amount", "actual_canceled_amount")
IMPORT_ORDER_FIELDS = (*IMPORT_AMOUNTS, "actual_payment_method", "last_settlement_file_id", "last_settlement_applied_at",
                       "settlement_source", "settlement_reference", "settlement_date", "payment_fee_status")
FILE_PROJECTION = {"_id": 0, "id": 1, "user_id": 1, "provider": 1, "file_hash": 1, "uploaded_at": 1, "header.currency": 1, "rows": 1}
ENTRY_FIELDS = ("id", "user_id", "file_id", "provider", "order_number", "currency", "event_type", "matched", "settlement_reference",
                "settlement_date", "provider_order_id", "transaction_id", "actual_payment_method", *IMPORT_AMOUNTS)
ENTRY_PROJECTION = {"_id": 0, **dict.fromkeys(ENTRY_FIELDS, 1)}


class EvidenceGap(ValueError):
    pass


def _fail(code):
    raise EvidenceGap(code)


def _text(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    value = str(value)
    return value if value and value == value.strip() and len(value) <= 180 and not any(ord(c) < 32 for c in value) else None


def _instant(value):
    if isinstance(value, datetime):
        # Native BSON datetimes are UTC even with Motor's default tz_aware=False.
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    from operational_payment_evidence import _instant as native_instant
    try:
        return native_instant(value)
    except (ValueError, TypeError):
        return None


def _money(value, *, signed=False):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and result == result.quantize(Decimal(".01")) and (signed or result >= 0) else None
    except (ValueError, TypeError, InvalidOperation):
        return None


def _amount(value):
    return format(value, ".2f") if value is not None else None


def _binding(row, owner):
    if not isinstance(row, dict) or row.get("_id", owner) != owner or row.get("owner_id", owner) != owner:
        return None
    version = row.get("revision")
    as_of = (row.get("engine") or {}).get("as_of", row.get("as_of"))
    start, finish = _instant(row.get("started_at")), _instant(as_of)
    if type(version) is not int or version < 0 or row.get("status") != "active" or not start or not finish:
        return None
    return {"owner_id": owner, "revision": version, "status": "active", "started_at": start.isoformat(), "as_of": finish.isoformat()}


def _raw(order):
    return (order.get("raw_by_source") or {}).get("salla_direct") or {}


def _order_version(order):
    candidates = {_instant(value) for value in (_raw(order).get("updated_at"), _raw(order).get("date_updated"),
        (order.get("g47_salla_snapshot") or {}).get("source_updated_at")) if value is not None}
    candidates.discard(None)
    if candidates:
        return next(iter(candidates)) if len(candidates) == 1 else None
    return _instant(order.get("source_updated_at") or order.get("updated_at"))


def _order_created(order):
    return _instant(order.get("created_at_utc") or order.get("order_created_at") or order.get("source_created_at")
                    or _raw(order).get("date") or _raw(order).get("created_at"))


def _identity(order):
    return _text(order.get("salla_order_id") or _raw(order).get("id") or order.get("order_id"))


def _unknown(code):
    return {"amount_sar": None, "known_subtotal_sar": None, "complete": False, "source": None, "gaps": [code]}


class _Budget:
    def __init__(self, db, owner, session, deadline, shared_budget=None):
        self.db, self.owner, self.session = db, owner, session
        self.deadline = min(deadline, time.monotonic() + MAX_SECONDS)
        self.bytes = self.rows = self.reads = 0
        self.journal_groups, self.journal_entries = {}, {}
        self.charge_manifest = None
        self.shared_budget, self.parent_error = shared_budget, None
        if shared_budget is not None:
            if not all(callable(getattr(shared_budget, name, None)) for name in ("consume", "remaining_ms", "check_capacity")):
                raise TypeError("native_cost_shared_budget_protocol_required")
            if getattr(shared_budget, "owner", owner) != owner:
                raise HTTPException(403, {"code": "finance_mcp_decision_tenant_query_denied"})

    def parent_call(self, method, *args):
        if self.shared_budget is None:
            return None
        try:
            return getattr(self.shared_budget, method)(*args)
        except HTTPException as error:
            # Native reader adapters may qualify their own HTTP failures as
            # unavailable evidence. The parent's denial must escape intact.
            self.parent_error = error
            raise

    def ms(self):
        parent_ms = self.parent_call("remaining_ms")
        left = self.deadline - time.monotonic()
        if left <= 0:
            _fail("native_cost_read_timeout")
        return max(1, min(1500, int(left * 1000), parent_ms if parent_ms is not None else 1500))

    def check_capacity(self, projected_bytes, projected_rows):
        # A size probe is not a bill. Only the metadata/payload actually
        # transferred is charged by consume, including external rechecks.
        self.parent_call("check_capacity", projected_bytes, projected_rows)
        if self.rows + projected_rows > MAX_ROWS or self.bytes + projected_bytes > MAX_BYTES:
            _fail("native_cost_source_capacity")

    def consume(self, collection, rows):
        self.rows += len(rows)
        self.bytes += sum(len(BSON.encode(row)) for row in rows)
        self.parent_call("consume", collection, rows)
        if self.rows > MAX_ROWS or self.bytes > MAX_BYTES:
            _fail("native_cost_source_capacity")

    def guard(self, collection, query):
        if collection not in COLLECTIONS or not isinstance(query, dict):
            _fail("native_cost_collection_denied")
        key = "owner_id" if collection in OWNER_COLLECTIONS else "user_id"
        if query.get(key) != self.owner or collection in OWNER_SINGLETONS and query.get("_id") != self.owner:
            _fail("native_cost_tenant_scope_denied")
        self.reads += 1
        if self.reads > MAX_READS:
            _fail("native_cost_read_capacity")

    async def aggregate(self, collection, query, stages, *, session=True):
        self.guard(collection, query)
        self.check_capacity(0, 1)
        cursor = self.db[collection].aggregate([{"$match": query}, *stages],
            session=self.session if session else None, maxTimeMS=self.ms(), allowDiskUse=False)
        try:
            rows = await cursor.to_list(MAX_ROWS + 1)
            self.consume(collection, rows)
            return rows
        finally:
            await cursor.close()

    async def rows_for(self, collection, query, projection=None, *, limit=2, sort=None, preflight=True, session=True):
        # Check exact matched cardinality/bytes before transferring payload.
        # This also bounds the native core's otherwise complete journal reads.
        if collection in {CHARGE_MODELS, FINANCE_MODELS}:
            preflight = True
        if preflight:
            stages = [{"$limit": min(limit + 1, MAX_ROWS + 1)}]
            if projection is not None:
                stages.append({"$project": projection})
            group = {"_id": None, "count": {"$sum": 1}, "bytes": {"$sum": {"$bsonSize": "$$ROOT"}}}
            if collection == CHARGE_PAGES:
                group["largest"] = {"$max": {"$bsonSize": "$$ROOT"}}
            stages.append({"$group": group})
            stats = await self.aggregate(collection, query, stages, session=session)
            if stats:
                self.check_capacity(stats[0]["bytes"], stats[0]["count"])
                if stats[0]["count"] > limit:
                    _fail("native_cost_source_capacity")
                if collection == CHARGE_PAGES and stats[0]["largest"] > CHARGE_PAGE_BYTES:
                    _fail("native_charge_export_page_invalid")
        self.guard(collection, query)
        self.check_capacity(0, 1)
        cursor = self.db[collection].find(query, projection, session=self.session if session else None).max_time_ms(self.ms()).limit(limit + 1)
        if sort:
            cursor = cursor.sort(*sort)
        try:
            rows = await cursor.to_list(limit + 1)
            self.consume(collection, rows)
            if len(rows) > limit:
                _fail("native_cost_source_capacity")
            return rows
        finally:
            await cursor.close()

    async def one(self, collection, query, projection=None, **kwargs):
        rows = await self.rows_for(collection, query, projection, limit=1, **kwargs)
        row = rows[0] if rows else None
        if collection == CHARGE_MODELS and kwargs.get("session", True) and self.charge_manifest is None:
            self.charge_manifest = deepcopy(row)
        return row


class _NativeCursor:
    def __init__(self, budget, collection, query, projection):
        self.budget, self.collection, self.query, self.projection = budget, collection, query, projection
        self.order = None

    def sort(self, *args):
        self.order = args
        return self

    async def to_list(self, length):
        rows = await self.budget.rows_for(self.collection, self.query, self.projection, limit=length, sort=self.order)
        if self.collection == GENERAL_LEDGER_COLLECTION and self.query.get("txn_group_id"):
            self.budget.journal_entries[self.query["txn_group_id"]] = rows
        return rows


class _NativeCollection:
    def __init__(self, budget, name):
        self.budget, self.name = budget, name

    async def find_one(self, query, projection=None, **kwargs):
        row = await self.budget.one(self.name, query, projection)
        if self.name == GROUPS_COLLECTION and query.get("txn_group_id") and row:
            self.budget.journal_groups[query["txn_group_id"]] = row
        return row

    def find(self, query, projection=None, **kwargs):
        return _NativeCursor(self.budget, self.name, query, projection)


class _NativeDB:
    """Only native decoders/core readers use this capability; no write methods."""
    def __init__(self, budget):
        self.budget = budget

    def __getitem__(self, name):
        if name not in COLLECTIONS:
            _fail("native_cost_collection_denied")
        return _NativeCollection(self.budget, name)


async def _state(budget, header):
    from operational_state_pages import metadata, hydrate
    from operational_balance_archive import unpack_financial_snapshot, unpack_issues
    from operational_financial_activity_runtime import prepare_in_thread
    paths = (*STATE_PATHS, PAGED, SNAPSHOT, ISSUES)
    query = {"_id": budget.owner, "owner_id": budget.owner, "revision": header["revision"]}
    probe = await budget.aggregate(STATES, query, [{"$project": {"_id": 0,
        "sizes": {str(i): {"$bsonSize": {"value": {"$ifNull": ["$" + path, None]}}} for i, path in enumerate(paths)},
        "snapshot_size": "$" + SNAPSHOT + ".size", "issues_size": "$" + ISSUES + ".size"}}])
    if len(probe) != 1:
        _fail("native_state_revision_changed")
    sizes = probe[0]["sizes"]
    if sizes[str(paths.index(PAGED))] > 32768:
        _fail("native_state_manifest_capacity")
    decoded_bytes = sum(sizes.values())
    if decoded_bytes > MAX_STATE_BYTES:
        _fail("native_state_selected_roots_capacity")
    for key in ("snapshot_size", "issues_size"):
        size = probe[0].get(key)
        if size is not None and (type(size) is not int or not 0 < size <= MAX_STATE_BYTES):
            _fail("native_state_packet_capacity")
        if size is not None:
            decoded_bytes += size
    if decoded_bytes > MAX_STATE_BYTES:
        _fail("native_state_packet_capacity")
    stored = await budget.one(STATES, query, {**HEADER, **{path: 1 for path in paths}})
    if _binding(stored, budget.owner) != header:
        _fail("native_state_revision_changed")
    if PAGED in stored:
        manifest = metadata(budget.owner, stored)["fields"]
        wanted = set(STATE_PATHS) | {ISSUES}
        refs = [ref for path, ref in manifest.items() if path in wanted]
        if sum(ref["size"] for ref in refs) + decoded_bytes > MAX_STATE_BYTES or sum(ref["leaves"] for ref in refs) > 64:
            _fail("native_state_selected_pages_capacity")
        stored = await hydrate(_NativeDB(budget), budget.owner, stored, selected=wanted, require_markers=wanted)
    def decode():
        value = unpack_issues(unpack_financial_snapshot(stored, selected={path[7:] for path in STATE_PATHS if path.startswith("engine.")}))
        for path in STATE_PATHS:
            part = _path(value, path)
            expected = list if path in {"engine.issues", "movements", "customer_returns"} else dict
            if part is not None and not isinstance(part, expected):
                _fail("native_state_shape_invalid")
        if sum(len(part) for path in STATE_PATHS if isinstance((part := _path(value, path)), (dict, list))) > MAX_ROWS:
            _fail("native_state_entry_capacity")
        return value
    return await prepare_in_thread(decode)


def _path(value, path):
    for key in path.split("."):
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _version_gap(state, order, oid):
    known = (state.get("engine") or {}).get("order_versions", {}).get(oid)
    native_order = ((state.get("engine") or {}).get("provider_fee_inputs") or {}).get("orders", {}).get(oid) or {}
    known = known or native_order.get("updated_at")
    current = _order_version(order)
    if not current or not _instant(known):
        return "native_order_version_unproven"
    return "native_order_version_changed" if current != _instant(known) else None


def _frozen_shipping(state, order, oid):
    engine = state.get("engine") or {}
    facts, obligations = engine.get("facts") or {}, engine.get("obligations") or {}
    frozen, event = facts.get("shipping:" + oid), facts.get("delivery_event:" + oid)
    if not isinstance(frozen, dict) or not isinstance(event, dict):
        return _unknown("historical_shipping_actual_unavailable")
    if (event.get("schema") != "operational_delivery_event_v1" or str(event.get("order_id")) != oid
            or not _order_created(order) or event.get("order_number") != order["order_number"]
            or _instant(event.get("order_created_at")) != _order_created(order)
            or event.get("party_id") != frozen.get("id") or event.get("party_type") != frozen.get("party_type")
            or not _instant(event.get("delivered_at")) or _instant(event.get("delivered_at")) != _instant(frozen.get("delivered_at"))):
        return _unknown("native_shipping_delivery_binding_incomplete")
    if any(str(issue.get("order_id") or issue.get("source_id") or "") in {oid, "shipping:" + oid}
           for issue in engine.get("issues") or [] if isinstance(issue, dict)):
        return _unknown("native_shipping_source_review_required")
    key = "shipping:" + oid
    component_mode = frozen.get("component_mode")
    keys = [key] if component_mode is False else [key + ":" + name for name in ("base_shipping", "cod_fixed_commission", "cod_commission")]
    parts = []
    for identity in keys:
        proof = (facts.get("shipping_fee:" + oid) or frozen) if identity == key else facts.get(identity)
        claim = obligations.get(identity)
        if not isinstance(proof, dict) or not isinstance(claim, dict):
            continue
        value = _money(proof.get("cost"))
        currency = proof.get("currency") or frozen.get("fee_currency")
        if (value is None or currency != "SAR" or claim.get("currency") != "SAR" or claim.get("kind") != "shipping"
                or claim.get("direction") != "payable" or claim.get("party_id") != frozen.get("id")
                or claim.get("party_type") != frozen.get("party_type") or _money(claim.get("confirmed")) != value
                or _money(claim.get("expected")) != 0 or claim.get("incomplete")):
            return _unknown("native_shipping_confirmed_fee_mismatch")
        parts.append({"source_key": identity, "amount_sar": _amount(value)})
    subtotal = sum((_money(part["amount_sar"]) for part in parts), Decimal(0)) if parts else None
    # Native reconciliation can attach an explicit actual fee to a delivery
    # whose original price was unknown. That is distinct from a missing fee.
    aggregate_agrees = (frozen.get("cost") is None and isinstance(facts.get("shipping_fee:" + oid), dict)
                        or _money(frozen.get("cost")) == subtotal)
    complete = component_mode is False and len(parts) == 1 and aggregate_agrees
    return {"amount_sar": _amount(subtotal) if complete else None, "known_subtotal_sar": _amount(subtotal),
        "complete": complete, "source": "operational_balance_engine:frozen_confirmed_shipping",
        "expense_net_sar": None, "input_vat_sar": None, "gross_payable_sar": _amount(subtotal) if complete else None,
        "vat_treatment": "native_recorded_aggregate_fee_no_separate_input_vat_assertion",
        "parts": parts, "gaps": [] if complete else ["native_shipping_component_set_not_certified"]}


async def _sealed_shipping(budget, order, rows):
    from accounting_shipping_native_contract import digest, quote, subaccounts, SOURCE
    from accounting_ledger_v2 import read_verified_journal_metadata_v2
    if not rows:
        return None
    if len(rows) != 1:
        return _unknown("native_shipping_event_identity_ambiguous")
    event = rows[0]
    proof = await budget.one(SHIPPING_EVIDENCE, {"_id": event.get("evidence_id"), "user_id": budget.owner})
    if (not proof or proof.get("status") != "sealed"
            or proof.get("seal") != digest({key: value for key, value in proof.items() if key not in {"_id", "seal"}})
            or event.get("_id") != digest([budget.owner, "fee", event.get("evidence_id")])
            or proof.get("order_id") != _identity(order) or proof.get("order_number") != order["order_number"]
            or proof.get("party_id") != event.get("party_id") or proof.get("party_type") != event.get("party_type")
            or proof.get("currency") != "SAR" or proof.get("delivery_status") != "delivered"
            or _instant(proof.get("source_revision")) != _order_version(order) or not _order_version(order)
            or not _order_created(order) or _instant(proof.get("order_created_at")) != _order_created(order)):
        return _unknown("native_shipping_sealed_source_binding_invalid")
    from order_currency import order_total_sar
    if _money(proof.get("sale_total")) != _money(order_total_sar(order)):
        return _unknown("native_shipping_order_amount_changed")
    costs, rate = event.get("costs") or {}, event.get("rate") or {}
    if not isinstance(costs, dict) or not isinstance(rate, dict):
        return _unknown("native_shipping_tax_components_invalid")
    expense, vat, gross = (_money(costs.get(key)) for key in ("expense", "input_vat", "gross"))
    if None in (expense, vat, gross) or expense + vat != gross:
        return _unknown("native_shipping_tax_components_invalid")
    if not event.get("txn_group_id"):
        return _unknown("native_zero_shipping_contract_journal_proof_unavailable")
    metadata = await read_verified_journal_metadata_v2(_NativeDB(budget), user_id=budget.owner,
        txn_group_id=event["txn_group_id"], mongo_session=budget.session, require_unreversed=True)
    group = budget.journal_groups.get(event["txn_group_id"]) or {}
    if (group.get("source") != SOURCE or group.get("txn_type") != "shipping_fee_accrual"
            or _instant(group.get("effective_at")) != _instant(proof.get("delivery_event_at"))):
        return _unknown("native_shipping_journal_scope_invalid")
    expected = {key: event.get(key) for key in ("party_type", "party_id", "order_number", "evidence_id", "rate", "costs")}
    if any(metadata.get(key) != value for key, value in expected.items()):
        return _unknown("native_shipping_journal_metadata_changed")
    if rate.get("kind") != "rich" and quote(rate, _money(proof.get("cod_amount"))) != costs:
        return _unknown("native_shipping_retained_rate_mismatch")
    legs = budget.journal_entries.get(event["txn_group_id"]) or []
    if rate.get("kind") == "rich":
        mapping = (("shipping_net", "expense", "shipping"), ("shipping_vat", "tax", "input_vat"),
                   ("cod_commission", "expense", "courier_cod_commission"), ("cod_commission_vat", "tax", "input_vat"))
    else:
        mapping = (("expense", "expense", "shipping" if event["party_type"] == "courier" else "store_delivery"),
                   ("input_vat", "tax", "input_vat"))
    expected_legs = []
    expense_sum = vat_sum = Decimal(0)
    for name, kind, identity in mapping:
        value = _money(costs.get(name))
        if value is None:
            return _unknown("native_shipping_tax_components_invalid")
        if value:
            expected_legs.append((kind, identity, "", "debit", _amount(value), name))
        if kind == "expense": expense_sum += value
        else: vat_sum += value
    if expense_sum != expense or vat_sum != vat:
        return _unknown("native_shipping_tax_components_invalid")
    expected_legs.append((event["party_type"], event["party_id"], subaccounts(event["party_type"])[1], "credit", _amount(gross), "payable"))
    actual_legs = [(leg.get("entity_type"), leg.get("entity_id"), leg.get("sub_account") or "", leg.get("side"),
                    _amount(_money(leg.get("amount"))), leg.get("leg_key")) for leg in legs]
    if sorted(actual_legs) != sorted(expected_legs) or any(leg.get("entry_type") != "shipping_fee_accrual" for leg in legs):
        return _unknown("native_shipping_journal_legs_mismatch")
    return {"amount_sar": _amount(expense), "known_subtotal_sar": _amount(expense), "complete": True,
        "expense_net_sar": _amount(expense), "input_vat_sar": _amount(vat), "gross_payable_sar": _amount(gross),
        "vat_treatment": rate.get("vat_treatment") or "native_sealed_separate_input_vat",
        "source": "accounting_shipping_native:verified_unreversed_journal", "event_id": event["_id"],
        "evidence_id": event["evidence_id"], "txn_group_id": event["txn_group_id"], "gaps": []}


def _payment(order, row, state, oid, *, owner, as_of):
    if not row:
        return _unknown("native_accepted_payment_fee_unavailable")
    if row.get("available") is not True:
        return _unknown(row.get("reason_code") or "native_accepted_payment_fee_incomplete")
    from dashboard_payment_fees import _override
    from order_currency import order_amount_to_sar
    from operational_statement_payment import BASIS
    # Native dashboard statement rows may prove only part of the order's
    # payment. That narrower actual fee is not a complete full-order charge.
    if row.get("recognition_basis") == BASIS and row.get("payment_coverage_complete") is not True:
        return _unknown("provider_statement_fee_coverage_incomplete")
    native_order = ((state.get("engine") or {}).get("provider_fee_inputs") or {}).get("orders", {}).get(oid) or {}
    if (row.get("order_id") != oid or native_order.get("order_number") != order["order_number"]
            or not _order_created(order) or _instant(native_order.get("created_at")) != _order_created(order)):
        return _unknown("native_payment_order_identity_changed")
    current_refunds = [_money(order.get(key)) for key in ("actual_refund_amount", "actual_partial_refund_amount")]
    if all(value is not None for value in current_refunds):
        source_refunds = _money(order_amount_to_sar(row.get("refunded_amount"), order))
        if source_refunds != sum(current_refunds, Decimal(0)):
            return _unknown("native_payment_refund_coverage_changed")
    if (_money(order.get("pending_refund_amount")) or 0) > 0:
        return _unknown("native_payment_pending_refund_coverage_unproven")
    # Preserve the native current-order capture/refund/statement binding checks
    # and its own foreign-currency conversion. No policy estimate is supplied.
    result = _override(order, {"owner_id": owner, "as_of": as_of,
        "operational_statement_fees": {order["order_number"]: row}})
    if not result or result[2] != "actual_statement":
        return _unknown("native_payment_actual_statement_required")
    net, vat = _money(result[0], signed=True), _money(result[1], signed=True)
    if net is None or vat is None:
        return _unknown("native_payment_fee_vat_unverified")
    return {"amount_sar": _amount(net + vat), "known_subtotal_sar": _amount(net + vat),
        "fee_net_sar": _amount(net), "fee_vat_sar": _amount(vat), "complete": True,
        "source": "dashboard_operational_statement_fees:accepted_actual_events",
        "vat_treatment": "native_actual_statement_net_plus_explicit_vat",
        "source_event_keys": row.get("source_event_keys") or [], "gaps": []}


def _imported_payment(order, files, entries):
    """Verify the existing importer's exact file-bound actuals, not an estimate.

    The Salla parser historically synthesizes zero VAT when its input column
    is missing. Such zeros remain unqualified here; native accepted-event
    proofs above can establish explicit zero independently.
    """
    from settlements_import.service import _consolidate_rows
    from dashboard_payment_fees import _provider, _method
    from order_currency import order_total_sar
    file_id, provider = order.get("last_settlement_file_id"), order.get("settlement_source")
    if order.get("payment_fee_status") != "actual" or not _text(file_id):
        return None
    docs = [row for row in files if row.get("id") == file_id]
    trace = [row for row in entries if row.get("file_id") == file_id and row.get("order_number") == order["order_number"]
             and row.get("event_type") not in {"salla_purchase", "settlement_fee"}]
    if len(docs) != 1 or not trace:
        return _unknown("native_imported_settlement_trace_missing_or_ambiguous")
    doc = docs[0]
    if (provider not in {"salla", "tabby", "tamara", "emkan"} or doc.get("provider") != provider
            or _provider(_method(order)) != provider or not re.fullmatch(r"[0-9a-f]{64}", str(doc.get("file_hash") or ""))
            or (doc.get("header") or {}).get("currency") != "SAR"
            or not _text(order.get("original_currency") or order.get("currency"))
            or type(doc.get("rows")) is not int or len(trace) > doc["rows"]
            or any(row.get("provider") != provider or row.get("currency", "SAR") != "SAR" or row.get("matched") is not True for row in trace)):
        return _unknown("native_imported_settlement_source_or_currency_mismatch")
    applied, uploaded = _instant(order.get("last_settlement_applied_at")), _instant(doc.get("uploaded_at"))
    if not applied or not uploaded or applied > uploaded or uploaded > datetime.now(timezone.utc):
        return _unknown("native_imported_settlement_application_binding_unproven")
    identities, row_ids = set(), set()
    for row in trace:
        row_id = _text(row.get("id"))
        if not row_id or row_id in row_ids or any(_money(row.get(key), signed=True) is None for key in IMPORT_AMOUNTS[:6]):
            return _unknown("native_imported_settlement_amounts_or_identity_incomplete")
        row_ids.add(row_id)
        identity = tuple((_amount(_money(row.get(key), signed=True)) if key in IMPORT_AMOUNTS else
                          str(row.get(key) if row.get(key) is not None else "")) for key in ENTRY_FIELDS
                         if key not in {"id", "user_id", "file_id", "actual_payment_method", "matched"})
        if identity in identities:
            return _unknown("native_imported_settlement_economic_identity_ambiguous")
        identities.add(identity)
        vat = _money(row["actual_payment_vat"], signed=True)
        if vat == 0:
            return _unknown("native_imported_zero_vat_column_provenance_unavailable")
    consolidated = _consolidate_rows(trace)
    actual = consolidated["actual_fields"]
    if (_money(actual["actual_gross_amount"]) - _money(actual["actual_refund_amount"]) - _money(actual["actual_partial_refund_amount"])
            - _money(actual["actual_payment_fee"], signed=True) - _money(actual["actual_payment_vat"], signed=True)
            != _money(actual["actual_net_amount"], signed=True)):
        return _unknown("native_imported_settlement_gross_net_not_reconciled")
    if (any(_money(order.get(key), signed=True) is None or _money(order[key], signed=True) != _money(actual.get(key), signed=True)
            for key in IMPORT_AMOUNTS)
            or _money(order_total_sar(order)) != _money(actual["actual_gross_amount"])
            or order.get("settlement_reference") != consolidated["settlement_reference"]
            or order.get("settlement_date") != consolidated["settlement_date"]):
        return _unknown("native_imported_settlement_current_order_mismatch")
    if (_money(order.get("pending_refund_amount")) or 0) > 0 or _money(actual["actual_canceled_amount"]) != 0:
        return _unknown("native_imported_settlement_refund_or_cancel_review_required")
    net, vat = _money(actual["actual_payment_fee"], signed=True), _money(actual["actual_payment_vat"], signed=True)
    return {"amount_sar": _amount(net + vat), "known_subtotal_sar": _amount(net + vat),
        "fee_net_sar": _amount(net), "fee_vat_sar": _amount(vat), "complete": True,
        "source": "settlements_import:consolidated_exact_current_file_rows", "file_id": file_id,
        "source_entry_ids": sorted(row_ids), "vat_treatment": "native_imported_positive_explicit_vat_reconciled_to_gross_net",
        "currency_basis": "native_sar_file_header_and_canonical_current_order_total_sar",
        "proof_scope": "last_native_import_file_matching_current_actual_fields;not_full_payment_timeline", "gaps": []}


def _cache_release_matches(budget, release):
    return budget.shared_budget is None or getattr(budget.shared_budget, "release", None) == release


async def _cached_order_states(budget, orders, header, release):
    from operational_order_charge_export import read_selected, mini_state, ExportUnavailable
    if not _cache_release_matches(budget, release):
        return {}, None, "native_charge_export_verified_source_required"
    try:
        cached = await read_selected(budget, budget.owner, list(dict.fromkeys(_identity(order) for order in orders.values())),
            source=header, release=release)
    except ExportUnavailable as error:
        return {}, None, str(error)
    states = {}
    for key, order in orders.items():
        payload = cached["rows"].get(_identity(order))
        if (isinstance(payload, dict) and not payload.get("unavailable")
                and payload.get("order_id") == _identity(order) and payload.get("order_number") == order["order_number"]):
            states[key] = (mini_state(payload, budget.owner, header), payload.get("payment_entry"))
    return states, cached, "native_charge_export_selected_rows_unavailable" if len(states) < len(orders) else None


async def _recheck_cached_generation(budget, header, cached, release):
    """A caller snapshot must not retain a superseded native export lease."""
    from operational_order_charge_export import MODEL_FIELDS, FINANCE_FIELDS, SCHEMA
    manifest = await budget.one(CHARGE_MODELS, {"_id": budget.owner, "owner_id": budget.owner}, MODEL_FIELDS, session=False)
    ready = await budget.one(FINANCE_MODELS, {"_id": budget.owner, "owner_id": budget.owner}, FINANCE_FIELDS, session=False)
    if (not _cache_release_matches(budget, release) or not manifest or manifest != budget.charge_manifest or manifest.get("schema") != SCHEMA
            or manifest.get("generation") != cached["generation"] or _binding(manifest.get("source"), budget.owner) != header
            or manifest.get("producer_release_id") != release.get("release_id")
            or manifest.get("producer_source_sha") != release.get("source_git_sha")):
        _fail("native_charge_export_not_current")
    if (not ready or ready.get("schema") != FINANCE_SCHEMA or type(ready.get("ready_revision")) is not int
            or ready["ready_revision"] != header["revision"] or ready.get("native_report_generation") != cached["generation"]
            or ready.get("producer_release_id") != release.get("release_id")
            or ready.get("producer_source_sha") != release.get("source_git_sha")
            or ready.get("native_export_basis") != "completed_canonical_native_report"):
        _fail("native_charge_export_native_report_not_current")


async def load_native_order_cost_evidence(db, owner, orders, *, session, expected_state, deadline, shared_budget=None, release=None):
    """Return internal order-keyed cost proof; this grants no execution authority.

    expected_state is the native header (or its flat revision/status/started_at/
    as_of export) for the authenticated owner. None requests a bounded header
    read. The caller must still perform its normal auth/release checks.
    An optional shared_budget supplies consume(collection, rows), remaining_ms()
    and non-billing check_capacity(projected_bytes, projected_rows). Parent
    denials propagate unchanged; this reader never resets its request counters.
    A verified caller release enables the selected native charge export before
    any large-state read. No release preserves the original native-only path.
    """
    from mezan_attribution_order_ledger import _order_key
    if not isinstance(owner, str) or not _text(owner) or not isinstance(orders, (list, tuple)) or len(orders) > MAX_ORDERS:
        raise ValueError("native_order_cost_scope_invalid")
    selected = {}
    for order in orders:
        if not isinstance(order, dict) or order.get("user_id") != owner or not _text(order.get("order_number")) or not _identity(order):
            raise ValueError("native_order_cost_identity_invalid")
        key = _order_key(order)
        if not key or key in selected or any(row["order_number"] == order["order_number"] for row in selected.values()):
            raise ValueError("native_order_cost_identity_ambiguous")
        selected[key] = order
    budget = _Budget(db, owner, session, deadline, shared_budget=shared_budget)
    result = {"orders": {}, "read_only": True, "complete": False, "source_revision": None, "gaps": [],
              "source_scope": "native_historical_shipping_and_actual_payment_only;no_other_direct_or_shared_expense_certification"}
    for key, order in selected.items():
        legacy = any(isinstance(order.get(field), dict) and (order[field].get("known") is True or order[field].get("profit_accounting_known") is True)
                     for field in ("mezan_profit", "profit_facts", "profit"))
        result["orders"][key] = {"shipping": _unknown("historical_shipping_actual_unavailable"),
            "payment": _unknown("native_accepted_payment_fee_unavailable"), "complete": False, "gaps": [],
            "legacy_fallback": {"present": legacy, "qualification": "legacy_order_fact_not_owner_order_revision_certified", "certified": False, "used": False}}
    if not selected:
        result["gaps"] = ["native_order_cohort_empty"]
    else:
        try:
            async with asyncio.timeout(max(0.001, budget.deadline - time.monotonic())):
                header_row = await budget.one(STATES, {"_id": owner, "owner_id": owner}, HEADER, preflight=False)
                header = _binding(header_row, owner)
                if header is None:
                    _fail("native_state_header_unavailable")
                expected = _binding(expected_state, owner) if expected_state is not None else header
                if expected != header:
                    _fail("native_state_revision_changed")
                result["source_revision"] = header
                pinned_release = dict(release) if isinstance(release, dict) else release
                cached_states, cached = {}, None
                if release is not None:
                    cached_states, cached, cache_gap = await _cached_order_states(budget, selected, header, pinned_release)
                    if cache_gap:
                        result["gaps"].append(cache_gap)
                state, state_gap = None, None
                if len(cached_states) < len(selected):
                    try:
                        state = await _state(budget, header)
                    except (EvidenceGap, ArchiveError) as error:
                        state_gap = str(error) if isinstance(error, EvidenceGap) else "native_state_integrity_unavailable"
                        result["gaps"].append(state_gap)
                numbers = [row["order_number"] for row in selected.values()]
                events = await budget.rows_for(SHIPPING_EVENTS, {"user_id": owner, "kind": "fee", "order_number": {"$in": numbers}}, EVENT_PROJECTION, limit=MAX_ORDERS * 2)
                legacy_events = await budget.rows_for(LEGACY_SHIPPING_EVENTS,
                    {"user_id": owner, "kind": "courier_fee", "facts.order_number": {"$in": numbers}}, LEGACY_PROJECTION, limit=MAX_ORDERS * 2)
                file_ids = sorted({row["last_settlement_file_id"] for row in selected.values()
                                   if row.get("payment_fee_status") == "actual" and _text(row.get("last_settlement_file_id"))})
                files = await budget.rows_for(SETTLEMENT_FILES, {"user_id": owner, "id": {"$in": file_ids}}, FILE_PROJECTION,
                    limit=len(file_ids) * 2) if file_ids else []
                entries = await budget.rows_for(SETTLEMENT_ENTRIES,
                    {"user_id": owner, "file_id": {"$in": file_ids}, "order_number": {"$in": numbers}}, ENTRY_PROJECTION,
                    limit=MAX_ORDERS * 10) if file_ids else []
                fees = {}
                if state is not None:
                    from operational_financial_activity_runtime import prepare_in_thread
                    from dashboard_operational_statement_fees import build_operational_statement_fee_index
                    live_numbers = [order["order_number"] for key, order in selected.items() if key not in cached_states]
                    fees = await prepare_in_thread(build_operational_statement_fee_index, owner, state, live_numbers, accepted_as_of=datetime.now(timezone.utc))
                for key, order in selected.items():
                    row, oid = result["orders"][key], _identity(order)
                    row["source_revision"] = header
                    native_state, native_fee = cached_states.get(key, (state, fees.get(order["order_number"])))
                    gap = _version_gap(native_state, order, oid) if native_state is not None else state_gap
                    if (order.get("g47_salla_snapshot") or {}).get("requires_authoritative_refresh"):
                        gap = "native_order_authoritative_refresh_required"
                    if gap:
                        row["gaps"].append(gap)
                    elif native_state is not None:
                        row["shipping"] = _frozen_shipping(native_state, order, oid)
                        try:
                            row["payment"] = _payment(order, native_fee, native_state, oid,
                                owner=owner, as_of=header["as_of"])
                        except (ValueError, TypeError, KeyError, HTTPException):
                            row["payment"] = _unknown("native_payment_current_order_binding_invalid")
                    if not row["payment"]["complete"] and gap != "native_order_authoritative_refresh_required":
                        try:
                            imported = _imported_payment(order, files, entries)
                        except (ValueError, KeyError, TypeError, AttributeError):
                            imported = _unknown("native_imported_settlement_trace_invalid")
                        if imported is not None:
                            row["payment"] = imported
                    native_events = [item for item in events if item.get("order_number") == order["order_number"]]
                    old_events = [item for item in legacy_events if (item.get("facts") or {}).get("order_number") == order["order_number"]]
                    if native_events and old_events:
                        row["shipping"] = _unknown("native_shipping_multiple_accounting_authorities")
                    elif native_events and gap != "native_order_authoritative_refresh_required":
                        try:
                            row["shipping"] = await _sealed_shipping(budget, order, native_events)
                        except (ValueError, KeyError, TypeError, HTTPException, AccountingLedgerV2Error) as error:
                            if isinstance(error, EvidenceGap) or error is budget.parent_error:
                                raise
                            row["shipping"] = _unknown("native_shipping_journal_or_source_integrity_invalid")
                    elif old_events:
                        row["shipping"] = _unknown("legacy_posted_shipping_event_needs_separate_verified_journal_adapter")
                    row["complete"] = row["shipping"]["complete"] and row["payment"]["complete"]
                    row["gaps"] = sorted(set(row["gaps"] + row["shipping"]["gaps"] + row["payment"]["gaps"]))
                if cached_states:
                    await _recheck_cached_generation(budget, header, cached, pinned_release)
                # Read outside a caller snapshot after the cache fences too,
                # so a newer owner state invalidates every returned component.
                after = await budget.one(STATES, {"_id": owner, "owner_id": owner}, HEADER, preflight=False, session=False)
                if _binding(after, owner) != header:
                    _fail("native_state_revision_changed")
                result["complete"] = all(row["complete"] for row in result["orders"].values())
        except (EvidenceGap, ArchiveError, PyMongoError, TimeoutError) as error:
            code = str(error) if isinstance(error, EvidenceGap) else "native_cost_read_timeout" if isinstance(error, TimeoutError) else "native_cost_source_unavailable"
            result["gaps"] = sorted(set(result["gaps"] + [code]))
            result["complete"] = False
            for row in result["orders"].values():
                row.update(shipping=_unknown(code), payment=_unknown(code), complete=False)
                row["gaps"] = sorted(set(row["gaps"] + [code]))
    result["read_budget"] = {"bytes": budget.bytes, "rows": budget.rows, "reads": budget.reads,
                             "maximum_bytes": MAX_BYTES, "maximum_state_bytes": MAX_STATE_BYTES,
                             "maximum_reads": MAX_READS, "maximum_orders": MAX_ORDERS}
    if any("capacity" in gap for gap in result["gaps"]):
        result["remediation"] = "reduce_order_batch_or_review_native_selected_root_capacity_for_this_revision;no_refresh_was_queued"
    return result
