"""Read-only TikTok source spend for operational balance account review.

Never posts financial movements: approved funding bindings continue to be
processed exclusively by the established operational balance engine.
"""
from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Any

from dashboard_tiktok_coverage import valid_spend, verified_tiktok_reporting_rows


def _same_reporting_advertiser(binding: dict[str, Any], account: dict[str, Any]) -> bool:
    """Scope funding evidence, including an older integration for the same advertiser."""
    if binding.get("platform") != "tiktok":
        return False
    integration = binding.get("integration_account_id")
    advertiser = binding.get("platform_account_id")
    return bool(
        integration and integration == account.get("mezan_integration_account_id")
        or advertiser and advertiser == str(account.get("ad_account_id") or account.get("external_account_id") or "")
    )


def project_tiktok_reporting_bindings(
    accounts: list[dict[str, Any]],
    state: dict[str, Any] | None,
    owner: str,
    native_bindings: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read the existing funding authority for this summary's advertisers only.

    Catalog selection and financial membership are not changed. The shared
    funding projector remains the authority for conflicts; preserve those
    conflicts even when it withholds the affected binding from its output.
    """
    from operational_ad_funding import bindings as project_funding_bindings

    native = [binding for binding in native_bindings
              if any(_same_reporting_advertiser(binding, account) for account in accounts)]
    scoped_state = None
    settings: dict[str, dict[str, Any]] = {}
    if state is not None:
        if not isinstance(state, dict) or state.get("owner_id") != owner:
            raise ValueError("operational_source_owner_mismatch")
        saved = state.get("ad_funding", {})
        if not isinstance(saved, dict) or any(not isinstance(value, dict) for value in saved.values()):
            raise ValueError("operational_ad_funding_invalid")
        settings = {identity: value for identity, value in saved.items()
                    if any(_same_reporting_advertiser(value, account) for account in accounts)}
        scoped_state = {"owner_id": owner, "ad_funding": settings}
    projected, conflicts = project_funding_bindings(scoped_state, owner, native)
    return projected, [settings[identity] for identity in conflicts]


def build_tiktok_reported_account_rows(
    accounts: list[dict[str, Any]],
    facts: list[dict[str, Any]],
    bindings: list[dict[str, Any]],
    start: str,
    end: str,
    *,
    binding_conflicts: list[dict[str, Any]] | None = None,
    cost_settings_coverage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    expected_days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    account_ids = [str(a.get("ad_account_id") or a.get("external_account_id") or "") for a in accounts]
    counts = Counter(account_ids)
    seen_ids: set[str] = set()
    items = []
    known_subtotal_sar = 0.0
    verified_account_days = 0
    cost_basis_complete = (
        cost_settings_coverage is None
        or (isinstance(cost_settings_coverage, dict)
            and cost_settings_coverage.get("complete") is True)
    )
    configuration_read_complete = (
        cost_settings_coverage is None
        or (isinstance(cost_settings_coverage, dict)
            and cost_settings_coverage.get("configuration_read_complete") is True)
    )
    all_complete = expected_days > 0 and cost_basis_complete and configuration_read_complete
    approved_bindings = [
        b for b in bindings if b.get("platform") == "tiktok"
        and b.get("confirmed_by") and b.get("confirmed_at")
        and b.get("status") not in {"inactive", "deleted", "archived"}
        and any(_same_reporting_advertiser(b, account) for account in accounts)
    ]
    relevant_conflicts = [binding for binding in binding_conflicts or []
                          if any(_same_reporting_advertiser(binding, account) for account in accounts)]
    # A reporting group does not authorize or replace a ledger binding.
    # Never pick a primary by list order or merge competing historical balances.
    group_binding_state = "setup_required"
    if relevant_conflicts or len(approved_bindings) > 1:
        group_binding_state = "review_required"
    elif len(approved_bindings) == 1:
        binding = approved_bindings[0]
        matches = [a for a in accounts
                   if a.get("mezan_integration_account_id") == binding.get("integration_account_id")
                   and str(a.get("ad_account_id") or a.get("external_account_id") or "") == binding.get("platform_account_id")]
        group_binding_state = ("existing_binding" if len(matches) == 1
                               and binding.get("funding_mode") in {"prepaid", "postpaid", "hybrid"}
                               else "review_required")
    for account in accounts:
        account_id = str(account.get("ad_account_id") or account.get("external_account_id") or "")
        if not account_id or counts[account_id] != 1 or account_id in seen_ids:
            all_complete = False
            continue
        seen_ids.add(account_id)
        own = [fact for fact in facts if fact.get("ad_account_id") == account_id]
        coverage, own = verified_tiktok_reporting_rows([account_id], start, end, own)
        # Include every independently verified account-day in the subtotal,
        # even when another day for that advertiser is missing.
        values = [
            fact.get("effective_spend_sar") if fact.get("effective_spend_sar") is not None
            else fact["spend_sar"] for fact in own
        ] if configuration_read_complete else []
        # A row-level cost conflict cannot erase another account's verified
        # amount. Configuration truncation is independent and can coexist with
        # that conflict, so only its explicit read flag withholds all valuations.
        # Missing ad-bank fees alone do not invalidate spend coverage.
        valid_values = [float(value) for value in values if valid_spend(value)]
        coverage_ok = (configuration_read_complete and expected_days > 0 and coverage["coverage_complete"]
                       and len(valid_values) == len(values))
        known_subtotal_sar += sum(valid_values)
        verified_account_days += len(valid_values)
        spend_sar = round(sum(valid_values), 2) if coverage_ok else None
        related = [binding for binding in approved_bindings if _same_reporting_advertiser(binding, account)]
        matches = [
            binding for binding in related
            if binding.get("integration_account_id") == account.get("mezan_integration_account_id")
            and binding.get("platform_account_id") == account_id
            and binding.get("funding_mode") in {"prepaid", "postpaid", "hybrid"}
        ]
        conflicted = any(_same_reporting_advertiser(binding, account) for binding in relevant_conflicts)
        binding_state = (
            "ambiguous" if conflicted or len(related) > 1
            else "approved" if len(matches) == 1
            else "ambiguous" if related else "setup_required"
        )
        if spend_sar is None:
            all_complete = False
        items.append({
            "account_id": account_id,
            "name": account.get("display_name") or account_id,
            "currency": account.get("currency"),
            "timezone": account.get("timezone"),
            "last_sync_at": account.get("last_sync_at"),
            "source_spend_sar": spend_sar,
            "binding_state": binding_state,
            "covered_days": len(valid_values),
            "expected_days": expected_days,
            "data_state": "complete" if coverage_ok else "incomplete",
        })
    items.sort(key=lambda item: (item["name"], item["account_id"]))
    if not items:
        all_complete = False
    return {
        "items": items,
        "accounts": len(items),
        "known_subtotal_sar": (
            round(known_subtotal_sar, 2)
            if configuration_read_complete and (cost_basis_complete or verified_account_days > 0)
            else None
        ),
        "verified_account_days": verified_account_days,
        "financial_group": {"platform": "tiktok", "currency": "SAR",
                            "binding_state": group_binding_state},
        "total_source_spend_sar": round(known_subtotal_sar, 2) if all_complete else None,
        "coverage_complete": all_complete,
        "source_only": True,
        "posted_to_operational_balances": False,
        "currency": "SAR",
        "period": {"from_date": start, "to_date": end},
        "scope": "owner_connected_tiktok_advertisers",
        **({"cost_settings_coverage": dict(cost_settings_coverage)
            if isinstance(cost_settings_coverage, dict) else {}}
           if cost_settings_coverage is not None else {}),
    }
