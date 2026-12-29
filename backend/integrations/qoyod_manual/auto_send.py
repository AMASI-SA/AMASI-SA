"""Plan-B automatic Qoyod sender.

This worker deliberately reuses :func:`manual_send_one`, the production path
that was proven by the closed four-order canary.  It does not call the legacy
Qoyod pipeline.  The existing Qoyod settings switches are the control plane:

* ``enabled`` and ``auto_send`` must be true;
* ``dry_run_mode`` must be false;
* new automatic work may start from the three approved Salla states:
  ``completed``, ``in_delivery``/``delivering``, or ``delivered``;
* the final live Salla check revalidates the same closed three-state policy
  immediately before every external write;
* the legacy pipeline must remain frozen;
* a successful closed canary must exist before the settings can arm it.

Safety properties:

* orders are processed sequentially in small batches;
* the manual sender's per-order lock and Qoyod reference lookup provide the
  duplicate barrier;
* COD keeps the manual sender invariant (invoice only, never a receipt);
* every order-specific failure is isolated for manual review while later
  orders continue;
* infrastructure and unknown errors never turn ``auto_send`` off; a failure
  with an order number is quarantined, while a round-level failure is retried
  on the next two-hour cycle (or an explicit owner-started cycle);
* every mutating run is written to ``qoyod_manual_auto_runs`` before the first
  external request.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from pymongo.errors import DuplicateKeyError

from integrations.qoyod.credentials import get_api_key
from integrations.qoyod.candidate_orders import (
    API_STATUS_TO_KEY,
    UNIFIED_CANDIDATE_AUTO_FLAG,
    build_candidate_audit,
)
from integrations.qoyod.eligible_orders import QOYOD_SYNC_START_DATE
from integrations.qoyod_manual.canary_batch import SAFE_ALREADY_SENT_CODES
from integrations.qoyod_manual.send import (
    ManualSendRefused,
    begin_shared_manual_qoyod_client,
    end_shared_manual_qoyod_client,
    manual_send_one,
)
from salla_integration.sync import resync_single_order
from .auto_cycle import INTERVAL_SECONDS, POLL_SECONDS

logger = logging.getLogger(__name__)

_TENANT = "main"
_WORKER_TASK: Optional[asyncio.Task] = None
_LAST_RUN_AT: Optional[datetime] = None
_LAST_RUN_OK = True
_LAST_ROUND: dict[str, Any] = {}
_AUDIT_FINISH_TIMEOUT_SECONDS = 3
_ABANDONED_RUN_AGE_SECONDS = 15 * 60
_ABANDONED_RUN_PAGE = 20


class _RunCheckpointFailed(RuntimeError):
    """Known provider outcomes must not be reclassified after storage failure."""

# Settings store the exact Salla slug selected by the operator.  Salla can
# expose the in-delivery state under more than one equivalent slug, so map the
# closed approved list to the three keys used to partition the single unified
# candidate snapshot. Nothing outside these aliases can arm the worker.
_TRIGGER_TO_PENDING_STATUS = {
    "completed": "completed",
    "تم التنفيذ": "completed",
    "تم التجهيز": "completed",
    "in_delivery": "in_delivery",
    "in delivery": "in_delivery",
    "shipping": "in_delivery",
    "delivering": "in_delivery",
    "جاري_التوصيل": "in_delivery",
    "جاري التوصيل": "in_delivery",
    "جارٍ التوصيل": "in_delivery",
    "delivered": "delivered",
    "تم التوصيل": "delivered",
}

_PENDING_STATUS_NATIVE_VALUES = {
    "completed": frozenset({"completed", "تم التنفيذ", "تم التجهيز"}),
    "in_delivery": frozenset({
        "in_delivery", "in delivery", "shipping", "delivering",
        "جاري التوصيل", "جارٍ التوصيل",
    }),
    "delivered": frozenset({"delivered", "تم التوصيل"}),
}

_CANONICAL_PENDING_STATUSES = ("completed", "in_delivery", "delivered")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _capabilities(settings: dict) -> dict:
    value = settings.get("capabilities") or {}
    return value if isinstance(value, dict) else {}


def _configured_pending_statuses(settings: dict) -> list[str]:
    """Resolve saved Salla trigger slugs to the closed Plan-B status keys."""
    resolved: list[str] = []
    for raw in list(settings.get("invoice_trigger_statuses") or []):
        if not isinstance(raw, str):
            continue
        value = raw.strip().lower()
        status_key = _TRIGGER_TO_PENDING_STATUS.get(value)
        if status_key and status_key not in resolved:
            resolved.append(status_key)
    # Settings may validate safety, but they cannot silently narrow the
    # canonical candidate definition. Rollout authorization is handled by the
    # independent, default-off UNIFIED_CANDIDATE_AUTO_FLAG.
    return list(_CANONICAL_PENDING_STATUSES) if resolved else []


def _trigger_statuses_are_safe(settings: dict) -> bool:
    raw = list(settings.get("invoice_trigger_statuses") or [])
    if not raw:
        return False
    valid_count = sum(
        isinstance(value, str)
        and value.strip().lower() in _TRIGGER_TO_PENDING_STATUS
        for value in raw
    )
    return (
        valid_count == len(raw)
        and bool(_configured_pending_statuses(settings))
    )


def _pending_row_matches_status(row: dict[str, Any], status_key: str) -> bool:
    canonical_status = API_STATUS_TO_KEY.get(status_key)
    if row.get("current_status_key") and canonical_status:
        return row.get("current_status_key") == canonical_status
    native = str(row.get("salla_status") or "").strip().lower()
    return native in _PENDING_STATUS_NATIVE_VALUES.get(status_key, frozenset())


def activation_issues(
    settings: dict,
    *,
    credentials_configured: bool,
    canary_succeeded: bool,
    salla_connected: bool = True,
) -> list[dict[str, str]]:
    """Return the closed list of reasons that block live Plan-B auto-send."""
    issues: list[dict[str, str]] = []

    def add(code: str, message: str) -> None:
        issues.append({"code": code, "message": message})

    if not credentials_configured:
        add("credentials_missing", "مفتاح قيود غير محفوظ")
    if not salla_connected:
        add(
            "salla_connection_required",
            "يجب ربط متجر سلة بحساب مالك المتجر قبل تشغيل الإرسال التلقائي",
        )
    if not settings.get("legacy_pipeline_frozen"):
        add("legacy_pipeline_not_frozen", "يجب إبقاء مسار قيود القديم مجمداً")
    if not _trigger_statuses_are_safe(settings):
        add(
            "completed_trigger_required",
            "حالات الإرسال التلقائي المسموحة فقط: تم التنفيذ، جاري التوصيل، "
            "تم التوصيل",
        )
    if settings.get("trigger_once_only") is not True:
        add("trigger_once_required", "يجب تفعيل إنشاء الفاتورة مرة واحدة فقط")
    if settings.get("auto_receipt") is not True:
        add("auto_receipt_required", "يجب تفعيل إنشاء سند القبض للطلبات المدفوعة")

    caps = _capabilities(settings)
    required_caps = (
        "create_customers", "create_products",
        "create_invoices", "create_receipts",
    )
    if any(caps.get(key) is not True for key in required_caps):
        add("capabilities_required", "يجب تفعيل صلاحيات عمليات قيود الأربع")
    if not canary_succeeded:
        add("successful_canary_required", "يجب نجاح تجربة الإرسال الآلي المقيدة أولاً")
    return issues


def is_live_requested(settings: dict) -> bool:
    return bool(
        settings.get("enabled")
        and settings.get("auto_send")
        and not settings.get("dry_run_mode")
    )


def durable_auto_send_desired(settings: dict) -> bool:
    """Return the merchant's durable intent independently of runtime health.

    Older settings documents predate auto_send_desired. For those rows, the
    visible master switches are the only trustworthy evidence of an explicit
    opt-in. Once written, the durable field is authoritative so a temporary
    credential pause cannot be mistaken for an operator opt-out.
    """
    explicit = settings.get("auto_send_desired")
    if isinstance(explicit, bool):
        return explicit
    return bool(settings.get("enabled") and settings.get("auto_send"))


_CREDENTIAL_PAUSE_REASONS = frozenset({
    "credentials_removed",
    "credentials_invalid_or_expired",
    "credentials_unverified",
})


def credential_pause_patch(
    settings: dict,
    *,
    reason: str,
    now_iso: str,
    error: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Build the fail-closed runtime pause without erasing operator intent."""
    return {
        "auto_send_desired": durable_auto_send_desired(settings),
        "enabled": False,
        "auto_send": False,
        UNIFIED_CANDIDATE_AUTO_FLAG: False,
        "plan_b_auto_send_armed_at": None,
        "plan_b_auto_send_disabled_at": now_iso,
        "plan_b_auto_send_disabled_reason": reason,
        "plan_b_auto_send_last_error": error,
        "updated_at": now_iso,
    }


