"""Monthly display is a canonical projection, never a second money ledger."""
from copy import deepcopy
from decimal import Decimal

import pytest
from fastapi import HTTPException

from operational_driver_monthly import build_month, month_days, page_entries


def source():
    def row(key, day, amount, side, component, reason):
        return {"id": key, "event_id": key, "business_date": day, "recorded_at": day + "T12:00:00+00:00",
                "amount": amount, "side": side, "component": component, "reason": reason,
                "currency": "SAR", "description": reason, "order_number": key if reason in {"shipping", "cod"} else None}
    return [row("opening", "2026-11-01", "1000.00", "for_party", "other", "opening"),
            row("nov-fee", "2026-11-20", "200.00", "for_party", "entitlement", "shipping"),
            row("nov-cash", "2026-11-20", "100.00", "for_us", "cash", "cod"),
            row("nov-pending", "2026-11-20", "40.00", "for_us", "pending", "driver_review_responsibility"),
            row("dec-fee", "2026-12-01", "50.00", "for_party", "entitlement", "shipping"),
            row("dec-paid", "2026-12-03", "20.00", "for_us", "entitlement", "payment"),
            row("dec-cash", "2026-12-03", "200.00", "for_us", "cash", "cod"),
            row("dec-remitted", "2026-12-04", "80.00", "for_party", "cash", "collection"),
            row("dec-release", "2026-12-05", "40.00", "for_party", "pending", "driver_responsibility_release")]


def model(rows=None, month="2026-12", **kwargs):
    return build_month(rows or source(), driver_id="driver", name="موصل تجريبي", month=month,
        revision=8, as_of="2026-12-20T12:00:00+00:00", started_at="2026-11-01T00:00:00+00:00",
        session_scope="session", current_month="2026-12", **kwargs)


def test_riyadh_month_lengths_rollover_and_validation():
    assert month_days("2024-02") == ("2024-02-01", "2024-02-29")
    assert month_days("2026-12") == ("2026-12-01", "2026-12-31")
    assert month_days("2027-01") == ("2027-01-01", "2027-01-31")
    for value in ("2026-2", "2026-13", "x", "2026-00"):
        with pytest.raises(HTTPException): month_days(value)


def test_month_excludes_opening_and_separates_physical_cash_from_pending():
    rows = source(); original = deepcopy(rows)
    result = model(rows)
    assert result["opening"] == {"entitlement": "200.00", "cash": "100.00", "pending": "40.00", "other": "1000.00", "net": "1060.00"}
    assert result["monthly"]["entitlement"] == "30.00"
    assert result["monthly"]["cash"] == "120.00"
    assert result["monthly"]["pending"] == "-40.00"
    assert result["monthly"]["net"] == "-50.00"
    assert result["closing"]["net"] == "1010.00"
    assert result["monthly"]["fees"] == "50.00" and result["monthly"]["paid"] == "20.00"
    assert result["monthly"]["cash_collected"] == "200.00" and result["monthly"]["cash_remitted"] == "80.00"
    assert result["monthly"]["pending_released"] == "40.00" and result["custody"]["pending"] == "0.00"
    assert rows == original


def test_latest_first_pages_keep_full_totals_and_canonical_balance_and_bind_cursor():
    rows = source()
    rows.extend({**rows[4], "id": f"additional-{i:02d}", "event_id": f"additional-{i:02d}",
                 "amount": "1.00", "business_date": "2026-12-10"} for i in range(19))
    report = model(rows)
    first = page_entries(report, "ledger", None, "scope")
    second = page_entries(report, "ledger", first["next_cursor"], "scope")
    third = page_entries(report, "ledger", second["next_cursor"], "scope")
    assert (len(first["items"]), len(second["items"]), len(third["items"])) == (10, 10, 4)
    all_rows = [*first["items"], *second["items"], *third["items"]]
    assert len({r["id"] for r in all_rows}) == first["total"] == 24
    assert all_rows[0]["balance_after"] == "1029.00"
    assert third["next_cursor"] is None
    assert report["closing"]["net"] == "1029.00"
    with pytest.raises(HTTPException): page_entries(report, "cash", first["next_cursor"], "scope")
    with pytest.raises(HTTPException): page_entries(report, "ledger", first["next_cursor"], "other-session")
    newer = model(rows + [{**rows[4], "id": "new", "amount": "3.00"}])
    with pytest.raises(HTTPException): page_entries(newer, "ledger", first["next_cursor"], "scope")


def test_archived_predecessor_stays_unchanged_and_late_change_is_explicit_current_adjustment():
    november = model(month="2026-11")
    archived = deepcopy(november)
    changed = source(); changed[1]["amount"] = "250.00"
    result = model(changed, predecessor=november)
    assert result["opening"]["net"] == "1060.00"
    assert result["closing"]["net"] == "1060.00"
    adjustments = [r for r in result["items"] if r.get("reason") == "late_period_adjustment"]
    assert len(adjustments) == 1
    assert adjustments[0]["source_entry_id"] == "nov-fee"
    assert adjustments[0]["original_business_date"] == "2026-11-20"
    assert adjustments[0]["effective_month"] == "2026-12" and adjustments[0]["amount"] == "50.00"
    assert result["monthly"]["net"] == "0.00"
    assert november == archived


def test_component_drilldowns_keep_vouchers_real_and_pending_out_of_cash():
    result = model()
    cash = page_entries(result, "cash", None, "scope")
    assert {r["id"] for r in cash["items"]} == {"dec-cash", "dec-remitted"}
    assert next(r for r in cash["items"] if r["id"] == "dec-remitted")["order_number"] is None
    fees = page_entries(result, "entitlement", None, "scope")
    assert {r["id"] for r in fees["items"]} == {"dec-fee", "dec-paid"}
    for entry in result["items"]:
        assert Decimal(entry["balance_after"]).is_finite()


def test_zero_net_carry_retains_gross_cash_entitlement_and_pending_components():
    rows = source()
    rows[0]["amount"] = "0.00"
    rows[1]["amount"] = "140.00"
    november = model(rows, month="2026-11")
    assert november["closing"]["net"] == "0.00"
    assert november["closing"]["entitlement"] == "140.00"
    assert november["closing"]["cash"] == "100.00" and november["closing"]["pending"] == "40.00"
    december = model(rows, predecessor=november)
    assert december["opening"] == november["closing"]
    assert december["closing"]["net"] == "-50.00"
