"""Read-only TikTok source spend for operational balance account review.

Never posts financial movements: approved funding bindings continue to be
processed exclusively by the established operational balance engine.
"""
from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Any

from dashboard_tiktok_coverage import valid_spend, verified_tiktok_reporting_rows


def build_tiktok_reported_account_rows(
    accounts: list[dict[str, Any]],
    facts: list[dict[str, Any]],
    bindings: list[dict[str, Any]],
    start: str,
    end: str,
) -> dict[str, Any]:
    expected_days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    account_ids = [str(a.get("ad_account_id") or a.get("external_account_id") or "") for a in accounts]
    counts = Counter(account_ids)
    seen_ids: set[str] = set()
    items = []
    known_subtotal_sar = 0.0
    verified_account_days = 0
    all_complete = expected_days > 0
    approved_bindings = [
        b for b in bindings if b.get("platform") == "tiktok"
        and b.get("confirmed_by") and b.get("confirmed_at")
        and b.get("status") not in {"inactive", "deleted", "archived"}
    ]
    # A reporting group does not authorize or replace a ledger binding.
    # Never pick a primary by list order or merge competing historical balances.
    group_binding_state = "setup_required"
    if len(approved_bindings) > 1:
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
        ]
        valid_values = [float(value) for value in values if valid_spend(value)]
        coverage_ok = (expected_days > 0 and coverage["coverage_complete"]
                       and len(valid_values) == len(values))
        known_subtotal_sar += sum(valid_values)
        verified_account_days += len(valid_values)
        spend_sar = round(sum(valid_values), 2) if coverage_ok else None
        matches = [
            binding for binding in bindings
            if binding.get("platform") == "tiktok"
            and binding.get("integration_account_id") == account.get("mezan_integration_account_id")
            and binding.get("platform_account_id") == account_id
            and binding.get("confirmed_by") and binding.get("confirmed_at")
            and binding.get("funding_mode") in {"prepaid", "postpaid", "hybrid"}
            and binding.get("status") not in {"inactive", "deleted", "archived"}
        ]
        binding_state = (
            "approved" if len(matches) == 1
            else "ambiguous" if len(matches) > 1 else "setup_required"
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
        "known_subtotal_sar": round(known_subtotal_sar, 2),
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
    }