def credential_recovery_plan(
    settings: dict,
    *,
    readiness_issues: list[dict[str, str]],
    orders_user_id: str,
    actor: str,
    canary_run_id: Optional[str],
    now_iso: str,
) -> dict[str, Any]:
    """Plan a credential-triggered resume; never mutate or bypass readiness."""
    desired = durable_auto_send_desired(settings)
    if not desired:
        return {
            "requested": False,
            "resumed": False,
            "reason": "operator_intent_disabled",
            "issues": [],
            "settings_patch": {},
        }

    issues = list(readiness_issues)
    if settings.get("dry_run_mode") is True:
        issues.append({
            "code": "dry_run_enabled",
            "message": "يجب إيقاف الوضع التجريبي قبل استئناف الإرسال التلقائي",
        })
    if issues:
        return {
            "requested": True,
            "resumed": False,
            "reason": "readiness_failed",
            "issues": issues,
            "settings_patch": {},
        }

    patch = {
        "auto_send_desired": True,
        "enabled": True,
        "auto_send": True,
        "dry_run_mode": False,
        UNIFIED_CANDIDATE_AUTO_FLAG: True,
        "plan_b_auto_send_armed_at": now_iso,
        "plan_b_auto_send_orders_user_id": str(orders_user_id),
        "plan_b_auto_send_actor": str(actor),
        "plan_b_auto_send_canary_run_id": canary_run_id,
        "plan_b_auto_send_disabled_at": None,
        "plan_b_auto_send_disabled_reason": None,
        "plan_b_auto_send_last_error": None,
        "plan_b_auto_send_last_recovery": {
            "reason": "credentials_verified",
            "recovered_at": now_iso,
        },
        "updated_at": now_iso,
    }
    candidate = {**settings, **patch}
    if not is_live_requested(candidate):
        raise ValueError("credential recovery produced a non-live state")
    return {
        "requested": True,
        "resumed": True,
        "reason": "credentials_verified",
        "issues": [],
        "settings_patch": patch,
    }


def is_armed(settings: dict) -> bool:
    """Cheap runtime gate. Full validation happens when settings are saved."""
    return bool(
        is_live_requested(settings)
        and settings.get(UNIFIED_CANDIDATE_AUTO_FLAG) is True
        and settings.get("plan_b_auto_send_armed_at")
        and settings.get("plan_b_auto_send_orders_user_id")
        and settings.get("legacy_pipeline_frozen")
        and _trigger_statuses_are_safe(settings)
        and settings.get("trigger_once_only") is True
    )


def status_snapshot(settings: dict) -> dict[str, Any]:
    desired = durable_auto_send_desired(settings)
    armed = is_armed(settings)
    disabled_reason = settings.get("plan_b_auto_send_disabled_reason")
    return {
        "desired": desired,
        "requested": is_live_requested(settings),
        "armed": armed,
        "credential_paused": disabled_reason in _CREDENTIAL_PAUSE_REASONS,
        "resume_pending": bool(desired and not armed),
        "armed_at": settings.get("plan_b_auto_send_armed_at"),
        "armed_by": settings.get("plan_b_auto_send_actor"),
        "last_error": settings.get("plan_b_auto_send_last_error"),
        "disabled_reason": settings.get("plan_b_auto_send_disabled_reason"),
        "unified_candidate_auto_enabled": (
            settings.get(UNIFIED_CANDIDATE_AUTO_FLAG) is True
        ),
        "worker": liveness(),
    }


async def _current_settings(db) -> dict:
    return await db.qoyod_settings.find_one(
        {"user_id": _TENANT}, {"_id": 0},
    ) or {}


