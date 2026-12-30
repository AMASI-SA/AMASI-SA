"""Pure Noon handover and batch-cost laboratory, never account authorization.

Visibility, saved defaults, sales eligibility and FBPI permission are separate
synthetic facts. Shipment snapshots retain their own handover. One batch trip
cost is never allocated to every parcel. No legacy account helper is imported.
"""
from copy import deepcopy
from decimal import Decimal

from .contract import ContractError, identity
from .fulfillment import amount_value, money_text, preview_flags, _identifier

CONTRACT_VERSION = "synthetic-noon-handover-v1"
METHODS = ("drop_off", "pickup")
MAX_RECORDS = 200


def _scope(context):
    if (not isinstance(context, dict) or context.get("synthetic") is not True
            or context.get("approved") is not True or context.get("source") != "synthetic_server_context"):
        return None
    scope = context.get("scope")
    if (not isinstance(scope, dict) or scope.get("channel") != "noon_ksa" or scope.get("country") != "SA"
            or scope.get("currency") != "SAR"
            or not all(_identifier(scope.get(key)) for key in ("seller_id", "warehouse_id"))):
        return None
    return {key: scope[key] for key in ("channel", "country", "seller_id", "warehouse_id", "currency")}


def _revision(value):
    return type(value) is int and 1 <= value <= 1000000000


def _stages(context, scope):
    context = context if scope is not None else {}
    methods, default = context.get("visible_methods"), context.get("saved_default")
    visible = (isinstance(methods, list) and len(methods) <= 2 and all(method in METHODS for method in methods)
               and len(set(methods)) == len(methods))
    saved = (isinstance(default, dict) and default.get("method") in METHODS and _revision(default.get("revision")))
    selling, fbpi = context.get("selling_eligible"), context.get("fbpi_authorized")
    proof = lambda known: "proved_synthetic" if known else "unproven"
    stages = {
        "handover_visibility": {"proof": proof(visible), "visible_methods": deepcopy(methods) if visible else None},
        "saved_default": {"proof": proof(saved), "method": default["method"] if saved else None,
                          "revision": default["revision"] if saved else None},
        "selling_eligibility": {"proof": proof(type(selling) is bool), "eligible": selling if type(selling) is bool else None},
        "fbpi_authorization": {"proof": proof(type(fbpi) is bool), "authorized": fbpi if type(fbpi) is bool else None},
    }
    blockers = []
    if scope is None:
        blockers.append("approved_noon_context_missing")
    if not visible:
        blockers.append("handover_visibility_unproven")
    if not saved:
        blockers.append("saved_default_unproven")
    elif visible and default["method"] not in methods:
        blockers.append("saved_default_not_visible")
    if type(selling) is not bool:
        blockers.append("selling_eligibility_unproven")
    elif not selling:
        blockers.append("selling_not_eligible")
    if type(fbpi) is not bool:
        blockers.append("fbpi_authorization_unproven")
    elif not fbpi:
        blockers.append("fbpi_not_authorized")
    return stages, blockers


def _cost(node):
    value = amount_value(node, "SAR")
    return {"known": value is not None, "amount": money_text(value), "currency": "SAR"}


def _aggregate_cost(nodes):
    """Sum proved bounded inputs without reapplying the individual-fee limit."""
    if not nodes or any(node["known"] is not True for node in nodes):
        return _cost(None)
    total = sum((Decimal(node["amount"]) for node in nodes), Decimal(0))
    return {"known": True, "amount": money_text(total), "currency": "SAR"}


