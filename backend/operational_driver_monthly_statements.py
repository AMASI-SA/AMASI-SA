"""Apply immutable month history to the existing full dated statement contract."""
from copy import deepcopy
from decimal import Decimal

from operational_balance_store import digest, fail
from operational_driver_monthly import build_month, day_at, driver_monthly_rows
from operational_driver_monthly_archive import load_archive, month_sequence, references
from operational_financial_activity_runtime import prepare_in_thread
from operational_workspace_projection import delta, decimal_text, row_order


def _mask(row, policy):
    result = deepcopy(row)
    related = result.pop("_reference_resources", [])
    if any(not policy.can_reference(item["kind"], item["id"]) for item in related):
        for key in ("note", "source_label", "from_name", "to_name", "reference", "customer_name",
                    "counterparty_name", "order_number", "order_id"):
            result.pop(key, None)
    return result


async def apply_driver_monthly_statement(db, owner, state, resource, policy, computed, period):
    """No-op until a close exists; never change ordinary restricted reports.

    The caller has already validated the requested dates and current grants.
    Archived month pages remain authoritative for that month's rows and opening.
    Open periods compare their source against the frozen predecessor and expose
    later source changes as dated, explicitly identified current-month rows.
    """
    refs = references(state, resource["id"])
    if not refs or period.get("scope") != "all" or period.get("balance_status") != "available":
        return period
    first, last = period["date_from"], period["date_to"]
    current_month = day_at(period["generated_at"])[:7]
    models = {}
    rows = None
    selected = list(month_sequence(first[:7], last[:7]))
    for month in selected:
        if month in refs:
            models[month] = await load_archive(db, owner, resource["id"], month, refs[month])
            continue
        if rows is None:
            rows = await prepare_in_thread(driver_monthly_rows, state, computed, resource, policy, require_complete=True)
        prior = [key for key in refs if key < month]
        predecessor = None
        if prior:
            previous = max(prior)
            if previous not in models:
                models[previous] = await load_archive(db, owner, resource["id"], previous, refs[previous])
            predecessor = models[previous]
        models[month] = await prepare_in_thread(build_month, rows, driver_id=resource["id"], name=resource["name"],
            month=month, revision=state["revision"], as_of=state["engine"]["as_of"], started_at=state["started_at"],
            session_scope=digest([owner, policy.actor["id"]]), current_month=current_month,
            predecessor=predecessor, can_print=period["can_print"])
    first_model = models[selected[0]]
    opening = Decimal(first_model["opening"]["net"]) + sum((delta(row, "store_driver")
        for row in first_model["items"] if row["business_date"] < first), Decimal(0))
    items = []
    for month in selected:
        items.extend(_mask(row, policy) for row in models[month]["items"] if first <= row["business_date"] <= last)
    items.sort(key=row_order)
    seen, running = set(), opening
    for row in items:
        if row["id"] in seen:
            fail("operational_driver_month_archive_invalid", "قيد مكرر بين الأشهر؛ تعذر إعداد الكشف", 503)
        seen.add(row["id"])
        running += delta(row, "store_driver")
        row["balance_after"] = decimal_text(running)
    totals = {side: decimal_text(sum((Decimal(row["amount"]) for row in items
        if not row.get("informational") and row["side"] == side), Decimal(0))) for side in ("for_party", "for_us")}
    return {**period, "items": items, "opening_balance": decimal_text(opening),
        "closing_balance": decimal_text(running), "totals": totals,
        "archived_months": [{"month": month, "snapshot_id": refs[month]["snapshot_id"]}
                            for month in selected if month in refs],
        "historical_policy": "immutable_closed_months_explicit_current_period_corrections"}
