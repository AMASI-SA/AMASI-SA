"""Versioned, provider-independent full snapshots for isolated order staging.

There is deliberately no import of orders, stock, Salla, ERP or accounting here.
Quantities are cumulative evidence, never stock movements. Money may be unknown.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json

CONTRACT_VERSION = "mezan.marketplace.staging.v1"
CHANNELS = ("amazon_sa", "noon_ksa", "trendyol_ksa")
STATUSES = frozenset({"pending", "confirmed", "partially_shipped", "shipped",
                      "cancelled", "partially_returned", "returned", "unknown"})
COUNTERS = ("quantity", "shipped_quantity", "cancelled_quantity", "returned_quantity")


class ContractError(ValueError):
    """A fixed, public error code; never contains an upstream payload."""


class ReviewConflict(ContractError):
    """An explicit review's optimistic revision no longer matches."""


POLICY_VERSION = "line-evidence-v3"
# Full-snapshot lifecycle edges. An arrival timestamp never permits a backwards
# edge. Equal timestamps additionally require strict cumulative line progress.
TRANSITIONS = {
    "unknown": STATUSES,
    "pending": STATUSES - {"unknown"},
    "confirmed": STATUSES - {"unknown", "pending"},
    "partially_shipped": frozenset({"partially_shipped", "shipped", "cancelled", "partially_returned", "returned"}),
    "shipped": frozenset({"shipped", "partially_returned", "returned"}),
    "cancelled": frozenset({"cancelled", "partially_returned", "returned"}),
    "partially_returned": frozenset({"partially_returned", "returned"}),
    "returned": frozenset({"returned"}),
}


