"""Opt-in, owner-bound reads of the native operational financial aggregate.

No reporting reducer, refresh, lease, transaction, provider or database writer
is available through this adapter. Missing state is not an opening balance of
zero. The native logical_state decoder remains the archive authority.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import os
import re
from threading import Event
import time

from fastapi import HTTPException

SCOPE = "mezan:finance:read"
STATES = "operational_balance_states_v1"
PAGES = "operational_balance_audit_pages_v1"
MAX_PAGES = 256
MAX_BYTES = 32 * 1024 * 1024
MAX_SECONDS = 15
MAX_ROWS = 100000
_busy = False
NAMES = frozenset({"mezan_finance_manifest", "mezan_finance_records", "mezan_finance_balances", "mezan_inventory_snapshot"})


def fail(code, status=409):
    raise HTTPException(status, {"code": "finance_mcp_" + code})


def capacity_failure(reason, actual, limit, *, report_roots=None, copy_roots=None):
    # Numeric aggregate diagnostics only. Keep the existing public error code.
    detail = {"code": "finance_mcp_capacity_exceeded",
              "capacity": {"reason": reason, "actual": actual, "limit": limit}}
    if report_roots is not None:
        detail["report_roots"] = report_roots
    if copy_roots is not None:
        detail["copy_roots"] = copy_roots
    raise HTTPException(503, detail)


CAPACITY_REASONS = frozenset({
    "stored_bson_bytes", "paged_root_bytes", "paged_leaf_count",
    "packed_issues_bytes", "packed_snapshot_bytes", "audit_manifest_pages",
    "archive_read_pages", "archive_read_bytes", "section_rows",
})


def safe_capacity(detail):
    value = detail.get("capacity") if isinstance(detail, dict) else None
    if (not isinstance(value, dict) or set(value) != {"reason", "actual", "limit"}
            or not isinstance(value["reason"], str) or value["reason"] not in CAPACITY_REASONS
            or type(value["actual"]) is not int or type(value["limit"]) is not int
            or not 0 <= value["limit"] < value["actual"]):
        return None
    return dict(value)


REPORT_ROOT_FIELDS = frozenset({"paged_root_bytes", "paged_leaf_count", "excluded_history_bytes", "excluded_history_leaves"})


def safe_report_roots(detail):
    value = detail.get("report_roots") if isinstance(detail, dict) else None
    if (not isinstance(value, dict) or set(value) != REPORT_ROOT_FIELDS
            or any(type(v) is not int or not 0 <= v <= 2**63-1 for v in value.values())):
        return None
    return dict(value)


# Keep the native report's established exclusion list and additionally omit
# only fields that operational_balance_service.report explicitly discards.
HISTORY_ROOTS = frozenset({"requests", "audit", "engine.audit"})
REPORT_UNUSED_ROOTS = frozenset({"engine.automatic_source_coverage", "engine.recovery_proof_v1"})
REPORT_EXCLUDED_ROOTS = HISTORY_ROOTS | REPORT_UNUSED_ROOTS
COPY_ROOT_FIELDS = frozenset({"paged_root_bytes", "paged_leaf_count",
                              "excluded_nonfinancial_bytes", "excluded_nonfinancial_leaves"})


# Only fixed public labels and aggregate sizes may enter a diagnostic.
# Unknown storage keys are counted together and are never disclosed.
REPORT_SIZE_GROUPS = {
    "movements": {"movements"}, "openings": {"openings"},
    "obligations": {"engine.obligations"}, "facts": {"engine.facts"},
    "provider_reports": {"engine.provider_reports"}, "provider_fee_inputs": {"engine.provider_fee_inputs"},
    "provider_valuation": {"engine.provider_sar_basis"},
    "coverage_and_recovery": {"engine.automatic_source_coverage", "engine.recovery_proof_v1"},
    "delivery": {"engine.delivery_register", "driver_payment_review_facts"},
    "diagnostic_issues": {"engine.issues"}, "courier_reports": {"engine.cod_reports"},
    "customer_activity": {"customer_returns", "customer_collections", "engine.customer_tender_coverage"},
    "salary_ads": {"engine.salary_days", "engine.ad_days", "engine.ad_balance_sar_basis"},
    "source_baselines": {"source_baselines"}, "profit": {"engine.profit_snapshot"}, "frozen_snapshot": {"snapshot"},
}


def grouped_sizes(report_fields):
    totals = {group: sum(report_fields[k]["size"] for k in keys if k in report_fields)
              for group, keys in REPORT_SIZE_GROUPS.items()}
    totals["other_report_inputs"] = sum(ref["size"] for ref in report_fields.values()) - sum(totals.values())
    return totals


def safe_grouped_sizes(groups, roots):
    if (not isinstance(roots, dict) or type(roots.get("paged_root_bytes")) is not int
            or not isinstance(groups, dict) or set(groups) != set(REPORT_SIZE_GROUPS) | {"other_report_inputs"}
            or any(type(n) is not int or not 0 <= n <= 2**63-1 for n in groups.values())
            or sum(groups.values()) != roots["paged_root_bytes"]):
        return None
    return dict(groups)


def report_input_sizes(report_fields):
    # Preserve the published seven-group contract of the earlier operator CLI.
    detailed = grouped_sizes(report_fields)
    broad = {key: detailed[key] for key in ("movements", "openings", "obligations", "facts", "coverage_and_recovery")}
    broad["provider"] = detailed["provider_reports"] + detailed["provider_fee_inputs"]
    broad["other_report_inputs"] = sum(detailed.values()) - sum(broad.values())
    return broad


def safe_copy_roots(detail):
    value = detail.get("copy_roots") if isinstance(detail, dict) else None
    group_fields = {name + "_bytes" for name in (*REPORT_SIZE_GROUPS, "other_report_inputs")}
    if (not isinstance(value, dict) or set(value) not in (COPY_ROOT_FIELDS, COPY_ROOT_FIELDS | group_fields)
            or any(type(v) is not int or not 0 <= v <= 2**63-1 for v in value.values())):
        return None
    return dict(value)


def capacity_root_counts(fields):
    # Materialize only the compact, validated root references, not archive values.
    def counts(include):
        selected = [r for k, r in fields.items() if include(k)]
        return sum(r["size"] for r in selected), sum(r["leaves"] for r in selected)
    report_bytes, report_leaves = counts(lambda k: k not in HISTORY_ROOTS)
    history_bytes, history_leaves = counts(lambda k: k in HISTORY_ROOTS)
    copy_bytes, copy_leaves = counts(lambda k: k not in REPORT_EXCLUDED_ROOTS)
    unused_bytes, unused_leaves = counts(lambda k: k in REPORT_UNUSED_ROOTS)
    sizes = grouped_sizes({k: ref for k, ref in fields.items() if k not in HISTORY_ROOTS})
    return ({"paged_root_bytes": report_bytes, "paged_leaf_count": report_leaves,
             "excluded_history_bytes": history_bytes, "excluded_history_leaves": history_leaves},
            {"paged_root_bytes": copy_bytes, "paged_leaf_count": copy_leaves,
             "excluded_nonfinancial_bytes": unused_bytes, "excluded_nonfinancial_leaves": unused_leaves,
             **{name + "_bytes": value for name, value in sizes.items()}})


def enabled():
    return os.environ.get("MEZAN_MCP_FINANCE_READ_ENABLED", "").lower() == "true"


def descriptors(factory):
    from .finance_projection import SECTIONS
    if not enabled():
        return []
    result = [
        factory("mezan_finance_balances", "Ready operational balances",
                "Read ready balances and update status without triggering any work. Start with section=status, "
                "then pass source_revision as expected_revision for parties/summaries pages. "
                "Only current-for-revision copies can return balances; data_complete and source_as_of "
                "describe saved evidence, not live provider freshness. No financial or cache writes.",
                {"section": {"type": "string", "enum": ["status", "parties", "summaries"], "default": "status"},
                 "expected_revision": {"type": "integer", "minimum": 0},
                 "offset": {"type": "integer", "minimum": 0, "maximum": MAX_ROWS, "default": 0},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 25}}),
        factory("mezan_finance_manifest", "Stored operational financial evidence",
                "Read the native logical-state manifest, revision and verified running release. "
                "No recalculation, refresh or writes. Missing sections are not zero balances. "
                "This is stored evidence, not proof of current balances or inventory coverage."),
        factory("mezan_finance_records", "Financial records at an explicit revision",
                "Read a bounded page of stored financial evidence or native hydrated audit. "
                "First obtain expected_revision from mezan_finance_manifest. Restart if revision changes. "
                "Identifiers are stable tenant-scoped aliases; PII/free text omitted. Check projection omissions. "
                "Follow next_offset until null. Never treat a page as the full ledger.",
                {"section": {"type": "string", "enum": list(SECTIONS)},
                 "expected_revision": {"type": "integer", "minimum": 0},
                 "offset": {"type": "integer", "minimum": 0, "maximum": MAX_ROWS, "default": 0},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 25}},
                ["section", "expected_revision"]),
    ]
    from . import inventory_read
    if inventory_read.enabled():
        result.append(inventory_read.descriptor(factory))
    for item in result:
        security = [{"type": "oauth2", "scopes": [os.environ.get("MEZAN_MCP_REQUIRED_SCOPE", "mezan:read"), SCOPE]}]
        item["securitySchemes"] = security
        item["_meta"]["securitySchemes"] = security
    return result


def response(state, owner, release, name, arguments):
    from .finance_projection import manifest, page, project_record
    sections = manifest(state)
    for row in sections:
        if (row["records"] or 0) > MAX_ROWS:
            capacity_failure("section_rows", row["records"], MAX_ROWS)
    metadata = project_record(owner, {"status": state.get("status"), "started_at": state.get("started_at"),
                                     "as_of": state.get("engine", {}).get("as_of")},
                              {"visited": 0, "private_fields_omitted": 0, "unsupported_fields_omitted": 0, "redacted_values": 0})
    result = {"read_only": True, "revision": state["revision"], "release": release,
              "source": STATES, "archive_source": PAGES, "native_logical_state_verified": True,
              "balance_recalculated": False, "stored_metadata": metadata,
              "financial_coverage_complete": False,
              "current_balances_tool": "mezan_finance_balances",
              "coverage_gaps": ["inventory_requires_its_separate_native_read_boundary",
                                "explicit_financial_field_projection_not_full_raw_export"],
              "consistency": "revision_checked_before_and_after_projection"}
    if name == "mezan_finance_manifest":
        result["sections"] = sections
    elif name == "mezan_finance_records":
        result.update(page(state, owner, arguments["section"], arguments.get("offset", 0), arguments.get("limit", 25)))
    else:
        raise ValueError("Unknown finance read tool")
    if len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode()) > 1024 * 1024:
        fail("response_capacity", 503)
    return result


async def invoke(db, name, principal, arguments):
    from operational_financial_activity_runtime import prepare_in_thread
    if name == "mezan_inventory_snapshot":
        from .inventory_read import read_ready
        try:
            return await read_ready(db, principal, arguments)
        except TimeoutError:
            fail("read_timeout", 503)
    if name == "mezan_finance_balances":
        from operational_finance_read_model import read_ready
        try:
            return await read_ready(db, principal, arguments)
        except TimeoutError:
            fail("read_timeout", 503)
    from . import finance_evidence_model
    if finance_evidence_model.enabled():
        try:
            return await finance_evidence_model.read_ready(db, principal, name, arguments)
        except TimeoutError:
            fail("read_timeout", 503)
    async with consistent_state(db, principal, arguments.get("expected_revision")) as (state, owner, release):
        result = await prepare_in_thread(response, state, owner, release, name, arguments)
    return result


async def authorize(db, principal, *, deadline):
    """One explicitly configured owner; no tenant/email inference or staff grant."""
    from .google_ads import BINDINGS, USER_PROJECTION, binding_id
    if (not enabled() or SCOPE not in principal.scopes
            or os.environ.get("MEZAN_MCP_REQUIRED_SCOPE", "mezan:read") not in principal.scopes):
        fail("scope_required", 403)
    issuer = os.environ.get("MEZAN_MCP_OAUTH_ISSUER", "").strip()
    raw = os.environ.get("MEZAN_MCP_FINANCE_OWNER_BINDING", "")
    try:
        if not issuer or not raw or len(raw) > 4096:
            raise ValueError()
        binding = json.loads(raw)
        fields = {"schema_version", "issuer", "subject", "tenant_id", "actor_id", "enabled"}
        if (not isinstance(binding, dict) or set(binding) != fields
                or type(binding["schema_version"]) is not int or binding["schema_version"] != 1
                or binding["enabled"] is not True
                or any(not isinstance(binding[k], str) or not 1 <= len(binding[k]) <= 512
                       for k in ("issuer", "subject", "tenant_id", "actor_id"))
                or binding["actor_id"] != binding["tenant_id"]
                or (binding["issuer"], binding["subject"], binding["tenant_id"])
                != (issuer, principal.subject, principal.tenant_id)):
            raise ValueError()
    except (TypeError, ValueError, KeyError):
        fail("owner_binding_required", 403)
    stored = await bounded_read(db[BINDINGS],
        {"_id": binding_id(issuer, principal.subject, principal.tenant_id)},
        {"issuer": 1, "subject": 1, "tenant_id": 1, "actor_id": 1,
         "enabled": 1, "finance_read_enabled": 1}, deadline=deadline)
    if stored is not None and (stored.get("enabled") is not True
            or stored.get("finance_read_enabled") is not True
            or any(stored.get(k) != binding[k] for k in ("issuer", "subject", "tenant_id", "actor_id"))):
        fail("binding_revoked", 403)
    actor = await bounded_read(db["users"], {"id": binding["actor_id"]}, USER_PROJECTION, deadline=deadline)
    if (not actor or actor.get("role") != "owner" or actor.get("disabled")
            or actor.get("deleted_at") or actor.get("is_active") is False):
        fail("owner_inactive", 403)
    return binding["tenant_id"]


def release_identity():
    from release_identity import release_health_payload
    release = release_health_payload()["release"]
    if (release.get("verified_identity_available") is not True
            or release.get("critical_file_hashes_match") is not True
            or release.get("frontend_build_verified") is not True
            or not re.fullmatch(r"[0-9a-f]{40}", str(release.get("source_git_sha")))
            or not re.fullmatch(r"rg5-[0-9a-f]{64}", str(release.get("release_id")))):
        fail("release_unverified", 503)
    return {k: release[k] for k in ("source_git_sha", "release_id", "protocol_version",
                                   "verified_identity_available", "boot_started_at")}


async def bounded_read(collection, query, projection=None, *, deadline):
    """CSOT bounds the socket; join cancellation before releasing admission."""
    import pymongo
    from operational_financial_activity_runtime import join_task
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        fail("read_timeout", 503)
    with pymongo.timeout(remaining):
        task = asyncio.ensure_future(collection.find_one(query, projection, max_time_ms=max(1, int(remaining * 1000))))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            try:
                await join_task(task)
            except (asyncio.CancelledError, Exception):
                pass
            raise


class NativeArchiveReads:
    """Only exact owner/id find_one calls; no cursors, aggregate or writes."""
    def __init__(self, db, owner, deadline):
        self._db, self.owner, self.deadline = db, owner, deadline
        self.pages, self.bytes = 0, 0

    def __getitem__(self, name):
        if name != PAGES:
            fail("collection_denied", 403)
        parent = self

        class Collection:
            async def find_one(self, query):
                if (not isinstance(query, dict) or set(query) != {"_id", "owner_id"}
                        or query["owner_id"] != parent.owner
                        or not isinstance(query["_id"], str)
                        or not re.fullmatch(r"[0-9a-f]{64}", query["_id"])):
                    fail("query_denied", 403)
                parent.pages += 1
                if parent.pages > MAX_PAGES:
                    capacity_failure("archive_read_pages", parent.pages, MAX_PAGES)
                row = await bounded_read(parent._db[PAGES], query, deadline=parent.deadline)
                from bson import BSON
                from operational_financial_activity_runtime import prepare_in_thread
                size = await prepare_in_thread(lambda: len(BSON.encode(row))) if row is not None else 0
                parent.bytes += size
                if parent.bytes > MAX_BYTES:
                    capacity_failure("archive_read_bytes", parent.bytes, MAX_BYTES)
                return row

        return Collection()


def preflight(owner, stored, *, report_only=False):
    from bson import BSON
    from operational_state_pages import storage_fields
    from operational_balance_archive import ISSUES, SNAPSHOT, MARKER
    fields = storage_fields(owner, stored)
    report_roots, copy_roots = capacity_root_counts(fields)
    if report_only:
        fields = {key: ref for key, ref in fields.items() if key not in REPORT_EXCLUDED_ROOTS}
    checks = [
        ("stored_bson_bytes", len(BSON.encode(stored)), MAX_BYTES),
        ("paged_root_bytes", sum(ref["size"] for ref in fields.values()), MAX_BYTES),
        ("paged_leaf_count", sum(ref["leaves"] for ref in fields.values()), MAX_PAGES),
    ]
    for key, reason in ((ISSUES, "packed_issues_bytes"), (SNAPSHOT, "packed_snapshot_bytes")):
        packet = stored.get(key)
        if isinstance(packet, dict) and type(packet.get("size")) is int:
            checks.append((reason, packet["size"], MAX_BYTES))
    manifest = stored.get(MARKER)
    if not report_only and isinstance(manifest, dict) and isinstance(manifest.get("pages"), list):
        checks.append(("audit_manifest_pages", len(manifest["pages"]), MAX_PAGES))
    for reason, actual, limit in checks:
        if actual > limit:
            capacity_failure(reason, actual, limit, report_roots=report_roots, copy_roots=copy_roots)
    return report_roots, copy_roots


class NativeReportReads(NativeArchiveReads):
    """Exact owner-bound native report input, without write-only histories."""
    def __getitem__(self, name):
        if name != STATES:
            return super().__getitem__(name)
        parent = self

        class Collection:
            async def find_one(self, query, projection=None):
                if (query != {"_id": parent.owner, "owner_id": parent.owner}
                        or projection != {"requests": 0, "audit": 0}):
                    fail("query_denied", 403)
                stored = await bounded_read(parent._db[STATES], query, projection,
                                            deadline=parent.deadline)
                if stored is None:
                    fail("state_missing", 404)
                from operational_financial_activity_runtime import prepare_in_thread
                parent.root_counts = await prepare_in_thread(lambda: preflight(parent.owner, stored, report_only=True))
                return stored

        return Collection()


async def read_mcp_report_state(adapter, owner):
    """Private MCP-only input; no original state/financial report path changes.

    Keep the native manifest/marker checks. Do not fetch sealed roots that the
    original report would immediately drop. Packed legacy values still follow
    the native complete decoder and original capacity limits.
    """
    from operational_state_pages import PAGED, hydrate, storage_fields
    from operational_financial_position_state import _report_state
    from operational_financial_activity_runtime import prepare_in_thread
    from operational_balance_archive import ArchiveError
    stored = await adapter[STATES].find_one({"_id": owner, "owner_id": owner},
                                            {"requests": 0, "audit": 0})
    try:
        if PAGED in stored:
            fields = set(storage_fields(owner, stored))
            selected = fields - REPORT_EXCLUDED_ROOTS
            stored = await hydrate(adapter, owner, stored, selected=selected,
                                   require_markers=fields - {"requests", "audit"})
            # Omit markers, not fabricated values. Legacy audit manifest is
            # handled unchanged by the native _report_state below.
            for path in REPORT_EXCLUDED_ROOTS & fields:
                if path.startswith("engine."):
                    stored["engine"].pop(path[7:], None)
        state = await prepare_in_thread(_report_state, stored, owner)
        for path in REPORT_UNUSED_ROOTS:
            state["engine"].pop(path[7:], None)
        return state
    except ArchiveError:
        fail("operational_audit_archive_invalid", 503)


@asynccontextmanager
async def consistent_state(db, principal, expected_revision=None, *, report_only=False):
    """Fail fast when busy; never acquire an operational or financial lease."""
    global _busy
    from operational_balance_store import logical_state
    from operational_financial_activity_runtime import preparation_scope, prepare_in_thread
    if _busy:
        fail("reader_busy", 429)
    _busy = True
    stop = Event()
    try:
        with preparation_scope(stop):
            async with asyncio.timeout(MAX_SECONDS):
                deadline = time.monotonic() + MAX_SECONDS
                owner = await authorize(db, principal, deadline=deadline)
                release = release_identity()
                query = {"_id": owner, "owner_id": owner}
                stored = await bounded_read(db[STATES], query,
                    {"revision": 1, "owner_id": 1} if report_only else None, deadline=deadline)
                if stored is None:
                    fail("state_missing", 404)
                revision = stored.get("revision")
                if type(revision) is not int or revision < 0 or stored.get("owner_id") != owner or stored.get("_id") != owner:
                    fail("state_invalid", 503)
                if expected_revision is not None and revision != expected_revision:
                    fail("revision_changed")
                if report_only:
                    adapter = NativeReportReads(db, owner, deadline)
                    try:
                        state = await read_mcp_report_state(adapter, owner)
                    except HTTPException as exc:
                        if safe_capacity(exc.detail) is not None and hasattr(adapter, "root_counts"):
                            exc.detail["report_roots"], exc.detail["copy_roots"] = adapter.root_counts
                        raise
                    if state.get("revision") != revision:
                        fail("revision_changed")
                else:
                    counts = await prepare_in_thread(preflight, owner, stored)
                    adapter = NativeArchiveReads(db, owner, deadline)
                    try:
                        state = await logical_state(adapter, owner, stored)
                    except HTTPException as exc:
                        if safe_capacity(exc.detail) is not None:
                            exc.detail["report_roots"], exc.detail["copy_roots"] = counts
                        raise
                # Projection/serialization is performed before the final fresh fence.
                yield state, owner, release
                await authorize(db, principal, deadline=deadline)
                after = await bounded_read(db[STATES], query, {"revision": 1, "owner_id": 1}, deadline=deadline)
                if not after or type(after.get("revision")) is not int or after["revision"] != revision:
                    fail("revision_changed")
    except TimeoutError:
        fail("read_timeout", 503)
    finally:
        stop.set()
        _busy = False
