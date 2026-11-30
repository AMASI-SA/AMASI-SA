"""Mezan 2 native exchange-rate and bank-fee settings per ad account.

This module is deliberately isolated from the legacy ``counterparties`` and
``ads_currency_settings`` collections.  The account catalogue comes only from
``mezan_integration_accounts_v2`` and settings are persisted only in
``mezan_ad_account_cost_settings_v2``.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from hashlib import sha256
import json
from uuid import uuid4
from zoneinfo import ZoneInfo
import pymongo
from pymongo.errors import DuplicateKeyError
from typing import Any, Callable, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator


COLLECTION = "mezan_ad_account_cost_settings_v2"
ACCOUNT_COLLECTION = "mezan_integration_accounts_v2"
ADVERTISING_PROVIDERS = (
    "snapchat_ads",
    "tiktok_ads",
    "meta_ads",
    "google_ads",
)
PROVIDER_LABELS = {
    "snapchat_ads": "Snapchat",
    "tiktok_ads": "TikTok",
    "meta_ads": "Meta",
    "google_ads": "Google Ads",
}
PROVIDER_ORDER = {provider: index for index, provider in enumerate(ADVERTISING_PROVIDERS)}
DEFAULT_USD_TO_SAR = 3.7544
DEFAULT_BANK_COMMISSION = {
    "snapchat_ads": 2.30,
    "tiktok_ads": 0.0,
    "meta_ads": 0.0,
    "google_ads": 0.0,
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any) -> str:
    return str(value or "").strip()


def _number(value: Any, fallback: float = 0.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return fallback
    return parsed if parsed == parsed and abs(parsed) != float("inf") else fallback


def _commission_policy(setting: dict[str, Any] | None, provider: str) -> dict[str, Any]:
    """Snapshot the current calculation policy, not an invented past rate."""
    default = DEFAULT_BANK_COMMISSION.get(provider, 0.0)
    if setting is None:
        return {"bank_commission_pct": default, "apply_bank_commission": default > 0}
    return {key: setting.get(key) for key in ("bank_commission_pct", "apply_bank_commission")}


def _canonical_day(value: Any) -> str:
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("invalid commission business day")
    return value


def _validated_history(setting: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    baseline = setting.get("bank_commission_baseline")
    revisions = setting.get("bank_commission_revisions")
    if not isinstance(baseline, dict) or not isinstance(revisions, list) or not revisions:
        raise ValueError("invalid commission history")
    last_day = ""
    for revision in revisions:
        if not isinstance(revision, dict):
            raise ValueError("invalid commission revision")
        day = _canonical_day(revision.get("effective_date"))
        if day <= last_day:
            raise ValueError("commission history is not strictly ordered")
        last_day = day
    if _commission_policy(revisions[-1], "") != _commission_policy(setting, ""):
        raise ValueError("commission history does not match current settings")
    return baseline, revisions


def commission_policy_for_day(
    setting: dict[str, Any] | None, provider: str, report_day: Any,
) -> dict[str, Any]:
    """The existing FX policy is intentionally independent of commission history."""
    if setting is None or not (
        "bank_commission_baseline" in setting or "bank_commission_revisions" in setting
    ):
        return _commission_policy(setting, provider)
    try:
        baseline, revisions = _validated_history(setting)
        day = _canonical_day(report_day)
        selected = baseline
        for revision in revisions:
            if revision["effective_date"] > day:
                break
            selected = revision
        return _commission_policy(selected, provider)
    except (TypeError, ValueError):
        return {"bank_commission_pct": None, "apply_bank_commission": None}


def commission_history_on_save(
    previous: dict[str, Any] | None, provider: str, new_policy: dict[str, Any], effective_date: str,
) -> dict[str, Any]:
    """Preserve the prior calculator semantics at the first prospective change.

    This does not reconstruct already-lost legacy revisions or change FX.
    A second change on the same Riyadh business day replaces that day's entry.
    """
    day = _canonical_day(effective_date)
    prior_policy = _commission_policy(previous, provider)
    new_policy = _commission_policy(new_policy, provider)
    if previous is not None and (
        "bank_commission_baseline" in previous or "bank_commission_revisions" in previous
    ):
        baseline, revisions = _validated_history(previous)
        if day < revisions[-1]["effective_date"]:
            raise ValueError("commission effective date regressed")
        revisions = [dict(row) for row in revisions]
    else:
        baseline, revisions = prior_policy, []
    if prior_policy != new_policy:
        revision = {"effective_date": day, **new_policy}
        if revisions and revisions[-1]["effective_date"] == day:
            revisions[-1] = revision
        else:
            revisions.append(revision)
    if not revisions:
        return {}
    return {"bank_commission_baseline": baseline, "bank_commission_revisions": revisions}


async def commission_policy_revision(db: Any, user_id: str) -> str:
    """Bind financial cards to the owner's complete dated commission policy."""
    fields = (
        "mezan_integration_account_id", "provider", "external_account_id", "ad_account_id",
        "bank_commission_pct", "apply_bank_commission", "bank_commission_baseline",
        "bank_commission_revisions", "bank_commission_revision_token",
    )
    # This read also runs outside the cold-card build timeout, on warm hits.
    # CSOT bounds Motor's actual socket/getMore work, not only its waiter.
    with pymongo.timeout(3):
        cursor = db[COLLECTION].find(
            {"user_id": user_id, "provider": {"$in": list(ADVERTISING_PROVIDERS)}},
            {"_id": 0, **dict.fromkeys(fields, 1)},
        )
        if hasattr(cursor, "max_time_ms"):
            cursor = cursor.max_time_ms(3000)
        if hasattr(cursor, "to_list"):
            rows = await cursor.to_list(length=501)
        else:
            rows = []
            async for row in cursor:
                rows.append(row)
                if len(rows) > 500:
                    break
    if len(rows) > 500:
        raise ValueError("commission revision read exceeds bound")
    # Preserve multiplicity while ignoring cursor order and unrelated save/FX
    # metadata. A truncated or non-JSON policy must not certify a warm card.
    encoded = sorted(json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False)
                     for row in rows)
    return sha256(json.dumps(encoded, separators=(",", ":")).encode("utf-8")).hexdigest()


class AccountCostSettingsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    native_currency: Literal["SAR", "USD"]
    exchange_rate_to_sar: float = Field(gt=0, le=20)
    bank_commission_pct: float = Field(ge=0, le=20)
    apply_bank_commission: bool

    @model_validator(mode="after")
    def normalize_sar_rate(self):
        if self.native_currency == "SAR" and abs(self.exchange_rate_to_sar - 1.0) > 0.000001:
            raise ValueError("SAR accounts must use exchange rate 1")
        return self


async def ensure_account_cost_settings_indexes(db: Any) -> None:
    await db[COLLECTION].create_index(
        [("user_id", 1), ("mezan_integration_account_id", 1)],
        unique=True,
        name="mezan_ad_account_cost_settings_v2_identity_unique",
    )
    await db[COLLECTION].create_index(
        [("user_id", 1), ("provider", 1), ("external_account_id", 1)],
        name="mezan_ad_account_cost_settings_v2_provider_account",
    )


async def _integration_accounts(db: Any, user_id: str) -> list[dict[str, Any]]:
    cursor = db[ACCOUNT_COLLECTION].find(
        {
            "user_id": user_id,
            "provider": {"$in": list(ADVERTISING_PROVIDERS)},
            "connection_provenance": "api_connection",
            "external_account_id": {"$nin": [None, ""]},
        },
        {
            "_id": 0,
            "mezan_integration_account_id": 1,
            "provider": 1,
            "external_account_id": 1,
            "ad_account_id": 1,
            "display_name": 1,
            "currency": 1,
            "timezone": 1,
            "connection_status": 1,
            "mezan_selected": 1,
            "last_sync_at": 1,
        },
    )
    rows = await cursor.to_list(length=500) if hasattr(cursor, "to_list") else [row async for row in cursor]
    seen: set[str] = set()
    output: list[dict[str, Any]] = []
    for row in rows:
        account_key = _text(row.get("mezan_integration_account_id"))
        external_id = _text(row.get("external_account_id") or row.get("ad_account_id"))
        provider = _text(row.get("provider"))
        if not account_key or not external_id or provider not in ADVERTISING_PROVIDERS:
            continue
        if account_key in seen:
            continue
        seen.add(account_key)
        output.append({**row, "external_account_id": external_id})
    output.sort(
        key=lambda row: (
            PROVIDER_ORDER.get(row.get("provider"), 99),
            _text(row.get("display_name")).casefold(),
            row.get("external_account_id") or "",
        )
    )
    return output