def snapshot_noon_shipment(approved_context, *, shipment_id, batch_id, shipment_fee=None, fulfillment="merchant"):
    """Capture a labelled lab snapshot; this never creates an actual shipment."""
    scope = _scope(approved_context)
    if scope is None:
        raise ContractError("approved_noon_context_missing")
    if not _identifier(shipment_id) or not _identifier(batch_id) or fulfillment not in ("merchant", "platform", "unknown"):
        raise ContractError("noon_shipment_identity_invalid")
    stages, _ = _stages(approved_context, scope)
    default = stages["saved_default"]
    if fulfillment == "merchant" and default["proof"] != "proved_synthetic":
        raise ContractError("saved_default_unproven")
    method = default["method"] if fulfillment == "merchant" else "platform" if fulfillment == "platform" else None
    return {"synthetic": True, "scope": deepcopy(scope), "shipment_id": shipment_id, "batch_id": batch_id,
            "fulfillment": fulfillment,
            "method_snapshot": {"method": method, "default_revision": default["revision"] if fulfillment == "merchant" else None},
            "shipment_fee": deepcopy(shipment_fee) if fulfillment != "platform" else None}


def _shipment_groups(shipments, scope):
    groups = {}
    for source in shipments:
        if (not isinstance(source, dict) or not _identifier(source.get("shipment_id"))
                or not _identifier(source.get("batch_id"))):
            raise ContractError("noon_shipment_identity_invalid")
        errors = []
        native_model = source.get("fulfillment")
        model = native_model if native_model in ("merchant", "platform", "unknown") else "unknown"
        if source.get("synthetic") is not True or source.get("scope") != scope:
            errors.append("shipment_scope_unproven")
        if model not in ("merchant", "platform"):
            errors.append("shipment_fulfillment_unproven")
        method = source.get("method_snapshot")
        valid = (isinstance(method, dict) and method.get("method") in METHODS and _revision(method.get("default_revision")))
        if model == "merchant" and not valid:
            errors.append("shipment_method_snapshot_unproven")
        fee = _cost(source.get("shipment_fee")) if model != "platform" else _cost(None)
        if model != "platform" and not fee["known"]:
            errors.append("shipment_fee_unproven")
        row = {"shipment_id": source["shipment_id"], "batch_id": source["batch_id"], "fulfillment": model,
               "method_snapshot": {"method": "platform", "default_revision": None} if model == "platform" else
                   {"method": method["method"], "default_revision": method["default_revision"]} if valid else {"method": None, "default_revision": None},
               "shipment_fee": fee, "blockers": sorted(set(errors))}
        row["status"] = "held" if errors else "isolated_platform" if model == "platform" else "proved_synthetic"
        group = groups.setdefault(row["shipment_id"], {"versions": {}, "batch_ids": set(), "input_records": 0})
        group["versions"][identity(row)] = row
        group["batch_ids"].add(row["batch_id"])
        group["input_records"] += 1
    result = []
    for shipment_id in sorted(groups):
        group = groups[shipment_id]
        row = deepcopy(group["versions"][min(group["versions"])])
        if len(group["versions"]) != 1:
            row["status"] = "held"
            row["blockers"] = sorted(set(row["blockers"] + ["shipment_snapshot_conflict"]))
            row["shipment_fee"] = _cost(None)
        row["affected_batch_ids"] = sorted(group["batch_ids"])
        row["duplicate_records"] = group["input_records"] - len(group["versions"])
        result.append(row)
    return result


def _trip_groups(batches, scope):
    groups = {}
    for source in batches:
        if not isinstance(source, dict) or not _identifier(source.get("batch_id")):
            raise ContractError("noon_batch_identity_invalid")
        errors = []
        record_proven = source.get("synthetic") is True and source.get("scope") == scope
        if not record_proven:
            errors.append("batch_scope_unproven")
        cost = _cost(source.get("transport_cost"))
        if not cost["known"]:
            errors.append("batch_transport_cost_unproven")
        if errors:
            cost = _cost(None)
        row = {"transport_cost": cost, "record_proven": record_proven, "blockers": sorted(set(errors))}
        group = groups.setdefault(source["batch_id"], {"versions": {}, "input_records": 0})
        group["versions"][identity(row)] = row
        group["input_records"] += 1
    return groups