async def _recover_legacy_circuit_breaker(
    db, settings: dict[str, Any],
) -> Optional[dict[str, Any]]:
    """Re-arm any circuit breaker persisted by an older worker.

    The current policy never disables the Qoyod application for an order
    failure.  An old deployment may still have persisted a global breaker,
    so recover it atomically after re-validating the same credential, canary,
    Salla-owner and settings contract used by the activation endpoint.
    """
    last_error = settings.get("plan_b_auto_send_last_error") or {}
    error_code = str(last_error.get("code") or "").strip()
    if not (
        settings.get("enabled") is True
        and settings.get("auto_send") is False
        and settings.get("dry_run_mode") is not True
        and settings.get("plan_b_auto_send_disabled_reason")
        == "circuit_breaker"
        and bool(error_code)
    ):
        return None

    orders_user_id = str(
        settings.get("plan_b_auto_send_orders_user_id") or ""
    ).strip()
    if not orders_user_id:
        return None

    try:
        key = await get_api_key(db, _TENANT)
        canary = await db.qoyod_manual_canary_runs.find_one(
            {"status": "succeeded"},
            {"_id": 0, "run_id": 1, "finished_at": 1},
            sort=[("finished_at", -1)],
        )
        salla_integration = await db.salla_integrations.find_one(
            {"user_id": orders_user_id, "status": "connected"},
            {"_id": 0, "user_id": 1},
        )
    except Exception:
        logger.exception(
            "Plan-B legacy breaker readiness check failed"
        )
        return None

    candidate = {
        **settings,
        "auto_send": True,
        "plan_b_auto_send_armed_at": _now().isoformat(),
    }
    issues = activation_issues(
        candidate,
        credentials_configured=bool(key),
        canary_succeeded=bool(canary),
        salla_connected=bool(salla_integration),
    )
    if issues or not is_armed(candidate):
        logger.warning(
            "Plan-B legacy breaker remains stopped issues=%s",
            [issue.get("code") for issue in issues],
        )
        return None

    now = _now()
    recovered_at = now.isoformat()
    recovery_audit = {
        "reason": "legacy_global_breaker_removed",
        "previous_error_code": error_code,
        "previous_run_id": last_error.get("run_id"),
        "previous_error_at": last_error.get("at"),
        "recovered_at": recovered_at,
    }
    result = await db.qoyod_settings.update_one(
        {
            "user_id": _TENANT,
            "enabled": True,
            "auto_send": False,
            "dry_run_mode": {"$ne": True},
            "plan_b_auto_send_disabled_reason": "circuit_breaker",
            "plan_b_auto_send_last_error.code": error_code,
            "plan_b_auto_send_orders_user_id": orders_user_id,
        },
        {
            "$set": {
                "auto_send": True,
                "plan_b_auto_send_armed_at": recovered_at,
                "plan_b_auto_send_disabled_at": None,
                "plan_b_auto_send_disabled_reason": None,
                "plan_b_auto_send_last_error": None,
                "plan_b_auto_send_last_recovery": recovery_audit,
                "updated_at": now,
            },
            "$inc": {"plan_b_auto_send_recovery_count": 1},
        },
    )
    if result.modified_count != 1:
        return None

    logger.warning(
        "Plan-B automatic sender recovered legacy global breaker"
    )
    return {
        **candidate,
        "plan_b_auto_send_armed_at": recovered_at,
        "plan_b_auto_send_disabled_at": None,
        "plan_b_auto_send_disabled_reason": None,
        "plan_b_auto_send_last_error": None,
        "plan_b_auto_send_last_recovery": recovery_audit,
    }


async def _acquire_lease(db, *, seconds: int = 45) -> Optional[str]:
    """Small distributed lease so multiple web processes do not scan together."""
    now = _now()
    owner = f"plan-b-auto-{uuid.uuid4().hex}"
    lease_until = now + timedelta(seconds=seconds)
    try:
        await db.qoyod_manual_auto_worker_leases.insert_one({
            "_id": _TENANT,
            "owner": owner,
            "lease_until": lease_until,
            "acquired_at": now,
        })
        return owner
    except DuplicateKeyError:
        pass

    try:
        result = await db.qoyod_manual_auto_worker_leases.update_one(
            {
                "_id": _TENANT,
                "$or": [
                    {"lease_until": {"$lt": now}},
                    {"lease_until": {"$exists": False}},
                ],
            },
            {"$set": {
                "owner": owner,
                "lease_until": lease_until,
                "acquired_at": now,
            }},
        )
        if result.modified_count == 1:
            return owner
    except Exception:
        logger.exception("Plan-B auto-send lease acquisition failed")
    return None


async def _release_lease(db, owner: Optional[str]) -> None:
    if not owner:
        return
    try:
        await db.qoyod_manual_auto_worker_leases.update_one(
            {"_id": _TENANT, "owner": owner},
            {"$set": {"lease_until": _now(), "released_at": _now()}},
        )
    except Exception:
        logger.exception("Plan-B auto-send lease release failed")


async def _lease_is_current(db, owner):
    try:
        return bool(await db.qoyod_manual_auto_worker_leases.find_one(
            {'_id': _TENANT, 'owner': owner, 'lease_until': {'$gt': _now()}}, {'_id': 1}))
    except Exception:
        return False  # Unknown ownership may not start another financial send.


async def _renew_worker_lease(db, owner):
    while True:
        await asyncio.sleep(10)
        result = await db.qoyod_manual_auto_worker_leases.update_one(
            {'_id': _TENANT, 'owner': owner, 'lease_until': {'$gt': _now()}},
            {'$set': {'lease_until': _now() + timedelta(seconds=45)}})
        if not result.matched_count:
            return


_LIVE_STATUS_NATIVE_BY_SLUG = {
    "completed": frozenset({"", "completed", "تم التنفيذ", "تم التجهيز"}),
    "in_delivery": frozenset({
        "", "in_delivery", "in delivery", "shipping",
        "جاري التوصيل", "جارٍ التوصيل",
    }),
    "delivered": frozenset({"", "delivered", "تم التوصيل"}),
}
_LIVE_STATUS_SLUG_ALIASES = {
    "completed": "completed",
    "تم التنفيذ": "completed",
    "in_delivery": "in_delivery",
    "in delivery": "in_delivery",
    "shipping": "in_delivery",
    "delivering": "in_delivery",
    "جاري_التوصيل": "in_delivery",
    "جاري التوصيل": "in_delivery",
    "delivered": "delivered",
    "تم التوصيل": "delivered",
}


def _live_salla_status_is_eligible(canonical: dict[str, Any]) -> bool:
    """Return whether the authoritative Salla status is Qoyod-eligible.

    A non-empty canonical slug is authoritative.  ``تم التجهيز`` is a custom
    native label that is accepted only when Salla classifies it as
    ``completed``; the same label without that trusted slug stays blocked.
    This explicit pair mapping also prevents a cancelled/refunded native state
    from being accepted because of a stale or conflicting slug.
    """
    slug = str(canonical.get("order_status") or "").strip().lower()
    native = str(canonical.get("order_status_native") or "").strip()
    native_normalized = native.lower()

    if slug:
        canonical_slug = _LIVE_STATUS_SLUG_ALIASES.get(slug)
        allowed_native = _LIVE_STATUS_NATIVE_BY_SLUG.get(canonical_slug or "")
        return bool(
            allowed_native is not None
            and native_normalized in allowed_native
        )

    # Older snapshots can legitimately lack a canonical slug.  Keep this
    # fallback closed to the three exact statuses; notably, تم التجهيز is not
    # present here and therefore still requires a trusted completed slug.
    return native_normalized in {
        "completed", "تم التنفيذ",
        "in_delivery", "in delivery", "shipping",
        "جاري التوصيل", "جارٍ التوصيل",
        "delivered", "تم التوصيل",
    }