def _effective_item(account: dict[str, Any], setting: dict[str, Any] | None) -> dict[str, Any]:
    provider = _text(account.get("provider"))
    provider_currency = _text(account.get("currency")).upper()
    native_currency = _text((setting or {}).get("native_currency")).upper()
    if native_currency not in {"SAR", "USD"}:
        native_currency = provider_currency if provider_currency in {"SAR", "USD"} else "SAR"
    default_rate = 1.0 if native_currency == "SAR" else DEFAULT_USD_TO_SAR
    exchange_rate = _number((setting or {}).get("exchange_rate_to_sar"), default_rate)
    if native_currency == "SAR":
        exchange_rate = 1.0
    elif exchange_rate <= 0:
        exchange_rate = DEFAULT_USD_TO_SAR
    default_pct = DEFAULT_BANK_COMMISSION.get(provider, 0.0)
    commission_pct = _number((setting or {}).get("bank_commission_pct"), default_pct)
    apply_fee = (setting or {}).get("apply_bank_commission")
    if not isinstance(apply_fee, bool):
        apply_fee = default_pct > 0
    return {
        "mezan_integration_account_id": account["mezan_integration_account_id"],
        "provider": provider,
        "provider_label": PROVIDER_LABELS.get(provider, provider),
        "external_account_id": account["external_account_id"],
        "display_name": account.get("display_name") or account["external_account_id"],
        "provider_currency": provider_currency or None,
        "timezone": account.get("timezone"),
        "connection_status": account.get("connection_status") or "unknown",
        "selected": account.get("mezan_selected") is True,
        "last_sync_at": account.get("last_sync_at"),
        "native_currency": native_currency,
        "exchange_rate_to_sar": round(exchange_rate, 6),
        "bank_commission_pct": round(max(0.0, commission_pct), 4),
        "apply_bank_commission": apply_fee,
        "configured": setting is not None,
        "updated_at": (setting or {}).get("updated_at"),
        "source_mode": "mezan2_ad_account_cost_settings_v1",
    }


async def list_account_cost_settings(db: Any, user_id: str, *, ensure_indexes: bool = True) -> dict[str, Any]:
    if ensure_indexes:
        await ensure_account_cost_settings_indexes(db)
    accounts = await _integration_accounts(db, user_id)
    ids = [row["mezan_integration_account_id"] for row in accounts]
    settings_cursor = db[COLLECTION].find(
        {"user_id": user_id, "mezan_integration_account_id": {"$in": ids}},
        {"_id": 0},
    )
    settings_rows = (
        await settings_cursor.to_list(length=500)
        if hasattr(settings_cursor, "to_list")
        else [row async for row in settings_cursor]
    )
    by_id = {row.get("mezan_integration_account_id"): row for row in settings_rows}
    items = [_effective_item(account, by_id.get(account["mezan_integration_account_id"])) for account in accounts]
    return {
        "generated_at": _now(),
        "items": items,
        "summary": {
            "accounts_total": len(items),
            "configured": sum(item["configured"] for item in items),
            "fee_enabled": sum(item["apply_bank_commission"] for item in items),
            "usd_accounts": sum(item["native_currency"] == "USD" for item in items),
            "sar_accounts": sum(item["native_currency"] == "SAR" for item in items),
        },
        "policy": {
            "source": ACCOUNT_COLLECTION,
            "settings_collection": COLLECTION,
            "legacy_counterparties_read": False,
            "legacy_ads_currency_settings_read": False,
            "accounting_write_reached": False,
            "qoyod_write_reached": False,
        },
    }


