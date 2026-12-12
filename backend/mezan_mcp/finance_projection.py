"""Explicit financial-only projection. No free text or raw party identifiers.

Records and exact decimal strings are never silently clipped. Unsupported
fields are counted, not echoed; identifiers use stable tenant-scoped aliases.
This is a stored-evidence export, not a balance calculation.
"""
from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
import math
import re

from .finance_read import fail

SECTIONS = {
    "openings": ("openings",), "movements": ("movements",), "audit": ("audit",),
    "obligations": ("engine", "obligations"), "facts": ("engine", "facts"),
    "reconciliation_audit": ("engine", "audit"), "provider_reports": ("engine", "provider_reports"),
    "courier_reports": ("engine", "cod_reports"), "provider_fees": ("engine", "provider_fee_inputs"),
    "salary_days": ("engine", "salary_days"), "ad_days": ("engine", "ad_days"),
    "ad_currency_basis": ("engine", "ad_balance_sar_basis"),
    "profit_snapshot": ("engine", "profit_snapshot"), "source_baselines": ("source_baselines",),
    "saved_balance_report": ("snapshot", "report"),
}
NUMBERS = frozenset("amount expected confirmed remaining balance opening closing debit credit gross net fee fees vat tax total subtotal quantity cost unit_cost average_cost total_cost inventory_value physical reserved held available rate fx_rate exchange_rate_to_sar sar_amount bank_amount bank_fee_amount actual_fee_amount source_cumulative_amount baseline_amount wallet_fraction ad_total_amount refund_amount paid_amount outstanding_amount fee_amount fee_rate tax_rate salary advance settled allocated allocated_amount unallocated_amount revision version count expected_amount confirmed_amount total_amount discount discount_amount shipping_amount shipping_fee payment_fee sales cost_of_goods payment_fees shipping advertising salaries profit known pending_orders known_orders orders order_count".split())
IDENTITIES = frozenset("id party_id account_id bank_id source_id target_id obligation_id movement_id order_id order_number product_id variant_id resource_id supplier_id employee_id customer_id courier_id driver_id actor_id reference source_ref payment_id transaction_id receipt_id lot_id warehouse_id location_id invoice_id source_invoice_id allocation_id reversal_of reverse_of reversed_by evidence_id request_id".split())
DATES = frozenset("at as_of date business_date occurred_at created_at updated_at approved_at confirmed_at recorded_at started_at cutoff_at effective_from effective_to period_start period_end fx_at fx_date".split())
FLAGS = frozenset("confirmed complete known baseline active authoritative reversed automatic_order_bank".split())
CONTAINERS = frozenset("allocations before after bank target source debit credit opening closing parties balances items entries rows components totals period currency_basis before_balance after_balance inventory_identity".split())
ENUM_KEYS = frozenset("kind party_type direction currency bank_currency original_currency status state source action source_type funding_mode funding_type settlement_scope cost_policy_version".split())
ENUM_VALUES = frozenset("SAR USD EUR QAR AED KWD BHD OMR GBP active ACTIVE draft frozen pending approved confirmed completed failed cancelled reversed bank cash supplier customer customer_wallet employee employee_custody external_person provider courier store_driver ad_account pos_receivable operating_expense owner_withdrawal payable receivable incoming outgoing for_us for_party settlement payment collection refund transfer adjustment accrual expense salary advance custody advertising shipping product component stock_component recurring prepaid postpaid hybrid account mezan2 opening balance opening_inventory moving-weighted-average-v1 baseline_saved system_started movement_created movement_reversed".split())
PRIVATE_FIELDS = frozenset("name bank_name recorded_by phone mobile email address customer_name customer_phone customer_email notes note description password token access_token refresh_token receipt_url evidence_url url iban account_number owner_id user_id _id".split())


# Exact stored fee evidence keeps native principal and statement money distinct.
# These are fixed financial fields; free text and raw identifiers stay omitted.
NUMBERS = NUMBERS | frozenset("paid native_paid sar_paid principal_amount statement_amount fee_net fee_vat fee_total refunded_amount wallet_amount order_total".split())
IDENTITIES = IDENTITIES | frozenset("statement_id statement_reference statement_ref file_hash row_fingerprint proof_hash receipt_fingerprint".split())
DATES = DATES | frozenset("order_created_at file_received_at principal_authorized_at accepted_at first_observed_at source_updated_at".split())
CONTAINERS = CONTAINERS | frozenset({"statement_fx", "sources", "native_balance"})
ENUM_KEYS = ENUM_KEYS | frozenset("provider native_currency statement_currency fee_currency basis schema recognition_basis business_date_basis principal_semantics".split())
ENUM_VALUES = ENUM_VALUES | frozenset("salla tabby tamara emkan paypal salla_order_fx salla_list_paid salla_statement_order_total_fee_only salla_order_total operational_statement_payment_v1 operational_statement_fx_v1 order_page_payment_events_v1 statement_order_created_at order_page_paid_v1 order_creation_date".split())