async def _still_qoyod_eligible(
    db, order_number: str, *, orders_user_id: str,
) -> bool:
    """Re-read the newest trace immediately before the external mutation.

    Only the three approved Qoyod statuses are accepted.  This function is
    shared by the manual route and automatic worker through
    :func:`_refresh_and_verify_salla_status` so their final gate cannot drift.
    """
    # Direct Salla resync snapshots are written under the authenticated
    # Orders owner id, while historical webhook traces use the MVP tenant.
    # Read both and sort by time so the authoritative snapshot created just
    # above wins over any older ``main`` row.
    row = await db.integration_inbox.find_one(
        {
            "user_id": {"$in": [_TENANT, str(orders_user_id)]},
            "salla_order_number": str(order_number),
        },
        {"_id": 0, "canonical_payload.order_status": 1,
         "canonical_payload.order_status_native": 1},
        sort=[("received_at", -1)],
    )
    if not row:
        return False
    canonical = row.get("canonical_payload") or {}
    return _live_salla_status_is_eligible(canonical)


async def _refresh_and_verify_salla_status(
    db, *, orders_user_id: str, order_number: str,
) -> tuple[bool, dict[str, Any]]:
    """Refresh the order from Salla, then apply the shared status gate.

    Automatic accounting must never rely only on a cached row: an operator
    may move the order to a cancelled/refunded state in Salla between two
    worker scans.  A failed authoritative refresh is a real preflight error
    and the caller quarantines only that order before any Qoyod mutation.
    """
    refresh = await resync_single_order(
        db,
        orders_user_id,
        order_number,
    )
    if not refresh.get("ok") or not refresh.get("found"):
        raise ManualSendRefused(
            "salla_status_refresh_failed",
            "تعذر التحقق من الحالة الحالية للطلب في سلة",
            {
                "order_number": order_number,
                "stage": refresh.get("stage"),
                "error": refresh.get("error"),
                "reason": refresh.get("reason"),
                "needs_reauth": bool(refresh.get("needs_reauth")),
            },
        )
    return await _still_qoyod_eligible(
        db,
        order_number,
        orders_user_id=orders_user_id,
    ), refresh


async def _open_quarantined_order_numbers(
    db, order_numbers: Optional[list[str]] = None,
) -> set[str]:
    query: dict[str, Any] = {"user_id": _TENANT, "status": "open"}
    if order_numbers is not None:
        normalized = [str(value) for value in order_numbers if str(value)]
        if not normalized:
            return set()
        query["order_number"] = {"$in": normalized}
    result: set[str] = set()
    cursor = db.qoyod_manual_auto_quarantines.find(
        query,
        {"_id": 0, "order_number": 1, "code": 1},
    )
    async for row in cursor:
        # A failed Salla status refresh is transient. It must never become a
        # permanent backlog exclusion; the next cycle rechecks it before any
        # Qoyod write.
        if row.get("code") == "salla_status_refresh_failed":
            continue
        result.add(str(row.get("order_number") or ""))
    return result


