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


def capacity_failure(reason, actual, limit, *, report_roots=None, report_groups=None):
    # Numeric aggregate diagnostics only. Keep the existing public error code.
    detail = {"code": "finance_mcp_capacity_exceeded",
              "capacity": {"reason": reason, "actual": actual, "limit": limit}}
    if report_roots is not None:
        detail["report_roots"] = report_roots
    if report_groups is not None:
        detail["report_groups"] = report_groups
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
                "Large archives may return a verified storage header with unknown section counts; "
                "inspect native_read_scope. This is stored evidence, not proof of current balances or inventory coverage."),
        factory("mezan_finance_records", "Financial records at an explicit revision",
                "Read a bounded page of stored financial evidence or native hydrated audit. "
                "First obtain expected_revision from mezan_finance_manifest. Restart if revision changes. "
                "Identifiers are stable tenant-scoped aliases; PII/free text omitted. Check projection omissions. "
                "Large archives verify only selected roots within the same budget; inspect native_read_scope. "
                "For streamed native roots follow next_cursor without offset, with the same revision and section, "
                "including beyond 100000 records. next_offset may be null while next_cursor continues; "
                "their order is native storage order and total count stays unknown until the terminal page. "
                "Otherwise follow next_offset until null. Never treat a page as the full ledger.",
                {"section": {"type": "string", "enum": list(SECTIONS)},
                 "expected_revision": {"type": "integer", "minimum": 0},
                 "cursor": {"type": "string", "minLength": 1, "maxLength": 1024},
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
    from .finance_selected import SCOPE_FIELD, header_manifest
    selected = state.get(SCOPE_FIELD)
    sections = header_manifest(state, owner) if selected and selected['kind'] == 'storage_manifest' else manifest(state)
    for row in sections:
        if (row["records"] or 0) > MAX_ROWS:
            capacity_failure("section_rows", row["records"], MAX_ROWS)
    metadata = project_record(owner, {"status": state.get("status"), "started_at": state.get("started_at"),
                                     "as_of": state.get("engine", {}).get("as_of")},
                              {"visited": 0, "private_fields_omitted": 0, "unsupported_fields_omitted": 0, "redacted_values": 0})
    result = {"read_only": True, "revision": state["revision"], "release": release,
              "source": STATES, "archive_source": PAGES, "native_logical_state_verified": selected is None,
              "balance_recalculated": False, "stored_metadata": metadata,
              "financial_coverage_complete": False,
              "current_balances_tool": "mezan_finance_balances",
              "coverage_gaps": ["inventory_requires_its_separate_native_read_boundary",
                                "explicit_financial_field_projection_not_full_raw_export"],
              "consistency": "revision_checked_before_and_after_projection"}
    if selected:
        result['native_read_scope'] = selected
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
    deadline = time.monotonic() + MAX_SECONDS
    archive_budget = _ArchiveBudget()
    if name == 'mezan_finance_records' and arguments.get('cursor') is not None:
        return await streamed_records(db,principal,arguments,deadline=deadline,archive_budget=archive_budget)
    try:
        async with consistent_state(db, principal, arguments.get("expected_revision"), deadline=deadline,archive_budget=archive_budget) as (state, owner, release):
            result = await prepare_in_thread(response, state, owner, release, name, arguments)
    except HTTPException as exc:
        capacity = safe_capacity(exc.detail)
        if capacity and capacity['reason']=='section_rows' and name=='mezan_finance_records':
            return await streamed_records(db,principal,arguments,deadline=deadline,archive_budget=archive_budget,fallback_error=exc)
        if (not capacity or capacity['reason'] not in {'paged_root_bytes', 'paged_leaf_count', 'section_rows'}
                or name not in {'mezan_finance_manifest', 'mezan_finance_records'}):
            raise
        from .finance_projection import SECTIONS
        selected = set() if name == 'mezan_finance_manifest' else {'.'.join(SECTIONS[arguments['section']])}
        try:
            async with consistent_state(db, principal, arguments.get('expected_revision'), selected=selected, deadline=deadline,archive_budget=archive_budget) as (state, owner, release):
                result = await prepare_in_thread(response, state, owner, release, name, arguments)
        except HTTPException as selected_error:
            if (capacity['reason']=='section_rows' and isinstance(selected_error.detail,dict)
                    and selected_error.detail.get('code')=='operational_selected_format_unsupported'):
                raise exc
            selected_capacity = safe_capacity(selected_error.detail)
            if (name != 'mezan_finance_records' or not selected_capacity
                    or selected_capacity['reason'] not in {'paged_root_bytes','paged_leaf_count','section_rows'}):
                raise
            # Large roots are native immutable BSON. Read only the requested
            # records through their verified leaf ranges, retaining the same
            # admission/deadline/revision fence. This is never a whole-root or
            # whole-state completeness claim.
            result=await streamed_records(db,principal,arguments,deadline=deadline,archive_budget=archive_budget,
                fallback_error=selected_error if selected_capacity['reason']=='section_rows' else None)
    return result


async def streamed_records(db,principal,arguments, *, deadline,archive_budget=None,fallback_error=None):
    from .finance_stream import page as stream_page
    from operational_balance_archive import ArchiveError
    from operational_financial_activity_runtime import prepare_in_thread
    archive_budget=archive_budget if archive_budget is not None else _ArchiveBudget()
    try:
        async with consistent_state(db,principal,arguments.get('expected_revision'),selected=set(),deadline=deadline,
                archive_budget=archive_budget) as (state,owner,release):
            result=await prepare_in_thread(response,state,owner,release,'mezan_finance_manifest',{})
            result.pop('sections',None)
            try:
                result.update(await stream_page(NativeArchiveReads(db,owner,deadline,budget=archive_budget),owner,state,
                    arguments['section'],arguments.get('offset'),arguments.get('limit',25),arguments.get('cursor')))
            except ArchiveError:
                fail('archive_record_page_invalid',503)
            if len(json.dumps(result,ensure_ascii=False,allow_nan=False).encode())>1024*1024:
                fail('response_capacity',503)
    except HTTPException as error:
        if (fallback_error is not None and isinstance(error.detail,dict) and error.detail.get('code') in {
                'operational_selected_format_unsupported','finance_mcp_section_requires_full_read'}):
            raise fallback_error
        raise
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


class _ArchiveBudget:
    """One request retains its archive admission across native fallbacks."""
    def __init__(self):
        self.pages = self.bytes = self.decoded_bytes = 0


class NativeArchiveReads:
    """Only exact owner/id find_one calls; no cursors, aggregate or writes."""
    def __init__(self, db, owner, deadline, *, budget=None):
        self._db, self.owner, self.deadline = db, owner, deadline
        self._budget = budget if budget is not None else _ArchiveBudget()

    @property
    def pages(self):
        return self._budget.pages

    @property
    def bytes(self):
        return self._budget.bytes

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
                parent._budget.pages += 1
                if parent.pages > MAX_PAGES:
                    capacity_failure("archive_read_pages", parent.pages, MAX_PAGES)
                row = await bounded_read(parent._db[PAGES], query, deadline=parent.deadline)
                from bson import BSON
                from operational_financial_activity_runtime import prepare_in_thread
                size = await prepare_in_thread(lambda: len(BSON.encode(row))) if row is not None else 0
                parent._budget.bytes += size
                if parent.bytes > MAX_BYTES:
                    capacity_failure("archive_read_bytes", parent.bytes, MAX_BYTES)
                if (isinstance(row,dict) and row.get('kind')=='state_leaf_v1'
                        and type(row.get('size')) is int and row['size']>0):
                    parent._budget.decoded_bytes += row['size']
                    if parent._budget.decoded_bytes > MAX_BYTES:
                        capacity_failure('archive_read_bytes', parent._budget.decoded_bytes, MAX_BYTES)
                return row

        return Collection()


def preflight(owner, stored, selected=None):
    from bson import BSON
    from operational_state_pages import storage_fields
    from operational_balance_archive import ISSUES, SNAPSHOT, MARKER
    fields = storage_fields(owner, stored)
    # Numeric metadata only; original archive reader and limits remain unchanged.
    report_fields = {k: v for k, v in fields.items()
                     if k not in {"requests", "audit", "engine.audit"}}
    total_bytes = sum(ref["size"] for ref in fields.values())
    total_leaves = sum(ref["leaves"] for ref in fields.values())
    report_roots = {"paged_root_bytes": sum(ref["size"] for ref in report_fields.values()),
                    "paged_leaf_count": sum(ref["leaves"] for ref in report_fields.values())}
    report_roots.update(excluded_history_bytes=total_bytes-report_roots["paged_root_bytes"],
                        excluded_history_leaves=total_leaves-report_roots["paged_leaf_count"])
    if selected is not None:
        from .finance_selected import related
        wanted = {key: ref for key, ref in fields.items() if related(key, selected)}
        total_bytes = sum(ref['size'] for ref in wanted.values())
        total_leaves = sum(ref['leaves'] for ref in wanted.values())
    checks = [
        ("stored_bson_bytes", len(BSON.encode(stored)), MAX_BYTES),
        ("paged_root_bytes", total_bytes, MAX_BYTES),
        ("paged_leaf_count", total_leaves, MAX_PAGES),
    ]
    for key, reason in ((ISSUES, "packed_issues_bytes"), (SNAPSHOT, "packed_snapshot_bytes")):
        if selected is not None:
            continue
        packet = stored.get(key)
        if isinstance(packet, dict) and isinstance(packet.get("size"), int):
            checks.append((reason, packet["size"], MAX_BYTES))
    manifest = stored.get(MARKER)
    if selected is None and isinstance(manifest, dict) and isinstance(manifest.get("pages"), list):
        checks.append(("audit_manifest_pages", len(manifest["pages"]), MAX_PAGES))
    for reason, actual, limit in checks:
        if actual > limit:
            capacity_failure(reason, actual, limit, report_roots=report_roots, report_groups=grouped_sizes(report_fields))
    return report_roots


@asynccontextmanager
async def consistent_state(db, principal, expected_revision=None, *, selected=None, deadline=None,archive_budget=None):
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
            deadline = deadline if deadline is not None else time.monotonic() + MAX_SECONDS
            async with asyncio.timeout(max(0, deadline - time.monotonic())):
                owner = await authorize(db, principal, deadline=deadline)
                release = release_identity()
                query = {"_id": owner, "owner_id": owner}
                stored = await bounded_read(db[STATES], query, deadline=deadline)
                if stored is None:
                    fail("state_missing", 404)
                revision = stored.get("revision")
                if type(revision) is not int or revision < 0 or stored.get("owner_id") != owner or stored.get("_id") != owner:
                    fail("state_invalid", 503)
                if expected_revision is not None and revision != expected_revision:
                    fail("revision_changed")
                if selected is None:
                    report_roots = await prepare_in_thread(preflight, owner, stored)
                else:
                    report_roots = await prepare_in_thread(preflight, owner, stored, selected)
                adapter = NativeArchiveReads(db, owner, deadline,budget=archive_budget)
                try:
                    if selected is None:
                        state = await logical_state(adapter, owner, stored)
                    else:
                        from .finance_selected import selected_state
                        state = await selected_state(adapter, owner, stored, selected)
                except HTTPException as exc:
                    if safe_capacity(exc.detail) is not None:
                        exc.detail["report_roots"] = report_roots
                    raise
                # Projection/serialization is performed before the final fresh fence.
                yield state, owner, release
                await authorize(db, principal, deadline=deadline)
                fence=dict(query)
                from operational_state_pages import PAGED
                from operational_balance_archive import SNAPSHOT
                if PAGED in stored:
                    # The native revision normally changes with these values.
                    # Exact metadata/compatibility matching also rejects a
                    # replaced root at the same revision, without reloading it.
                    fence.update({PAGED:stored[PAGED],SNAPSHOT:stored[SNAPSHOT]})
                after = await bounded_read(db[STATES], fence, {"revision": 1, "owner_id": 1}, deadline=deadline)
                if not after or type(after.get("revision")) is not int or after["revision"] != revision:
                    fail("revision_changed")
    except TimeoutError:
        fail("read_timeout", 503)
    finally:
        stop.set()
        _busy = False
