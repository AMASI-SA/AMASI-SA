"""Staged Snapchat Integration V2 shadow-sync orchestrator."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .client import SnapchatClientError, SnapchatV2Client
from .connection import SnapchatConnectionError, SnapchatConnectionManager
from .entities import list_entities, sync_entities
from .facts import upsert_hourly_facts
from .lease import (
    acquire_lease,
    build_owner_id,
    ensure_lease_indexes,
    heartbeat_lease,
    recover_expired_leases,
    release_lease,
)
from resource_governor import (
    CooperativeCancellation, ResourcePressure, StageMetric, governor,
)
from .projections import (
    RIYADH_TIMEZONE,
    SNAPCHAT_DAILY_PROJECTIONS_COLLECTION,
    build_and_persist_daily_projections,
    business_day_window,
)
from .operational_hours import fetch_current_operational_hours
from .provider_total import fetch_provider_total
from .reconciliation import reconcile_day
from .sync_runs import (
    complete_sync_run,
    create_sync_run,
    ensure_sync_run_indexes,
    fail_sync_run,
    heartbeat_sync_run,
    new_sync_run,
    recover_abandoned_sync_runs,
    set_level_status,
    update_sync_stage,
)
from .total_facts import upsert_total_facts
from .committed_totals import publish_committed_totals
from .empty_hierarchy import empty_hierarchy_proof, complete_empty_response
from .cadence import automatic_next_due, shadow_interval_seconds

MAX_SYNC_DAYS = 30
HEARTBEAT_SECONDS = 20.0
logger = logging.getLogger(__name__)


class _CapturedCatalogGeneration:
    """Bound original API captures; never assert saved inventory or money."""

    REQUIRED = ("campaign", "ad_squad")
    RAW_FIELDS = ("daily_budget_micro", "lifetime_spend_cap_micro", "lifetime_budget_micro",
                  "start_time", "end_time")
    MAX_ROWS = 500
    MAX_INPUT_BYTES = 256 * 1024
    MAX_OUTPUT_BYTES = 64 * 1024
    MAX_NODES = 12000

    def __init__(self, user_id, account_id, run_id):
        self.scope = {"user_id": user_id, "ad_account_id": account_id, "sync_run_id": run_id}
        self.parts = {kind: {"status": "unavailable", "row_count": None, "canonical_digest": None}
                      for kind in self.REQUIRED}
        self.persistence = {kind: {"status": "not_attempted", "rows_saved_reported": None}
                            for kind in self.REQUIRED}
        self.ids, self.parents = {}, set()
        # Reserve bounded scope/generation overhead before any input is copied.
        self.rows, self.bytes, self.nodes = 0, 8192, 100
        self.unavailable = None
        self.scope_valid = True
        try:
            for value in self.scope.values():
                self._string(value, required=True)
        except (ValueError, UnicodeError):
            self.scope_valid = False
            self.scope = {key: None for key in self.scope}

    @staticmethod
    def _string(value, *, required=False):
        if (type(value) is not str or len(value) > 128
                or required and (not value or value.strip() != value)
                or any(ord(char) < 32 for char in value)):
            raise ValueError("invalid_scalar")
        # len is checked before encoding; no giant string is copied to measure it.
        if len(value.encode("utf-8")) > 512:
            raise ValueError("invalid_scalar")
        return 2 + sum(2 if char in {'"', '\\'} else 1 if ord(char) < 127
                       else 6 if ord(char) <= 65535 else 12 for char in value)

    @classmethod
    def _scalar_size(cls, value):
        if value is None:
            return 4
        if type(value) is str:
            return cls._string(value)
        if type(value) is int and value.bit_length() <= 63:
            return 24
        if type(value) is float and math.isfinite(value):
            return 32
        # No repr/default=str, recursion or deepcopy for unsupported values.
        raise ValueError("invalid_scalar")

    @staticmethod
    def _object_size(items):
        return 2 + max(0, len(items) - 1) + sum(len(key) + 3 + size for key, size in items)

    def capture(self, kind, fetched):
        if kind not in self.REQUIRED:
            return
        part = self.parts[kind]
        try:
            if self.unavailable is not None:
                part["status"] = self.unavailable
                return
            if not self.scope_valid or type(fetched) is not dict or part["status"] != "unavailable":
                raise ValueError("invalid_source")
            for key, expected in self.scope.items():
                if key in fetched:
                    self._string(fetched[key], required=True)
                    if fetched[key] != expected:
                        raise ValueError("scope_mismatch")
            rows, proof = fetched.get("rows"), fetched.get("coverage")
            if type(rows) is not list or type(proof) is not dict:
                raise ValueError("invalid_receipt")
            if self.rows + len(rows) > self.MAX_ROWS:
                part["status"] = "capacity_unavailable"
                self.unavailable = "capacity_unavailable"
                return
            expected, completed, count = (proof.get(key) for key in
                                          ("expected_requests", "completed_requests", "rows_received"))
            self._string(proof.get("status"), required=True)
            self._string(proof.get("data_state"), required=True)
            if (proof.get("status") != "complete"
                    or proof.get("data_state") != ("confirmed_data" if rows else "confirmed_no_data")
                    or type(expected) is not int or not 0 < expected < 2**63
                    or type(completed) is not int or completed != expected
                    or type(count) is not int or count != len(rows)):
                raise ValueError("invalid_receipt")
            seen, parents = set(), set()
            size, nodes = 2 + max(0, len(rows) - 1), 1
            # Validate the complete fixed projection before making canonical copies.
            for row in rows:
                if type(row) is not dict or type(row.get("raw")) is not dict:
                    raise ValueError("invalid_row")
                for key, expected_value in self.scope.items():
                    if key in row:
                        self._string(row[key], required=True)
                        if row[key] != expected_value:
                            raise ValueError("scope_mismatch")
                self._string(row.get("entity_type"), required=True)
                if row.get("ad_account_id") != self.scope["ad_account_id"] or row.get("entity_type") != kind:
                    raise ValueError("scope_mismatch")
                identity = row.get("external_id")
                self._string(identity, required=True)
                if identity in seen:
                    raise ValueError("duplicate_identity")
                seen.add(identity)
                campaign, squad = row.get("campaign_id"), row.get("ad_squad_id")
                for value in (campaign, squad, row.get("status")):
                    if value is not None:
                        self._string(value)
                if kind == "campaign" and (campaign not in (None, identity) or squad is not None):
                    raise ValueError("invalid_parent")
                if kind == "ad_squad":
                    self._string(campaign, required=True)
                    if squad not in (None, identity):
                        raise ValueError("invalid_parent")
                    parents.add(campaign)
                fields = [(key, self._scalar_size(value)) for key, value in
                    (("entity_type", kind), ("external_id", identity), ("campaign_id", campaign),
                     ("ad_squad_id", squad), ("status", row.get("status")))]
                raw_fields = [(key, self._scalar_size(row["raw"][key])) for key in self.RAW_FIELDS if key in row["raw"]]
                row_nodes = 13 + 2 * len(raw_fields)
                size += self._object_size([*fields, ("raw", self._object_size(raw_fields))])
                nodes += row_nodes
                if row_nodes > 24 or self.nodes + nodes > self.MAX_NODES or self.bytes + size > self.MAX_INPUT_BYTES:
                    part["status"] = "capacity_unavailable"
                    self.unavailable = "capacity_unavailable"
                    return
            header = [(key, self._string(value)) for key, value in self.scope.items()]
            size = self._object_size([*header, ("entity_type", self._string(kind)), ("rows", size)])
            if self.bytes + size > self.MAX_INPUT_BYTES:
                part["status"] = "capacity_unavailable"
                self.unavailable = "capacity_unavailable"
                return
            canonical_rows = [{"entity_type": kind, "external_id": row["external_id"],
                "campaign_id": row.get("campaign_id"), "ad_squad_id": row.get("ad_squad_id"),
                "status": row.get("status"), "raw": {key: row["raw"][key] for key in self.RAW_FIELDS if key in row["raw"]}}
                for row in sorted(rows, key=lambda row: row["external_id"])]
            packet = {**self.scope, "entity_type": kind, "rows": canonical_rows}
            raw = json.dumps(packet, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("ascii")
            if len(raw) > size:
                raise ValueError("canonical_size_mismatch")
            self.rows += len(rows)
            self.bytes += size
            self.nodes += nodes
            self.ids[kind] = seen
            if kind == "ad_squad":
                self.parents = parents
            part.update(status="captured", row_count=len(rows), canonical_digest=hashlib.sha256(raw).hexdigest())
        except (ValueError, TypeError, OverflowError, UnicodeError):
            part.update(status="invalid", row_count=None, canonical_digest=None)
            self.unavailable = "invalid"

    def begin_save(self, kind):
        if kind in self.persistence:
            self.persistence[kind]["status"] = "pending"

    def saved(self, kind, result):
        if kind not in self.persistence:
            return
        count = result.get("rows_saved") if type(result) is dict else None
        valid = type(count) is int and 0 <= count <= self.MAX_ROWS
        self.persistence[kind] = {"status": "reported_success" if valid and count == self.parts[kind]["row_count"] else "unverified_ack",
                                  "rows_saved_reported": count if valid else None}

    def failed(self, kind):
        if kind in self.persistence and self.persistence[kind]["status"] == "pending":
            self.persistence[kind] = {"status": "failed", "rows_saved_reported": None}

    def snapshot(self):
        statuses = {part["status"] for part in self.parts.values()}
        hierarchy = "unproven"
        status = "capacity_unavailable" if "capacity_unavailable" in statuses else "invalid" if "invalid" in statuses else "partial"
        digest = None
        if statuses == {"captured"}:
            hierarchy = "validated" if self.parents <= self.ids["campaign"] else "invalid"
            status = "captured" if hierarchy == "validated" else "invalid"
            if status == "captured":
                body = {**self.scope, "required_entity_types": list(self.REQUIRED),
                        "parts": {kind: self.parts[kind]["canonical_digest"] for kind in self.REQUIRED}}
                digest = hashlib.sha256(json.dumps(body, ensure_ascii=True, allow_nan=False,
                    sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()
        value = {"version": 1, "meaning": "captured_catalog_generation_only",
            "scope": {**self.scope, "required_entity_types": list(self.REQUIRED)},
            "api_capture": {"status": status, "entity_types": {kind: dict(part) for kind, part in self.parts.items()},
                            "generation_digest": digest},
            "persistence": {"entity_types": {kind: dict(part) for kind, part in self.persistence.items()}},
            "hierarchy_structure_status": hierarchy, "persisted_inventory_complete": False,
            "provider_atomicity_proven": False, "all_account_completeness_proven": False,
            "budget_ownership_complete": False, "committed_remaining_native": None,
            "reporting_lag_buffer_native": None, "authority_eligible": False}
        # Only fixed metadata, bounded scope strings and two digests reach output.
        if len(json.dumps(value, ensure_ascii=True, allow_nan=False).encode("ascii")) > self.MAX_OUTPUT_BYTES:
            value["scope"] = {key: None for key in self.scope} | {"required_entity_types": list(self.REQUIRED)}
            value["api_capture"] = {"status": "capacity_unavailable", "generation_digest": None,
                "entity_types": {kind: {"status": "capacity_unavailable", "row_count": None,
                    "canonical_digest": None} for kind in self.REQUIRED}}
            value["persistence"] = {"entity_types": {kind: {"status": "unverified_ack",
                "rows_saved_reported": None} for kind in self.REQUIRED}}
            value["hierarchy_structure_status"] = "unproven"
        return value


def _campaign_scope_ids(campaign_rows: list[dict], report_campaign_ids: list[str] | None) -> list[str]:
    return sorted({str(row.get("campaign_id") or "").strip() for row in campaign_rows
                   if str(row.get("campaign_id") or "").strip()
                   and any(float(row.get(field) or 0) > 0 for field in
                           ("spend_native", "impressions", "swipes", "video_views", "purchases", "purchase_value_native"))}
                  | {str(value).strip() for value in (report_campaign_ids or []) if str(value).strip()})


def _current_campaign_catalog_scope(fetched: dict, account_id: str) -> dict | None:
    """Transient same-response scope; stored inactive catalog rows are not evidence."""
    coverage = fetched.get("coverage") or {}
    rows = fetched.get("rows")
    expected = coverage.get("expected_requests")
    if (not isinstance(rows, list) or coverage.get("status") != "complete"
            or coverage.get("data_state") != ("confirmed_data" if rows else "confirmed_no_data")
            or type(expected) is not int or expected <= 0
            or type(coverage.get("completed_requests")) is not int
            or coverage["completed_requests"] != expected
            or type(coverage.get("rows_received")) is not int
            or coverage["rows_received"] != len(rows)):
        return None
    ids = []
    for row in rows:
        if (not isinstance(row, dict) or row.get("ad_account_id") != account_id
                or row.get("entity_type") != "campaign"
                or not isinstance(row.get("external_id"), str) or not row["external_id"].strip()):
            return None
        ids.append(row["external_id"].strip())
    if len(set(ids)) != len(ids):
        return None
    return {"ad_account_id": account_id, "campaign_ids": sorted(ids)}


async def _release_lease_then_admission(
    db: Any,
    *,
    user_id: str,
    account_id: str,
    owner_id: str,
    outcome: str,
    now: Callable[[], datetime],
    admission_token: Any,
) -> None:
    """Best-effort Mongo lease cleanup with unconditional token release."""
    try:
        await release_lease(
            db, user_id, account_id, owner_id, outcome=outcome, now=now,
        )
    except BaseException as exc:  # preserve the run result/original exception
        if isinstance(exc, Exception):
            logger.exception("Snapchat account lease cleanup failed")
    finally:
        await asyncio.shield(governor.release(admission_token))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _reset_operational_observation(
    db: Any, identity: dict[str, Any], *, sync_run_id: str, owner_id: str,
    heartbeat: Callable[..., Any],
) -> bool:
    """Invalidate only the projection observed before checking lease ownership.

    The heartbeat may lose its acknowledgement after another worker acquires
    the lease. Snapshot CAS prevents that former worker clearing the winner's
    attempt or completed observation after the await returns.
    """
    collection = db[SNAPCHAT_DAILY_PROJECTIONS_COLLECTION]
    previous = await collection.find_one(identity, {"_id": 1, "sync_run_id": 1,
        "generated_at": 1, "operational_attempt_run_id": 1, "operational_attempt_owner_id": 1})
    if previous is None:
        return False
    await heartbeat({})
    predicate = {**identity, "_id": previous["_id"],
        **{key: previous.get(key) for key in ("sync_run_id", "generated_at",
            "operational_attempt_run_id", "operational_attempt_owner_id")}}
    result = await collection.update_one(predicate, {
        "$unset": {"operational_observation": "", "operational_hours": ""},
        "$set": {"operational_attempt_run_id": sync_run_id, "operational_attempt_owner_id": owner_id}})
    return result.matched_count == 1


def _parse_date(value: date | str | None, *, field: str) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise ValueError(f"{field} must use YYYY-MM-DD") from exc


def _date_range(
    date_from: date | str | None,
    date_to: date | str | None,
    *,
    now: datetime,
) -> list[date]:
    riyadh_today = now.astimezone(ZoneInfo(RIYADH_TIMEZONE)).date()
    start = _parse_date(date_from, field="date_from")
    end = _parse_date(date_to, field="date_to")
    if (start is None) != (end is None):
        raise ValueError("date_from and date_to must be supplied together")
    if start is None:
        start, end = riyadh_today - timedelta(days=1), riyadh_today
    assert end is not None
    if end < start:
        raise ValueError("date_to must be on or after date_from")
    if end > riyadh_today:
        raise ValueError("future Snapchat reporting dates are not allowed")
    count = (end - start).days + 1
    if count > MAX_SYNC_DAYS:
        raise ValueError(f"Snapchat reporting range cannot exceed {MAX_SYNC_DAYS} days")
    if start < riyadh_today - timedelta(days=MAX_SYNC_DAYS - 1):
        raise ValueError(f"Snapchat sync is limited to the latest {MAX_SYNC_DAYS} Riyadh dates")
    return [start + timedelta(days=offset) for offset in range(count)]


def _ceil_current_hour(value: datetime) -> datetime:
    current = value.astimezone(timezone.utc)
    floor = current.replace(minute=0, second=0, microsecond=0)
    return floor + timedelta(hours=1)


def _sync_window(
    report_dates: list[date],
    *,
    account_timezone: str,
    now: datetime,
) -> tuple[datetime, datetime]:
    first, last = report_dates[0], report_dates[-1]
    account_start, _ = business_day_window(first, account_timezone)
    _, account_end = business_day_window(last, account_timezone)
    riyadh_start, _ = business_day_window(first, RIYADH_TIMEZONE)
    _, riyadh_end = business_day_window(last, RIYADH_TIMEZONE)
    start = min(account_start, riyadh_start)
    end = max(account_end, riyadh_end)
    current_cap = _ceil_current_hour(now)
    if end > current_cap:
        end = current_cap
    if end <= start:
        raise ValueError("Snapchat sync window is empty")
    return start, end


class SnapchatV2SyncPipeline:
    def __init__(
        self,
        db: Any,
        *,
        now: Callable[[], datetime] = _utcnow,
        connection_manager: SnapchatConnectionManager | None = None,
        client_factory: Callable[..., SnapchatV2Client] | None = None,
    ) -> None:
        self.db = db
        self.now = now
        self.connection = connection_manager or SnapchatConnectionManager(db, now=now)
        self.client_factory = client_factory

    def _client(self, user_id: str) -> SnapchatV2Client:
        if self.client_factory is not None:
            return self.client_factory(self.db, str(user_id))
        return SnapchatV2Client(
            self.db,
            str(user_id),
            token_store=self.connection.tokens,
            now=self.now,
        )

    async def _heartbeat(
        self,
        *,
        user_id: str,
        ad_account_id: str,
        owner_id: str,
        sync_run_id: str,
        heartbeat_lock: asyncio.Lock,
    ) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            await self._heartbeat_once(
                user_id=user_id,
                ad_account_id=ad_account_id,
                owner_id=owner_id,
                sync_run_id=sync_run_id,
                heartbeat_lock=heartbeat_lock,
            )

    async def _heartbeat_once(
        self,
        *,
        user_id: str,
        ad_account_id: str,
        owner_id: str,
        sync_run_id: str,
        heartbeat_lock: asyncio.Lock,
    ) -> None:
        async with heartbeat_lock:
            await heartbeat_lease(
                self.db,
                user_id,
                ad_account_id,
                owner_id,
                now=self.now,
            )
            alive = await heartbeat_sync_run(
                self.db,
                sync_run_id,
                owner_id=owner_id,
                now=self.now,
            )
            if not alive:
                raise RuntimeError("Snapchat V2 sync run heartbeat was rejected")

    async def _sync_identities(
        self,
        client: SnapchatV2Client,
        *,
        user_id: str,
        account_id: str,
        sync_run_id: str,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        summary: dict[str, Any] = {}
        errors: list[dict[str, Any]] = []
        captured = _CapturedCatalogGeneration(user_id, account_id, sync_run_id)
        for entity_type in ("campaign", "ad_squad", "ad"):
            await update_sync_stage(
                self.db,
                sync_run_id,
                f"identity_{entity_type}",
                details={"entity_type": entity_type},
                now=self.now,
            )
            try:
                fetched = await client.fetch_entities(account_id, entity_type)
                captured.capture(entity_type, fetched)
                captured.begin_save(entity_type)
                saved = await sync_entities(
                    self.db,
                    user_id=user_id,
                    ad_account_id=account_id,
                    entity_type=entity_type,
                    rows=fetched["rows"],
                    sync_run_id=sync_run_id,
                    now=self.now(),
                )
                captured.saved(entity_type, saved)
                summary[entity_type] = {
                    **saved,
                    "coverage": fetched["coverage"],
                }
                if entity_type == "campaign":
                    scope = _current_campaign_catalog_scope(fetched, account_id)
                    if scope is not None:
                        summary["_campaign_catalog_scope"] = scope
            except Exception as exc:  # noqa: BLE001
                captured.failed(entity_type)
                errors.append(
                    {
                        "level": entity_type,
                        "code": str(getattr(exc, "code", type(exc).__name__))[:96],
                        "retryable": bool(getattr(exc, "retryable", False)),
                    }
                )
                summary[entity_type] = {
                    "rows_saved": 0,
                    "coverage": {
                        "status": "incomplete",
                        "data_state": "unknown_incomplete",
                    },
                }
        await set_level_status(
            self.db,
            sync_run_id,
            "identity",
            "complete" if not errors else "partial",
            coverage={
                "status": "complete" if not errors else "partial",
                "errors": errors,
            },
            now=self.now,
        )
        summary["captured_catalog_generation"] = captured.snapshot()
        return summary, errors

    async def _sync_breakdown_performance(
        self,
        client: SnapchatV2Client,
        *,
        user_id: str,
        account: dict[str, Any],
        sync_run_id: str,
        entity_type: str,
        campaign_rows: list[dict[str, Any]],
        start_utc: datetime,
        end_utc: datetime,
        action_report_time: str,
        report_dates: list[date] | None = None,
        report_campaign_ids: list[str] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        # Request real child reports for the exact parent scope. Membership
        # alone never creates facts or a complete zero-performance observation.
        campaign_ids = _campaign_scope_ids(campaign_rows, report_campaign_ids)
        parent_lookup: dict[str, str] = {}
        if entity_type == "ad":
            identities = await list_entities(
                self.db,
                user_id=user_id,
                ad_account_id=str(account["ad_account_id"]),
                entity_type="ad",
                active_only=False,
                limit=20_000,
            )
            parent_lookup = {
                str(row.get("external_id") or "")
                .strip(): str(row.get("ad_squad_id") or "")
                .strip()
                for row in identities
                if str(row.get("external_id") or "").strip()
                and str(row.get("ad_squad_id") or "").strip()
            }
        await update_sync_stage(
            self.db,
            sync_run_id,
            f"{entity_type}_performance_fetch",
            details={"campaigns_with_activity": len(campaign_ids)},
            now=self.now,
        )
        try:
            selected_dates = list(report_dates or [])
            if not selected_dates:
                account_zone = ZoneInfo(str(account.get("timezone") or "UTC"))
                first = start_utc.astimezone(account_zone).date()
                last = (
                    (end_utc - timedelta(microseconds=1))
                    .astimezone(account_zone)
                    .date()
                )
                selected_dates = [
                    first + timedelta(days=offset)
                    for offset in range((last - first).days + 1)
                ]
            performance = await client.fetch_breakdown_daily_total_facts(
                account,
                campaign_ids=campaign_ids,
                entity_type=entity_type,
                report_dates=selected_dates,
                sync_run_id=sync_run_id,
                action_report_time=action_report_time,
                ad_squad_by_ad_id=parent_lookup,
            )
            report_coverage = performance.get("coverage") or {}
            expected = report_coverage.get("expected_requests")
            completed = report_coverage.get("completed_requests")
            if (report_coverage.get("status") != "complete"
                    or (entity_type == "campaign" and performance["rows"] and not (
                        type(expected) is int and expected > 0
                        and type(completed) is int and completed >= expected))):
                raise SnapchatClientError(
                    f"snapchat_{entity_type}_report_coverage_incomplete",
                    "Snapchat report coverage does not prove the returned fact scope.",
                    coverage=report_coverage,
                )
            if entity_type in {"ad_squad", "ad"} and not performance["rows"]:
                raise SnapchatClientError(
                    f"snapchat_{entity_type}_zero_performance_proof_unavailable",
                    "The provider returned no child facts; committed zero-performance proof is not represented.",
                    coverage={**report_coverage, "provider_data_state": report_coverage.get("data_state")},
                )
            write = await upsert_total_facts(
                self.db,
                performance["rows"],
                now=self.now(),
            )
            coverage = {
                **dict(performance.get("coverage") or {}),
                "campaigns_requested": len(campaign_ids),
                "identity_parent_matches": len(parent_lookup),
            }
            await set_level_status(
                self.db,
                sync_run_id,
                entity_type,
                "complete",
                coverage=coverage,
                now=self.now,
            )
            result = {
                **write,
                "coverage": coverage,
            }
            if entity_type == "campaign":
                result["report_campaign_ids"] = sorted({
                    str(row.get("campaign_id") or row.get("external_id") or "").strip()
                    for row in performance["rows"]
                    if str(row.get("campaign_id") or row.get("external_id") or "").strip()
                })
            return result, None
        except Exception as exc:  # noqa: BLE001
            code = str(getattr(exc, "code", type(exc).__name__))[:96]
            coverage = {
                **dict(getattr(exc, "coverage", {}) or {}),
                "status": "partial",
                "data_state": "unknown_incomplete",
                "reason": code,
                "campaigns_requested": len(campaign_ids),
            }
            await set_level_status(
                self.db,
                sync_run_id,
                entity_type,
                "partial",
                coverage=coverage,
                now=self.now,
            )
            error = {
                "level": entity_type,
                "code": code,
                "retryable": bool(getattr(exc, "retryable", False)),
            }
            return {"rows_saved": 0, "coverage": coverage}, error

    async def run(
        self,
        user_id: str,
        ad_account_id: str | None = None,
        *,
        date_from: date | str | None = None,
        date_to: date | str | None = None,
        action_report_time: str = "conversion",
        run_type: str = "rolling_refresh",
        automatic: bool = False,
    ) -> dict[str, Any]:
        current = self.now().astimezone(timezone.utc)
        report_dates = _date_range(date_from, date_to, now=current)
        await self.connection.ensure_indexes()
        await ensure_lease_indexes(self.db)
        await ensure_sync_run_indexes(self.db)
        recovered_leases = await recover_expired_leases(self.db, now=self.now)
        recovered_runs = await recover_abandoned_sync_runs(self.db, now=self.now)

        try:
            _, account = await self.connection.validate_ready(
                str(user_id),
                ad_account_id=ad_account_id,
            )
        except SnapchatConnectionError as exc:
            return {
                "status": "failed",
                "stage": "connection_validation",
                "error": {
                    "code": exc.code,
                    "retryable": exc.retryable,
                    "needs_reauth": exc.needs_reauth,
                },
            }

        account_id = str(account["ad_account_id"])
        start_utc, end_utc = _sync_window(
            report_dates,
            account_timezone=str(account.get("timezone") or ""),
            now=current,
        )
        try:
            admission_token, _ = await governor.acquire(
                "snapchat", task_name=f"snapchat:{run_type}"
            )
        except ResourcePressure:
            # Admission refusal is pre-publish: do not acquire an account
            # lease and do not create a visible sync run.
            return {
                "status": "skipped",
                "reason": "resource_pressure",
                "retryable": True,
                "ad_account_id": account_id,
            }

        owner_id = build_owner_id()
        try:
            acquired = await acquire_lease(
                self.db,
                str(user_id),
                account_id,
                owner_id,
                now=self.now,
            )
        except BaseException:
            await governor.release(admission_token)
            raise
        if not acquired:
            await governor.release(admission_token)
            return {
                "status": "skipped",
                "reason": "lease_unavailable",
                "ad_account_id": account_id,
            }

        if automatic:
            try:
                next_due = await automatic_next_due(
                    self.db, str(user_id), account_id, now=self.now(),
                )
            except BaseException:
                await _release_lease_then_admission(
                    self.db, user_id=str(user_id), account_id=account_id,
                    owner_id=owner_id, outcome="cadence_unavailable", now=self.now,
                    admission_token=admission_token,
                )
                raise
            if next_due is not None:
                await _release_lease_then_admission(
                    self.db, user_id=str(user_id), account_id=account_id,
                    owner_id=owner_id, outcome="cadence_gate_2h", now=self.now,
                    admission_token=admission_token,
                )
                return {"status": "skipped", "reason": "cadence_gate_2h",
                        "ad_account_id": account_id, "next_due_at": next_due}

        run = new_sync_run(
            str(user_id),
            account_id,
            owner_id=owner_id,
            run_type=run_type,
            request_window={
                "start_utc": start_utc,
                "end_utc": end_utc,
                "date_from": report_dates[0].isoformat(),
                "date_to": report_dates[-1].isoformat(),
                "action_report_time": action_report_time,
            },
            now=current,
        )
        try:
            await create_sync_run(self.db, run)
        except BaseException:
            await _release_lease_then_admission(
                self.db,
                user_id=str(user_id), account_id=account_id, owner_id=owner_id,
                outcome="failed", now=self.now, admission_token=admission_token,
            )
            raise
        sync_run_id = run["sync_run_id"]
        heartbeat_lock = asyncio.Lock()
        run_metric = StageMetric(
            "snapchat_account_run", run_type=run_type, concurrency=1,
        )
        heartbeat_task = asyncio.create_task(
            self._heartbeat(
                user_id=str(user_id),
                ad_account_id=account_id,
                owner_id=owner_id,
                sync_run_id=sync_run_id,
                heartbeat_lock=heartbeat_lock,
            )
        )

        def raise_if_heartbeat_stopped() -> None:
            if heartbeat_task.done():
                if heartbeat_task.cancelled():
                    raise RuntimeError("Snapchat V2 sync heartbeat task was cancelled")
                heartbeat_error = heartbeat_task.exception()
                if heartbeat_error is not None:
                    raise heartbeat_error
                raise RuntimeError("Snapchat V2 sync heartbeat task stopped unexpectedly")

        async def publish_heartbeat(_progress: dict[str, int]) -> None:
            # The background task is intentionally independent, but its failure
            # must not be hidden while facts continue to publish.
            raise_if_heartbeat_stopped()
            await self._heartbeat_once(
                user_id=str(user_id),
                ad_account_id=account_id,
                owner_id=owner_id,
                sync_run_id=sync_run_id,
                heartbeat_lock=heartbeat_lock,
            )
            raise_if_heartbeat_stopped()

        outcome = "failed"
        client = self._client(str(user_id))
        warnings: list[dict[str, Any]] = []
        financial_committed = False
        identity_summary: dict[str, Any] = {}
        operational_summary: dict[str, Any] = {}
        try:
            # Admission happened before the lease in the shared entry-point
            # governor. This checkpoint is still safe: no provider page or
            # fact write has started yet.
            governor.safe_checkpoint()
            # A newer attempt invalidates the former short-lived observation,
            # even if this run fails before building a replacement projection.
            open_day = current.astimezone(ZoneInfo(RIYADH_TIMEZONE)).date()
            operational_identity = {"user_id": str(user_id), "provider": "snapchat_ads",
                "ad_account_id": account_id, "report_date": open_day.isoformat(),
                "projection_timezone": RIYADH_TIMEZONE, "action_report_time": action_report_time}
            if open_day in report_dates:
                await _reset_operational_observation(self.db, operational_identity,
                    sync_run_id=sync_run_id, owner_id=owner_id, heartbeat=publish_heartbeat)
            await update_sync_stage(
                self.db,
                sync_run_id,
                "connection_validation",
                "complete",
                details={"ad_account_id": account_id},
                now=self.now,
            )
            await update_sync_stage(
                self.db,
                sync_run_id,
                "hourly_performance_fetch",
                details={"window_count_policy_days": 7},
                now=self.now,
            )
            hourly = await client.fetch_hourly_facts(
                account,
                start_utc=start_utc,
                end_utc=end_utc,
                sync_run_id=sync_run_id,
                action_report_time=action_report_time,
            )
            if (hourly.get("coverage") or {}).get("status") != "complete":
                raise SnapchatClientError(
                    "snapchat_hourly_coverage_incomplete",
                    "Snapchat HOUR coverage was not complete.",
                    retryable=True,
                    coverage=hourly.get("coverage") or {},
                )

            # Last cancellation fence before the first authoritative write.
            # After upsert_hourly_facts begins, this run completes its coherent
            # publish unit until staging/commit gates arrive in PR 3.
            governor.safe_checkpoint()

            await update_sync_stage(
                self.db,
                sync_run_id,
                "hourly_fact_publish",
                details={"rows_received": len(hourly["rows"])},
                now=self.now,
            )
            fact_write = await upsert_hourly_facts(
                self.db,
                hourly["rows"],
                now=self.now(),
                on_batch_persisted=publish_heartbeat,
            )
            # Fence financial completion even for a valid zero-row payload and
            # close the recovery race between the final batch and level status.
            await publish_heartbeat(
                {
                    "batch_rows": 0,
                    "batches_complete": fact_write["write_batches"],
                    "batches_total": fact_write["write_batches"],
                    "rows_persisted": fact_write["rows_saved"],
                    "rows_total": fact_write["rows_received"],
                }
            )
            await set_level_status(
                self.db,
                sync_run_id,
                "financial",
                "complete",
                coverage=hourly["coverage"],
                now=self.now,
            )
            financial_committed = True
            await set_level_status(
                self.db,
                sync_run_id,
                "campaign",
                "complete",
                coverage={
                    **hourly["coverage"],
                    "campaign_rows": len(hourly["campaign_rows"]),
                },
                now=self.now,
            )
            # Publish Ads Manager-compatible campaign DAY facts before the
            # large identity catalog. Production accounts can have more than
            # ten thousand Ads; campaign outcome parity must not depend on the
            # request budget consumed by identity discovery or child levels.
            total_report_dates = report_dates[-7:]
            breakdown_summary: dict[str, Any] = {}
            campaign_summary, campaign_error = await self._sync_breakdown_performance(
                client,
                user_id=str(user_id),
                account=account,
                sync_run_id=sync_run_id,
                entity_type="campaign",
                campaign_rows=hourly["campaign_rows"],
                start_utc=start_utc,
                end_utc=end_utc,
                action_report_time=action_report_time,
                report_dates=total_report_dates,
            )
            # Scope is handed off only after the DAY response and its fact
            # publication succeed. Keep the ID list out of persisted summaries.
            report_campaign_ids = campaign_summary.pop("report_campaign_ids", [])
            breakdown_summary["campaign"] = campaign_summary
            if campaign_error:
                warnings.append(campaign_error)

            # Refresh names and parent identities after the account-level
            # campaign report. Identity freshness is useful for presentation,
            # but it is not allowed to gate the headline purchase total.
            identity_summary, identity_errors = await self._sync_identities(
                client,
                user_id=str(user_id),
                account_id=account_id,
                sync_run_id=sync_run_id,
            )
            warnings.extend(identity_errors)
            # IDs exist only in this run's local handoff. Do not persist or
            # expose them in summaries, diagnostics, empty proofs or logs.
            catalog_scope = identity_summary.pop("_campaign_catalog_scope", None)
            child_scope_error = None
            if (not campaign_error and not report_campaign_ids
                    and complete_empty_response(campaign_summary.get("coverage") or {})
                    and isinstance(catalog_scope, dict)
                    and catalog_scope.get("ad_account_id") == account_id
                    and catalog_scope.get("campaign_ids")):
                fallback_ids = _campaign_scope_ids(hourly["campaign_rows"], catalog_scope["campaign_ids"])
                try:
                    client.preflight_child_total_scope(fallback_ids, total_report_dates)
                    report_campaign_ids = fallback_ids
                except SnapchatClientError as exc:
                    child_scope_error = exc
            empty_proof = empty_hierarchy_proof(
                account, total_report_dates, action_report_time,
                campaign_summary, identity_summary,
            ) if not campaign_error and not hourly["campaign_rows"] else None
            # Exact account-day hierarchy facts are the intelligence/read surface,
            # not the financial source. Bound each rolling run to seven days
            # so large historical backfills cannot exhaust Snapchat's request
            # budget; older days retain their previously persisted TOTAL rows
            # and hourly facts remain available as the safe fallback.
            for entity_type in ("ad_squad", "ad"):
                if child_scope_error is not None:
                    coverage = dict(child_scope_error.coverage or {})
                    await set_level_status(self.db, sync_run_id, entity_type, "partial",
                                           coverage=coverage, now=self.now)
                    breakdown_summary[entity_type] = {"rows_saved": 0, "coverage": coverage}
                    warnings.append({"level": entity_type, "code": child_scope_error.code, "retryable": False})
                    continue
                if empty_proof is not None:
                    # No synthetic child facts or requests: all three complete
                    # catalogs are empty and bounded DAY stats confirm no data.
                    coverage = {"status": "complete", "data_state": "confirmed_no_data",
                                "proof_source": "complete_empty_catalog_and_account_day"}
                    await set_level_status(self.db, sync_run_id, entity_type, "complete",
                                           coverage=coverage, now=self.now)
                    breakdown_summary[entity_type] = {"rows_saved": 0, "coverage": coverage}
                    continue
                level_summary, level_error = await self._sync_breakdown_performance(
                    client,
                    user_id=str(user_id),
                    account=account,
                    sync_run_id=sync_run_id,
                    entity_type=entity_type,
                    campaign_rows=hourly["campaign_rows"],
                    start_utc=start_utc,
                    end_utc=end_utc,
                    action_report_time=action_report_time,
                    report_dates=total_report_dates,
                    report_campaign_ids=report_campaign_ids,
                )
                breakdown_summary[entity_type] = level_summary
                if level_error:
                    warnings.append(level_error)
                # Once authoritative publishing begins, finish the coherent
                # run unit. Page/entity cancellation requires staging and is
                # intentionally deferred until that commit gate exists.

            await update_sync_stage(
                self.db,
                sync_run_id,
                "projection_build",
                details={"report_days": len(report_dates)},
                now=self.now,
            )
            projections = await build_and_persist_daily_projections(
                self.db,
                user_id=str(user_id),
                account=account,
                report_dates=report_dates,
                action_report_time=action_report_time,
                coverage=hourly["coverage"],
                sync_run_id=sync_run_id,
                now=self.now(),
            )
            by_key = {
                (row["report_date"], row["projection_timezone"]): row
                for row in projections
            }
            if open_day in report_dates:
                # A first-ever projection did not exist at the reset above.
                # Never replace a newer worker's attempt marker.
                await self.db[SNAPCHAT_DAILY_PROJECTIONS_COLLECTION].update_one(
                    {**operational_identity, "sync_run_id": sync_run_id,
                        "operational_attempt_run_id": {"$in": [None, sync_run_id]},
                        "operational_attempt_owner_id": {"$in": [None, owner_id]}},
                    {"$set": {"operational_attempt_run_id": sync_run_id,
                        "operational_attempt_owner_id": owner_id},
                     "$unset": {"operational_observation": "", "operational_hours": ""}})

            await update_sync_stage(
                self.db,
                sync_run_id,
                "reconciliation",
                now=self.now,
            )
            reconciliations: list[dict[str, Any]] = []
            for report_date in report_dates:
                account_projection = by_key[
                    (report_date.isoformat(), str(account["timezone"]))
                ]
                dashboard_projection = by_key[
                    (report_date.isoformat(), RIYADH_TIMEZONE)
                ]
                window_start = dashboard_projection["window_start_utc"]
                window_end = dashboard_projection["window_end_utc"]
                current_open = window_start <= current < window_end
                try:
                    provider_total = await fetch_provider_total(
                        client,
                        account,
                        start_utc=window_start,
                        end_utc=window_end,
                        action_report_time=action_report_time,
                    )
                    reconciliation = await reconcile_day(
                        self.db,
                        user_id=str(user_id),
                        account=account,
                        report_date=report_date,
                        provider_total=provider_total,
                        snap_page_projection=account_projection,
                        dashboard_projection=dashboard_projection,
                        action_report_time=action_report_time,
                        current_open_hour=current_open,
                        sync_run_id=sync_run_id,
                        now=self.now(),
                    )
                    reconciliations.append(reconciliation)
                    if not reconciliation.get("reconciled"):
                        warnings.append(
                            {
                                "level": "reconciliation",
                                "date": report_date.isoformat(),
                                "reason_codes": reconciliation.get("reason_codes")
                                or [],
                            }
                        )
                except Exception as exc:  # noqa: BLE001
                    warnings.append(
                        {
                            "level": "reconciliation",
                            "date": report_date.isoformat(),
                            "code": str(getattr(exc, "code", type(exc).__name__))[:96],
                            "retryable": bool(getattr(exc, "retryable", False)),
                        }
                    )
                # Do not cancel between authoritative daily writes without a
                # staging/commit gate; pressure remains observable in metrics.

            # Spend-only observations never enter canonical hourly facts or
            # campaign/conversion metrics. The optional current-day UI path
            # cannot turn a financially incomplete source run into complete.
            open_projection = by_key.get((open_day.isoformat(), RIYADH_TIMEZONE))
            if open_projection and not open_projection.get("source_fact_count"):
                try:
                    observation = await fetch_current_operational_hours(
                        client, account, report_date=open_day, sync_run_id=sync_run_id,
                        now=self.now(), projection_generated_at=open_projection["generated_at"],
                        owner_id=owner_id, action_report_time=action_report_time)
                    await publish_heartbeat({})
                    result = await self.db[SNAPCHAT_DAILY_PROJECTIONS_COLLECTION].update_one(
                        {**operational_identity, "sync_run_id": sync_run_id,
                            "generated_at": open_projection["generated_at"],
                            "operational_attempt_run_id": sync_run_id,
                            "operational_attempt_owner_id": owner_id}, {"$set": observation})
                    operational_summary = {"status": "complete" if result.matched_count == 1 else "superseded"}
                except Exception as exc:  # optional observation fails closed
                    operational_summary = {"status": "unavailable", "code": str(getattr(exc, "code", type(exc).__name__))[:96]}

            summary = {
                "date_from": report_dates[0].isoformat(),
                "date_to": report_dates[-1].isoformat(),
                "ad_account_id": account_id,
                "action_report_time": action_report_time,
                "rows_received": fact_write["rows_received"],
                "rows_saved": fact_write["rows_saved"],
                "campaign_rows": len(hourly["campaign_rows"]),
                "account_rows": len(hourly["account_rows"]),
                "breakdown_performance": breakdown_summary,
                "empty_hierarchy_proof": empty_proof,
                "provider_calls": client.provider_calls,
                "request_windows": hourly["request_windows"],
                "identity": identity_summary,
                "operational_observation": operational_summary,
                "reconciliation_days": len(reconciliations),
                "reconciled_days": sum(
                    bool(row.get("reconciled")) for row in reconciliations
                ),
                "warnings": warnings,
                "recovered_leases": recovered_leases,
                "recovered_runs": recovered_runs,
                "shadow_mode": True,
                "ui_switched": False,
            }
            await complete_sync_run(
                self.db,
                sync_run_id,
                summary=summary,
                now=self.now,
            )
            finished = (
                await self.db["mezan_snapchat_sync_runs_v2"].find_one(
                    {"sync_run_id": sync_run_id},
                    {"_id": 0, "status": 1},
                )
                or {}
            )
            outcome = str(finished.get("status") or "partial")
            if outcome == "complete":
                await publish_committed_totals(self.db, sync_run_id)
            success_at = self.now().astimezone(timezone.utc)
            await self.db["mezan_snapchat_connections_v2"].update_one(
                {"user_id": str(user_id), "provider": "snapchat_ads"},
                {
                    "$set": {
                        "financial_last_success_at": success_at,
                        "last_sync_run_id": sync_run_id,
                        "last_sync_status": outcome,
                        "next_due_at": success_at + timedelta(seconds=shadow_interval_seconds()),
                        "updated_at": success_at,
                    }
                },
                upsert=True,
            )
            return {
                "status": outcome,
                "sync_run_id": sync_run_id,
                "summary": summary,
            }
        except CooperativeCancellation:
            outcome = "skipped"
            now = self.now().astimezone(timezone.utc)
            await self.db["mezan_snapchat_sync_runs_v2"].update_one(
                {"sync_run_id": sync_run_id},
                {"$set": {
                    "status": "skipped",
                    "reason": "resource_pressure",
                    "retryable": True,
                    "finished_at": now,
                    "updated_at": now,
                }},
            )
            return {
                "status": "skipped",
                "reason": "resource_pressure",
                "retryable": True,
                "sync_run_id": sync_run_id,
            }
        except Exception as exc:  # noqa: BLE001
            if not financial_committed:
                await set_level_status(
                    self.db,
                    sync_run_id,
                    "financial",
                    "failed",
                    coverage=getattr(exc, "coverage", None)
                    or {
                        "status": "incomplete",
                        "data_state": "unknown_incomplete",
                        "reason": str(getattr(exc, "code", type(exc).__name__))[:96],
                    },
                    now=self.now,
                )
            await fail_sync_run(
                self.db,
                sync_run_id,
                exc,
                stage=(
                    "post_financial_sync_failed"
                    if financial_committed
                    else "financial_sync_failed"
                ),
                now=self.now,
            )
            await self.db["mezan_snapchat_connections_v2"].update_one(
                {"user_id": str(user_id), "provider": "snapchat_ads"},
                {
                    "$set": {
                        "last_sync_run_id": sync_run_id,
                        "last_sync_status": "failed",
                        "last_error_code": str(
                            getattr(exc, "code", type(exc).__name__)
                        )[:96],
                        "updated_at": self.now().astimezone(timezone.utc),
                    }
                },
                upsert=True,
            )
            return {
                "status": "failed",
                "sync_run_id": sync_run_id,
                "error": {
                    "code": str(getattr(exc, "code", type(exc).__name__))[:96],
                    "retryable": bool(getattr(exc, "retryable", False)),
                    "needs_reauth": bool(getattr(exc, "needs_reauth", False)),
                },
            }
        finally:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                pass
            await _release_lease_then_admission(
                self.db,
                user_id=str(user_id), account_id=account_id, owner_id=owner_id,
                outcome=outcome, now=self.now, admission_token=admission_token,
            )
            run_metric.finish(status=outcome)


__all__ = ["MAX_SYNC_DAYS", "SnapchatV2SyncPipeline"]
