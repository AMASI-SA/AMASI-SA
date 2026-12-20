"""Riyadh-month views of the canonical courier ledger and immutable closings.

Amounts below are display components of existing money, not new obligations or
movements. An opening with no gross provenance remains an explicit ``other``
component; it is never guessed to be cash held by a courier.
"""
from base64 import b64decode, urlsafe_b64encode
from calendar import monthrange
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import json
import re
from zoneinfo import ZoneInfo

from operational_balance_store import digest, fail
from operational_financial_activity_runtime import preparation_checkpoint
from operational_workspace_projection import delta, decimal_text, row_order, with_running_balances

RIYADH = ZoneInfo("Asia/Riyadh")
COMPONENTS = ("entitlement", "cash", "pending", "other")
PAGE_SIZE = 10


def month_days(month):
    try:
        if not isinstance(month, str) or not re.fullmatch(r"\d{4}-\d{2}", month):
            raise ValueError()
        year, number = (int(value) for value in month.split("-"))
        return date(year, number, 1).isoformat(), date(year, number, monthrange(year, number)[1]).isoformat()
    except (ValueError, TypeError):
        fail("operational_driver_month_invalid", "اختر شهرًا صحيحًا", 422)


def day_at(stamp):
    try:
        parsed = stamp if isinstance(stamp, datetime) else datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError()
        return parsed.astimezone(RIYADH).date().isoformat()
    except (TypeError, ValueError, AttributeError):
        fail("operational_driver_month_incomplete", "تاريخ المصدر غير موثق؛ أعد مطابقة الحساب", 409)


