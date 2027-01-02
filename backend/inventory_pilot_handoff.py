"""Opt-in owner evidence on GET movements. No balance, valuation or cutover decision."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from importlib.metadata import version
import platform
from collections import Counter
from hashlib import sha256
import json
import re

from bson import json_util
from bson import BSON, ObjectId, Timestamp
from fastapi import HTTPException
from pymongo.errors import PyMongoError

import customer_return_restock as restock
from operational_balance_store import digest
from accounting_module_contract import require_owner
from accounting_atomic import SessionDatabase
from inventory_stocktake_service import COUNTS, LOCATIONS, RECEIPTS, scope
from inventory_write_gate import root_db
from product_fulfillment_rules import FULFILLMENT_DECISIONS

# Fixed, unambiguous base products only. No client-supplied owner, product or query.
PILOT = {
    "AMS10010": "1846625714",
    "AMS10012": "1442449138",
    "AMS10013": "263815903",
    "AMS10015": "1496471055",
    "AMS10019": "1675141548",
    "AMS10020": "865092653",
    "AMS10021": "760411129",
    "AMS10022": "1953977018",
    "AMS10027": "826645306",
    "AMS11912": "1081589450",
    "AMS12095": "1765741918",
    "AMS12109": "661484896",
    "AMS12110": "350005851",
}
LIMIT = 500
MAX_BYTES = 4 * 1024 * 1024
TIMEOUT = 20
IDENTITY = "item_type product_id mezan_product_id salla_product_id sku variant_id salla_variant_id configuration_key"
SOURCE = "source_type source_id source_line_id quantity unit valuation_status preparation_state"
LINKS = "receipt_id lot_id"
PLACE = "warehouse_id location_id"
PROOF = (f"id {LINKS} {IDENTITY} {SOURCE} {PLACE} status invoice_id line_id operation_id "
         "source_document_id supplier_id recorded_by created_at posted_at occurred_at financial_effect "
         "currency operational_unit_cost operational_total_cost unit_purchase_cost total_purchase_cost "
         "returned_quantity adopted_quantity schema_version cutover_id physical_receipt_id net_purchase_cost cost_policy_version")
ALLOCATION = f"id {LINKS} {PLACE} quantity item_index inventory_row_key configuration_key binding_id bundle_leaf_id resource_id sourcing_segment_id preparation_state"
EVENT = (f"id event_type {SOURCE} {PLACE} {LINKS} proof_id invoice_id invoice_line_id source_operation_id "
         "original_quantity recorded_by occurred_at financial_writer financial_effect currency return_date supplier_id reservation_id allocation_index original_issue_id consumed_batch_id")
RESTOCK = ("id event_type status case_id order_number order_item_id reservation_id allocation_index "
           "original_issue_id consumed_batch_id original_quantity receipt_id proof_id location_id warehouse_id "
           "product_id salla_product_id variant_id configuration_key expected_version quantity "
           "recorded_by occurred_at financial_effect")
HOLD = ("id order_number line_key status quantity product_id mezan_product_id sku created_at "
        "updated_at released_at consumed_at consumed_by consumed_batch_id")
UNIT = "product_id variant_id bundle_revision order_id order_line_id plan_id consumption_id unit_index state created_at consumed_at actor_id"
DIRECT = "mezan_inventory_reservations_v2"
CURRENT = "unified_orders"
LIFECYCLE = "lifecycle_version requested_quantity reserved_quantity issued_quantity source_revision source_updated_at"
ISSUED = ALLOCATION + " consumed_at consumed_batch_id consumed_by"
ISSUE_FIELDS = ("id event_type status order_number order_item_id reservation_id source_revision batch_id "
                "quantity_before quantity_after physical_quantity_delta financial_effect inventory_authority "
                "recorded_by reason occurred_at")
OPERATIONS = {"batch_id", "quantity", "allocation_start", "allocation_count", "occurred_at"}
LIFECYCLE_FIELDS = set(LIFECYCLE.split()) | {"issued_allocations", "issue_operations", "demand_identity", "legacy_issue_origin"}
NATIVE_EVENTS = {"inventory_reserved", "inventory_reservation_amended", "inventory_released", "inventory_issue"}


def check(condition):
    if not condition:
        raise HTTPException(409, "pilot13_evidence_unresolved")


def fields(names, prefix=""):
    return {prefix + key: 1 for key in names.split()}


def pick(row, names):
    result = {k: row[k] for k in names.split() if k in row}
    check(not any(isinstance(v, (dict, list, bytes)) for v in result.values()))
    return result


async def read_handoff(db, user, *, originals=False):
    try:
        return await asyncio.wait_for(_snapshot(root_db(db), user, originals), timeout=TIMEOUT)
    except HTTPException:
        raise
    except (TimeoutError, asyncio.TimeoutError, PyMongoError):
        raise HTTPException(503, "pilot13_snapshot_unavailable") from None
    except Exception:
        # Never include an underlying database or serialization error in the response.
        raise HTTPException(409, "pilot13_evidence_unresolved") from None


async def read_handoff_bytes(db, user, *, expected_source_git_sha, expected_reader_sha256):
    """Return the existing canonical envelope bytes for the trusted read edge.

    This is not an HTTP authentication surface. The caller supplies its already
    authorized owner and reviewed pins; the snapshot checks the fresh owner.
    The service serializes manifest_fields once, forwarding these original
    bytes unchanged. Source A/release RG never establish deployment commit M.
    """
    if (not isinstance(expected_source_git_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", expected_source_git_sha)
            or not isinstance(expected_reader_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_reader_sha256)):
        raise HTTPException(409, "pilot13_source_pin_invalid")
    try:
        return await asyncio.wait_for(_snapshot(root_db(db), user, True, raw_bytes=True,
            expected_source_git_sha=expected_source_git_sha, expected_reader_sha256=expected_reader_sha256), timeout=TIMEOUT)
    except HTTPException:
        raise
    except (TimeoutError, asyncio.TimeoutError, PyMongoError):
        raise HTTPException(503, "pilot13_snapshot_unavailable") from None
    except Exception:
        raise HTTPException(409, "pilot13_evidence_unresolved") from None


def _pinned(session, point):
    # Motor delegates to PyMongo. Unsupported driver versions fail closed.
    if not isinstance(point, Timestamp) or getattr(getattr(session, "delegate", None), "_snapshot_time", None) != point:
        raise HTTPException(503, "pilot13_snapshot_unavailable")


def _canonical(value):
    return json_util.dumps(value, json_options=json_util.CANONICAL_JSON_OPTIONS,
                           ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


FULL = {RECEIPTS, LOCATIONS, restock.EVENTS, "mezan_inventory_reservations_v2",
        "mezan_component_consumption_units_v1"}
PROJECTED = {"return_cases", FULFILLMENT_DECISIONS, "order_review_workflows"}
# Private full documents are indivisible. Never pass unknown free-form fields
# through as evidence, or describe a redacted record as a full original.
SAFE = set((PROOF + " " + ALLOCATION + " " + EVENT + " " + RESTOCK + " " + HOLD + " " + UNIT +
            """ _id user_id occupancy items placed_at condition total_quantity state code display_code cabinet_id
            cabinet_code row column position updated_by created_by inventory_identity eligibility_identity
            number grid_x grid_y purpose max_items location_numbering cabinet_number warehouse_code
            room_id section_id room_number section_number room_code section_code barcode_value
            barcode_symbology qr_value last_verified_scan
            path kind reference_id receipt_ids unit_cost actual_cost cost_policy direct_unit_cost
            received_quantity unresolved_quantity purchase_option_labels deferred_option_labels
            selections inputs deferred_option_ids option_id value_id
            allocations supplier_service_ids warehouse_ids configuration_keys release_reason
            specifications purchase_configuration selected_context resource_demands bundle_leaves prebuilt
            idempotency_key adopted_receipt_ids purchase_invoice_id purchase_invoice_line_id
            average_cost_before average_cost_after on_hand_before tax_treatment payload_fingerprint
            amounts net tax gross request_hash preview_hash reference selected_context_hash
            reserved_quantity consumed_quantity leaf_id sourcing_mode source_consumption_id
            source_unit_id source_order_id source_order_line_id last_verified_scan_at""").split())


def _controlled_options(row):
    from operational_opening_inventory import valid_configuration_snapshot
    from operational_purchase_metadata import CHOICE

    if (row.get("source_type") not in ("standalone_inventory_entry", "operational_opening_inventory")
            or not valid_configuration_snapshot(row)):
        return False
    config = row["purchase_configuration"]
    deferred, fixed = config["deferred_option_ids"], config["selections"]
    if config["inputs"] or len(deferred) + len(fixed) > 100:
        return False

    def identifier(v):
        return isinstance(v, str) and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", v))

    def label(v):
        return (isinstance(v, str) and bool(re.fullmatch(r"[A-Za-z\u0621-\u063a\u0641-\u064a0-9 ()_-]{1,80}", v))
                and bool(v.strip()) and sum(c.isdigit() for c in v) < 7
                and not re.search(r"secret|password|token|bearer|credentials|authorization", v, re.I))

    if not all(identifier(x) for x in deferred) or deferred != sorted(set(deferred)):
        return False
    labels = row["deferred_option_labels"]
    if len(labels) != len(deferred) or not all(
            isinstance(d, dict) and set(d) == {"option_id", "name"} and d["option_id"] == oid
            and label(d["name"]) for oid, d in zip(deferred, labels)):
        return False
    choices = {}
    for d in row["purchase_option_labels"]:
        if (not isinstance(d, dict) or set(d) != {"option_id", "name", "type", "value_id",
                                                "value", "option_name", "value_name"}
                or not identifier(d["option_id"]) or not identifier(d["value_id"])
                or d["option_id"] in choices or d["option_id"] in deferred
                or not isinstance(d["type"], str) or d["type"] not in CHOICE
                or not label(d["name"]) or d["name"] != d["option_name"]
                or not label(d["value"]) or d["value"] != d["value_name"]):
            return False
        choices[d["option_id"]] = d["value_id"]
    return fixed == [{"option_id": k, "value_id": choices[k]} for k in sorted(choices)]


def _safe_original(value, path=()):
    if isinstance(value, dict):
        checked = set()
        if path == (DIRECT,) and any(k in value for k in LIFECYCLE_FIELDS):
            if not _lifecycle_shape(value):
                return False
            checked |= LIFECYCLE_FIELDS
        if path == ("mezan_component_consumption_units_v1",) and "inventory_shortages" in value:
            shortages = value["inventory_shortages"]
            if (not isinstance(shortages, list) or len(shortages) > LIMIT
                    or any(not isinstance(row, dict) or set(row) != {"binding_id", "resource_id", "missing_quantity"}
                           or not _identifier(row["binding_id"]) or not _identifier(row["resource_id"])
                           or not _quantity(row["missing_quantity"], positive=True) for row in shortages)):
                return False
            checked.add("inventory_shortages")
        if path == (restock.EVENTS,) and value.get("event_type") in NATIVE_EVENTS:
            if not _native_shape(value):
                return False
            checked |= set(ISSUE_FIELDS.split()) | {"before_allocations", "allocations"}
        if path in ((RECEIPTS,), (LOCATIONS, "occupancy", "items")) and any(
                value.get(k) for k in ("purchase_option_labels", "deferred_option_labels", "purchase_configuration")):
            receipt = path == (RECEIPTS,)
            key = value.get("id" if receipt else "receipt_id")
            if (not isinstance(key, str) or not key or key != value.get("_id" if receipt else "lot_id")
                    or not _controlled_options(value)):
                return False
            # Validated in place, including writer-derived specifications. Keep the entire document.
            checked |= {"purchase_configuration", "purchase_option_labels", "deferred_option_labels", "specifications"}
        if path == (LOCATIONS, "occupancy") and isinstance(value.get("items"), dict):
            return False
        return all(k in checked or ((k in SAFE or (path[-1:] == ("bundle_leaves",)
                                                   and k == "name" and isinstance(v, str)))
                   and _safe_original(v, path + (k,))
                   and (k not in {"specifications", "selected_context", "inputs", "purchase_option_labels",
                                  "deferred_option_labels"} or not v))
                   for k, v in value.items())
    if isinstance(value, list):
        return all(_safe_original(v, path) for v in value)
    return not isinstance(value, (bytes, bytearray))


def _identifier(value, *, nullable=False):
    return value is None if nullable and value is None else (
        isinstance(value, str) and 0 < len(value) <= 256 and value == value.strip())


def _quantity(value, *, positive=False, signed=False):
    try:
        if isinstance(value, bool):
            return False
        number = Decimal(str(value))
        return (number.is_finite() and abs(number) <= Decimal("1e15")
                and (signed or (number > 0 if positive else number >= 0)))
    except (InvalidOperation, ValueError, TypeError):
        return False


def _instant(value, *, nullable=False):
    if value is None:
        return nullable
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.tzinfo is not None
    except (AttributeError, TypeError, ValueError):
        return False


def _legacy_shape(marker):
    keys = {"version", "allocation_start", "allocation_count", "allocations_hash", "reservation_id",
            "reservation_mongo_id", "consumed_at", "consumed_batch_id", "consumed_by", "source_revision", "source_updated_at"}
    return (isinstance(marker, dict) and set(marker) == keys and type(marker["version"]) is int and marker["version"] == 1
        and type(marker["allocation_start"]) is int and marker["allocation_start"] == 0
        and type(marker["allocation_count"]) is int and 0 < marker["allocation_count"] <= 10000
        and isinstance(marker["allocations_hash"], str) and re.fullmatch(r"[0-9a-f]{64}", marker["allocations_hash"])
        and all(_identifier(marker[k]) for k in ("reservation_id", "reservation_mongo_id"))
        and all(_identifier(marker[k], nullable=True) for k in ("consumed_batch_id", "consumed_by"))
        and _instant(marker["consumed_at"], nullable=True) and _instant(marker["source_updated_at"], nullable=True)
        and (marker["source_revision"] is None or type(marker["source_revision"]) is int and marker["source_revision"] >= 0))


def _lifecycle_shape(row):
    if (type(row.get("lifecycle_version")) is not int or row["lifecycle_version"] != 1
            or any(not _quantity(row.get(k)) for k in ("requested_quantity", "reserved_quantity", "issued_quantity"))
            or type(row.get("source_revision")) is not int or row["source_revision"] < 0
            or not _instant(row.get("source_updated_at"), nullable=True)):
        return False
    issued, operations = row.get("issued_allocations"), row.get("issue_operations", [])
    live = row.get("allocations", [])
    if (not isinstance(issued, list) or len(issued) > 10000 or not isinstance(live, list) or len(live) > 10000
            or not isinstance(operations, list) or len(operations) > 1000
            or any(not isinstance(part, dict) or not _quantity(part.get("quantity"), positive=True)
                   or not _safe_original(part, (DIRECT, "issued_allocations")) for part in [*issued, *live])):
        return False
    for operation in operations:
        if (not isinstance(operation, dict) or set(operation) != OPERATIONS or not _identifier(operation["batch_id"])
                or not _quantity(operation["quantity"], positive=True) or not _instant(operation["occurred_at"])
                or type(operation["allocation_start"]) is not int or operation["allocation_start"] < 0
                or type(operation["allocation_count"]) is not int or operation["allocation_count"] < 1
                or operation["allocation_start"] + operation["allocation_count"] > len(issued)):
            return False
    demand = row.get("demand_identity", {})
    if (not isinstance(demand, dict) or set(demand) - {"product_id", "mezan_product_id", "variant_id", "sku", "source_identity", "configuration_keys"}
            or any(not isinstance(demand.get(k, ""), str) for k in ("product_id", "mezan_product_id", "variant_id", "sku"))
            or not isinstance(demand.get("configuration_keys", []), list)
            or any(not _identifier(v) for v in demand.get("configuration_keys", []))):
        return False
    source = demand.get("source_identity", {})
    if (not isinstance(source, dict) or set(source) - {"product_id", "salla_product_id", "variant_id", "specifications"}
            or source.get("specifications") not in (None, {})
            or any(v is not None and not _identifier(v) for k, v in source.items() if k != "specifications")):
        return False
    return "legacy_issue_origin" not in row or _legacy_shape(row["legacy_issue_origin"])


def _native_shape(row):
    expected = set(ISSUE_FIELDS.split()) | {"_id", "user_id", "before_allocations", "allocations"}
    return (set(row) == expected and row.get("_id") == row.get("id") and _identifier(row.get("id"))
        and row.get("status") == "committed" and row.get("financial_effect") == "none"
        and row.get("inventory_authority") == "mezan_operational_inventory_v2"
        and all(_identifier(row.get(k)) for k in ("user_id", "order_number", "order_item_id", "reservation_id", "recorded_by"))
        and _instant(row.get("occurred_at")) and _identifier(row.get("batch_id"), nullable=True)
        and (row.get("source_revision") is None or type(row["source_revision"]) is int and row["source_revision"] >= 0)
        and all(_quantity(row.get(k)) for k in ("quantity_before", "quantity_after"))
        and _quantity(row.get("physical_quantity_delta"), signed=True)
        and isinstance(row.get("reason"), str) and bool(re.fullmatch(r"[a-z_]{0,100}", row["reason"]))
        and all(isinstance(row.get(k), list) and len(row[k]) <= 10000
                and all(isinstance(p, dict) and _quantity(p.get("quantity"), positive=True)
                        and _safe_original(p, (restock.EVENTS, k)) for p in row[k])
                for k in ("before_allocations", "allocations")))


def _source_shape(source, fence):
    watermark, job = source.get("g47_salla_snapshot", {}), source.get("inventory_order_intake", {})
    if not isinstance(watermark, dict) or not isinstance(job, dict) or not isinstance(fence, dict):
        return False
    for record in (watermark, fence, job):
        for name in ("revision", "source_revision", "version"):
            if name in record and (type(record[name]) is not int or record[name] < 1):
                return False
    for record in (watermark, fence):
        if ("source_updated_at" in record and not _instant(record["source_updated_at"], nullable=True)
                or any(k in record and type(record[k]) is not bool for k in ("cancelled", "requires_authoritative_refresh"))):
            return False
    if "status" in fence and fence["status"] not in {"active", "partial", "not_reserved", "cancelled", "blocked"}:
        return False
    entry = job.get("pending_review_entry")
    if entry is None:
        return True
    if (not isinstance(entry, dict) or set(entry) != {"source_revision", "source_updated_at", "received_at", "receipt_basis"}
            or type(entry["source_revision"]) is not int or entry["source_revision"] < 1
            or not _instant(entry["source_updated_at"], nullable=True)
            or entry["receipt_basis"] not in {"canonical_commit", "webhook_ingress"}):
        return False
    return isinstance(entry["received_at"], datetime) or _instant(entry["received_at"])


def _same_source_time(*values):
    if all(value is None for value in values):
        return True
    return all(_instant(value) for value in values) and len({
        datetime.fromisoformat(value.replace("Z", "+00:00")) for value in values}) == 1


def _same_legacy_time(left, right):
    def instant(value):
        if value is None or value == "":
            return None
        if isinstance(value, datetime):
            return (value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value).astimezone(timezone.utc)
        if _instant(value):
            return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
        raise ValueError("legacy_issue_time_unresolved")
    try:
        return instant(left) == instant(right)
    except ValueError:
        return False


def _safe_projection(value, projection, path=""):
    if isinstance(value, list):
        return all(_safe_projection(v, projection, path) for v in value)
    if isinstance(value, dict):
        return (not path or path not in projection) and all(
            _safe_projection(v, projection, f"{path}.{k}" if path else k) for k, v in value.items())
    return path in projection and not isinstance(value, (bytes, bytearray))


def no_secrets(value):
    blocked = {"password", "passwd", "access_token", "refresh_token", "mongo_uri",
               "mongo_url", "connection_string", "authorization", "credentials", "secret"}
    if isinstance(value, dict):
        check(not blocked.intersection(str(k).casefold() for k in value))
        for key, child in value.items():
            no_secrets(key)
            no_secrets(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            no_secrets(child)
    elif isinstance(value, str):
        check("mongodb://" not in value.lower() and "mongodb+srv://" not in value.lower())


def _bindings(data, originals, collection, view, state):
    selected = {row["document_id"]: row for row in data[view]}
    result = []
    seen = set()
    for part in originals[collection]:
        for doc in part["documents"]:
            key = str(doc["_id"])
            direct = view == "reservations"
            lifecycle = direct and doc.get("lifecycle_version") == 1
            if key not in selected or (not lifecycle and doc.get(state) != "consumed"):
                continue
            row = selected[key]
            check((lifecycle or row[state] == "consumed") and (not direct or row["id"] == doc.get("id")))
            for allocation in row.get("issued_allocations", []) if lifecycle else row["allocations"]:
                index = allocation["index"]
                parts = doc.get("issued_allocations" if lifecycle else "allocations") or []
                check(type(index) is int and 0 <= index < len(parts))
                if (key, index) in seen:
                    continue
                seen.add((key, index))
                original = parts[index]
                issue = restock.issue_id(doc, index)
                check(issue == allocation["issue_id"])
                binding = dict(collection=collection, query_index=part["query_index"],
                               origin="customer_return_restock.issue_id" if direct else "inventory_stocktake_service.movements",
                               stored_mongo_event=False, source_issue_id=issue, document_id=key,
                               allocation_index=index, occurred_at=original.get("consumed_at", doc.get("consumed_at")),
                               quantity=original.get("quantity"), proof_id=original.get("receipt_id"),
                               lot_id=original.get("lot_id"), linked_to_pilot=allocation["linked_to_pilot"],
                               allocation_sha256=sha256(_canonical(original)).hexdigest())
                if direct:
                    binding.update(reservation_id=doc["id"], order_number=doc.get("order_number"),
                                   order_item_id=doc.get("line_key"), consumed_batch_id=original.get("consumed_batch_id", doc.get("consumed_batch_id")))
                    if lifecycle:
                        binding["allocation_field"] = "issued_allocations"
                else:
                    binding.update(pick(doc, "consumption_id order_id order_line_id plan_id unit_index"))
                result.append(binding)
    return result


def _source_pins(*, lifecycle=False):
    names = """inventory_pilot_handoff.py inventory_stocktake_service.py accounting_module_contract.py accounting_write_control.py accounting_atomic.py inventory_write_gate.py fulfillment_v2_routes.py customer_return_restock.py operational_balance_store.py product_fulfillment_rules.py operational_atomic.py operational_salla_release.py purchase_receiving_service.py salla_integration/crypto.py inventory_stocktake_routes.py operational_inventory_purchase_receipts.py operational_opening_inventory.py operational_purchase_metadata.py inventory_option_configuration.py standalone_inventory_entry.py release_identity.py""".split()
    root = Path(__file__).parent
    if lifecycle:
        names.append("inventory_reservation_lifecycle.py")
    return {"backend/" + name: {"sha256": sha256((root / name).read_bytes()).hexdigest()} for name in names}


def _private(body, data, capture, point):
    originals = {}
    for part in capture["parts"]:
        docs = part["documents"]
        part["sha256"] = sha256(_canonical(docs)).hexdigest()
        part["row_sha256"] = [sha256(_canonical(d)).hexdigest() for d in docs]
        originals.setdefault(part["collection"], []).append(part)
    lifecycle = "lineage_contract" in data
    check(set(originals) == FULL | PROJECTED | ({CURRENT} if lifecycle else set()))
    meta = {k: v for k, v in body.items() if k not in data}
    meta.update(schema="amasi-pilot13-private-originals-v3" if lifecycle else "amasi-pilot13-private-originals-v2", atClusterTime=point,
                source_head=meta["release"].get("source_git_sha"), source_file_pins=_source_pins(lifecycle=lifecycle),
                reference_reader_sha256="3a07a65dd2a09682a7810b4192359228802107b0b27a330034107bcc3bd6197f",
                reviewed_source_head="967ef4556c1cfc1b4679737323a41551076267a4",
                reviewed_source_A="4dbe0ed30bd177d7583eda94ef4a9772bada05b6",
                pilot=PILOT, namespace=capture["namespace"], cluster=capture["cluster"], queries=capture["queries"],
                limits=dict(documents_per_query=LIMIT, bson_read_bytes=MAX_BYTES, envelope_bytes=MAX_BYTES,
                            actual_read_bson_bytes=capture["bytes"], max_time_ms=4000, timeout_seconds=TIMEOUT,
                            byte_scope="helper queries and original rereads only"),
                driver=dict(python=platform.python_version(), motor=version("motor"), pymongo=version("pymongo")),
                created_at=datetime.now(timezone.utc).isoformat(), component_consumption="held",
                absence_is_zero=False, posting_authorized=False, erp_activation=False, cutover_activation=False,
                originals_are_not_additional_movements=True, opening_collection_queries_added=True,
                cost_evidence_only=True, valuation_authorized=False)
    meta["collection_sha256"] = {k: sha256(_canonical(v)).hexdigest() for k, v in originals.items()}
    return {"metadata": meta, "helper_projection": data, "originals": originals,
            "derived_source_issue_bindings": _bindings(data, originals, "mezan_inventory_reservations_v2",
                                                       "reservations", "status"),
            "derived_component_issue_bindings": _bindings(data, originals, "mezan_component_consumption_units_v1",
                                                          "component_units", "state"),
            "binding_coverage": ("selected issued-history slices only; native envelopes are the same effects; empty does not prove absence"
                                 if lifecycle else "selected consumed allocations only; empty does not prove absence")}


def _seal(data, owner, point, capture=None, *, raw_bytes=False, expected_source_git_sha=None, expected_reader_sha256=None):
    from release_identity import BOOT_RELEASE_IDENTITY as release
    manifest = {}
    for name, values in data.items():
        if isinstance(values, list) or name == "actual_restock":
            manifest[name] = {"count": None if values is None else len(values),
                              "sha256": sha256(_canonical(values)).hexdigest(),
                              "row_sha256": [sha256(_canonical(v)).hexdigest() for v in values or []]}
    body = {"schema": "pilot13-v2" if "lineage_contract" in data else "pilot13-v1", "read_only": True, "owner_id": owner, "is_owner": True,
            "atClusterTime": {"t": point.time, "i": point.inc},
            "release": pick(release, "verified_identity_available source_git_sha release_id protocol_version"),
            "reader_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
            "manifest": manifest, **data}
    if capture is not None:
        payload = _private(body, data, capture, point)
        no_secrets(payload)
        envelope = dict(hash_algorithm="sha256", hash_scope="canonical ExtendedJSON v2 UTF8 payload",
                        payload_sha256=sha256(_canonical(payload)).hexdigest(), payload=payload)
        content = _canonical(envelope)
        if max(len(BSON.encode(envelope)), len(content)) > MAX_BYTES:
            raise HTTPException(413, "pilot13_evidence_limit")
        check(_canonical(json_util.loads(content)) == content)
        if raw_bytes:
            reader = body["reader_sha256"]
            if (release.get("verified_identity_available") is not True
                    or release.get("source_git_sha") != expected_source_git_sha
                    or release.get("protocol_version") != 5
                    or not isinstance(release.get("release_id"), str)
                    or not re.fullmatch(r"rg5-[0-9a-f]{64}", release["release_id"])
                    or reader != expected_reader_sha256):
                raise HTTPException(409, "pilot13_verified_source_pin_required")
            meta = payload["metadata"]
            lifecycle = meta["schema"] == "amasi-pilot13-private-originals-v3"
            identity = dict(source_git_sha=release["source_git_sha"], deployment_git_sha=None,
                deployment_identity_available=False, release_id=release["release_id"], protocol_version=5,
                verified_identity_available=True, reader_sha256=reader)
            profile = dict(name="lifecycle-v3" if lifecycle else "legacy-v2", private_schema=meta["schema"],
                helper_schema=body["schema"], lineage_version=1 if lifecycle else 0,
                source_pin_count=len(meta["source_file_pins"]))
            manifest = dict(schema=meta["schema"], payload_sha256=envelope["payload_sha256"],
                release=body["release"], deployment_git_sha=None, deployment_identity_available=False,
                reader_sha256=reader, source_file_pins=meta["source_file_pins"], sha256=sha256(content).hexdigest(),
                bytes=len(content), atClusterTime={"$timestamp": {"t": point.time, "i": point.inc}},
                created_at=meta["created_at"])
            return dict(original_envelope_raw=content, manifest_fields=manifest, source_identity=identity,
                        profile=profile, observed_at=meta["created_at"])
        return json.loads(content)
    no_secrets(body)
    encoded = _canonical(body)
    if len(encoded) > MAX_BYTES:
        raise HTTPException(413, "pilot13_evidence_limit")
    # Keep the v1 view readable and reject lossy BSON conversions.
    body["evidence_sha256"] = sha256(encoded).hexdigest()
    options = json_util.JSONOptions(json_mode=json_util.JSONMode.LEGACY, strict_number_long=True,
                                    datetime_representation=json_util.DatetimeRepresentation.NUMBERLONG)
    result = json.loads(json_util.dumps(body, json_options=options, ensure_ascii=False, allow_nan=False))
    restored = json_util.loads(json.dumps(result))
    restored.pop("evidence_sha256")
    check(_canonical(restored) == encoded)
    if len(json.dumps(result, ensure_ascii=False).encode()) > MAX_BYTES:
        raise HTTPException(413, "pilot13_evidence_limit")
    return result


class _EvidenceSession(SessionDatabase):
    """Expose only session-bound reads used by owner checks and the fixed helper."""
    def __getitem__(self, name):
        if name == "users":
            lookup = super().__getitem__(name).find_one

            async def find_one(query, projection):
                check(query == {"id": self._owner} and isinstance(projection, dict))
                row = await lookup(query, projection, max_time_ms=4000)
                # Refuse non-owners before scope() can read staff assignments.
                if projection.get("role"):
                    require_owner(row or {})
                return row
            return SimpleNamespace(find_one=find_one)
        check(name in FULL | PROJECTED | {CURRENT, COUNTS, "mezan_products_v2", "purchase_invoices",
              "mz2_operational_inventory_openings_v1", "mz2_standalone_inventory_entries_v1",
              "mz2_inventory_purchase_receipts_v1"})
        lookup = super().__getitem__(name).find

        def find(query, projection):
            check(query.get("user_id") == self._owner)
            return lookup(query, projection)
        return SimpleNamespace(find=find)


async def _snapshot(raw, user, originals, *, raw_bytes=False, expected_source_git_sha=None, expected_reader_sha256=None):
    async with await raw.client.start_session(snapshot=True) as session:
        # Capture the server's exact snapshot point, never operationTime, wall time
        # or a financial revision. Motor pins subsequent reads to this atClusterTime.
        actor_id = user.get("id")
        if not isinstance(actor_id, str) or not actor_id:
            raise HTTPException(403, "pilot13_owner_required")
        anchor = await raw.command({
            "find": "users", "filter": {"id": actor_id}, "projection": {"_id": 0, "id": 1},
            "limit": 2, "readConcern": {"level": "snapshot"}, "maxTimeMS": 3000,
        }, session=session)
        cursor = anchor["cursor"]
        point = cursor.get("atClusterTime")
        _pinned(session, point)
        if cursor["firstBatch"] != [{"id": actor_id}]:
            raise HTTPException(403, "pilot13_owner_required")
        scoped = _EvidenceSession(raw, session)
        scoped._owner = actor_id
        actor, owner, context = await scope(scoped, user)
        require_owner(actor)
        check(context["is_owner"] and owner == actor_id)
        if raw_bytes and actor.get("is_active") is not True:
            raise HTTPException(403, "pilot13_active_owner_required")
        scoped._capture = None
        if originals:
            topology = raw.client.topology_description
            scoped._capture = dict(parts=[], queries=[], namespace=raw.name, bytes=0,
                                   cluster={"type": topology.topology_type_name,
                                            "set_name": topology.replica_set_name})
        data = await _read(scoped, owner)
        _pinned(session, point)
        return await asyncio.to_thread(_seal, data, owner, point, scoped._capture, raw_bytes=raw_bytes,
            expected_source_git_sha=expected_source_git_sha, expected_reader_sha256=expected_reader_sha256)


async def _read(db, owner):
    remaining = MAX_BYTES

    async def fetch(collection, query, projection):
        nonlocal remaining
        cursor = db[collection].find(query, projection)
        result = []
        async for doc in cursor.max_time_ms(4000).limit(LIMIT + 1):
            remaining -= len(BSON.encode(doc))
            if len(result) >= LIMIT or remaining < 0:
                raise HTTPException(413, "pilot13_evidence_limit")
            result.append(doc)
        return result

    capture = getattr(db, "_capture", None)
    recording = isinstance(capture, dict)

    async def rows(collection, query, projection):
        query_index = len(capture["queries"]) if recording else None
        scoped = {**query, "user_id": owner}
        record = recording and collection in FULL | PROJECTED | {CURRENT}
        selected = {**projection, "_id": 1} if record else projection
        result = await fetch(collection, scoped, selected)
        if recording:
            capture["queries"].append(dict(query_index=query_index, collection=collection, query=scoped,
                                           projection=selected, count=len(result), original_reread=record))
        if record:
            actual = None if collection in FULL else {**projection, "_id": 1, "user_id": 1}
            docs = await fetch(collection, scoped, actual)
            check(len(docs) == len(result) and all(d["user_id"] == owner for d in docs)
                  and {_canonical(d["_id"]) for d in docs} == {_canonical(d["_id"]) for d in result})
            if actual is None:
                if not all(_safe_original(d, (collection,)) for d in docs):
                    raise HTTPException(409, "pilot13_private_shape_unapproved")
            else:
                # Even a projected scalar may contain an unexpected nested document.
                check(all(_safe_projection(d, actual) for d in docs))
            capture["parts"].append({"collection": collection, "query_index": query_index, "query": scoped,
                            "helper_projection": selected, "helper_count": len(result),
                            "shape": "full_original_document" if actual is None else "original_source_projection",
                            "actual_projection": actual, "count": len(docs), "documents": docs})
            if projection.get("_id") == 0:
                for doc in result:
                    doc.pop("_id")
        if recording:
            capture["bytes"] = MAX_BYTES - remaining
        return result

    expected = {sku: "mpv2_" + pid for sku, pid in PILOT.items()}
    aliases = {key: sku for sku, pid in PILOT.items() for key in (pid, int(pid), expected[sku])}
    ids = list(aliases)
    catalog = await rows("mezan_products_v2", {"$or": [
        {"sku": {"$in": list(PILOT)}}, {"mezan_product_id": {"$in": list(expected.values())}},
        {"salla_product_id": {"$in": ids}}]},
        {"_id": 0, **fields("sku mezan_product_id salla_product_id supplier_id")})
    check(len(catalog) == len(PILOT) and {p.get("sku") for p in catalog} == set(PILOT))
    for p in catalog:
        pick(p, "sku mezan_product_id salla_product_id supplier_id")
        check(p.get("mezan_product_id") == expected[p["sku"]] and str(p.get("salla_product_id")) == PILOT[p["sku"]])

    def match(prefix):
        return [{prefix + key: {"$in": ids}} for key in ("mezan_product_id", "product_id", "salla_product_id")]

    def selected(item):
        return any(item.get(k) in ids for k in ("product_id", "mezan_product_id", "salla_product_id"))

    receipts = await rows(RECEIPTS, {"$or": match("") + match("inventory_identity.")},
                          {"adopted_receipt_ids": 1, **fields(PROOF), **fields(IDENTITY, "inventory_identity.")})
    proofs = []
    covered = set()
    for doc in receipts:
        identity = doc.get("inventory_identity") or {}
        check(isinstance(doc.get("id"), str) and doc["id"] and doc["id"] == doc["_id"])
        keys = {aliases.get(row[k]) for row in (doc, identity)
                for k in ("mezan_product_id", "product_id", "salla_product_id") if row.get(k)}
        check(len(keys) == 1 and None not in keys)
        for row in (doc, identity):
            check(not row.get("variant_id") and not row.get("salla_variant_id"))
            check(not row.get("sku") or row["sku"] in keys)
        covered.update(keys)
        proof = {**pick(doc, PROOF), "inventory_identity": pick(identity, IDENTITY)}
        if "adopted_receipt_ids" in doc:
            refs = doc["adopted_receipt_ids"]
            check(isinstance(refs, list) and all(isinstance(r, str) and r for r in refs))
            proof["adopted_receipt_ids"] = refs
        proofs.append(proof)
    proof_ids = [p["id"] for p in proofs]
    check(len(proof_ids) == len(set(proof_ids)))
    check(covered == set(PILOT))

    origins = await _origins(rows, proofs)
    invoices = {p["invoice_id"] for p in proofs if p.get("source_type") == "purchase_invoice"}
    parties = []
    if invoices:
        keys = "id supplier_counterparty_id supplier_id currency state"
        for invoice in await rows("purchase_invoices", {"id": {"$in": list(invoices)}}, fields(keys)):
            parties.append(pick(invoice, keys))
        check(len(parties) == len(invoices) and {p["id"] for p in parties} == invoices)

    def links(prefix):
        return [{prefix + k: {"$in": proof_ids}} for k in LINKS.split()]

    lots = []
    item_fields = f"{IDENTITY} {SOURCE} {LINKS} placed_at condition"
    locations = await rows(LOCATIONS, {"$or": match("occupancy.items.") + links("occupancy.items.")},
                           {**fields("id warehouse_id code display_code state"), **fields(item_fields, "occupancy.items.")})
    for loc in locations:
        for index, item in enumerate((loc.get("occupancy") or {}).get("items") or []):
            if selected(item) or item.get("receipt_id") in proof_ids or item.get("lot_id") in proof_ids:
                lots.append({**pick(loc, "id warehouse_id code display_code state"),
                             "item_index": index, "item": pick(item, item_fields)})

    direct_holds = {}

    async def holds(collection, header, identity_key, direct):
        key = "allocations." + identity_key + "."
        row_keys = ["receipt:" + rid for rid in proof_ids]
        criteria = match(key) + links(key) + links("allocations.")
        criteria.append({"allocations.inventory_row_key": {"$in": row_keys}})
        if direct:
            criteria += links("issued_allocations.") + match("issued_allocations.eligibility_identity.")
            criteria.append({"issued_allocations.inventory_row_key": {"$in": row_keys}})
        docs = await rows(collection, {"$or": criteria + (match("") if direct else [])},
                          {**fields(header), **fields(ALLOCATION, "allocations."), **fields(IDENTITY + " " + LINKS, key),
                           **({**fields(LIFECYCLE), "issued_allocations": 1, "issue_operations": 1,
                               "legacy_issue_origin": 1} if direct else {})})
        result = []
        for doc in docs:
            lifecycle = direct and doc.get("lifecycle_version") == 1
            if lifecycle:
                check(_lifecycle_shape(doc))
            allocations = []
            for index, a in enumerate(doc.get("allocations") or []):
                identity = a.get(identity_key) or {}
                linked = (selected(identity)
                          or any(row.get(k) in proof_ids for row in (identity, a) for k in LINKS.split())
                          or a.get("inventory_row_key") in row_keys)
                if not linked and not (direct and selected(doc) and not identity):
                    continue
                part = {"index": index, "linked_to_pilot": linked, **pick(a, ALLOCATION),
                        identity_key: pick(identity, IDENTITY + " " + LINKS)}
                if doc.get("status" if direct else "state") == "consumed" and not lifecycle:
                    part["issue_id"] = restock.issue_id(doc, index)
                allocations.append(part)
            if allocations or (direct and selected(doc)):
                check(isinstance(doc["_id"], (str, ObjectId)))
                if direct:
                    # Keep original allocation indices, including non-pilot siblings as context only.
                    direct_holds[doc.get("id")] = {**doc, "user_id": owner}
                item = {"document_id": str(doc["_id"]), **pick(doc, header),
                        "allocation_count": len(doc.get("allocations") or []), "allocations": allocations}
                if lifecycle:
                    issued = []
                    for index, a in enumerate(doc["issued_allocations"]):
                        identity = a.get("eligibility_identity") or {}
                        linked = (selected(identity) or any(r.get(k) in proof_ids for r in (identity, a) for k in LINKS.split())
                                  or a.get("inventory_row_key") in row_keys)
                        if linked:
                            issued.append({"index": index, "linked_to_pilot": True, **pick(a, ISSUED),
                                "eligibility_identity": pick(identity, IDENTITY + " " + LINKS),
                                "issue_id": restock.issue_id(doc, index)})
                    item.update(pick(doc, LIFECYCLE), issued_allocations=issued,
                                issued_allocation_count=len(doc["issued_allocations"]))
                    # In v2, allocations describes only the live remainder;
                    # issued_allocations is the append-only movement history.
                    if doc.get("status") != "active":
                        item.update(allocations=[], allocation_count=0)
                result.append(item)
        return result

    reservations = await holds("mezan_inventory_reservations_v2", HOLD, "eligibility_identity", True)
    units = await holds("mezan_component_consumption_units_v1", UNIT, "inventory_identity", False)
    hold_ids = {h["id"] for h in reservations if h.get("id")}
    check(len(hold_ids) == len(reservations))
    # Read both saved decisions independently. A mismatch is evidence, not permission to repair.
    orders = {"order_number": {"$in": list({h["order_number"] for h in reservations if h.get("order_number")})}}
    decision_fields = "id evaluated_at inventory_reservation_status inventory_reservation_ids"
    decisions = []
    for collection, prefix in ((FULFILLMENT_DECISIONS, ""), ("order_review_workflows", "fulfillment_decision.")):
        projection = {"order_number": 1, **fields(decision_fields, prefix)}
        for doc in await rows(collection, orders, projection):
            decision = (doc.get("fulfillment_decision") or {}) if prefix else doc
            refs = decision.get("inventory_reservation_ids")
            check(refs is None or isinstance(refs, list))
            decisions.append({"collection": collection, **pick(doc, "order_number"),
                              **pick(decision, "id evaluated_at inventory_reservation_status"),
                              "inventory_reservation_ids": None if refs is None else [i for i in refs if i in hold_ids]})

    events, credits, native = [], [], []
    # Read a credit even if a broken proof link would otherwise hide it.
    anchors = links("") + [{"proof_id": {"$in": proof_ids}}]
    credit_links = match("") + [{"reservation_id": {"$in": list(hold_ids)}}]
    native_links = [{"reservation_id": {"$in": list(hold_ids)}}]
    native_links += links("allocations.") + links("allocations.eligibility_identity.")
    query = {"$or": anchors + [{"event_type": restock.EVENT, "$or": credit_links},
        {"event_type": "inventory_issue", "$or": native_links}]}
    for doc in await rows(restock.EVENTS, query, {
            **fields(EVENT), **fields(RESTOCK), **fields("net tax gross", "amounts."),
            **fields(ISSUE_FIELDS), "allocations": 1, "before_allocations": 1}):
        if doc.get("event_type") == restock.EVENT:
            check(doc.get("id") == doc.get("_id"))
            credits.append(pick(doc, RESTOCK))
        elif doc.get("event_type") == "inventory_issue":
            # The original _id is selected for private captures; public reads
            # require its deterministic id too, without exposing Mongo identity.
            original = {k: v for k, v in doc.items() if k not in {"amounts"}}
            original.setdefault("_id", original.get("id"))
            original.setdefault("user_id", owner)
            check(_native_shape(original))
            native.append(original)
        else:
            events.append({**pick(doc, EVENT), "amounts": pick(doc.get("amounts") or {}, "net tax gross")})
    actual = await _verified_restock(rows, owner, proofs, direct_holds, credits, anchors + credit_links)
    differences = []
    delta = f"id product_id variant_id sku {PLACE} difference difference_value unit_cost unit"
    for doc in await rows(COUNTS, {"status": "posted", "$or": match("posted_differences.")},
                          {**fields("id posted_at posted_by"), **fields(delta, "posted_differences.")}):
        for item in doc.get("posted_differences", []):
            if selected(item):
                differences.append({**pick(doc, "id posted_at posted_by"), "line": pick(item, delta)})
    result = {"purchase_parties": parties, "source_lines": origins, "products": catalog, "receipts": proofs, "lots": lots, "reservations": reservations,
            "component_units": units, "decisions": decisions, "warehouse_events": events,
            "posted_differences": differences, "actual_restock": actual or None,
            "actual_restock_coverage": {"ordinary_product": "committed_salla_opening_only",
                                        "component_consumption": "held", "absence_is_zero": False},
            "coverage": "stored product IDs and linked proof IDs only; no inference from inspection or absence"}
    lifecycle_holds = [h for h in direct_holds.values() if h.get("lifecycle_version") == 1]
    if lifecycle_holds or native:
        result.update(await _lineage(rows, owner, lifecycle_holds, native))
    return result


async def _lineage(rows, owner, holds, native):
    """Prove aggregate envelopes and stable issue slices describe one effect."""
    from inventory_reservation_lifecycle import _hash, legacy_issue_allocations_hash

    by_hold = {h["id"]: h for h in holds}
    check(len(by_hold) == len(holds))
    grouped, seen = {}, set()
    for event in native:
        check(event["id"] not in seen and event["reservation_id"] in by_hold)
        seen.add(event["id"])
        key = (event["reservation_id"], event["batch_id"])
        check(key not in grouped)
        grouped[key] = event
    origins, matched = [], set()
    for hold in holds:
        issued, covered = hold["issued_allocations"], set()
        check(sum(Decimal(str(p["quantity"])) for p in issued) == Decimal(str(hold["issued_quantity"])))
        active = hold.get("allocations", []) if hold.get("status") == "active" else []
        check(sum(Decimal(str(p["quantity"])) for p in active) == Decimal(str(hold["reserved_quantity"])))
        marker = hold.get("legacy_issue_origin")
        if marker is not None:
            count = marker["allocation_count"]
            check(_legacy_shape(marker) and count <= len(issued)
                  and marker["reservation_id"] == hold["id"]
                  and marker["reservation_mongo_id"] == str(hold["_id"])
                  and marker["allocations_hash"] == legacy_issue_allocations_hash(issued[:count])
                  and all((p.get("consumed_by") or None) == marker["consumed_by"]
                          and (p.get("consumed_batch_id") or None) == marker["consumed_batch_id"]
                          and _same_legacy_time(p.get("consumed_at"), marker["consumed_at"]) for p in issued[:count]))
            covered.update(range(count))
            origins.append(dict(origin="legacy_issue_origin", reservation_id=hold["id"],
                document_id=str(hold["_id"]), allocation_field="issued_allocations", allocation_start=0,
                allocation_count=count, source_issue_ids=[restock.issue_id(hold, i) for i in range(count)],
                native_event_id=None, stored_mongo_event=False, same_physical_effect=True,
                legacy_issue_origin=marker))
        for operation in hold.get("issue_operations", []):
            start, count = operation["allocation_start"], operation["allocation_count"]
            indices = set(range(start, start + count))
            check(not covered.intersection(indices) and start + count <= len(issued))
            parts = issued[start:start + count]
            event = grouped.get((hold["id"], operation["batch_id"]))
            check(event is not None)
            total = sum(Decimal(str(p["quantity"])) for p in parts)
            check(event["user_id"] == owner and event["order_number"] == hold["order_number"]
                and event["order_item_id"] == hold["line_key"] and event["event_type"] == "inventory_issue"
                and _canonical(event["allocations"]) == _canonical(parts) and event["before_allocations"] == []
                and Decimal(str(operation["quantity"])) == total == Decimal(str(event["quantity_after"]))
                and Decimal(str(event["quantity_before"])) == 0
                and Decimal(str(event["physical_quantity_delta"])) == -total
                and all(p.get("consumed_batch_id") == operation["batch_id"] and _instant(p.get("consumed_at"))
                        and p.get("consumed_by") == event["recorded_by"]
                        and datetime.fromisoformat(p["consumed_at"].replace("Z", "+00:00"))
                        <= datetime.fromisoformat(operation["occurred_at"].replace("Z", "+00:00"))
                        <= datetime.fromisoformat(event["occurred_at"].replace("Z", "+00:00")) for p in parts))
            expected = "inventory-lifecycle:" + _hash([owner, hold["order_number"], hold["id"], "inventory_issue",
                event["source_revision"], event["batch_id"], [], parts])
            check(event["id"] == expected)
            matched.add(event["id"])
            covered.update(indices)
            origins.append(dict(origin="inventory_issue", reservation_id=hold["id"], document_id=str(hold["_id"]),
                allocation_field="issued_allocations", allocation_start=start, allocation_count=count,
                source_issue_ids=[restock.issue_id(hold, i) for i in range(start, start + count)],
                native_event_id=event["id"], stored_mongo_event=True, source_revision=event["source_revision"],
                batch_id=event["batch_id"], quantity=event["quantity_after"], same_physical_effect=True))
        # A gap is not proof that a row came from legacy conversion. Only the
        # writer's positive marker or an original native envelope covers it.
        check(covered == set(range(len(issued))))
    check(matched == seen)

    numbers = sorted({h["order_number"] for h in holds})
    columns = {"_id": 0, "order_number": 1, "g47_salla_snapshot.revision": 1,
        "g47_salla_snapshot.source_updated_at": 1, "g47_salla_snapshot.cancelled": 1,
        "g47_salla_snapshot.requires_authoritative_refresh": 1,
        "inventory_order_intake.version": 1, "inventory_order_intake.source_revision": 1,
        **fields("source_revision source_updated_at received_at receipt_basis", "inventory_order_intake.pending_review_entry.")}
    source_rows = await rows(CURRENT, {"order_number": {"$in": numbers}}, columns)
    sources = {s["order_number"]: s for s in source_rows}
    check(len(sources) == len(source_rows))
    fence_columns = {"_id": 0, "order_number": 1,
        **fields("source_revision source_updated_at cancelled status", "inventory_source_fence.")}
    decision_rows = await rows(FULFILLMENT_DECISIONS, {"order_number": {"$in": numbers}}, fence_columns)
    fences = {d["order_number"]: d.get("inventory_source_fence", {}) for d in decision_rows}
    check(len(fences) == len(decision_rows))
    current = []
    for hold in holds:
        source = sources.get(hold["order_number"], {})
        watermark = source.get("g47_salla_snapshot", {})
        fence = fences.get(hold["order_number"], {})
        check(_source_shape(source, fence))
        job = source.get("inventory_order_intake", {})
        source_revision = watermark.get("revision")
        check(source_revision is None or type(source_revision) is int)
        is_current = (type(source_revision) is int and source_revision == hold["source_revision"]
            == fence.get("source_revision") and not watermark.get("requires_authoritative_refresh")
            and type(watermark.get("cancelled")) is bool and type(fence.get("cancelled")) is bool
            and watermark["cancelled"] == fence["cancelled"]
            and _same_source_time(watermark.get("source_updated_at"), fence.get("source_updated_at"), hold.get("source_updated_at")))
        current.append(dict(order_number=hold["order_number"], reservation_id=hold["id"],
            source_revision=source_revision, source_updated_at=watermark.get("source_updated_at"),
            hold_source_revision=hold["source_revision"], fence_source_revision=fence.get("source_revision"),
            cancelled=watermark.get("cancelled"), fence_cancelled=fence.get("cancelled"),
            requires_authoritative_refresh=bool(watermark.get("requires_authoritative_refresh")),
            current=is_current, pending_review_entry=job.get("pending_review_entry"),
            job_source_revision=job.get("source_revision")))
    envelopes = [{**pick(e, ISSUE_FIELDS), "allocations": e["allocations"],
                  "provenance_only": True, "additional_physical_effect": False} for e in native]
    return dict(issue_origins=origins, native_issue_envelopes=envelopes, current_sources=current,
        lineage_contract=dict(version=1, cohort="pilot13", native_envelopes_are_not_additional_movements=True,
            effect_identity="owner+original_issue_id", issued_indices="append_only", bounded_full_snapshot=True,
            global_history_complete=False, absence_is_zero=False, posting_authorized=False,
            current_source_proof_separate_from_historical_issue=True))


async def _origins(rows, proofs):
    """Read exact source indices. Catalog supplier and receipt supplier are distinct."""
    from operational_opening_inventory import BATCHES, SOURCE
    from standalone_inventory_entry import ENTRIES, SOURCE as ENTRY
    from operational_inventory_purchase_receipts import RECEIPTS as PURCHASES, SOURCE as PURCHASE
    result = []
    header = "id invoice_id recorded_by recorded_at source_type schema_version request_hash preview_hash"
    line_fields = "kind quantity unit unit_cost total_cost warehouse_id location_id invoice_line_id"
    for source, collection in ((SOURCE, BATCHES), (ENTRY, ENTRIES), (PURCHASE, PURCHASES)):
        group = [p for p in proofs if p.get("source_type") == source]
        if not group:
            continue
        docs = await rows(collection, {"id": {"$in": list({p["source_id"] for p in group})}},
                          {**fields(header), **fields("status currency batch_id invoice.supplier_id", "result."),
                           **fields(line_fields, "result.lines."),
                           **fields(IDENTITY, "result.lines.inventory_identity.")})
        batches = {d["id"]: d for d in docs}
        check(len(batches) == len(docs))
        for proof in group:
            doc = batches.get(proof["source_id"])
            if not doc:
                result.append({"proof_id": proof["id"], "collection": collection, "missing": True})
                continue
            data = doc["result"]
            index = int(proof["source_line_id"])
            check(doc["source_type"] == source and data["batch_id"] == doc["id"]
                  and str(index) == proof["source_line_id"] and 0 <= index < len(data["lines"]))
            line = data["lines"][index]
            check(data.get("status") == "approved" and data.get("currency") == proof.get("currency")
                  and line.get("inventory_identity") == proof["inventory_identity"]
                  and all(line.get(k) == proof.get(k) for k in ("quantity", "unit", "location_id", "warehouse_id"))
                  and all(line.get(k) is not None and line[k] == proof.get("operational_" + k)
                          for k in ("unit_cost", "total_cost")))
            result.append({"proof_id": proof["id"], "collection": collection, **pick(doc, header),
                           **pick(data, "status currency batch_id"), **pick(data.get("invoice") or {}, "supplier_id"),
                           "index": index, "line": pick(line, line_fields),
                           "inventory_identity": pick(line.get("inventory_identity") or {}, IDENTITY)})
    return result


async def _verified_restock(rows, owner, proofs, holds, credits, links):
    """Return only original warehouse events. A case mirror is corroboration, not a second movement."""
    by_proof = {p["id"]: p for p in proofs}
    by_id, totals = {}, Counter()
    for event in credits:
        check(set(event) == set(RESTOCK.split()))
        check(all(isinstance(v, str) and v.strip() for k, v in event.items()
                  if k not in {"quantity", "original_quantity", "allocation_index", "expected_version", "variant_id"}))
        check(event["variant_id"] is None and event["id"] not in by_id)
        check(all(type(event[k]) is int and event[k] > 0 for k in
                  ("quantity", "original_quantity", "expected_version")))
        from inventory_reservation_lifecycle import issued_history
        hold = issued_history(holds.get(event["reservation_id"]) or {})
        i = event["allocation_index"]
        check(hold.get("status") == "consumed" and hold.get("consumed_at") and hold.get("order_number")
              and restock.units(hold.get("quantity")) and event["original_quantity"] <= hold["quantity"]
              and type(i) is int and 0 <= i < len(hold.get("allocations") or []))
        part = hold["allocations"][i]
        hold = {**hold, "consumed_batch_id": part.get("consumed_batch_id", hold.get("consumed_batch_id"))}
        proof = by_proof.get(event["receipt_id"]) or {}
        identity = part.get("eligibility_identity") or {}
        check(isinstance(identity, dict) and restock.matches(
            {**event, "_id": event["id"], "user_id": owner}, hold, i))
        rid, pid = event["receipt_id"], event["salla_product_id"]
        check(pid in PILOT.values() and event["product_id"] == "mpv2_" + pid)
        token = "salla-opening-" + sha256(json.dumps([pid, ""], separators=(",", ":")).encode()).hexdigest()
        batch = digest([restock.SOURCE, owner, token])
        check(proof.get("source_type") == restock.SOURCE and proof.get("source_id") == batch
              and proof.get("source_line_id") == "0" and rid == digest([restock.SOURCE, owner, batch, 0])
              and proof.get("recorded_by") == owner and proof.get("status") == "posted"
              and proof.get("financial_effect") == "none" and proof.get("unit") == "piece"
              and restock.units(proof.get("quantity")) and event["original_quantity"] <= proof["quantity"]
              and identity.get("receipt_id") == identity.get("lot_id") == rid
              and part.get("inventory_row_key") == "receipt:" + rid and part.get("lot_id") == rid
              and all(proof.get(k) == event[k] for k in ("location_id", "warehouse_id"))
              and all(row.get("item_type") == "product" and not row.get("salla_variant_id")
                      and not row.get("variant_id") and row.get("product_id") == event["product_id"]
                      and row.get("configuration_key") == event["configuration_key"]
                      for row in (identity, proof, proof.get("inventory_identity") or {})))
        totals[event["original_issue_id"]] += event["quantity"]
        check(totals[event["original_issue_id"]] <= event["original_quantity"])
        by_id[event["id"]] = event

    # Look in both directions to detect a missing canonical event or a missing case.
    case_ids = {e["case_id"] for e in credits}
    cases = await rows("return_cases", {"$or": [
        {"id": {"$in": list(case_ids)}},
        {"events": {"$elemMatch": {"type": restock.EVENT, "$or": links}}}]},
        {"_id": 0, **fields("id order_number version"),
         **fields(RESTOCK + " type at actor.id version", "events.")})
    mirrored, seen = set(), set()
    product_ids = {"mpv2_" + p for p in PILOT.values()}
    for case in cases:
        case_id = case.get("id")
        check(isinstance(case_id, str) and case_id not in seen)
        seen.add(case_id)
        for row in case.get("events") or []:
            check(isinstance(row, dict))
            if row.get("type") != restock.EVENT:
                continue
            key = row.get("id")
            check(isinstance(key, str) and all(isinstance(row.get(k), (str, type(None)))
                  for k in ("receipt_id", "proof_id", "reservation_id", "product_id")))
            if (key not in by_id and row.get("receipt_id") not in by_proof and row.get("proof_id") not in by_proof
                    and row.get("reservation_id") not in holds and row.get("salla_product_id") not in PILOT.values()
                    and row.get("product_id") not in product_ids):
                continue
            event = by_id.get(key)
            check(event and key not in mirrored and event["case_id"] == case_id
                  and case.get("order_number") == event["order_number"] and type(case.get("version")) is int
                  and case["version"] > event["expected_version"] and type(row.get("version")) is int
                  and all(type(row.get(k)) is type(v) for k, v in event.items())
                  and row == restock.case_event(event))
            mirrored.add(key)
    check(mirrored == set(by_id))
    return [by_id[key] for key in sorted(by_id)]
