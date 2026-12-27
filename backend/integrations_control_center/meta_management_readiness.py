"""Read-only Meta campaign-management readiness checks.

This module deliberately performs no provider mutation.  It proves the native
V2 credential, granted scopes, readable ad accounts and the current user's ad
account tasks before Mezan exposes any campaign-management action.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import re
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from fastapi import Depends, HTTPException, Query

from .meta_account_selection import get_meta_account_selection, load_selected_meta_accounts
from .meta_native_reporting import _credential
from .meta_oauth_security import (
    debug_meta_token,
    meta_appsecret_proof,
    meta_graph_base,
    meta_graph_version,
    decrypt_meta_token,
    META_CREDENTIALS_COLLECTION,
)

REQUIRED_SCOPES = frozenset({"ads_read", "ads_management", "business_management"})
WRITE_TASKS = frozenset({"MANAGE", "ADVERTISE"})
META_RAW_MAX_BYTES = 128 * 1024
META_RAW_MAX_SECONDS = 15
META_RAW_FIELDS = "id,currency,timezone_name,spend_cap,amount_spent"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _safe_error(response: httpx.Response) -> str:
    try:
        payload = response.json() or {}
        error = payload.get("error") or {}
        code = error.get("code")
        subcode = error.get("error_subcode")
        return ":".join(str(item) for item in (code, subcode) if item is not None) or f"http_{response.status_code}"
    except Exception:  # noqa: BLE001
        return f"http_{response.status_code}"


async def _graph_get(
    client: httpx.AsyncClient,
    access_token: str,
    path: str,
    *,
    fields: str,
    extra_params: dict[str, Any] | None = None,
    max_response_bytes: int | None = None,
    read_budget: dict[str, int] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    params = {
        "access_token": access_token,
        "appsecret_proof": meta_appsecret_proof(access_token),
        "fields": fields,
        "limit": 100,
    }
    params.update(extra_params or {})
    if max_response_bytes is not None:
        # Opt-in only. Existing buffered GET callers retain their exact path.
        if (type(max_response_bytes) is not int or not 0 < max_response_bytes <= META_RAW_MAX_BYTES
                or read_budget is not None and (not isinstance(read_budget, dict)
                    or type(read_budget.get("used")) is not int or not 0 <= read_budget["used"] < META_RAW_MAX_BYTES)):
            return None, "meta_raw_response_capacity"
        budget = read_budget if read_budget is not None else {"used": 0}
        raw = bytearray()
        async with client.stream("GET", f"{meta_graph_base()}/{path.lstrip('/')}",
                                 params=params, follow_redirects=False) as response:
            async for chunk in response.aiter_bytes(chunk_size=8192):
                budget["used"] += len(chunk)
                if len(raw) + len(chunk) > max_response_bytes or budget["used"] > META_RAW_MAX_BYTES:
                    return None, "meta_raw_response_capacity"
                raw.extend(chunk)
            if not 200 <= response.status_code < 300:
                return None, "meta_raw_provider_unavailable"
        try:
            payload = json.loads(raw)
        except (ValueError, TypeError):
            return None, "meta_raw_invalid_payload"
        if not isinstance(payload, dict) or payload.get("error"):
            return None, "meta_raw_invalid_payload"
        return payload, None
    response = await client.get(
        f"{meta_graph_base()}/{path.lstrip('/')}",
        params=params,
    )
    if response.status_code >= 400:
        return None, _safe_error(response)
    payload = response.json() or {}
    return payload if isinstance(payload, dict) else None, None


class _MetaRawUnavailable(ValueError):
    pass


def _meta_raw_result(account_id, *, values=None, observed_at=None, reason=None, source_digest=None):
    """SDK25 strings only; no monetary scale or zero meaning is established."""
    return {
        "provider": "meta_ads", "account_id": account_id, "api_version": "v25.0" if values is not None else None,
        "status": "observed" if values is not None else "unknown",
        "observation_kind": "new_native_meta_account_settings_read",
        "raw": ({key: values[key] for key in ("spend_cap", "amount_spent")} if values is not None else None),
        "currency": values["currency"] if values is not None else None,
        "timezone": values["timezone_name"] if values is not None else None,
        "observed_at": observed_at.isoformat() if values is not None else None,
        "source_digest": source_digest if values is not None else None,
        **({"reason": reason} if reason else {}),
        "monetary_unit": None, "zero_semantics": None,
        "units_qualified": False, "zero_semantics_qualified": False,
        "authority_eligible": False, "global_budget_evidence_complete": False,
        "all_account_completeness_proven": False, "non_atomic": True, "externally_mutable": True,
        "read_only": True, "provider_write_reached": False,
    }


def _meta_raw_now():
    value = _now()
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise _MetaRawUnavailable("invalid_observation_clock")
    value = value.astimezone(timezone.utc)
    if not 0 <= (datetime.now(timezone.utc) - value).total_seconds() < META_RAW_MAX_SECONDS:
        raise _MetaRawUnavailable("invalid_observation_clock")
    return value


async def _meta_raw_binding(db, user_id, account_id):
    from auth import account_is_disabled
    from bson import BSON

    if meta_graph_version() != "v25.0" or meta_graph_base() != "https://graph.facebook.com/v25.0":
        raise _MetaRawUnavailable("unsupported_api_contract")

    async def unique(name, query, fields):
        rows = await db[name].find(query, {key: 1 for key in fields}).max_time_ms(1500).limit(2).to_list(length=2)
        if len(rows) != 1:
            raise _MetaRawUnavailable("source_binding_unproved")
        return rows[0]

    owner = await unique("users", {"id": user_id}, ("_id", "id", "role", "disabled", "is_active", "deleted_at"))
    if owner.get("role") != "owner" or account_is_disabled(owner):
        raise _MetaRawUnavailable("owner_unavailable")
    connection = await unique("mezan_integrations_v2", {"user_id": user_id, "provider": "meta_ads"},
        ("_id", "user_id", "provider", "connection_status", "connection_provenance", "needs_reauth", "updated_at",
         "permission_observation_id", "permissions_observed", "granted_scopes", "missing_scopes"))
    if (connection.get("connection_status") != "connected"
            or connection.get("connection_provenance") != "api_connection" or connection.get("needs_reauth") is True):
        raise _MetaRawUnavailable("source_binding_unproved")
    selected = await load_selected_meta_accounts(db, user_id)
    identities = [row.get("ad_account_id") for row in selected]
    if (any(type(value) is not str or not re.fullmatch(r"act_[0-9]{1,30}", value) for value in identities)
            or len(set(identities)) != len(identities) or account_id not in identities):
        raise _MetaRawUnavailable("selected_account_unproved")
    account = await unique("mezan_integration_accounts_v2", {
        "user_id": user_id, "provider": "meta_ads", "connection_status": "connected",
        "connection_provenance": "api_connection", "mezan_selected": True,
        "$or": [{"ad_account_id": {"$in": [account_id, account_id[4:]]}},
                {"external_account_id": {"$in": [account_id, account_id[4:]]}}],
    }, ("_id", "user_id", "provider", "ad_account_id", "external_account_id", "currency", "timezone",
        "connection_status", "connection_provenance", "mezan_selected", "selection_status", "selected_at", "updated_at",
        "mezan_integration_account_id"))
    for key in ("ad_account_id", "external_account_id"):
        identity = account.get(key)
        if identity is not None and (type(identity) is not str or
                (identity if identity.startswith("act_") else "act_" + identity) != account_id):
            raise _MetaRawUnavailable("selected_account_unproved")
    credential = await unique(META_CREDENTIALS_COLLECTION, {"user_id": user_id, "provider": "meta_ads"},
        ("_id", "user_id", "provider", "access_token_ciphertext", "access_token_expires_at",
         "scope", "external_user_id", "graph_version", "updated_at"))
    scopes = credential.get("scope")
    if not isinstance(scopes, list) or not all(type(scope) is str for scope in scopes) or "ads_read" not in scopes:
        raise _MetaRawUnavailable("native_read_permission_unproved")
    packet = BSON.encode({"owner": owner, "connection": connection, "selected_ids": sorted(identities),
                          "account": account, "credential": credential})
    if len(packet) > META_RAW_MAX_BYTES:
        raise _MetaRawUnavailable("source_capacity")
    return hashlib.sha256(packet).hexdigest(), credential


def _meta_raw_fields(payload, account_id):
    if not isinstance(payload, dict) or payload.get("id") != account_id:
        raise _MetaRawUnavailable("native_fields_unproved")
    values = {key: payload.get(key) for key in META_RAW_FIELDS.split(",")}
    if any(type(value) is not str or not value or len(value.encode("utf-8")) > 256
           or any(ord(char) < 32 for char in value) for value in values.values()):
        raise _MetaRawUnavailable("native_fields_unproved")
    if not re.fullmatch(r"[A-Z]{3}", values["currency"]):
        raise _MetaRawUnavailable("native_fields_unproved")
    try:
        ZoneInfo(values["timezone_name"])
    except (ZoneInfoNotFoundError, ValueError):
        raise _MetaRawUnavailable("native_fields_unproved") from None
    return values


async def read_meta_account_cap_raw_observation(db, user_id, account_id, *, deadline=None):
    """Internal, server-owner-bound raw read; never an authorization/receipt.

    The caller owns its existing authenticated owner boundary. Actual local
    binding plus two native GETs are rechecked; remote changes are not fenced.
    SDK25 declares strings only, including an uninterpreted string '0'.
    """
    safe_id = account_id if type(account_id) is str and re.fullmatch(r"act_[0-9]{1,30}", account_id) else None
    if safe_id is None or type(user_id) is not str or not user_id or len(user_id) > 200:
        return _meta_raw_result(None, reason="source_binding_unproved")
    loop = asyncio.get_running_loop()
    end = loop.time() + META_RAW_MAX_SECONDS
    if deadline is not None:
        if type(deadline) not in (int, float) or not math.isfinite(deadline):
            return _meta_raw_result(safe_id, reason="invalid_deadline")
        end = min(end, deadline)
    if end <= loop.time():
        return _meta_raw_result(safe_id, reason="read_timeout")
    try:
        async with asyncio.timeout_at(end):
            original, credential = await _meta_raw_binding(db, user_id, safe_id)
            token = await _credential(db, user_id, _meta_raw_now())
            expected = decrypt_meta_token(credential.get("access_token_ciphertext"))
            if not token or not expected or not hmac.compare_digest(token.encode(), expected.encode()):
                raise _MetaRawUnavailable("credential_changed")

            async def recheck():
                current, _ = await _meta_raw_binding(db, user_id, safe_id)
                if current != original:
                    raise _MetaRawUnavailable("source_changed")
                actual = await _credential(db, user_id, _meta_raw_now())
                if not actual or not hmac.compare_digest(actual.encode(), token.encode()):
                    raise _MetaRawUnavailable("credential_changed")

            await recheck()
            budget = {"used": 0}
            async with httpx.AsyncClient(timeout=META_RAW_MAX_SECONDS, follow_redirects=False,
                limits=httpx.Limits(max_connections=1, max_keepalive_connections=1)) as client:
                observed_at = _meta_raw_now()
                first, error = await _graph_get(client, token, safe_id, fields=META_RAW_FIELDS,
                    max_response_bytes=META_RAW_MAX_BYTES, read_budget=budget)
                if error:
                    raise _MetaRawUnavailable("native_read_unavailable")
                first = _meta_raw_fields(first, safe_id)
                await recheck()
                second, error = await _graph_get(client, token, safe_id, fields=META_RAW_FIELDS,
                    max_response_bytes=META_RAW_MAX_BYTES, read_budget=budget)
                if error:
                    raise _MetaRawUnavailable("native_read_unavailable")
                second = _meta_raw_fields(second, safe_id)
                if first != second:
                    raise _MetaRawUnavailable("native_fields_changed")
                await recheck()
                if loop.time() >= end:
                    raise _MetaRawUnavailable("read_timeout")
            if loop.time() >= end:
                raise _MetaRawUnavailable("read_timeout")
            digest = hashlib.sha256((original + json.dumps(first, sort_keys=True, ensure_ascii=True)).encode()).hexdigest()
            return _meta_raw_result(safe_id, values=first, observed_at=observed_at, source_digest=digest)
    except TimeoutError:
        return _meta_raw_result(safe_id, reason="read_timeout")
    except _MetaRawUnavailable as exc:
        return _meta_raw_result(safe_id, reason=str(exc))
    except Exception:  # Optional diagnostics; external CancelledError propagates.
        return _meta_raw_result(safe_id, reason="native_read_unavailable")


async def _graph_list(
    client: httpx.AsyncClient,
    access_token: str,
    path: str,
    *,
    fields: str,
    limit: int = 500,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    after: str | None = None
    for _ in range(10):
        params = {
            "access_token": access_token,
            "appsecret_proof": meta_appsecret_proof(access_token),
            "fields": fields,
            "limit": min(100, max(1, limit - len(rows))),
        }
        if after:
            params["after"] = after
        response = await client.get(
            f"{meta_graph_base()}/{path.lstrip('/')}", params=params
        )
        if response.status_code >= 400:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "meta_management_read_failed",
                    "message": "تعذر قراءة كيانات الحساب الإعلاني من Meta.",
                    "provider_code": _safe_error(response),
                },
            )
        payload = response.json() or {}
        page_rows = payload.get("data") or []
        rows.extend(row for row in page_rows if isinstance(row, dict))
        if len(rows) >= limit:
            break
        next_after = str((((payload.get("paging") or {}).get("cursors") or {}).get("after")) or "").strip()
        if not next_after or next_after == after:
            break
        after = next_after
    return rows[:limit]


def _tasks_for_user(payload: dict[str, Any] | None, external_user_id: str) -> list[str]:
    rows = (payload or {}).get("data") or []
    for row in rows:
        if str(row.get("id") or "") == external_user_id:
            granted = list(row.get("tasks") or []) + list(row.get("permitted_tasks") or [])
            return sorted({str(task).upper() for task in granted if task})
    return []


async def inspect_meta_management_readiness(db: Any, user_id: str) -> dict[str, Any]:
    access_token = await _credential(db, user_id, _now())
    debug = await debug_meta_token(access_token)
    scopes = sorted({str(scope) for scope in debug.get("scopes") or [] if scope})
    missing_scopes = sorted(REQUIRED_SCOPES - set(scopes))
    external_user_id = str(debug.get("user_id") or "")
    selection = await get_meta_account_selection(db, user_id)
    accounts = [row for row in selection.get("accounts") or [] if row.get("selected")]
    if not accounts:
        accounts = list(selection.get("accounts") or [])

    account_results: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=20.0) as client:
        for account in accounts:
            account_id = str(account.get("account_id") or "")
            metadata, metadata_error = await _graph_get(
                client,
                access_token,
                account_id,
                fields="id,name,account_status,disable_reason,currency,timezone_name,business{id,name}",
            )
            business_id = str(((metadata or {}).get("business") or {}).get("id") or "").strip()
            assigned, assigned_error = await _graph_get(
                client,
                access_token,
                f"{account_id}/assigned_users",
                fields="id,name,tasks,user_type,permitted_tasks",
                extra_params={"business": business_id} if business_id else None,
            )
            tasks = _tasks_for_user(assigned, external_user_id)
            role_verified = bool(tasks)
            write_task_present = bool(WRITE_TASKS.intersection(tasks))
            active = str((metadata or {}).get("account_status") or account.get("account_status") or "") == "1"
            readable = metadata is not None
            ready = not missing_scopes and readable and active and role_verified and write_task_present
            account_results.append(
                {
                    "account_id": account_id,
                    "display_name": (metadata or {}).get("name") or account.get("display_name") or account_id,
                    "currency": (metadata or {}).get("currency") or account.get("currency"),
                    "timezone": (metadata or {}).get("timezone_name") or account.get("timezone"),
                    "account_status": (metadata or {}).get("account_status") or account.get("account_status"),
                    "disable_reason": (metadata or {}).get("disable_reason"),
                    "business_id": business_id or None,
                    "readable": readable,
                    "role_verified": role_verified,
                    "tasks": tasks,
                    "write_task_present": write_task_present,
                    "ready": ready,
                    "errors": [item for item in (metadata_error, assigned_error) if item],
                }
            )

    write_ready = any(row["ready"] for row in account_results)
    capabilities = {
        "campaign_status_update": write_ready,
        "adset_status_update": write_ready,
        "ad_status_update": write_ready,
        "campaign_budget_update": write_ready,
        "adset_budget_update": write_ready,
        "adset_bid_update": write_ready,
        "campaign_create": write_ready,
        "campaign_clone": write_ready,
    }
    return {
        "provider": "meta_ads",
        "checked_at": _now().isoformat(),
        "token_valid": bool(debug.get("is_valid")),
        "scopes": scopes,
        "missing_scopes": missing_scopes,
        "accounts": account_results,
        "capabilities": capabilities,
        "write_ready": write_ready,
        "read_only_check": True,
        "source_only": True,
        "provider_write_reached": False,
        "campaign_write_reached": False,
        "accounting_write_reached": False,
        "qoyod_write_reached": False,
    }


async def read_meta_campaign_hierarchy(
    db: Any,
    user_id: str,
    account_id: str,
) -> dict[str, Any]:
    selection = await get_meta_account_selection(db, user_id)
    allowed = {
        str(row.get("account_id") or "")
        for row in selection.get("accounts") or []
    }
    normalized = account_id if account_id.startswith("act_") else f"act_{account_id}"
    if normalized not in allowed:
        raise HTTPException(
            status_code=404,
            detail={
                "code": "meta_account_not_discovered",
                "message": "الحساب الإعلاني غير موجود ضمن حسابات Meta المكتشفة في ميزان.",
            },
        )
    access_token = await _credential(db, user_id, _now())
    async with httpx.AsyncClient(timeout=25.0) as client:
        campaigns = await _graph_list(
            client,
            access_token,
            f"{normalized}/campaigns",
            fields=(
                "id,name,status,effective_status,objective,buying_type,"
                "daily_budget,lifetime_budget,budget_remaining,start_time,stop_time"
            ),
        )
        adsets = await _graph_list(
            client,
            access_token,
            f"{normalized}/adsets",
            fields=(
                "id,name,campaign_id,status,effective_status,daily_budget,"
                "lifetime_budget,bid_amount,bid_strategy,billing_event,"
                "optimization_goal,start_time,end_time"
            ),
        )
        ads = await _graph_list(
            client,
            access_token,
            f"{normalized}/ads",
            fields="id,name,campaign_id,adset_id,status,effective_status,creative{id,name}",
        )
    return {
        "provider": "meta_ads",
        "account_id": normalized,
        "campaigns": campaigns,
        "adsets": adsets,
        "ads": ads,
        "counts": {
            "campaigns": len(campaigns),
            "adsets": len(adsets),
            "ads": len(ads),
        },
        "fetched_at": _now().isoformat(),
        "read_only_check": True,
        "source_only": True,
        "provider_write_reached": False,
        "campaign_write_reached": False,
        "accounting_write_reached": False,
        "qoyod_write_reached": False,
    }
def attach_meta_management_readiness_routes(
    router: Any,
    db: Any,
    current_user: Callable,
    require_access: Callable[[Any], dict],
) -> None:
    @router.get("/meta_ads/management-readiness")
    async def meta_management_readiness(user: dict = Depends(current_user)) -> dict:
        principal = require_access(user)
        return await inspect_meta_management_readiness(db, str(principal["id"]))

    @router.get("/meta_ads/management-hierarchy")
    async def meta_management_hierarchy(
        account_id: str = Query(min_length=4, max_length=160),
        user: dict = Depends(current_user),
    ) -> dict:
        principal = require_access(user)
        return await read_meta_campaign_hierarchy(
            db, str(principal["id"]), account_id
        )


__all__ = [
    "attach_meta_management_readiness_routes",
    "inspect_meta_management_readiness",
    "read_meta_campaign_hierarchy",
]
