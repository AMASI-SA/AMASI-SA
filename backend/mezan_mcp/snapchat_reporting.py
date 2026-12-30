"""MCP projection of the existing account-timezone reports, without refresh."""
from datetime import date

from .snapchat import fail


def _with_scope_reconciliation(report):
    """Describe native scopes without promoting them to reconciled snapshots.

    Native platform totals can follow campaign/status filters while daily and
    hourly charts still contain the selected account. Salla attribution is a
    separate account-wide exact-match cohort. Neither source proves that its
    independently saved charts and totals were observed together.
    """
    source = report.get("source") or {}
    result_source = report.get("result_source")
    account_scope = "selected_account_all_campaigns"
    exact_scope = "selected_account_exact_attribution"
    totals_scope = "unverified"
    if result_source == "platform" and source.get("platform_source_isolated") is True:
        totals_scope = {
            "all_ads_direct_account_total": account_scope,
            "filtered_campaign_sum": "filtered_campaigns",
        }.get(source.get("platform_totals_scope"), "unverified")
    attribution = source.get("salla_attribution") or {}
    if result_source == "salla" and attribution.get("account_totals_exact_match_only") is True:
        totals_scope = exact_scope

    daily_scope = "not_available" if not report.get("daily") else "unverified"
    if report.get("daily") and source.get("report_scope") == "single_selected_account_native_timezone":
        if result_source == "platform":
            daily_scope = account_scope
        elif result_source == "salla" and totals_scope == exact_scope:
            daily_scope = exact_scope

    hourly_scope = "not_available" if not report.get("hourly") else "unverified"
    if (report.get("hourly") and source.get("stored_granularity") == "ACCOUNT_LOCAL_HOUR"
            and report.get("action_report_time") in {"conversion", "impression"}
            and source.get("hourly_result_source") == result_source
            and source.get("hourly_action_report_time") == report.get("action_report_time")):
        if result_source == "platform":
            hourly_scope = account_scope
        elif (result_source == "salla" and
                (source.get("salla_hourly_attribution") or {}).get("campaign_rows_exact_match_only") is True):
            hourly_scope = exact_scope

    scopes = {"totals": totals_scope, "daily": daily_scope, "hourly": hourly_scope}
    gaps = []
    for component, scope in scopes.items():
        if scope == "unverified":
            gaps.append(component + "_scope_unverified")
        elif scope == "not_available":
            gaps.append(component + "_series_unavailable")
    mismatch = False
    for component in ("daily", "hourly"):
        scope = scopes[component]
        if totals_scope != "unverified" and scope not in {"unverified", "not_available", totals_scope}:
            mismatch = True
            gaps.append(component + "_totals_scope_mismatch")
    same_scope = False if mismatch else (None if gaps else True)
    gaps.extend(("series_totals_equality_unverified", "series_snapshot_alignment_unverified"))
    return {**report, "scope_reconciliation": {
        **{component + "_scope": scope for component, scope in scopes.items()},
        "same_scope": same_scope,
        "status": "different_scopes" if mismatch else "not_verified",
        "equality_verified": False,
        "snapshot_alignment_verified": False,
        "missing_data": gaps,
    }}


async def read_workspace(db, owner, arguments):
    from integrations_control_center.snapchat_campaign_management import _selected_account
    from integrations_control_center.snapchat_account_timezone_manager import build_account_timezone_campaign_report
    from integrations_control_center.snapchat_campaign_result_source_routes import RESULT_SOURCE_PLATFORM, RESULT_SOURCE_SALLA
    from integrations_control_center.snapchat_native_data_common import SnapchatNativeSyncError

    a = arguments
    await _selected_account(db, owner, a["account_id"])
    start, end = date.fromisoformat(a["from_date"]), date.fromisoformat(a["to_date"])
    if not 0 <= (end - start).days < 62:
        fail("report_range_invalid", 422)
    kind = a.get("entity_type", "campaigns")
    if a.get("group_id") and (kind != "ads" or not a.get("campaign_id")):
        fail("report_group_scope_invalid", 422)
    common = {"account_id": a["account_id"], "from_date": a["from_date"], "to_date": a["to_date"],
              "page": a.get("page", 1), "limit": a.get("limit", 25), "active_campaigns_only": False,
              "action_report_time": a.get("action_report_time", "conversion")}
    try:
        if kind == "campaigns":
            # Both views reuse the same existing native financial/attribution
            # pipeline; platform conversion value must never become Salla sales.
            platform = await build_account_timezone_campaign_report(db, owner, **common,
                campaign_query=a.get("campaign_id"), result_source=RESULT_SOURCE_PLATFORM)
            salla = await build_account_timezone_campaign_report(db, owner, **common,
                campaign_query=a.get("campaign_id"), result_source=RESULT_SOURCE_SALLA)
            result = {"snapchat": _with_scope_reconciliation(platform),
                      "salla_attribution": _with_scope_reconciliation(salla)}
        elif kind == "groups":
            from integrations_control_center.snapchat_adsquad_performance import build_account_timezone_adsquad_report
            result = {"snapchat": await build_account_timezone_adsquad_report(db, owner, **common,
                query=None, campaign_id=a.get("campaign_id"))}
        else:
            from integrations_control_center.snapchat_ad_performance import build_account_timezone_ad_report
            result = {"snapchat": await build_account_timezone_ad_report(db, owner, **common,
                query=None, campaign_id=a.get("campaign_id"), ad_squad_id=a.get("group_id"))}
    except SnapchatNativeSyncError as exc:
        fail("report_unavailable", exc.status_code)
    return {**result, "account_id": a["account_id"], "entity_type": kind,
            "source": "mezan_native_snapchat_account_timezone_reports", "live_provider_read": False,
            "accounting_write_reached": False, "qoyod_write_reached": False}
