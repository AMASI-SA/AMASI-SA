"""Read-only ad-account FX and bank-fee calculations for Dashboard V2.

The module applies the account settings stored by Mezan 2 to native advertising
facts at report time.  It never mutates provider facts, accounting records, or
Qoyod.  Native provider spend remains the evidence; the effective SAR cost and
bank fee are derived for the requested dashboard period.
"""
from __future__ import annotations

from collections import defaultdict
from math import isfinite
from typing import Any

from dashboard_tiktok_coverage import valid_spend

from ads_manager.account_cost_settings import (
    ACCOUNT_COLLECTION,
    COLLECTION as COST_SETTINGS_COLLECTION,
    DEFAULT_BANK_COMMISSION,
    DEFAULT_USD_TO_SAR,
    PROVIDER_LABELS,
    commission_policy_for_day,
)


PROVIDER_IDS = {
    "snapchat": "snapchat_ads",
    "meta": "meta_ads",
    "tiktok": "tiktok_ads",
    "google": "google_ads",
}
PROVIDER_ORDER = {provider: index for index, provider in enumerate(PROVIDER_IDS)}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _number(value: Any, fallback: float = 0.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return fallback
    if parsed != parsed or abs(parsed) == float("inf"):
        return fallback
    return parsed


def _currency(value: Any) -> str:
    normalized = _text(value).upper()
    return normalized if normalized in {"SAR", "USD"} else ""


def _tiktok_fx_evidence_issue(
    source_row: dict[str, Any], account: dict[str, Any], setting: dict[str, Any] | None
) -> str | None:
    """Refuse ambiguous TikTok native units; retain existing approved rate policy."""
    native = _currency(source_row.get("currency_native"))
    if not native or not valid_spend(source_row.get("spend_native")):
        return "invalid_native_amount_or_currency"
    for reported in (source_row.get("currency"), account.get("currency")):
        if _text(reported) and _currency(reported) != native:
            return "native_currency_conflict"
    if setting is not None:
        if _currency(setting.get("native_currency")) != native:
            return "configured_currency_conflict"
        rate = setting.get("exchange_rate_to_sar")
        if not valid_spend(rate) or not 0 < float(rate) <= 20:
            return "invalid_configured_fx"
        if native == "SAR" and abs(float(rate) - 1.0) > 0.000001:
            return "invalid_configured_fx"
    return None


def _binding_indexes(rows: list[dict[str, Any]]) -> tuple[dict, dict]:
    """Keep multiplicity rather than silently choosing the last matching row."""
    by_identity = defaultdict(list)
    by_external = defaultdict(list)
    for row in rows:
        identity = _text(row.get("mezan_integration_account_id"))
        provider = _text(row.get("provider"))
        external = _text(row.get("external_account_id") or row.get("ad_account_id"))
        if identity:
            by_identity[identity].append(row)
        if provider and external:
            by_external[(provider, external)].append(row)
    return by_identity, by_external


def _tiktok_binding_issue(indexes: tuple[dict, dict], identity: str, external: str) -> str | None:
    """Check both lookup paths before accepting FX or fee settings."""
    by_identity, by_external = indexes
    ids = by_identity.get(identity, []) if identity else []
    externals = by_external.get(("tiktok_ads", external), []) if external else []
    if len(ids) > 1 or len(externals) > 1:
        return "ambiguous_binding"
    if ids and externals and ids[0] is not externals[0]:
        return "conflicting_binding"
    row = (ids or externals or [None])[0]
    if row is None:
        return None
    row_identity = _text(row.get("mezan_integration_account_id"))
    row_external = _text(row.get("external_account_id") or row.get("ad_account_id"))
    if (
        _text(row.get("provider")) != "tiktok_ads"
        or row_external != external
        or (identity and row_identity and row_identity != identity)
    ):
        return "conflicting_binding"
    return None


async def _to_list(cursor: Any, length: int = 1000) -> list[dict[str, Any]]:
    if hasattr(cursor, "to_list"):
        return await cursor.to_list(length=length)
    return [row async for row in cursor]


def apply_cost_settings_to_fact_rows(
    platform_rows: dict[str, list[dict[str, Any]]],
    integration_accounts: list[dict[str, Any]],
    settings_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Return effective SAR spend and bank fees without changing source rows."""
    accounts_by_identity: dict[str, dict[str, Any]] = {}
    accounts_by_external: dict[tuple[str, str], dict[str, Any]] = {}
    for account in integration_accounts:
        provider = _text(account.get("provider"))
        external_id = _text(
            account.get("external_account_id") or account.get("ad_account_id")
        )
        identity = _text(account.get("mezan_integration_account_id"))
        if identity:
            accounts_by_identity[identity] = account
        if provider and external_id:
            accounts_by_external[(provider, external_id)] = account

    settings_by_identity: dict[str, dict[str, Any]] = {}
    settings_by_external: dict[tuple[str, str], dict[str, Any]] = {}
    for setting in settings_rows:
        identity = _text(setting.get("mezan_integration_account_id"))
        provider = _text(setting.get("provider"))
        external_id = _text(setting.get("external_account_id"))
        if identity:
            settings_by_identity[identity] = setting
        if provider and external_id:
            settings_by_external[(provider, external_id)] = setting

    account_binding_indexes = _binding_indexes(integration_accounts)
    setting_binding_indexes = _binding_indexes(settings_rows)

    adjusted: dict[str, list[dict[str, Any]]] = {}
    account_totals: dict[tuple[str, str], dict[str, Any]] = {}
    coverage = {
        "source_rows": 0,
        "native_spend_rows": 0,
        "stored_sar_fallback_rows": 0,
        "unresolved_rows": 0,
        "tiktok_fx_unresolved_rows": 0,
        "tiktok_binding_unresolved_rows": 0,
        "meta_numeric_unresolved_rows": 0,
        "configured_accounts": 0,
        "defaulted_accounts": 0,
    }

    for provider_slug, rows in platform_rows.items():
        provider_id = PROVIDER_IDS.get(provider_slug, provider_slug)
        output_rows: list[dict[str, Any]] = []
        for source_row in rows:
            coverage["source_rows"] += 1
            external_id = _text(source_row.get("ad_account_id"))
            source_identity = _text(source_row.get("mezan_integration_account_id"))
            account = (
                accounts_by_identity.get(source_identity)
                if source_identity
                else None
            ) or accounts_by_external.get((provider_id, external_id), {})
            identity = source_identity or _text(
                account.get("mezan_integration_account_id")
            )
            setting = (
                settings_by_identity.get(identity)
                if identity
                else None
            ) or settings_by_external.get((provider_id, external_id))

            if provider_id == "tiktok_ads":
                binding_issue = (
                    _tiktok_binding_issue(account_binding_indexes, identity, external_id)
                    or _tiktok_binding_issue(setting_binding_indexes, identity, external_id)
                )
                issue = binding_issue or _tiktok_fx_evidence_issue(source_row, account, setting)
                if issue:
                    coverage["unresolved_rows"] += 1
                    if binding_issue:
                        coverage["tiktok_binding_unresolved_rows"] += 1
                    else:
                        coverage["tiktok_fx_unresolved_rows"] += 1
                    # Keep original evidence and its identity for coverage/duplicate
                    # checks, but do not put an unvalued row in account subtotals.
                    output_rows.append({
                        **source_row,
                        "effective_spend_sar": None,
                        "effective_cost_unresolved": True,
                        "effective_cost_issue": issue,
                    })
                    continue

            native_currency = _currency((setting or {}).get("native_currency"))
            if not native_currency:
                native_currency = _currency(
                    source_row.get("currency_native")
                    or source_row.get("currency")
                    or account.get("currency")
                )

            default_rate = 1.0 if native_currency == "SAR" else DEFAULT_USD_TO_SAR
            exchange_rate = _number(
                (setting or {}).get("exchange_rate_to_sar"),
                default_rate,
            )
            if native_currency == "SAR":
                exchange_rate = 1.0
            elif native_currency == "USD" and exchange_rate <= 0:
                exchange_rate = DEFAULT_USD_TO_SAR

            spend_native_value = source_row.get("spend_native")
            has_native_spend = spend_native_value is not None and native_currency in {"SAR", "USD"}
            if provider_id == "meta_ads":
                # A present malformed source amount must not become a confirmed
                # zero or be silently replaced by a different source amount.
                issue = None
                if spend_native_value is not None and not valid_spend(spend_native_value):
                    issue = "invalid_native_amount"
                elif not has_native_spend and not valid_spend(source_row.get("spend_sar")):
                    issue = "missing_or_invalid_stored_sar"
                elif has_native_spend and not isfinite(float(spend_native_value) * exchange_rate):
                    issue = "invalid_effective_spend"
                if issue:
                    coverage["unresolved_rows"] += 1
                    coverage["meta_numeric_unresolved_rows"] += 1
                    output_rows.append({
                        **source_row,
                        "effective_spend_sar": None,
                        "effective_cost_unresolved": True,
                        "effective_cost_issue": issue,
                    })
                    continue
            if has_native_spend:
                spend_native = max(0.0, _number(spend_native_value))
                effective_spend_sar = spend_native * exchange_rate
                spend_source = "native_spend_x_account_rate"
                coverage["native_spend_rows"] += 1
            else:
                spend_native = None
                effective_spend_sar = max(0.0, _number(source_row.get("spend_sar")))
                spend_source = "stored_sar_fallback"
                if source_row.get("spend_sar") is None:
                    coverage["unresolved_rows"] += 1
                else:
                    coverage["stored_sar_fallback_rows"] += 1

            default_pct = _number(DEFAULT_BANK_COMMISSION.get(provider_id), 0.0)
            # An absent settings document may use the established provider default.
            # An existing document with ambiguous fee policy is not evidence of zero.
            commission_policy_complete = True
            if setting is None:
                commission_pct = default_pct
                apply_fee = default_pct > 0
            else:
                day_policy = commission_policy_for_day(setting, provider_id, source_row.get("date"))
                apply_fee = day_policy.get("apply_bank_commission")
                raw_pct = day_policy.get("bank_commission_pct")
                if apply_fee is False:
                    # Explicitly disabled spend-based commission proves zero fee.
                    commission_pct = (
                        float(raw_pct) if valid_spend(raw_pct) and float(raw_pct) <= 20 else 0.0
                    )
                elif apply_fee is True and valid_spend(raw_pct) and float(raw_pct) <= 20:
                    commission_pct = float(raw_pct)
                else:
                    commission_pct = None
                    commission_policy_complete = False

            row = {
                **source_row,
                "effective_spend_sar": round(effective_spend_sar, 6),
                "effective_exchange_rate_to_sar": round(exchange_rate, 6),
                "effective_native_currency": native_currency or None,
                "effective_spend_source": spend_source,
                "effective_cost_setting_configured": setting is not None,
            }
            output_rows.append(row)

            key = (provider_id, external_id or identity or "unknown")
            current = account_totals.setdefault(key, {
                "provider": provider_id,
                "provider_label": PROVIDER_LABELS.get(provider_id, provider_id),
                "external_account_id": external_id,
                "mezan_integration_account_id": identity or None,
                "display_name": (
                    account.get("display_name")
                    or source_row.get("display_name")
                    or external_id
                    or "حساب إعلاني غير معروف"
                ),
                "native_currency": native_currency or None,
                "exchange_rate_to_sar": round(exchange_rate, 6),
                "spend_native": 0.0,
                "spend_sar": 0.0,
                "bank_commission_pct": (
                    round(commission_pct, 4) if commission_pct is not None else None
                ),
                "apply_bank_commission": apply_fee if isinstance(apply_fee, bool) else None,
                "bank_commission_policy_complete": True,
                "_commission_spend": defaultdict(float),
                "_fee_subject_spend": 0.0,
                "configured": setting is not None,
                "native_spend_complete": True,
                "source_rows": 0,
            })
            current["source_rows"] += 1
            if effective_spend_sar != 0:
                current["bank_commission_policy_complete"] = (
                    current["bank_commission_policy_complete"] and commission_policy_complete
                )
            if commission_policy_complete:
                pct = round(commission_pct, 4)
                current["_commission_spend"][(apply_fee, pct)] += effective_spend_sar
                if apply_fee:
                    current["_fee_subject_spend"] += effective_spend_sar
            current["spend_sar"] += effective_spend_sar
            if spend_native is None:
                current["native_spend_complete"] = False
            else:
                current["spend_native"] += spend_native
        adjusted[provider_slug] = output_rows

    accounts: list[dict[str, Any]] = []
    for current in account_totals.values():
        spend_sar = round(_number(current.get("spend_sar")), 2)
        fee_complete = (
            current["spend_sar"] == 0
            or current["bank_commission_policy_complete"]
        )
        policy_spend = current.pop("_commission_spend")
        fee_subject = round(current.pop("_fee_subject_spend"), 2)
        # Keep the established per-rate rounding; do not reprice older days.
        known_fee = round(sum(round(round(amount, 2) * pct / 100, 2)
                              for (enabled, pct), amount in policy_spend.items() if enabled), 2)
        fee = known_fee if fee_complete else None
        if not fee_complete and policy_spend:
            known_spend = round(sum(policy_spend.values()), 2)
            if all(isfinite(value) for value in (known_fee, fee_subject, known_spend)):
                # A later/earlier unknown policy does not erase other proved
                # day buckets. Keep the account's full fee unknown separately.
                current["recognized_commission"] = {
                    "fee_sar": known_fee,
                    "fee_subject_spend_sar": fee_subject,
                    "spend_sar": known_spend,
                }
        if len(policy_spend) > 1:
            current["bank_commission_pct"] = None
            current["apply_bank_commission"] = any(enabled for enabled, _ in policy_spend)
        current["fee_subject_spend_sar"] = fee_subject
        accounts.append({
            **current,
            "spend_native": (
                round(_number(current.get("spend_native")), 6)
                if current.get("native_spend_complete")
                else None
            ),
            "spend_sar": spend_sar,
            "bank_commission_fee_sar": fee,
            "bank_commission_complete": fee_complete,
            "source_mode": "mezan2_ad_account_cost_settings_v1",
        })

    accounts.sort(key=lambda row: (
        PROVIDER_ORDER.get(
            next(
                (slug for slug, provider_id in PROVIDER_IDS.items()
                 if provider_id == row.get("provider")),
                "",
            ),
            99,
        ),
        _text(row.get("display_name")).casefold(),
        _text(row.get("external_account_id")),
    ))
    coverage["configured_accounts"] = sum(bool(row.get("configured")) for row in accounts)
    coverage["defaulted_accounts"] = len(accounts) - coverage["configured_accounts"]
    coverage.update({
        "complete": coverage["unresolved_rows"] == 0,
        "legacy_ads_currency_settings_read": False,
        "accounting_write_reached": False,
        "qoyod_write_reached": False,
    })

    unresolved_fee_accounts = sum(not row["bank_commission_complete"] for row in accounts)
    coverage["unresolved_bank_commission_accounts"] = unresolved_fee_accounts
    coverage["bank_commission_complete"] = (
        coverage["complete"] and unresolved_fee_accounts == 0
    )
    known_fee = round(sum(
        _number(row.get("bank_commission_fee_sar"))
        if row["bank_commission_complete"] else
        _number((_recognized_partial_commission(row) or {}).get("fee_sar"))
        for row in accounts
    ), 2)
    total_fee = known_fee if coverage["bank_commission_complete"] else None
    fee_subject_spend = round(sum(
        _number(row.get("fee_subject_spend_sar"))
        for row in accounts
    ), 2)
    return {
        "platform_rows": adjusted,
        "accounts": accounts,
        "total_fee_sar": total_fee,
        "known_fee_sar": known_fee,
        "fee_subject_spend_sar": fee_subject_spend,
        "total_effective_spend_sar": round(sum(
            _number(row.get("spend_sar")) for row in accounts
        ), 2),
        "coverage": coverage,
    }


async def apply_mezan_v2_ad_account_costs(
    db: Any,
    user_id: str,
    platform_rows: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Load Mezan 2 account settings and apply them to report facts."""
    providers = [provider for slug, provider in PROVIDER_IDS.items() if slug != "google"]
    scope = {"user_id": user_id, "provider": {"$in": providers}}
    google_ids = sorted({row["ad_account_id"] for row in platform_rows.get("google", [])})
    if google_ids:
        scope = {"user_id": user_id, "$or": [
            {"provider": {"$in": providers}},
            {"provider": "google_ads", "external_account_id": {"$in": google_ids}},
            {"provider": "google_ads", "ad_account_id": {"$in": google_ids}},
        ]}
    accounts = await _to_list(db[ACCOUNT_COLLECTION].find(
        {**scope, "connection_provenance": "api_connection"}, {"_id": 0},
    ), 501)
    settings = await _to_list(db[COST_SETTINGS_COLLECTION].find(scope, {"_id": 0}), 501)
    result = apply_cost_settings_to_fact_rows(platform_rows, accounts, settings)
    # Internal read authority is separate from per-row valuation failures.
    # Both can occur together; a numeric fallback cannot disprove truncation.
    result["configuration_read_complete"] = len(accounts) <= 500 and len(settings) <= 500
    if not result["configuration_read_complete"]:
        result["coverage"]["complete"] = False
        result["coverage"]["bank_commission_complete"] = False
        result["total_fee_sar"] = None
    return result


def bank_commission_amount_available(value: Any) -> bool:
    """A numeric subtotal alone does not prove commission coverage."""
    if not isinstance(value, dict):
        return False
    coverage = value.get("coverage")
    if not isinstance(coverage, dict) or coverage.get("complete") is not True:
        return False
    if coverage.get("bank_commission_complete") is False:
        return False
    amount = value.get("total_fee_sar")
    if isinstance(amount, bool) or not isinstance(amount, (int, float)):
        return False
    try:
        return isfinite(amount) and amount >= 0
    except OverflowError:
        return False


def _recognized_partial_commission(row: dict[str, Any]) -> dict[str, Any] | None:
    """Validate the explicit known-day subset without certifying the account."""
    if (row.get("bank_commission_complete") is not False
            or row.get("bank_commission_fee_sar") is not None):
        return None
    part = row.get("recognized_commission")
    if not isinstance(part, dict):
        return None
    values = [part.get(key) for key in ("fee_sar", "fee_subject_spend_sar", "spend_sar")]
    values.append(row.get("spend_sar"))
    try:
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not isfinite(value) or value < 0 for value in values):
            return None
    except OverflowError:
        return None
    fee, subject, known_spend, account_spend = values
    if subject > known_spend or known_spend > account_spend or (fee > 0 and subject == 0):
        return None
    return part


def recognized_bank_commission_summary(*sources: Any) -> dict[str, Any] | None:
    """Keep proved account/day fees when another fee is unknown.

    This is a recognized subtotal, never a claim that the full portfolio is
    complete. Truncated configuration reads cannot certify any account terms.
    """
    accounts: list[dict[str, Any]] = []
    total = subject = 0.0
    recognized = False
    for source in sources:
        if not isinstance(source, dict) or source.get("configuration_read_complete") is False:
            continue
        if bank_commission_amount_available(source):
            accounts.extend(source.get("accounts") or [])
            total += source["total_fee_sar"]
            subject += _number(source.get("fee_subject_spend_sar"))
            recognized = True
            continue
        for row in source.get("accounts") or []:
            if not isinstance(row, dict):
                continue
            partial = _recognized_partial_commission(row)
            if row.get("bank_commission_complete") is not True and partial is None:
                continue
            fee = partial["fee_sar"] if partial is not None else row.get("bank_commission_fee_sar")
            if isinstance(fee, bool) or not isinstance(fee, (int, float)) or fee < 0:
                continue
            try:
                finite = isfinite(fee)
            except OverflowError:
                finite = False
            if not finite:
                continue
            accounts.append(row)
            total += fee
            subject += (partial["fee_subject_spend_sar"] if partial is not None else
                _number(row.get("fee_subject_spend_sar", (
                    row.get("spend_sar") if row.get("apply_bank_commission") is True else 0.0
                ))))
            recognized = True
    if not recognized or not isfinite(total) or not isfinite(subject):
        return None
    return {"accounts": accounts, "total_fee_sar": round(total, 2),
            "fee_subject_spend_sar": subject}


def bank_commission_payment_breakdown(
    bank_commissions: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Shape ad-account bank fees as one payment-fee group with account rows."""
    value = bank_commissions or {}
    accounts = [
        (row, _recognized_partial_commission(row)) for row in (value.get("accounts") or [])
        if _number(row.get("spend_sar")) > 0
    ]
    if not accounts:
        return None
    subject = _number(value.get("fee_subject_spend_sar"))
    total_fee = _number(value.get("total_fee_sar"))
    weighted_pct = round(total_fee / subject * 100, 4) if subject > 0 else 0.0
    return {
        "key": "ad_bank_commissions",
        "name": "عمولات الحسابات الإعلانية",
        "total_sales": round(subject, 2),
        "fee_amount": round(total_fee, 2),
        "vat_amount": 0.0,
        "orders_count": 0,
        "commission_percent": weighted_pct,
        "fixed_fee": 0.0,
        "vat_percent": 0.0,
        "source": "mezan_ad_account_cost_settings_v2",
        "sub_methods": [
            {
                "key": f"ad_bank:{row.get('mezan_integration_account_id') or row.get('external_account_id')}",
                "display": (f"{row.get('provider_label')} — {row.get('display_name')}"
                            + (" — الجزء المثبت" if partial is not None else "")),
                "name": row.get("display_name"),
                "parent_name": "عمولات الحسابات الإعلانية",
                "kind": "ad_bank_commission",
                "provider": row.get("provider"),
                "provider_label": row.get("provider_label"),
                "external_account_id": row.get("external_account_id"),
                "native_currency": row.get("native_currency"),
                "exchange_rate_to_sar": row.get("exchange_rate_to_sar"),
                "spend_native": None if partial is not None else row.get("spend_native"),
                "total_sales": (partial["fee_subject_spend_sar"] if partial is not None
                                else row.get("spend_sar")),
                "fee_amount": (partial["fee_sar"] if partial is not None
                               else row.get("bank_commission_fee_sar")),
                "orders_count": 0,
                "commission_percent": (round(partial["fee_sar"] / partial["fee_subject_spend_sar"] * 100, 4)
                    if partial is not None and partial["fee_subject_spend_sar"] > 0 else
                    0.0 if partial is not None else row.get("bank_commission_pct")),
                "fixed_fee": 0.0,
                "vat_percent": 0.0,
                "apply_bank_commission": (partial["fee_subject_spend_sar"] > 0 if partial is not None
                                          else row.get("apply_bank_commission") is True),
                "configured": row.get("configured") is True,
                **({"recognized_partial": True, "bank_commission_complete": False,
                    "recognized_spend_sar": partial["spend_sar"]} if partial is not None else {}),
            }
            for row, partial in accounts
        ],
    }


def merge_ad_bank_fees_into_dashboard(
    response: dict[str, Any],
    ads: dict[str, Any],
) -> dict[str, Any]:
    """Add ad bank fees once to payment fees, net sales, and net profit."""
    totals = response.setdefault("totals", {})
    bank_commissions = ads.get("bank_commissions") or {}
    bank_fee = round(_number(bank_commissions.get("total_fee_sar")), 2)
    previous_payment_total = _number(totals.get("total_payment_fees"))
    totals["ad_bank_commission_fees"] = bank_fee
    totals["total_payment_fees"] = round(previous_payment_total + bank_fee, 2)
    if totals.get("net_profit") is not None:
        totals["net_profit"] = round(_number(totals["net_profit"]) - bank_fee, 2)
    config = response.get("net_sales_config") or {}
    if config.get("deduct_payment_fees", True) and totals.get("net_sales") is not None:
        totals["net_sales"] = round(_number(totals["net_sales"]) - bank_fee, 2)

    existing = [
        row for row in (response.get("payment_breakdown") or [])
        if row.get("key") != "ad_bank_commissions"
    ]
    ad_entry = bank_commission_payment_breakdown(bank_commissions)
    response["payment_breakdown"] = existing + ([ad_entry] if ad_entry else [])
    return response


__all__ = [
    "PROVIDER_IDS",
    "apply_cost_settings_to_fact_rows",
    "apply_mezan_v2_ad_account_costs",
    "bank_commission_amount_available",
    "recognized_bank_commission_summary",
    "bank_commission_payment_breakdown",
    "merge_ad_bank_fees_into_dashboard",
]
