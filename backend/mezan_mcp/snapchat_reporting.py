"""MCP projection of the existing account-timezone reports, without refresh."""
from datetime import date

from .snapchat import fail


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
            result = {"snapchat": platform, "salla_attribution": salla}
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