def _batch_preview(batch_id, shipments, trip):
    rows = [row for row in shipments if batch_id in row["affected_batch_ids"]]
    platform = [row for row in rows if row["fulfillment"] == "platform" and row["status"] == "isolated_platform"]
    active = [row for row in rows if row not in platform]
    result = {"batch_id": batch_id, "status": "held", "shipment_ids": [row["shipment_id"] for row in active],
        "excluded_platform_shipments": [row["shipment_id"] for row in platform],
        "transport_cost": {**_cost(None), "counted_once": False}, "shipment_fees": _cost(None),
        "total_cost": _cost(None), "trip_record_proven": False, "duplicate_batch_records": 0, "blockers": []}
    if platform and not active:
        result.update(status="isolated_platform", blockers=["platform_batch_excluded"])
        return result
    errors = result["blockers"]
    if not active:
        errors.append("batch_shipment_manifest_unproven")
    for row in active:
        errors.extend(row["blockers"])
    if trip is None:
        errors.append("batch_transport_cost_unproven")
    else:
        result["trip_record_proven"] = all(row["record_proven"] for row in trip["versions"].values())
        result["duplicate_batch_records"] = trip["input_records"] - len(trip["versions"])
        if len(trip["versions"]) != 1:
            errors.append("batch_transport_cost_conflict")
        else:
            view = trip["versions"][min(trip["versions"])]
            errors.extend(view["blockers"])
            result["transport_cost"] = {**deepcopy(view["transport_cost"]), "counted_once": view["transport_cost"]["known"]}
    if active and all(not row["blockers"] and row["shipment_fee"]["known"] for row in active):
        result["shipment_fees"] = _aggregate_cost([row["shipment_fee"] for row in active])
    if not errors and result["transport_cost"]["known"] and result["shipment_fees"]["known"]:
        result["total_cost"] = _aggregate_cost([result["transport_cost"], result["shipment_fees"]])
        result["status"] = "proved_synthetic"
    errors[:] = sorted(set(errors))
    return result


def _summary(batches, shipments):
    active = [row for row in batches if row["status"] != "isolated_platform"]
    summary = {"batch_count": len(active), "trip_count": len(active) if active and all(row["trip_record_proven"] for row in active) else None,
        "transport_total": None, "shipment_fee_total": None, "total_cost": None,
        "known_total_subtotal": None, "unknown_batches": None,
        "excluded_platform_shipments": sum(row["status"] == "isolated_platform" for row in shipments), "currency": "SAR"}
    if not active:
        return summary
    summary["unknown_batches"] = sum(not row["total_cost"]["known"] for row in active)
    for output, field in (("transport_total", "transport_cost"), ("shipment_fee_total", "shipment_fees"), ("total_cost", "total_cost")):
        if all(row[field]["known"] for row in active):
            summary[output] = money_text(sum((Decimal(row[field]["amount"]) for row in active), Decimal(0)))
    proved = [Decimal(row["total_cost"]["amount"]) for row in active if row["total_cost"]["known"]]
    if proved:
        summary["known_total_subtotal"] = money_text(sum(proved, Decimal(0)))
    return summary


def preview_noon_handover(approved_context, *, shipments=(), batches=()):
    """Separate lab evidence and costs; never infer account rights or zero cost."""
    if (not isinstance(shipments, (tuple, list)) or not isinstance(batches, (tuple, list))
            or len(shipments) > MAX_RECORDS or len(batches) > MAX_RECORDS):
        raise ContractError("noon_preview_limit")
    scope = _scope(approved_context)
    stages, blockers = _stages(approved_context, scope)
    default = stages["saved_default"]
    result = {"mode": "synthetic_noon_handover_preview", "contract_version": CONTRACT_VERSION, **preview_flags(),
        "scope": scope, "stages": stages, "status": "held" if blockers else "proved_synthetic",
        "new_shipment_handover": {"status": "held" if blockers else "proved_synthetic", "method": default["method"],
                                   "default_revision": default["revision"], "blockers": list(blockers)},
        "shipments": [], "batches": [], "summary": _summary([], []), "blockers": list(blockers)}
    if scope is None:
        return result
    result["shipments"] = _shipment_groups(shipments, scope)
    trips = _trip_groups(batches, scope)
    batch_ids = set(trips) | {batch_id for row in result["shipments"] for batch_id in row["affected_batch_ids"]}
    result["batches"] = [_batch_preview(batch_id, result["shipments"], trips.get(batch_id)) for batch_id in sorted(batch_ids)]
    result["summary"] = _summary(result["batches"], result["shipments"])
    result["blockers"] = sorted(set(result["blockers"] + [code for row in result["batches"] if row["status"] == "held" for code in row["blockers"]]))
    if result["blockers"]:
        result["status"] = "held"
    elif result["batches"] and all(row["status"] == "isolated_platform" for row in result["batches"]):
        result["status"] = "isolated_platform"
    return result