def _amount(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount != amount.quantize(Decimal(".01")):
            raise ValueError()
        return amount
    except (ValueError, TypeError, InvalidOperation):
        fail("operational_driver_month_incomplete", "مبلغ المصدر غير مطابق", 409)


def _component_delta(row):
    result = dict.fromkeys(COMPONENTS, Decimal(0))
    if not row.get("informational"):
        component = row.get("component") or "other"
        if component not in COMPONENTS or row.get("side") not in {"for_us", "for_party"}:
            fail("operational_driver_month_incomplete", "مكوّن حركة الحساب غير مطابق", 409)
        change = delta(row, "store_driver")
        result[component] = -change if component in {"cash", "pending"} else change
    return result


def _add(*values):
    result = {key: sum((Decimal(value.get(key, "0")) for value in values), Decimal(0)) for key in COMPONENTS}
    result["net"] = result["entitlement"] - result["cash"] - result["pending"] + result["other"]
    return result


def _text(values):
    return {key: decimal_text(value) for key, value in values.items()}


def components(rows):
    return _add(*(_component_delta(row) for row in rows))


def _fingerprint(row):
    """Only economic identity fields; a name change is not a late correction."""
    return {key: row.get(key) for key in ("id", "business_date", "amount", "side", "component", "informational")}


def _late_adjustments(rows, predecessor, effective_month, observed_day):
    cutoff = predecessor["date_to"]
    prior = {r["id"]: r for r in predecessor["source_rows"]}
    current = {r["id"]: r for r in rows if r["business_date"] <= cutoff}
    results = []
    for identity in sorted(set(prior) | set(current)):
        before, after = prior.get(identity), current.get(identity)
        if before is not None and after is not None and _fingerprint(before) == _fingerprint(after):
            continue
        old = _component_delta(before) if before else dict.fromkeys(COMPONENTS, Decimal(0))
        new = _component_delta(after) if after else dict.fromkeys(COMPONENTS, Decimal(0))
        source = after or before
        for component in COMPONENTS:
            value = new[component] - old[component]
            if not value:
                continue
            credit = value if component not in {"cash", "pending"} else -value
            key = "driver-month-adjustment:" + digest([predecessor["snapshot_id"], identity,
                component, _fingerprint(before) if before else None, _fingerprint(after) if after else None])
            effective_day = observed_day if observed_day[:7] == effective_month else effective_month + "-01"
            results.append({**deepcopy(source), "id": key, "event_id": key,
                "business_date": effective_day, "effective_month": effective_month,
                "effective_date_basis": "observed_saved_snapshot_in_current_open_month",
                "original_business_date": source["business_date"], "source_entry_id": identity,
                "source_month": source["business_date"][:7], "source_reason": source.get("reason"),
                "reason": "late_period_adjustment",
                "description": "تصحيح لاحق لفترة مقفلة", "amount": decimal_text(abs(value)),
                "component": component, "side": "for_party" if credit > 0 else "for_us",
                "informational": False, "before_source": _fingerprint(before) if before else None,
                "after_source": _fingerprint(after) if after else None,
                "closed_snapshot_id": predecessor["snapshot_id"]})
    return results


def build_month(rows, *, driver_id, name, month, revision, as_of, started_at,
                session_scope, current_month, predecessor=None, can_print=True):
    first, last = month_days(month)
    month_days(current_month)
    source_day, start_day = day_at(as_of), day_at(started_at)
    if last < start_day or month > current_month:
        fail("operational_driver_month_unavailable", "الفترة خارج السجل التشغيلي المحفوظ", 422)
    seen = set()
    safe = []
    for row in rows:
        preparation_checkpoint()
        item = deepcopy(row)
        if (not isinstance(item.get("id"), str) or not item["id"] or item["id"] in seen
                or item.get("currency", "SAR") != "SAR"):
            fail("operational_driver_month_incomplete", "هوية حركة الحساب غير مطابقة", 409)
        seen.add(item["id"])
        try:
            if date.fromisoformat(item["business_date"]).isoformat() != item["business_date"]:
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            fail("operational_driver_month_incomplete", "تاريخ حركة الحساب غير موثق", 409)
        _amount(item["amount"])
        item.setdefault("component", "other")
        _component_delta(item)
        item.pop("balance_after", None)
        safe.append(item)
    safe.sort(key=row_order)
    # Monetary reviews/manual entries can be committed after the last provider
    # refresh. Their proved clocks must remain visible, while closing eligibility
    # still requires source coverage through the complete month cutoff.
    as_of_day = max([source_day, *(row["business_date"] for row in safe)])
    if first > as_of_day:
        fail("operational_driver_month_unavailable", "الفترة خارج السجل التشغيلي المحفوظ", 422)
    cutoff = None
    if predecessor:
        if (predecessor.get("driver_id") != driver_id or predecessor["month"] >= month
                or predecessor.get("currency") != "SAR"):
            fail("operational_driver_month_archive_invalid", "ربط الرصيد المرحّل غير مطابق", 503)
        cutoff = predecessor["date_to"]
        # All post-closing corrections are effective in the current open month.
        # Existing source dates stay attached, and the saved month never changes.
        corrections = _late_adjustments(safe, predecessor, current_month, source_day)
        view = [row for row in safe if row["business_date"] > cutoff and row.get("reason") != "opening"] + corrections
        base = predecessor["closing"]
    else:
        view, base = safe, {}
    opening_rows = [row for row in view if row.get("reason") == "opening" or row["business_date"] < first]
    opening = _add(base, components(opening_rows))
    items = [row for row in view if row.get("reason") != "opening" and first <= row["business_date"] <= last]
    items.sort(key=row_order)
    running = opening["net"]
    for row in items:
        running += delta(row, "store_driver")
        row["balance_after"] = decimal_text(running)
    monthly = components(items)
    closing = _add(opening, monthly)
    gross = dict.fromkeys(("fees", "paid", "cash_collected", "cash_remitted", "pending_added", "pending_released"), Decimal(0))
    for row in items:
        if row.get("informational"):
            continue
        change = _component_delta(row)
        reason = row.get("source_reason") if row.get("reason") == "late_period_adjustment" else row.get("reason")
        if row["component"] == "entitlement":
            gross["fees" if reason == "shipping" else "paid"] += change["entitlement"] * (
                1 if reason == "shipping" else -1)
        elif row["component"] == "cash":
            gross["cash_collected" if reason == "cod" else "cash_remitted"] += change["cash"] * (
                1 if reason == "cod" else -1)
        elif row["component"] == "pending":
            gross["pending_added" if change["pending"] > 0 else "pending_released"] += abs(change["pending"])
    economic = [row for row in items if not row.get("informational")]
    pending_cases = {}
    for row in safe:
        if row["component"] == "pending" and not row.get("informational") and row["business_date"] <= last:
            key = row.get("source_entry_id") or row["id"]
            pending_cases[key] = pending_cases.get(key, Decimal(0)) + _component_delta(row)["pending"]
    residuals = {}
    for row in safe:
        case = row.get("pending_case")
        if isinstance(case, dict) and row["business_date"] <= last:
            residuals[case["assignment_id"]] = deepcopy(case)
    result = {"driver_id": driver_id, "name": name, "month": month, "date_from": first,
        "date_to": last, "through_date": min(last, as_of_day), "currency": "SAR", "revision": revision,
        "as_of": as_of, "source_through_date": source_day, "started_at": started_at, "session_scope": session_scope,
        "status": "open", "complete": True, "opening": _text(opening),
        "monthly": _text({**monthly, **gross}), "closing": _text(closing),
        "custody": _text({**closing, "cash": max(closing["cash"], Decimal(0)),
            "pending": max(closing["pending"], Decimal(0))}),
        "opening_components_basis": "recorded_components_with_unallocated_opening",
        "items": list(reversed(items)), "source_rows": [r for r in safe if r["business_date"] <= last],
        "ledger_count": len(items), "entitlement_count": sum(r["component"] == "entitlement" for r in economic),
        "cash_count": sum(r["component"] == "cash" for r in economic),
        "pending_count": sum(value > 0 for value in pending_cases.values()),
        "pending_cases": [residuals[key] for key in sorted(residuals)],
        "can_close": last < source_day and month < current_month, "can_print": bool(can_print),
        "predecessor_snapshot_id": predecessor.get("snapshot_id") if predecessor else None,
        "late_correction_policy": "effective_current_open_month_preserve_closed_source"}
    # Net figures and complete row contents are bound, independently of session.
    result["snapshot_id"] = digest({key: value for key, value in result.items()
                                    if key not in {"session_scope", "can_print", "can_close"}})
    return result


def public_month(model):
    return {key: value for key, value in model.items() if key not in {"items", "source_rows"}}


def page_entries(model, kind, cursor, scope):
    if kind not in {"ledger", "entitlement", "cash"}:
        fail("operational_driver_month_kind_invalid", "نوع تفاصيل الحساب غير صحيح", 422)
    binding = digest([model["driver_id"], model["month"], model["snapshot_id"], kind, scope])
    offset = 0
    if cursor:
        try:
            if not isinstance(cursor, str) or len(cursor) > 2048:
                raise ValueError()
            value = json.loads(b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True))
            if (set(value) != {"offset", "binding"} or value["binding"] != binding
                    or type(value["offset"]) is not int or value["offset"] < 0 or value["offset"] % PAGE_SIZE):
                raise ValueError()
            offset = value["offset"]
        except (ValueError, TypeError, UnicodeDecodeError):
            fail("operational_driver_month_cursor_changed", "تغير الحساب أو الفترة؛ أعد قراءة الملخص", 409)
    rows = [row for row in model["items"] if kind == "ledger" or row["component"] == kind and not row.get("informational")]
    if offset > len(rows):
        fail("operational_driver_month_cursor_changed", "تغيرت تفاصيل الحساب؛ أعد قراءة الملخص", 409)
    selected = rows[offset:offset + PAGE_SIZE]
    next_cursor = None
    if offset + PAGE_SIZE < len(rows):
        next_cursor = urlsafe_b64encode(json.dumps({"offset": offset + PAGE_SIZE,
            "binding": binding}, separators=(",", ":")).encode()).decode().rstrip("=")
    return {"snapshot_id": model["snapshot_id"], "revision": model["revision"], "month": model["month"],
        "kind": kind, "total": len(rows), "items": deepcopy(selected), "next_cursor": next_cursor}


