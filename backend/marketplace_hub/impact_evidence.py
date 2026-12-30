"""Pure lifecycle and exact mapping evidence for proposed effects only."""
from .contract import COUNTERS


def lifecycle_issue(order):
    """Check the full order's aggregate state before using any of its lines."""
    if not isinstance(order, dict):
        return "invalid_order"
    if order.get("review_required") or order.get("review_status") == "conflicted":
        return "order_requires_review"
    status = order.get("status")
    if not isinstance(status, str) or status not in {"pending", "confirmed", "partially_shipped", "shipped", "cancelled", "partially_returned", "returned"}:
        return "lifecycle_unknown"
    lines = order.get("lines")
    if not isinstance(lines, list) or not 1 <= len(lines) <= 100:
        return "lines_incomplete"
    totals, seen = dict.fromkeys(COUNTERS, 0), set()
    for line in lines:
        if not isinstance(line, dict):
            return "line_incomplete"
        line_id = line.get("external_line_id")
        if not isinstance(line_id, str) or not line_id.strip() or line_id in seen:
            return "line_identity_unproven"
        seen.add(line_id)
        for key in COUNTERS:
            value = line.get(key)
            if value is None:
                return "quantities_incomplete"
            if type(value) is not int or not (1 if key == "quantity" else 0) <= value <= 100000:
                return "quantities_inconsistent"
            totals[key] += value
        if (line["shipped_quantity"] + line["cancelled_quantity"] > line["quantity"]
                or line["returned_quantity"] > line["shipped_quantity"]):
            return "quantities_inconsistent"
    quantity, shipped, cancelled, returned = (totals[key] for key in COUNTERS)
    proved = {
        "pending": shipped == 0 and returned == 0 and cancelled < quantity,
        "confirmed": shipped == 0 and returned == 0 and cancelled < quantity,
        "partially_shipped": 0 < shipped < quantity - cancelled and returned == 0,
        "shipped": shipped > 0 and shipped + cancelled == quantity and returned == 0,
        "cancelled": cancelled > 0 and shipped + cancelled == quantity and returned == 0,
        "partially_returned": returned > 0 and (returned < shipped or shipped + cancelled < quantity),
        "returned": returned == shipped and shipped > 0 and shipped + cancelled == quantity,
    }
    return None if proved[status] else "status_quantities_inconsistent"


def _identifier(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip() and len(value) <= 200


def mapping_identity(value):
    """Missing/None options is unknown; [] is proved absence of options."""
    if not isinstance(value, dict) or not _identifier(value.get("seller_sku")):
        return None
    if any(key not in value for key in ("variant_id", "listing_id", "options")):
        return None
    if any(value[key] is not None and not _identifier(value[key]) for key in ("variant_id", "listing_id")):
        return None
    options = value["options"]
    if not isinstance(options, list) or len(options) > 20:
        return None
    pairs = []
    for option in options:
        if not isinstance(option, dict) or not all(_identifier(option.get(key)) for key in ("name", "value")):
            return None
        pairs.append((option["name"], option["value"]))
    if len({name for name, _ in pairs}) != len(pairs):
        return None
    return (value["seller_sku"], value["variant_id"], value["listing_id"], tuple(sorted(pairs)))


def matching_components(line, bindings):
    """Select one exact binding, with no SKU fallback for unknown/variant data."""
    key = mapping_identity(line)
    if key is None:
        return None, "mapping_identity_incomplete"
    if isinstance(bindings, dict):
        matches = [bindings[key[0]]] if key[1:] == (None, None, ()) and key[0] in bindings else []
    elif isinstance(bindings, list) and len(bindings) <= 200:
        related = [row for row in bindings if isinstance(row, dict) and row.get("seller_sku") == key[0]]
        if any(mapping_identity(row) is None for row in related):
            return None, "mapping_identity_incomplete"
        matches = [row.get("components") for row in related if mapping_identity(row) == key]
    else:
        matches = []
    if len(matches) != 1:
        return None, "mapping_ambiguous" if len(matches) > 1 else "mapping_not_found"
    parts = matches[0]
    if not isinstance(parts, list) or not 1 <= len(parts) <= 30:
        return None, "components_unproven"
    seen = set()
    for part in parts:
        if (not isinstance(part, dict) or not _identifier(part.get("component_sku"))
                or type(part.get("units")) is not int or not 1 <= part["units"] <= 10000
                or part["component_sku"] in seen):
            return None, "components_unproven"
        seen.add(part["component_sku"])
    return parts, None
