"""Read-only reconciliation of ONE saved Salla opening, independent of later prices."""
from decimal import Decimal, InvalidOperation


def saved_opening(result):
    if not isinstance(result, dict) or result.get("status") != "approved":
        return {}
    lines = result.get("lines")
    if (not isinstance(lines, list) or len(lines) != 1 or not isinstance(lines[0], dict)
            or result.get("currency") != "SAR" or result.get("financial_effect") != "none"):
        return {}
    line = lines[0]
    try:
        qty, cost, total = (Decimal(str(line[k])) for k in ("quantity", "unit_cost", "total_cost"))
        if (not all(v.is_finite() and 0 < v <= 10**12 for v in (qty, cost, total))
                or qty != qty.to_integral_value() or cost != cost.quantize(Decimal(".01"))
                or cost * qty != total or total != Decimal(str(result["total_cost"]))
                or qty != Decimal(str(result["total_quantity"]))):
            return {}
    except (KeyError, InvalidOperation, ValueError, TypeError):
        return {}
    return {"approved_quantity": int(qty), "approved_cost": format(cost, ".2f"),
            "approved_total": format(total, ".2f")}