def text(value, *, optional=False, limit=200):
    if optional and value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ContractError("invalid_text")
    if any(ord(char) < 32 for char in value):
        raise ContractError("invalid_text")
    return value.strip()


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(text(value).replace("Z", "+00:00"))
    except (ValueError, TypeError) as exc:
        raise ContractError("invalid_timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ContractError("timezone_required")
    return parsed.astimezone(timezone.utc).isoformat()


def identity(*parts):
    """Length-safe composite identity; order IDs alone are never a key."""
    return sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def validate_event(value):
    if not isinstance(value, dict):
        raise ContractError("invalid_event")
    result = {key: text(value.get(key)) for key in (
        "channel", "seller_id", "external_order_id", "event_id")}
    if result["channel"] not in CHANNELS:
        raise ContractError("unsupported_channel")
    result["occurred_at"] = timestamp(value.get("occurred_at"))
    result["status"] = value.get("status", "unknown")
    if result["status"] not in STATUSES:
        raise ContractError("invalid_status")
    # This contract is deliberately Saudi-only. Unknown currency is not SAR.
    if value.get("currency") != "SAR":
        raise ContractError("saudi_currency_unproven")
    result["currency"] = "SAR"
    result["fulfillment"] = value.get("fulfillment", "unknown")
    if result["fulfillment"] not in {"merchant", "platform", "unknown"}:
        raise ContractError("invalid_fulfillment")
    lines = value.get("lines")
    if not isinstance(lines, list) or not 1 <= len(lines) <= 100:
        raise ContractError("invalid_lines")
    result["lines"] = []
    seen = set()
    for source in lines:
        if not isinstance(source, dict):
            raise ContractError("invalid_line")
        line = {key: text(source.get(key)) for key in ("external_line_id", "seller_sku", "title")}
        if line["external_line_id"] in seen:
            raise ContractError("duplicate_line")
        seen.add(line["external_line_id"])
        line.update({key: text(source.get(key), optional=True) for key in ("variant_id", "listing_id")})
        for key in COUNTERS:
            count = source.get(key)
            if type(count) is not int or count < (1 if key == "quantity" else 0) or count > 100000:
                raise ContractError("invalid_quantity")
            line[key] = count
        if (line["shipped_quantity"] + line["cancelled_quantity"] > line["quantity"]
                or line["returned_quantity"] > line["shipped_quantity"]):
            raise ContractError("inconsistent_quantities")
        amount = source.get("unit_price")
        if amount is not None:
            if not isinstance(amount, str) or len(amount) > 30:
                raise ContractError("invalid_money")
            try:
                decimal = Decimal(amount)
            except InvalidOperation as exc:
                raise ContractError("invalid_money") from exc
            if not decimal.is_finite() or decimal < 0 or decimal > Decimal("1000000000") or decimal.as_tuple().exponent < -2:
                raise ContractError("invalid_money")
            amount = format(decimal, ".2f")
        line["unit_price"] = amount
        options = source.get("options", [])
        if not isinstance(options, list) or len(options) > 20:
            raise ContractError("invalid_options")
        if any(not isinstance(option, dict) for option in options):
            raise ContractError("invalid_options")
        line["options"] = [{key: text(option.get(key)) for key in ("name", "value")} for option in options]
        result["lines"].append(line)
    result["lines"].sort(key=lambda line: line["external_line_id"])
    if result["status"] == "cancelled" and any(
        line["quantity"] != line["cancelled_quantity"] + line["shipped_quantity"]
        for line in result["lines"]
    ):
        raise ContractError("cancellation_quantity_unproven")
    quantity = sum(line["quantity"] for line in result["lines"])
    shipped = sum(line["shipped_quantity"] for line in result["lines"])
    cancelled = sum(line["cancelled_quantity"] for line in result["lines"])
    returned = sum(line["returned_quantity"] for line in result["lines"])
    proven = {
        "pending": shipped == 0 and returned == 0 and cancelled < quantity,
        "confirmed": shipped == 0 and returned == 0 and cancelled < quantity,
        "partially_shipped": 0 < shipped < quantity - cancelled and returned == 0,
        "shipped": shipped > 0 and shipped + cancelled == quantity and returned == 0,
        "cancelled": cancelled > 0 and shipped + cancelled == quantity and returned == 0,
        "partially_returned": returned > 0 and (returned < shipped or shipped + cancelled < quantity),
        "returned": returned == shipped and shipped > 0 and shipped + cancelled == quantity,
        "unknown": True,
    }
    if not proven[result["status"]]:
        raise ContractError("status_quantity_unproven")
    return result


def reduce_event(previous, raw_event):
    """Return (proved snapshot, disposition) independently of arrival order.

    Same-time strictly dominating line quantities prove forward progress. Mixed
    directions or contradictory clocks/statuses have no winner: ``conflict_*``
    instructs the repository to retain the candidate for durable review and to
    exclude the order from confirmed component calculations. There is no source
    sequence in v1; event IDs are never used as chronological tie breakers.
    """
    event = validate_event(raw_event)
    if previous is None:
        return {**event, "contract_version": CONTRACT_VERSION, "synthetic": True}, "inserted"
    for key in ("channel", "seller_id", "external_order_id", "currency", "fulfillment"):
        if previous[key] != event[key]:
            raise ContractError("identity_conflict")
    if previous["event_id"] == event["event_id"]:
        if all(previous[key] == event[key] for key in event):
            return deepcopy(previous), "duplicate"
        raise ContractError("event_identity_conflict")
    old_lines = {line["external_line_id"]: line for line in previous["lines"]}
    if set(old_lines) != {line["external_line_id"] for line in event["lines"]}:
        raise ContractError("incomplete_snapshot")
    increases = decreases = False
    terminal_revision = False
    for line in event["lines"]:
        old = old_lines[line["external_line_id"]]
        if any(old[key] != line[key] for key in ("seller_sku", "variant_id", "listing_id", "quantity", "options")):
            raise ContractError("line_identity_conflict")
        increases = increases or any(line[key] > old[key] for key in COUNTERS[1:])
        decreases = decreases or any(line[key] < old[key] for key in COUNTERS[1:])
        if previous["status"] == "cancelled" and any(
            line[key] != old[key] for key in ("shipped_quantity", "cancelled_quantity")
        ):
            terminal_revision = True

    def retain(outcome):
        return deepcopy(previous), outcome

    older = event["occurred_at"] < previous["occurred_at"]
    equal_time = event["occurred_at"] == previous["occurred_at"]
    # A terminal cumulative witness cannot become dismissible merely because it was
    # delivered second. Newer source data that removes that witness contradicts
    # it in either arrival direction; incomparable shipping/cancellation totals
    # are likewise not a proved replacement, regardless of their source clock.
    # The store retains both payloads and forbids choosing the first snapshot as
    # a way to erase protected evidence. Never merge these quantities or elect
    # an older source snapshot as authoritative here.
    incoming_lines = {line["external_line_id"]: line for line in event["lines"]}
    completed_states = {"shipped", "cancelled", "returned"}
    for terminal, other, terminal_lines, other_lines in (
        (previous, event, old_lines, incoming_lines),
        (event, previous, incoming_lines, old_lines),
    ):
        if terminal["status"] not in completed_states:
            continue
        loses_terminal_progress = any(
            terminal_lines[key][counter] > other_lines[key][counter]
            for key in terminal_lines for counter in COUNTERS[1:]
        )
        if loses_terminal_progress and (other["occurred_at"] > terminal["occurred_at"] or (increases and decreases)):
            return retain("conflict_terminal_evidence")
    # Mixed S/C totals can validate both shipped and cancelled labels. Neither
    # label proves the other wrong when quantities are identical, even if one
    # timestamp is later: both lifecycle edges are forbidden by this contract.
    if (not increases and not decreases and previous["status"] != event["status"]
            and (previous["status"] in completed_states or event["status"] in completed_states)
            and event["status"] not in TRANSITIONS[previous["status"]]
            and previous["status"] not in TRANSITIONS[event["status"]]):
        return retain("conflict_terminal_evidence")
    if increases and decreases:
        return retain("conflict_line_progress")
    if decreases:
        # More cumulative quantity is insufficient if its own state would be
        # a forbidden backwards edge from the lesser-quantity snapshot. This
        # must run before stale/equal-time shortcuts, in either arrival order.
        if previous["status"] not in TRANSITIONS[event["status"]]:
            return retain("conflict_state_regression")
        if older:
            return retain("stale")
        if previous["status"] in {"cancelled", "returned"}:
            return retain("terminal")
        if equal_time:
            return retain("dominated_evidence")
        return retain("conflict_quantity_regression")
    if increases:
        if terminal_revision or previous["status"] == "returned":
            return retain("conflict_terminal_revision")
        if older:
            return retain("conflict_source_time_regression")
        if event["status"] not in TRANSITIONS[previous["status"]]:
            return retain("conflict_state_regression")
        if event["status"] == "unknown":
            return retain("conflict_unknown_status")
        return {**event, "contract_version": CONTRACT_VERSION, "synthetic": True}, "updated"
    # Identical counters do not establish ordering between contradictory states.
    if previous["status"] in {"cancelled", "returned"} and event["status"] != previous["status"]:
        return retain("terminal")
    if event["status"] not in TRANSITIONS[previous["status"]]:
        return retain("conflict_state_regression" if not older else "stale")
    same_content = all(previous[key] == event[key] for key in event if key not in {"event_id", "occurred_at"})
    if equal_time:
        return retain("equivalent" if same_content else "conflict_equal_timestamp")
    if older:
        # An older forward state contradicts the recorded newer state too.
        if previous["status"] not in TRANSITIONS[event["status"]]:
            return retain("conflict_state_regression")
        return retain("stale")
    return {**event, "contract_version": CONTRACT_VERSION, "synthetic": True}, "updated"