async def save_account_cost_settings(
    db: Any,
    user_id: str,
    mezan_integration_account_id: str,
    payload: AccountCostSettingsInput,
) -> dict[str, Any]:
    await ensure_account_cost_settings_indexes(db)
    account = await db[ACCOUNT_COLLECTION].find_one(
        {
            "user_id": user_id,
            "mezan_integration_account_id": mezan_integration_account_id,
            "provider": {"$in": list(ADVERTISING_PROVIDERS)},
            "connection_provenance": "api_connection",
        },
        {"_id": 0},
    )
    if not account:
        raise HTTPException(status_code=404, detail={
            "code": "mezan2_ad_account_not_found",
            "message": "الحساب الإعلاني غير موجود ضمن حسابات ميزان 2 المرتبطة.",
        })
    external_id = _text(account.get("external_account_id") or account.get("ad_account_id"))
    now_iso = _now()
    document = {
        "user_id": user_id,
        "mezan_integration_account_id": mezan_integration_account_id,
        "provider": account.get("provider"),
        "external_account_id": external_id,
        "display_name_snapshot": account.get("display_name") or external_id,
        "native_currency": payload.native_currency,
        "exchange_rate_to_sar": 1.0 if payload.native_currency == "SAR" else float(payload.exchange_rate_to_sar),
        "bank_commission_pct": float(payload.bank_commission_pct),
        "apply_bank_commission": bool(payload.apply_bank_commission),
        "source_mode": "mezan2_ad_account_cost_settings_v1",
        "updated_at": now_iso,
    }
    identity_query = {"user_id": user_id, "mezan_integration_account_id": mezan_integration_account_id}
    previous = await db[COLLECTION].find_one(identity_query, {"_id": 0})
    day = datetime.fromisoformat(now_iso).astimezone(ZoneInfo("Asia/Riyadh")).date().isoformat()
    try:
        document.update(commission_history_on_save(previous, str(account.get("provider")), document, day))
    except (TypeError, ValueError):
        raise HTTPException(status_code=409, detail="Invalid existing bank commission history")
    # A same-day A -> B -> A changes the read fence even when its final dated
    # policy is identical. Unchanged resaves retain the prior token in storage.
    provider = str(account.get("provider"))
    if _commission_policy(previous, provider) != _commission_policy(document, provider):
        document["bank_commission_revision_token"] = uuid4().hex
    # A concurrent save must not overwrite an earlier commission revision.
    cas = {
        **identity_query,
        "updated_at": previous["updated_at"] if previous and "updated_at" in previous else {"$exists": False},
    }
    try:
        result = await db[COLLECTION].update_one(
            cas,
            {"$set": document, "$setOnInsert": {"created_at": now_iso}},
            upsert=previous is None,
        )
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Account cost settings changed; reload before saving")
    if previous is not None and result.matched_count != 1:
        raise HTTPException(status_code=409, detail="Account cost settings changed; reload before saving")
    return _effective_item(
        {**account, "external_account_id": external_id},
        document,
    )


def attach_account_cost_settings_routes(
    router: APIRouter,
    db: Any,
    current_user: Callable,
    require_owner: Callable[[Any], dict],
) -> None:
    @router.get("/account-cost-settings")
    async def get_account_cost_settings(
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        owner = require_owner(user)
        return await list_account_cost_settings(db, str(owner["id"]))

    @router.put("/account-cost-settings/{mezan_integration_account_id}")
    async def put_account_cost_settings(
        mezan_integration_account_id: str,
        payload: AccountCostSettingsInput,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        owner = require_owner(user)
        return await save_account_cost_settings(
            db,
            str(owner["id"]),
            mezan_integration_account_id,
            payload,
        )


__all__ = [
    "ACCOUNT_COLLECTION",
    "ADVERTISING_PROVIDERS",
    "COLLECTION",
    "AccountCostSettingsInput",
    "attach_account_cost_settings_routes",
    "ensure_account_cost_settings_indexes",
    "list_account_cost_settings",
    "save_account_cost_settings",
]