async def _load_candidate_rows(
    db, *, settings: dict[str, Any], orders_user_id: str,
    batch_limit: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Load one unified snapshot and select a fair, bounded worker batch.

    A round performs exactly one ``build_candidate_audit`` call for its Orders
    owner.  The three status groups, every counter, and the persisted run-audit
    metadata are derived from that same in-memory result.  No Salla request is
    made here; the selected order alone is refreshed immediately before its
    existing ``manual_send_one`` path is allowed to POST.
    """
    snapshot = await build_candidate_audit(
        db,
        orders_user_id=str(orders_user_id),
        markers_user_id=_TENANT,
        marker_user_ids=(_TENANT, str(orders_user_id)),
        from_date=QOYOD_SYNC_START_DATE,
    )
    all_candidates = [
        row for row in (snapshot.get("orders") or [])
        if row.get("worker_candidate") is True
    ]
    quarantined = await _open_quarantined_order_numbers(
        db,
        [str(row.get("order_number") or "") for row in all_candidates],
    )
    runnable_candidates = [
        row for row in all_candidates
        if str(row.get("order_number") or "") not in quarantined
    ]
    pending_statuses = _configured_pending_statuses(settings)
    candidate_groups = [
        [
            row for row in runnable_candidates
            if _pending_row_matches_status(row, pending_status)
        ]
        for pending_status in pending_statuses
    ]

    candidates: list[dict[str, Any]] = []
    seen_order_numbers: set[str] = set()
    max_group_size = max((len(group) for group in candidate_groups), default=0)
    for index in range(max_group_size):
        for group in candidate_groups:
            if index >= len(group):
                continue
            row = group[index]
            order_number = str(row.get("order_number") or "")
            if not order_number or order_number in seen_order_numbers:
                continue
            seen_order_numbers.add(order_number)
            candidates.append(row)
            if len(candidates) >= max(1, int(batch_limit)):
                break
        if len(candidates) >= max(1, int(batch_limit)):
            break

    authoritative_status_counts = {
        API_STATUS_TO_KEY[pending_status]: sum(
            _pending_row_matches_status(row, pending_status)
            for row in all_candidates
        )
        for pending_status in pending_statuses
    }
    runnable_status_counts = {
        API_STATUS_TO_KEY[pending_status]: len(group)
        for pending_status, group in zip(pending_statuses, candidate_groups)
    }
    snapshot_captured_at = snapshot.get("captured_at") or _now().isoformat()
    snapshot_fingerprint = (
        snapshot.get("snapshot_fingerprint")
        or (snapshot.get("reference_hashes") or {}).get("worker_candidates")
    )
    return candidates, {
        "authoritative_backlog_count": len(all_candidates),
        "runnable_candidate_count": len(runnable_candidates),
        "open_quarantined_candidate_count": max(
            0, len(all_candidates) - len(runnable_candidates)
        ),
        "status_candidate_count": sum(runnable_status_counts.values()),
        "batch_candidate_count": len(candidates),
        "candidate_snapshot": {
            "source_authority": snapshot.get("source_authority"),
            "orders_user_id": str(orders_user_id),
            "from_date": snapshot.get("from_date"),
            "to_date": snapshot.get("to_date"),
            "captured_at": snapshot_captured_at,
            "snapshot_fingerprint": snapshot_fingerprint,
            "status_counts": (
                snapshot.get("worker_candidate_status_counts")
                or authoritative_status_counts
            ),
            "status_display_counts": snapshot.get(
                "worker_candidate_status_display_counts"
            ) or {},
            "runnable_status_counts": runnable_status_counts,
        },
    }


def _qoyod_status_codes(value: Any) -> set[int]:
    """Extract provider HTTP status codes from nested safe error details."""
    result: set[int] = set()
    if isinstance(value, dict):
        for key, nested in value.items():
            if key == "status_code":
                try:
                    result.add(int(nested))
                except (TypeError, ValueError):
                    pass
            else:
                result.update(_qoyod_status_codes(nested))
    elif isinstance(value, (list, tuple)):
        for nested in value:
            result.update(_qoyod_status_codes(nested))
    return result


def is_transient_qoyod_failure(exc: ManualSendRefused) -> bool:
    """Return True only for network, throttle, or Qoyod 5xx failures."""
    statuses = _qoyod_status_codes(exc.extra or {})
    return any(
        status_code == 0
        or status_code == 429
        or status_code >= 500
        for status_code in statuses
    )


def is_credential_failure(exc: ManualSendRefused) -> bool:
    """Classify only missing/unauthorized credentials as a global pause."""
    if exc.code == "qoyod_credentials_missing":
        return True
    if exc.code != "qoyod_http_error":
        return False
    try:
        status_code = int((exc.extra or {}).get("status_code") or 0)
    except (TypeError, ValueError):
        return False
    return status_code in {401, 403}


async def _pause_for_credential_failure(
    db,
    *,
    settings: dict[str, Any],
    exc: ManualSendRefused,
    run_id: str,
) -> None:
    """Pause the runtime once; keep backlog rows eligible for later resume."""
    now_iso = _now().isoformat()
    status_code = (exc.extra or {}).get("status_code")
    safe_error = {
        "code": (
            "qoyod_credentials_missing"
            if exc.code == "qoyod_credentials_missing"
            else "qoyod_credentials_invalid_or_expired"
        ),
        "status_code": status_code,
        "run_id": run_id,
        "at": now_iso,
    }
    await db.qoyod_settings.update_one(
        {"user_id": _TENANT},
        {"$set": credential_pause_patch(
            settings,
            reason="credentials_invalid_or_expired",
            now_iso=now_iso,
            error=safe_error,
        )},
        upsert=True,
    )


async def _quarantine_order(
    db, *, order_number: str, exc: ManualSendRefused, run_id: str,
) -> None:
    """Persist an order-local refusal without disabling the worker."""
    now = _now()
    await db.qoyod_manual_auto_quarantines.update_one(
        {"_id": f"{_TENANT}:{order_number}"},
        {
            "$set": {
                "user_id": _TENANT,
                "order_number": order_number,
                "status": "open",
                "code": exc.code,
                "message": exc.message,
                "detail": exc.extra,
                "run_id": run_id,
                "last_seen_at": now,
            },
            "$setOnInsert": {
                "first_seen_at": now,
            },
            "$inc": {"attempt_count": 1},
        },
        upsert=True,
    )


def _result_counts(results: list[dict[str, Any]]) -> dict[str, int]:
    return {
        key: sum(row.get("outcome") == outcome for row in results)
        for key, outcome in (
            ("sent_count", "sent"), ("already_sent_count", "already_sent"),
            ("manual_review_count", "manual_review"),
            ("retry_later_count", "retry_later"),
            ("credential_paused_count", "credentials_paused"),
        )
    }


async def _hold_interrupted_order(db, *, order_number, run_id, provider_started, attempt_started_at):
    # An older abandoned audit must not reopen work that completed later.
    # Invoice-only success remains distinct from paid invoice success.
    from integrations.qoyod.unsent_orders import _is_real
    completed = await db.qoyod_manual_send_locks.find_one({
        "user_id": _TENANT, "order_number": order_number, "status": "succeeded",
        "finished_at": {"$gt": attempt_started_at},
    }, {"_id": 0, "manual_qoyod_invoice_id": 1, "manual_qoyod_payment_id": 1})
    if completed and _is_real(completed.get("manual_qoyod_invoice_id")):
        paid = _is_real(completed.get("manual_qoyod_payment_id"))
        invoice_only = False
        if not paid:
            invoice_only = bool(await db.integration_inbox.find_one({
                "salla_order_number": order_number,
                "manual_qoyod_invoice_id": completed["manual_qoyod_invoice_id"],
                "manual_send_last_status": "succeeded_invoice_only",
                "manual_send_at": {"$gt": attempt_started_at},
            }, {"_id": 1}))
        if paid or invoice_only:
            return {"order_number": order_number, "outcome": "already_sent",
                    "code": "later_send_completed", "invoice_only": invoice_only,
                    "invoice_id": completed["manual_qoyod_invoice_id"],
                    "payment_id": completed.get("manual_qoyod_payment_id")}
    refusal = ManualSendRefused(
        "automatic_run_interrupted",
        "توقفت المحاولة قبل تثبيت النتيجة؛ يحتاج الطلب إلى مراجعة المرجع "
        "في قيود قبل السماح بمحاولة جديدة.",
        {"provider_outcome_unconfirmed": bool(provider_started)},
    )
    # This code is deliberately outside the automatic retry allow-list. The
    # existing reviewed reconciliation/manual path must resolve the hold.
    collection = db.qoyod_manual_auto_quarantines
    identity = f"{_TENANT}:{order_number}"
    existing = await collection.find_one({"_id": identity})
    from qoyod_auto_unified.common import RETRYABLE_SYNC_FAILURE_CODES
    if existing and existing.get("status") == "open" and existing.get("code") not in RETRYABLE_SYNC_FAILURE_CODES:
        # Preserve the original actionable refusal rather than replacing it
        # with a less specific interruption message during stale-run repair.
        return {"order_number": order_number, "outcome": "manual_review",
                "code": existing.get("code"), "detail": existing.get("detail") or {}}
    at = (existing or {}).get("resolved_at")
    if (existing or {}).get("status") == "resolved" and isinstance(at, datetime):
        at = at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at
        started = attempt_started_at.replace(tzinfo=timezone.utc) if attempt_started_at.tzinfo is None else attempt_started_at
        if at > started:
            return {"order_number": order_number, "outcome": "manual_review",
                    "code": "later_review_evidence_preserved"}
    selector = {"_id": identity}
    if existing:
        selector.update({key: existing[key] if key in existing else {"$exists": False}
                         for key in ("status", "last_seen_at", "resolved_at")})
    now = _now()
    try:
        await collection.update_one(selector, {
            "$set": {"user_id": _TENANT, "order_number": order_number, "status": "open",
                     "code": refusal.code, "message": refusal.message, "detail": refusal.extra,
                     "run_id": run_id, "last_seen_at": now},
            "$setOnInsert": {"first_seen_at": now}, "$inc": {"attempt_count": 1},
            "$unset": {"next_retry_at": "", "recovery_class": "", "retry_scheduled_at": ""},
        }, upsert=not bool(existing))
    except DuplicateKeyError:
        # A newer review won the insert race; never overwrite its evidence.
        pass
    return {"order_number": order_number, "outcome": "manual_review",
            "code": refusal.code, "detail": refusal.extra}


async def _recover_abandoned_runs(db, owner, *, limit=_ABANDONED_RUN_PAGE):
    """Close a bounded page after exclusive lease takeover, without guessing sends.

    A new worker's exclusive lease proves prior owners cannot start more work.
    Recover their audits immediately; only legacy audits without an owner need
    the age fallback. This never unlocks an invoice or proves provider absence.
    """
    cutoff = _now() - timedelta(seconds=_ABANDONED_RUN_AGE_SECONDS)
    page_size = max(1, min(_ABANDONED_RUN_PAGE, int(limit)))
    projection = {"_id": 0, "run_id": 1, "started_at": 1, "order_numbers": 1,
                  "results": 1, "result.results": 1, "active_order_number": 1,
                  "cycle_id": 1, "lease_owner": 1}
    audits = []
    # Prioritize known lease takeovers so a large historical backlog cannot
    # postpone the hold for a request interrupted just before this worker won.
    for selector, index in (
        ({"lease_owner": {"$type": "string", "$nin": ["", owner]}},
         "qoyod_manual_auto_runs_takeover"),
        ({"lease_owner": {"$in": [None, ""]}, "started_at": {"$lt": cutoff}},
         "qoyod_manual_auto_runs_legacy_recovery"),
    ):
        remaining = page_size - len(audits)
        if not remaining:
            break
        audits.extend(await db.qoyod_manual_auto_runs.find(
            {"status": "in_progress", **selector}, projection,
        ).hint(index).sort("started_at", 1).limit(remaining).max_time_ms(2000).to_list(length=remaining))
    recovered = 0
    for audit in audits:
        if not await _lease_is_current(db, owner):
            break
        run_id = audit.get("run_id")
        if not run_id:
            continue
        results = list(audit.get("results") or (audit.get("result") or {}).get("results") or [])
        known = {str(row.get("order_number")) for row in results}
        # New audits identify the exact interrupted order. Historical audits
        # lack that evidence, so an unrecorded outcome must remain uncertain.
        unresolved = ([audit["active_order_number"]] if audit.get("active_order_number")
                      else [] if "active_order_number" in audit
                      else audit.get("order_numbers") or [])
        for reference in unresolved:
            reference = str(reference)
            if reference and reference not in known:
                results.append(await _hold_interrupted_order(
                    db, order_number=reference, run_id=run_id, provider_started=True,
                    attempt_started_at=audit["started_at"]))
                known.add(reference)
        from .cycle_manifest import CURRENT_CYCLE, record_results
        cycle = CURRENT_CYCLE.get()
        if cycle and cycle.get("cycle_id") == audit.get("cycle_id"):
            await record_results(db, {"results": results})
        finished_at = _now()
        result = {"ok": False, "status": "interrupted", "run_id": run_id,
                  "reason": "abandoned_run", "results": results,
                  "finished_at": finished_at.isoformat(), **_result_counts(results)}
        updated = await db.qoyod_manual_auto_runs.update_one(
            {"run_id": run_id, "status": "in_progress", "started_at": audit["started_at"],
             "lease_owner": audit["lease_owner"] if "lease_owner" in audit else {"$exists": False}},
            {"$set": {"status": "interrupted", "finished_at": finished_at,
                      "result": result, "results": results,
                      "active_order_number": None}},
        )
        recovered += int(updated.modified_count == 1)
    return recovered


async def _recover_abandoned_audit_page(db):
    """Repair metadata during a financial cooldown under the same worker lease."""
    owner = await _acquire_lease(db)
    if not owner:
        return 0
    try:
        # This page cannot send. Its wall-time budget stays below the 45-second
        # lease, and each audit additionally checks current ownership.
        return await asyncio.wait_for(_recover_abandoned_runs(db, owner), timeout=10)
    finally:
        await _release_lease(db, owner)


async def run_once(db, *, batch_limit: int = 5) -> dict[str, Any]:
    """Run one bounded, sequential automatic-send round."""
    global _LAST_RUN_AT, _LAST_RUN_OK, _LAST_ROUND
    settings = await _current_settings(db)
    if settings.get(UNIFIED_CANDIDATE_AUTO_FLAG) is not True:
        result = {
            "ok": True,
            "status": "unified_auto_rollout_disabled",
            "sent_count": 0,
            "candidate_count": 0,
        }
        _LAST_RUN_OK = True
        _LAST_ROUND = result
        _LAST_RUN_AT = _now()
        return result
    recovered = await _recover_legacy_circuit_breaker(db, settings)
    if recovered is not None:
        settings = recovered
    if not is_armed(settings):
        result = {"ok": True, "status": "not_armed", "sent_count": 0}
        _LAST_RUN_OK = True
        _LAST_ROUND = result
        _LAST_RUN_AT = _now()
        return result

    owner = await _acquire_lease(db)
    if not owner:
        result = {"ok": True, "status": "lease_busy", "sent_count": 0}
        _LAST_RUN_OK = True
        _LAST_ROUND = result
        _LAST_RUN_AT = _now()
        return result

    client_scope_token = None
    run_id = None
    audit_inserted = False
    results: list[dict[str, Any]] = []
    result = None
    active_order_number = None
    provider_started = False
    candidate_counts = {}
    started_at = None
    lease_heartbeat = asyncio.create_task(_renew_worker_lease(db, owner))

    async def record_result(row):
        nonlocal active_order_number
        results.append(row)
        try:
            saved = await db.qoyod_manual_auto_runs.update_one(
                {"run_id": run_id, "status": "in_progress", "lease_owner": owner},
                {"$set": {"results": results, "last_progress_at": _now(),
                          "active_order_number": None}},
            )
            if not saved.matched_count:
                raise _RunCheckpointFailed("automatic_run_audit_changed")
            # Commit each disposition before the next external call. A later
            # cancellation can no longer replay the completed prefix forever.
            from .cycle_manifest import record_results
            await record_results(db, {"results": [row]})
            active_order_number = None
        except Exception as exc:
            raise _RunCheckpointFailed(type(exc).__name__) from exc

    try:
        # Re-read after the lease. A save/disable may have happened while the
        # worker was waiting.
        settings = await _current_settings(db)
        if not is_armed(settings):
            result = {"ok": True, "status": "disarmed", "sent_count": 0}
            _LAST_RUN_OK = True
            _LAST_ROUND = result
            return result

        await _recover_abandoned_runs(db, owner)
        orders_user_id = str(settings["plan_b_auto_send_orders_user_id"])
        candidates, candidate_counts = await _load_candidate_rows(
            db,
            settings=settings,
            orders_user_id=orders_user_id,
            batch_limit=batch_limit,
        )

        if not candidates:
            result = {
                "ok": True,
                "status": "idle",
                "sent_count": 0,
                "candidate_count": candidate_counts[
                    "authoritative_backlog_count"
                ],
                **candidate_counts,
            }
            _LAST_RUN_OK = True
            _LAST_ROUND = result
            return result

        run_id = f"qoyod-auto-{uuid.uuid4().hex[:16]}"
        started_at = _now()
        from .cycle_manifest import CURRENT_CYCLE
        cycle = CURRENT_CYCLE.get()
        audit = {
            "run_id": run_id,
            "status": "in_progress",
            "actor": "auto-plan-b",
            "lease_owner": owner,
            "active_order_number": None,
            "cycle_id": (cycle or {}).get("cycle_id"),
            "order_numbers": [str(r["order_number"]) for r in candidates],
            "started_at": started_at,
            "settings_armed_at": settings.get("plan_b_auto_send_armed_at"),
            **candidate_counts,
        }
        # Audit exists before the first external write.
        await db.qoyod_manual_auto_runs.insert_one(audit)
        audit_inserted = True

        # The loop is sequential. Keep one task-local client (and therefore
        # one complete Qoyod invoice-reference snapshot) for this batch only.
        client_scope_token = begin_shared_manual_qoyod_client()
        lease_lost = False
        for row in candidates:
            if not await _lease_is_current(db, owner):
                lease_lost = True
                break
            order_number = str(row["order_number"])
            active_order_number = order_number
            provider_started = False
            progress = await db.qoyod_manual_auto_runs.update_one(
                {"run_id": run_id, "status": "in_progress", "lease_owner": owner},
                {"$set": {"active_order_number": order_number}},
            )
            if not progress.matched_count:
                raise _RunCheckpointFailed("automatic_run_audit_changed")
            try:
                still_eligible, refresh = await _refresh_and_verify_salla_status(
                    db,
                    orders_user_id=orders_user_id,
                    order_number=order_number,
                )
                if not still_eligible:
                    snapshot = refresh.get("plan_b_status_snapshot") or {}
                    await record_result({
                        "order_number": order_number,
                        "outcome": "skipped_status_changed",
                        "current_status": snapshot.get("status_native")
                            or snapshot.get("status_slug"),
                    })
                    continue
                if not await _lease_is_current(db, owner):
                    lease_lost = True
                    break
                manual_job = await db.qoyod_manual_send_jobs.find_one({
                    "user_id": _TENANT, "order_number": order_number,
                    "status": {"$in": ["queued", "running", "needs_review"]},
                }, {"_id": 0, "status": 1})
                if manual_job:
                    # The durable job itself fences automatic work even when
                    # its separate quarantine projection could not be written.
                    await record_result({
                        "order_number": order_number, "outcome": "manual_review",
                        "code": ("manual_job_outcome_unknown" if manual_job["status"] == "needs_review"
                                 else "manual_job_pending"),
                    })
                    continue
                provider_started = True
                payload = await manual_send_one(
                    db,
                    user_id=_TENANT,
                    orders_user_id=orders_user_id,
                    order_number=order_number,
                    actor=f"auto-plan-b:{run_id}",
                    allow_historical_positive_total=True,
                )
                await record_result({
                    "order_number": order_number,
                    "outcome": "sent",
                    "invoice_only": bool(payload.get("invoice_only")),
                    "invoice_id": payload.get("invoice_id"),
                    "payment_id": payload.get("payment_id"),
                })
            except _RunCheckpointFailed:
                raise
            except ManualSendRefused as exc:
                if is_credential_failure(exc):
                    await _pause_for_credential_failure(
                        db,
                        settings=settings,
                        exc=exc,
                        run_id=run_id,
                    )
                    await record_result({
                        "order_number": order_number,
                        "outcome": "credentials_paused",
                        "code": exc.code,
                    })
                    # A credential failure is global, not order-local. Stop
                    # this bounded round without quarantining any backlog row.
                    break
                if is_transient_qoyod_failure(exc):
                    status_codes = sorted(_qoyod_status_codes(exc.extra or {}))
                    retryable = ManualSendRefused(
                        "qoyod_transient_error",
                        "تعذر تأكيد نتيجة قيود مؤقتاً؛ ستسبق أي محاولة "
                        "لاحقة مصالحة المرجع لمنع التكرار.",
                        {
                            "source_code": exc.code,
                            "status_codes": status_codes,
                        },
                    )
                    await _quarantine_order(
                        db,
                        order_number=order_number,
                        exc=retryable,
                        run_id=run_id,
                    )
                    await record_result({
                        "order_number": order_number,
                        "outcome": "retry_later",
                        "code": retryable.code,
                        "message": retryable.message,
                        "detail": retryable.extra,
                    })
                    continue
                if exc.code in SAFE_ALREADY_SENT_CODES:
                    await record_result({
                        "order_number": order_number,
                        "outcome": "already_sent",
                        "code": exc.code,
                    })
                    continue
                if exc.code == "in_progress":
                    await record_result({
                        "order_number": order_number,
                        "outcome": "skipped_in_progress",
                        "code": exc.code,
                    })
                    continue
                if exc.code == "salla_status_refresh_failed":
                    # Persist the transient failure through the installed
                    # bounded retry scheduler. Without this write the same
                    # oldest row consumes every later worker batch forever.
                    await _quarantine_order(
                        db,
                        order_number=order_number,
                        exc=exc,
                        run_id=run_id,
                    )
                    await record_result({
                        "order_number": order_number,
                        "outcome": "retry_later",
                        "code": exc.code,
                        "message": exc.message,
                        "detail": exc.extra,
                    })
                    continue
                await _quarantine_order(
                    db,
                    order_number=order_number,
                    exc=exc,
                    run_id=run_id,
                )
                await record_result({
                    "order_number": order_number,
                    "outcome": "manual_review",
                    "code": exc.code,
                    "message": exc.message,
                    "detail": exc.extra,
                })
                continue
            except Exception as exc:  # noqa: BLE001
                error_reference = uuid.uuid4().hex[:8]
                logger.exception(
                    "Plan-B auto-send unhandled order=%s run=%s ref=%s",
                    order_number, run_id, error_reference,
                )
                isolated = ManualSendRefused(
                    "unhandled_exception",
                    f"خطأ غير متوقع (مرجع {error_reference})",
                    {"error_reference": error_reference},
                )
                await _quarantine_order(
                    db,
                    order_number=order_number,
                    exc=isolated,
                    run_id=run_id,
                )
                await record_result({
                    "order_number": order_number,
                    "outcome": "manual_review",
                    "code": "unhandled_exception",
                    "error_reference": error_reference,
                })
                continue

        finished_at = _now()
        sent_count = sum(r["outcome"] == "sent" for r in results)
        already_count = sum(r["outcome"] == "already_sent" for r in results)
        manual_review_count = sum(
            r["outcome"] == "manual_review" for r in results
        )
        retry_later_count = sum(
            r["outcome"] == "retry_later" for r in results
        )
        credential_paused_count = sum(
            r["outcome"] == "credentials_paused" for r in results
        )
        result = {
            "ok": True,
            "status": (
                "lease_lost" if lease_lost else (
                    "credentials_paused" if credential_paused_count else "succeeded"
                )
            ),
            "run_id": run_id,
            "sent_count": sent_count,
            "already_sent_count": already_count,
            "manual_review_count": manual_review_count,
            "retry_later_count": retry_later_count,
            "credential_paused_count": credential_paused_count,
            "candidate_count": candidate_counts[
                "authoritative_backlog_count"
            ],
            **candidate_counts,
            "results": results,
            "started_at": started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
        }
        _LAST_RUN_OK = True
        _LAST_ROUND = result
        return result
    except asyncio.CancelledError:
        result = {"ok": False, "status": "cancelled", "run_id": run_id}
        _LAST_RUN_OK = False
        _LAST_ROUND = result
        raise
    except Exception as exc:
        _LAST_RUN_OK = False
        error_reference = uuid.uuid4().hex[:8]
        logger.exception(
            "Plan-B auto-send round failed before completion ref=%s",
            error_reference,
        )
        # Keep the application armed. Finally records any interrupted order
        # conservatively, even if an earlier provider write already completed.
        result = {
            "ok": False,
            "status": "round_failed",
            "error_reference": error_reference,
            "exception_type": type(exc).__name__,
        }
        _LAST_ROUND = result
        return result
    finally:
        _LAST_RUN_AT = _now()
        if audit_inserted:
            async def finish_audit():
                nonlocal result
                if active_order_number and not any(
                    row.get("order_number") == active_order_number for row in results
                ):
                    held = await _hold_interrupted_order(
                        db, order_number=active_order_number, run_id=run_id,
                        provider_started=provider_started, attempt_started_at=started_at,
                    )
                    results.append(held)
                if result is None or result.get("status") != "succeeded":
                    # The audit is owned by this run even if the cycle lease
                    # moved. Restore any result interrupted between its audit
                    # checkpoint and manifest checkpoint, under the live owner.
                    from .cycle_manifest import record_results
                    with suppress(Exception):
                        await record_results(db, {"results": results})
                finished = _now()
                result = result if result is not None else {"ok": False, "status": "interrupted"}
                result.update({"run_id": run_id, "results": results,
                               "started_at": started_at.isoformat(),
                               "finished_at": finished.isoformat(), **_result_counts(results)})
                finalized = await db.qoyod_manual_auto_runs.update_one(
                    {"run_id": run_id, "status": "in_progress", "lease_owner": owner},
                    {"$set": {"status": result["status"], "finished_at": finished,
                              "result": result, "results": results,
                              "active_order_number": None}},
                )
                if not finalized.matched_count:
                    raise _RunCheckpointFailed("automatic_run_audit_changed")
            try:
                await asyncio.wait_for(finish_audit(), _AUDIT_FINISH_TIMEOUT_SECONDS)
            except (asyncio.CancelledError, Exception) as exc:
                # A down database/hard exit cannot be finalized synchronously;
                # the bounded takeover repair handles it without provider I/O.
                logger.warning("Plan-B audit finalization deferred run=%s code=%s",
                               run_id, type(exc).__name__)
                _LAST_RUN_OK = False
                if result is not None:
                    result["audit_finalized"] = False
                    if result.get("status") == "succeeded":
                        result.update(ok=False, status="audit_finalize_pending",
                                      exception_type=type(exc).__name__)
        lease_heartbeat.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await lease_heartbeat
        if client_scope_token is not None:
            end_shared_manual_qoyod_client(client_scope_token)
        await _release_lease(db, owner)


async def _run_automatic_batch(db, *, batch_limit: int) -> dict[str, Any]:
    from .recovery_campaign import tick as recovery_tick
    from .recovery_adapter import ProductionPorts
    if await recovery_tick(db, ProductionPorts):
        return {"ok": True, "status": "recovery_campaign", "sent_count": 0}
    return await run_once(db, batch_limit=batch_limit)


async def _loop(db, *, interval_sec: float, batch_limit: int, wake_event=None) -> None:
    from .auto_cycle import run_due_cycle, INTERVAL_SECONDS
    logger.info(
        "Plan-B Qoyod auto-send worker started interval=%ss batch=%s",
        INTERVAL_SECONDS, batch_limit,
    )
    while True:
        recovered = 0
        try:
            recovered = await _recover_abandoned_audit_page(db)
            cycle = await run_due_cycle(db, batch_limit=batch_limit)
            if cycle.get('status') == 'continuing':
                await asyncio.sleep(.05)
                continue
        except Exception:
            # run_once already isolates failures; this protects task liveness.
            logger.exception("Plan-B Qoyod auto-send worker tick escaped")
        # Drain old audit metadata in small pages without shortening the
        # database-enforced financial cooldown. Normal idle polling stays 60s.
        pause = min(interval_sec, 5) if recovered == _ABANDONED_RUN_PAGE else interval_sec
        if wake_event is None:
            await asyncio.sleep(pause)
        else:
            try:
                await asyncio.wait_for(wake_event.wait(), pause)
            except asyncio.TimeoutError:
                pass
            wake_event.clear()


def start_worker(
    db, *, interval_sec: float = POLL_SECONDS, batch_limit: int = 5, wake_event=None,
) -> asyncio.Task:
    global _WORKER_TASK
    if _WORKER_TASK is not None and not _WORKER_TASK.done():
        return _WORKER_TASK
    _WORKER_TASK = asyncio.create_task(
        _loop(db, interval_sec=interval_sec, batch_limit=batch_limit, wake_event=wake_event),
        name="qoyod-plan-b-auto-send-worker",
    )
    return _WORKER_TASK


def liveness() -> dict[str, Any]:
    from background_worker_process import is_worker_process, status as background_status
    running = _WORKER_TASK is not None and not _WORKER_TASK.done()
    if not is_worker_process():
        running = background_status()['running']
    return {
        "running": running,
        "execution": "background_process",
        "last_run_at": _LAST_RUN_AT.isoformat() if _LAST_RUN_AT else None,
        "last_run_ok": _LAST_RUN_OK,
        "last_round": _LAST_ROUND,
        "automatic_interval_seconds": INTERVAL_SECONDS,
        "automatic_interval_minutes": INTERVAL_SECONDS // int(POLL_SECONDS),
        "cadence_basis": "last_finished_at",
    }