def build_noon_handover_demo():
    """Fixed, public-safe synthetic examples for optional catalog embedding."""
    context = {"synthetic": True, "approved": True, "source": "synthetic_server_context",
        "scope": {"channel": "noon_ksa", "country": "SA", "seller_id": "SYN-NOON-DEMO-SELLER",
                  "warehouse_id": "SYN-NOON-DEMO-WAREHOUSE", "currency": "SAR"},
        "visible_methods": ["drop_off", "pickup"], "saved_default": {"method": "drop_off", "revision": 1},
        "selling_eligible": True, "fbpi_authorized": True}
    money = lambda amount: {"amount": amount, "currency": "SAR"}
    trip = lambda batch_id, amount: {"synthetic": True, "scope": deepcopy(context["scope"]), "batch_id": batch_id,
                                    "transport_cost": money(amount) if amount is not None else None}
    first = snapshot_noon_shipment(context, shipment_id="SYN-NOON-SHIP-1", batch_id="SYN-NOON-BATCH-1", shipment_fee=money("2.50"))
    second = snapshot_noon_shipment(context, shipment_id="SYN-NOON-SHIP-2", batch_id="SYN-NOON-BATCH-1", shipment_fee=money("3.50"))
    changed = deepcopy(context)
    changed["saved_default"] = {"method": "pickup", "revision": 2}
    new = snapshot_noon_shipment(changed, shipment_id="SYN-NOON-SHIP-NEW", batch_id="SYN-NOON-BATCH-NEW")
    platform = snapshot_noon_shipment(context, shipment_id="SYN-NOON-PLATFORM", batch_id="SYN-NOON-PLATFORM-BATCH", fulfillment="platform")
    examples = [
        ("visible_only", "ظهور الخيار لا يثبت الحفظ أو الأهلية أو التفويض", {**context, "saved_default": None, "selling_eligible": None, "fbpi_authorized": None}, (), ()),
        ("saved_not_eligible", "الافتراضي محفوظ وأهلية البيع مستقلة", {**context, "selling_eligible": False, "fbpi_authorized": None}, (), ()),
        ("eligible_without_fbpi", "أهلية البيع لا تثبت تفويض FBPI", {**context, "fbpi_authorized": None}, (), ()),
        ("default_snapshot", "تغيير الافتراضي يبقي الشحنة القديمة كما هي", changed, (first, new), (trip("SYN-NOON-BATCH-1", "10.00"),)),
        ("batch_cost_once", "رحلة واحدة للدفعة ورسوم كل شحنة منفصلة", context, (first, second, first), (trip("SYN-NOON-BATCH-1", "10.00"), trip("SYN-NOON-BATCH-1", "10.00"))),
        ("unknown_trip_cost", "تكلفة الرحلة المجهولة لا تصبح صفرًا", context, (first,), (trip("SYN-NOON-BATCH-1", None),)),
        ("platform_isolated", "تنفيذ المنصة لا يدخل تكلفة دفعة البائع", context, (platform,), (trip("SYN-NOON-PLATFORM-BATCH", "999.00"),)),
    ]
    return {"mode": "synthetic_noon_handover_demo", "contract_version": CONTRACT_VERSION, **preview_flags(),
        "scenarios": [{"id": key, "title": title, "preview": preview_noon_handover(ctx, shipments=ships, batches=batch_rows)}
                      for key, title, ctx, ships, batch_rows in examples],
        "release_blockers": ["real_selling_eligibility_unproven", "real_fbpi_permission_unproven",
                             "real_handover_settings_unproven", "operational_shipping_and_cost_authority_unapproved"]}