def driver_monthly_rows(state, computed, resource, policy, *, require_complete=False):
    """Complete statement rows with original reserve and evidenced release dates."""
    from operational_balance_workspace import ledger_items
    from operational_driver_responsibility import KIND, checked
    from operational_driver_review_report import validated_review_facts

    rows = ledger_items(state, computed, resource, policy)
    full_scope = resource["access"].get("balance") and resource["access"].get("movements") == "all"
    # Ordinary statements also support explicitly restricted views. Preserve
    # that contract and do not append another actor's historical reserve legs.
    if not full_scope:
        if require_complete:
            fail("operational_report_forbidden", "يتطلب الحساب الشهري صلاحية الرصيد وجميع الحركات", 403)
        return rows
    obligations = {item["id"]: item for item in computed["obligations"]}
    movements = {item["id"]: item for item in state.get("movements", ())}
    facts = state.get("engine", {}).get("facts", {})
    approved = {f["id"]: f for f in validated_review_facts(state)[0]}
    for row in rows:
        row.pop("balance_after", None)
        reason = row.get("reason")
        source = obligations.get(row["id"]) or movements.get(row["id"]) or {}
        review_fact = approved.get(row["id"].removeprefix("driver-review-info:")) if reason == "driver_payment_review" else None
        if review_fact:
            source = {**source, "order_id": review_fact.get("order_id"), "delivered_at": review_fact.get("delivered_at"),
                "workspace_resources": [{"kind": "store_driver", "id": resource["id"]},
                    {"kind": review_fact["destination_type"], "id": review_fact["destination_id"]}]}
        related = source.get("workspace_resources") or [{"kind": "store_driver", "id": resource["id"]}]
        if source.get("bank_id") and source.get("bank_kind"):
            related = [*related, {"kind": source["bank_kind"], "id": source["bank_id"]}]
        row["_reference_resources"] = related
        row["order_id"] = source.get("order_id") if row.get("order_number") else None
        delivered = source.get("delivered_at")
        delivery_fact = facts.get("delivery_event:" + str(source.get("order_id") or ""), {})
        if (not delivered and (delivery_fact.get("party_type"), delivery_fact.get("party_id")) == ("store_driver", resource["id"])):
            delivered = delivery_fact.get("delivered_at")
        if delivered:
            row["delivered_at"] = delivered
        if reason == "shipping":
            row["component"] = "entitlement"
            frozen = facts.get(row.get("automatic_group"), {})
            delivered = delivered or frozen.get("delivered_at")
            if delivered:
                row["delivered_at"] = delivered
                row["business_date"] = day_at(delivered)
        elif reason == "cod":
            row["component"] = "cash"
        elif reason == KIND:
            row["component"] = "pending"
            original = source.get("responsibility_source") or {}
            row["delivered_at"] = original.get("delivered_at")
        else:
            movement = movements.get(row["id"], {})
            original = movements.get(movement.get("reverse_of"), movement)
            movement_kind, direction = original.get("kind"), original.get("direction")
            if movement_kind in {"payment", "settlement"} and direction == "outgoing":
                row["component"] = "entitlement"
            elif movement_kind in {"collection", "settlement"} and direction == "incoming":
                row["component"] = "cash"
            elif movement_kind == "refund":
                row["component"] = "entitlement" if direction == "incoming" else "cash"
            else:
                row["component"] = "other"
    replaced, historical = set(), []
    for item in computed["obligations"]:
        if (item.get("kind") != KIND or item.get("party_id") != resource["id"]
                or item.get("party_type") != "store_driver" or item.get("currency") != "SAR"):
            continue
        sealed = state.get("engine", {}).get("obligations", {}).get(item["id"], {})
        release = sealed.get("responsibility_release")
        manual = sealed.get("manual_review_release")
        if not release and not manual:
            continue
        fact = approved.get(manual["event_id"] if manual else release["review_event_id"])
        if not fact:
            fail("operational_driver_month_incomplete", "تعذر مطابقة تاريخ اعتماد التحصيل", 409)
        if manual:
            # Preserve an already validated explicit manual override, including a
            # partial release, without pretending it satisfied the stricter proof.
            original = sealed.get("responsibility_source", {})
            reserve_amount = decimal_text(_amount(manual["before_confirmed"]))
            release_amount = decimal_text(_amount(manual["released_amount"]))
            delivered_at = original.get("delivered_at") or fact.get("delivered_at")
            business_day = sealed.get("business_date") or day_at(delivered_at)
            release_at = manual["approved_at"]
        else:
            original = checked(sealed, state["owner_id"])
            reserve_amount = release_amount = original["amount"]
            delivered_at = original["delivered_at"]
            business_day = day_at(delivered_at)
            release_at = release["approved_at"]
        # Replacing the current residual with its original reserve and release
        # restores history with exactly the same present financial effect.
        common = {"currency": "SAR", "component": "pending",
            "order_id": original.get("order_id") or fact.get("order_id"),
            "order_number": original.get("order_number") or fact.get("order_number"),
            "delivered_at": delivered_at, "party_id": resource["id"],
            "party_type": "store_driver", "party_name": resource["name"]}
        replaced.add(item["id"])
        historical.append({**common, "id": item["id"], "event_id": item["id"], "reason": KIND, "amount": reserve_amount,
            "business_date": business_day, "recorded_at": delivered_at or sealed.get("recorded_at") or "",
            "side": "for_us", "description": "تحصيل غير نقدي معلّق"})
        key = "driver-responsibility-release:" + fact["id"]
        destination = fact.get("destination_type")
        reference_kind = "bank" if destination == "bank" else "pos_receivable" if destination == "pos_receivable" else "cash" if destination == "cash" else "store_driver"
        destination_id = fact.get("destination_id") or resource["id"]
        residual = _amount(item.get("outstanding", "0"))
        pending_case = None
        if manual and residual > 0:
            pending_case = {"assignment_id": fact["assignment_id"],
                "order_number": original.get("order_number") or fact.get("order_number"),
                "amount": decimal_text(residual), "currency": "SAR", "review_status": "approved",
                "can_correct": False, "can_approve": False,
                "reason": "approved_partial_responsibility_remaining"}
        historical.append({**common, "id": key, "event_id": key, "reason": "driver_responsibility_release", "amount": release_amount,
            "business_date": day_at(release_at), "recorded_at": release_at,
            "side": "for_party", "description": "اعتماد التحصيل غير النقدي",
            "reference": fact.get("transaction_reference") if policy.can_reference(reference_kind, destination_id) else None,
            "_reference_resources": [{"kind": reference_kind, "id": destination_id}],
            **({"pending_case": pending_case} if pending_case else {}),
            "source_entry_id": item["id"]})
    projected, status = with_running_balances(resource, [row for row in rows if row["id"] not in replaced] + historical)
    if status != "available" and require_complete:
        fail("operational_driver_month_incomplete", "تفاصيل الحساب لا تطابق الرصيد المعتمد", 409)
    return projected