def alias(owner, value):
    # Tenant separation and stable joins; aliases are NOT authentication tokens.
    return "ref_" + hashlib.sha256(json.dumps([owner, str(value)], ensure_ascii=True).encode()).hexdigest()


def section(state, name):
    value = state
    for key in SECTIONS[name]:
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value


def numeric(value):
    from bson.decimal128 import Decimal128
    if isinstance(value, Decimal128):
        value = value.to_decimal()
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, Decimal)) or isinstance(value, float) and math.isfinite(value):
        value = str(value)
    return value if isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,30}(?:\.[0-9]{1,30})?", value) else None


def project_record(owner, value, stats, *, depth=0):
    from operational_financial_activity_runtime import preparation_checkpoint
    preparation_checkpoint()
    stats["visited"] += 1
    if depth > 24 or stats["visited"] > 100000:
        fail("response_capacity", 503)
    if isinstance(value, list):
        return [project_record(owner, v, stats, depth=depth + 1) for v in value]
    if not isinstance(value, dict):
        if value is None or isinstance(value, bool):
            return value
        safe = numeric(value)
        if safe is None:
            stats["redacted_values"] += 1
        return safe
    result = {}
    for key, child in value.items():
        preparation_checkpoint()
        if key in PRIVATE_FIELDS:
            stats["private_fields_omitted"] += 1
        elif key in IDENTITIES:
            if isinstance(child, (str, int)) and not isinstance(child, bool) and len(str(child)) <= 512:
                result[key + "_ref"] = alias(owner, child)
            elif child is None:
                result[key + "_ref"] = None
            else:
                stats["redacted_values"] += 1
        elif key in NUMBERS and numeric(child) is not None:
            result[key] = numeric(child)
        elif key in FLAGS and (child is None or isinstance(child, bool)):
            result[key] = child
        elif key in DATES:
            if isinstance(child, (datetime, date)):
                result[key] = child.isoformat()
            elif isinstance(child, str) and re.fullmatch(r"[0-9T:+.Z-]{10,40}", child):
                try:
                    datetime.fromisoformat(child.replace("Z", "+00:00"))
                    result[key] = child
                except ValueError:
                    stats["redacted_values"] += 1
            elif child is None:
                result[key] = None
            else:
                stats["redacted_values"] += 1
        elif key in ENUM_KEYS:
            if isinstance(child, str) and child in ENUM_VALUES:
                result[key] = child
            elif child is None:
                result[key] = None
            else:
                stats["redacted_values"] += 1
        elif key in CONTAINERS:
            result[key] = project_record(owner, child, stats, depth=depth + 1)
        else:
            stats["unsupported_fields_omitted"] += 1
    return result


def manifest(state):
    result = []
    for name in SECTIONS:
        value = section(state, name)
        result.append({"section": name, "present": value is not None,
                       "records": len(value) if isinstance(value, (dict, list)) else None,
                       "readable_shape": isinstance(value, (dict, list))})
    return result


def page(state, owner, name, offset, limit):
    value = section(state, name)
    if value is None:
        fail("section_not_stored", 404)
    if not isinstance(value, (dict, list)):
        fail("section_shape_unsupported", 503)
    if offset > len(value):
        fail("offset_out_of_range", 422)
    stats = {"visited": 0, "private_fields_omitted": 0, "unsupported_fields_omitted": 0, "redacted_values": 0}
    if isinstance(value, dict):
        keys = sorted(value)
        rows = [{"key_ref": alias(owner, key), "value": project_record(owner, value[key], stats)}
                for key in keys[offset:offset + limit]]
    else:
        rows = [{"index": index, "value": project_record(owner, value[index], stats)}
                for index in range(offset, min(offset + limit, len(value))) ]
    if name == "movements":
        # Revision and page do not participate in the ERP deduplication key.
        # Native movement IDs are digests. Arbitrary legacy identifiers and
        # user-entered references remain stable aliases, never free-text PII.
        identities = [row.get("id") if isinstance(row, dict) else None for row in value]
        if any(not isinstance(i, str) or not i or len(i) > 512 for i in identities) or len(set(identities)) != len(identities):
            fail("movement_identity_invalid", 503)
        for row in rows:
            source = value[row["index"]]
            identity = source["id"]
            row["erpnext_source_key"] = "mezan:movement:v1:" + alias(owner, identity)
            row["source_movement_id"] = identity if re.fullmatch(r"[a-f0-9]{64}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", identity) else None
            row["source_reference_ref"] = alias(owner, source["reference"]) if isinstance(source.get("reference"), str) and source["reference"] else None
            row["source_record_sha256"] = hashlib.sha256(json.dumps(row["value"], sort_keys=True, ensure_ascii=True).encode()).hexdigest()
    stats.pop("visited")
    end = offset + len(rows)
    return {"section": name, "records": rows, "total_records": len(value),
            "offset": offset, "next_offset": end if end < len(value) else None,
            "page_complete": True, "section_complete": offset == 0 and end == len(value),
            "projection": {"schema": "financial_fields_v1", "identifiers": "tenant_scoped_aliases", **stats}}
