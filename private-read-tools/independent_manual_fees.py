"""Independent fees over complete private source reads. No IO or candidate imports.

Actual imported fees require the linked statement rows, not only promoted
order fields. Accepted operational proof and unsupported refund/capture shapes
are never silently replaced by a tariff estimate.
"""
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_EVEN, ROUND_HALF_UP
import hashlib
import json
import re
import zlib
from zoneinfo import ZoneInfo

from bson import BSON
import independent_week_oracle as arithmetic


ZERO = Decimal(0)
CENT = Decimal(".01")
RIYADH = ZoneInfo("Asia/Riyadh")
VERSION = "salla-tamara-tabby-emkan-statements-2026-08-v4"
DEFAULTS = {
    "mada": ("مدى", "1", "1", "15"), "apple_pay": ("Apple Pay", "2.2", "1", "15"),
    "google_pay": ("Google Pay", "2.2", "1", "15"), "stc_pay": ("STC Pay", "1.3", "1", "15"),
    "visa": ("Visa", "2.2", "1", "15"), "mastercard": ("MasterCard", "2.2", "1", "15"),
    "credit_card": ("بطاقة ائتمانية", "2.2", "1", "15"), "debit_card": ("بطاقة بنكية", "2.2", "1", "15"),
    "salla_wallet": ("محفظة سلة", "0", "0", "0"), "tamara": ("تمارا", "6.99", "1.5", "15"),
    "tabby": ("تابي", "6.99", "1", "15"), "emkan": ("إمكان", "6.99", "1.5", "15"),
    "bank_transfer": ("تحويل بنكي", "0", "0", "0"), "cash_on_delivery": ("الدفع عند الاستلام", "0", "0", "0"),
}
LEGACY = {"mada": (1, 1, 15), "apple_pay": (2.5, 1, 15), "stc_pay": (2.5, 1, 15),
    "visa": (2.75, 1, 15), "mastercard": (2.75, 1, 15), "credit_card": (2.75, 1, 15),
    "debit_card": (2, 1, 15), "salla_wallet": (0, 0, 0), "tamara": (6.99, 0, 15),
    "tabby": (5, 0, 15), "emkan": (5, 0, 15), "bank_transfer": (0, 0, 0), "cash_on_delivery": (0, 0, 0)}
ALIASES = {key.replace("_", " "): key for key in DEFAULTS}
ALIASES.update({value[0].casefold(): key for key, value in DEFAULTS.items()})
ALIASES.update({"applepay": "apple_pay", "googlepay": "google_pay", "stcpay": "stc_pay",
    "master card": "mastercard", "credit card": "credit_card", "debit card": "debit_card",
    "امكان": "emkan", "إمكان": "emkan", "emkan installment": "emkan", "imkan": "emkan",
    "tabby installment": "tabby", "tamara installment": "tamara", "paypal": "paypal",
    "باي بال": "paypal", "بايبال": "paypal", "bank transfer": "bank_transfer", "cod": "cash_on_delivery",
    "salla": "salla_generic", "سلة": "salla_generic"})
SALLA = {"mada", "apple_pay", "google_pay", "stc_pay", "visa", "mastercard", "credit_card", "debit_card", "salla_wallet", "salla_generic"}
SNAPSHOT_FIELDS = {"facts", "delivery_register", "obligations", "provider_fee_inputs", "provider_reports",
                   "cod_reports", "order_versions", "profit_snapshot", "customer_tender_coverage"}


class FeeGap(ValueError):
    pass


def fail(code):
    raise FeeGap(code)


def num(value, *, nonnegative=False):
    try:
        return arithmetic.number(value, nonnegative=nonnegative)
    except arithmetic.Unproved:
        fail("fee_amount_unproved")


def cents(value):
    return num(value).quantize(CENT, rounding=ROUND_HALF_UP)


def method_key(value):
    if isinstance(value, dict):
        keys = {method_key(value[k]) for k in ("code", "slug") if value.get(k)}
        return keys.pop() if len(keys) == 1 else None
    if not isinstance(value, str):
        return None
    text = " ".join(value.strip().casefold().replace("_", " ").split())
    return ALIASES.get(text)


def provider(value):
    key = method_key(value)
    return "salla" if key in SALLA else key if key in {"tabby", "tamara", "emkan", "paypal"} else None


def stamp(value):
    if isinstance(value, dict):
        text, zone = value.get("date"), value.get("timezone")
        try:
            point = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
            if point.tzinfo is None:
                if not isinstance(zone, str):
                    fail("fee_timestamp_timezone_unproved")
                point = point.replace(tzinfo=ZoneInfo(zone))
            return point
        except (ValueError, TypeError, KeyError):
            fail("fee_timestamp_unproved")
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        return arithmetic.instant(value)
    except arithmetic.Unproved:
        fail("fee_timestamp_unproved")


def read_rows(read, collection, query):
    try:
        rows = read(collection, query)
    except Exception:
        fail("fee_source_read_unverified")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        fail("fee_source_shape_unproved")
    return rows


def effective_settings(settings):
    if not isinstance(settings, dict):
        fail("payment_settings_shape_unproved")
    result = deepcopy(settings)
    rows = settings.get("payment_methods") or []
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        fail("payment_settings_shape_unproved")
    rows = deepcopy(rows)
    by_key = {}
    for index, row in enumerate(rows):
        key = method_key(row.get("name"))
        if key in by_key:
            fail("payment_settings_alias_ambiguous")
        if key:
            by_key[key] = index
        elif isinstance(row.get("name"), str) and any(alias and alias in row["name"].casefold() for alias in ALIASES):
            fail("payment_settings_fuzzy_alias_requires_review")
        else:
            # The source accepts more Arabic and fuzzy aliases than this
            # bounded oracle. An unrecognized saved label could already own a
            # canonical rail, so it cannot prove that a default is missing.
            fail("payment_settings_alias_requires_review")
    for key, (name, rate, fixed, vat) in DEFAULTS.items():
        default = {"name": name, "commission_percent": rate, "fixed_fee": fixed, "vat_percent": vat}
        if key not in by_key:
            rows.append(default)
            continue
        if settings.get("payment_fee_defaults_version") == VERSION:
            continue
        row = rows[by_key[key]]
        try:
            current = tuple(round(float(row.get(field) or 0), places) for field, places in (
                ("commission_percent", 4), ("fixed_fee", 2), ("vat_percent", 4)))
        except (ValueError, TypeError, OverflowError):
            fail("payment_settings_migration_unproved")
        if current == LEGACY.get(key) or key == "emkan" and current == (6.99, 0, 15):
            row.update({field: default[field] for field in ("commission_percent", "fixed_fee", "vat_percent")})
    result.update(payment_methods=rows, payment_fee_defaults_version=VERSION)
    return result


def unpack_state(state, owner):
    if state.get("owner_id") != owner or type(state.get("revision")) is not int or state["revision"] < 0:
        fail("operational_fee_header_invalid")
    result = deepcopy(state)
    engine = result.get("engine")
    if not isinstance(engine, dict):
        fail("operational_fee_engine_unproved")
    marker = {"stored_in_financial_snapshot_v1": True}
    marked = {key for key in SNAPSHOT_FIELDS if engine.get(key) == marker}
    packet = result.get("packed_financial_snapshot_v1")
    if packet is None:
        if marked:
            fail("operational_fee_packet_missing")
        return result
    if (not isinstance(packet, dict) or type(packet.get("version")) is not int or packet["version"] != 1
            or not isinstance(packet.get("fields"), list) or not packet["fields"]
            or any(not isinstance(field, str) for field in packet["fields"])
            or packet["fields"] != sorted(set(packet["fields"])) or not set(packet["fields"]) <= SNAPSHOT_FIELDS
            or marked != set(packet["fields"]) or type(packet.get("size")) is not int
            or not 0 < packet["size"] <= 64 * 1024 * 1024 or not isinstance(packet.get("data"), bytes)):
        fail("operational_fee_packet_unproved")
    try:
        decoder = zlib.decompressobj()
        data = decoder.decompress(packet["data"], packet["size"] + 1)
        if (len(data) != packet["size"] or not decoder.eof or decoder.unused_data
                or hashlib.sha256(data).hexdigest() != packet.get("sha256")):
            fail("operational_fee_packet_integrity_failed")
        decoded = BSON(data).decode()
    except FeeGap:
        raise
    except Exception:
        fail("operational_fee_packet_decode_failed")
    fields = decoded.get("fields")
    if (decoded.get("owner_id") != owner or not isinstance(fields, dict)
            or sorted(fields) != packet["fields"] or any(value == marker for value in fields.values())):
        fail("operational_fee_packet_scope_failed")
    engine.update(fields)
    return result


def operational_relevant_orders(owner, read, as_of):
    rows = read_rows(read, "operational_balance_states_v1", {"_id": owner, "owner_id": owner})
    if len(rows) > 1:
        fail("operational_fee_state_ambiguous")
    if not rows:
        return set()
    state = unpack_state(rows[0], owner)
    if state.get("status") != "active":
        return set()
    inputs = state["engine"].get("provider_fee_inputs") or {}
    reconciliation = state.get("provider_statement_reconciliation") or {}
    if not isinstance(inputs, dict) or not isinstance(reconciliation, dict):
        fail("operational_fee_inputs_unproved")
    events = inputs.get("statement_payment_events") or {}
    accepted = reconciliation.get("events") or {}
    orders = inputs.get("orders") or {}
    if any(not isinstance(value, dict) for value in (events, accepted, orders)):
        fail("operational_fee_events_unproved")
    count = state["engine"].get("statement_payment_fee_event_count")
    if count is not None and (type(count) is not int or count < 0 or count != len(events)):
        fail("operational_fee_event_count_conflict")
    if events or accepted:
        if stamp(state["engine"].get("as_of")) > as_of:
            fail("operational_fee_source_future")
        if stamp(state.get("started_at")) > stamp(state["engine"].get("as_of")):
            fail("operational_fee_source_interval_invalid")
    result = set()
    for event in [*events.values(), *accepted.values()]:
        if not isinstance(event, dict) or not event.get("order_id"):
            fail("operational_fee_event_binding_unproved")
        order = orders.get(str(event["order_id"]))
        if not isinstance(order, dict) or order.get("order_number") is None:
            fail("operational_fee_order_binding_unproved")
        result.add(str(order["order_number"]))
    return result


def documented_actual(owner, order, read, as_of):
    identity, party = order.get("last_settlement_file_id"), order.get("settlement_source")
    if not isinstance(identity, str) or not identity or not isinstance(party, str) or not party:
        fail("actual_fee_statement_link_missing")
    files = read_rows(read, "settlement_files", {"user_id": owner, "id": identity})
    if len(files) != 1 or files[0].get("user_id") != owner or files[0].get("provider") != party:
        fail("actual_fee_file_binding_unproved")
    file = files[0]
    if (not re.fullmatch(r"[0-9a-f]{64}", str(file.get("file_hash") or ""))
            or type(file.get("rows")) is not int or file["rows"] <= 0):
        fail("actual_fee_file_audit_unproved")
    rows = read_rows(read, "settlement_entries", {"user_id": owner, "order_number": str(order["order_number"]), "file_id": identity})
    rows = [row for row in rows if row.get("event_type") not in {"salla_purchase", "settlement_fee"}]
    if not rows or len(rows) > file["rows"]:
        fail("actual_fee_statement_rows_missing")
    seen = set()
    for row in rows:
        if (row.get("user_id") != owner or row.get("provider") != party or row.get("file_id") != identity
                or str(row.get("order_number")) != str(order["order_number"]) or row.get("matched") is not True
                or not isinstance(row.get("id"), str) or not row["id"] or row["id"] in seen):
            fail("actual_fee_entry_binding_unproved")
        seen.add(row["id"])
    # Mongo datetime types must have been preserved/restored by the capture
    # evidence layer. A bare ISO string does not prove its original BSON type.
    instants = [order.get("last_settlement_applied_at"), file.get("uploaded_at"), *(row.get("created_at") for row in rows)]
    if any(not isinstance(value, datetime) for value in instants):
        fail("actual_fee_import_datetime_unproved")
    imported, uploaded, *created = [stamp(value) for value in instants]
    if not imported <= uploaded <= min(created) or max(created) > as_of:
        fail("actual_fee_import_sequence_unproved")
    sums = {}
    for key in ("actual_payment_fee", "actual_payment_vat", "actual_net_amount", "actual_refund_amount",
                "actual_partial_refund_amount", "actual_canceled_amount"):
        values = [num(row[key]) if key in row else None for row in rows]
        if any(value is None or value != cents(value) for value in values):
            fail("actual_fee_entry_amount_unproved")
        sums[key] = sum(values, ZERO)
        if num(order.get(key)) != sums[key]:
            fail("actual_fee_promoted_amount_conflict")
    gross = max([ZERO, *[num(row.get("actual_gross_amount")) for row in rows]])
    if num(order.get("actual_gross_amount")) != gross:
        fail("actual_fee_promoted_gross_conflict")
    methods = {row.get("actual_payment_method") for row in rows if row.get("actual_payment_method")}
    if len(methods) > 1 or methods and order.get("actual_payment_method") not in methods:
        fail("actual_fee_method_binding_unproved")
    return sums["actual_payment_fee"] + sums["actual_payment_vat"]


def policy_capture_fee(principal, policy, as_of):
    version = policy.get("fee_model_version", 1)
    if type(version) is not int or version not in (1, 2):
        fail("fee_policy_model_unsupported")
    if version == 1:
        try:
            return arithmetic.policy_fee(principal, policy)
        except arithmetic.Unproved as error:
            fail(str(error))
    if any(not policy.get(key) for key in ("id", "confirmed_by", "confirmed_at", "evidence")):
        fail("fee_component_policy_evidence_unproved")
    if stamp(policy["confirmed_at"]) > as_of:
        fail("fee_component_policy_confirmation_future")
    components = policy.get("components")
    if (not isinstance(components, list) or not 1 <= len(components) <= 20
            or policy.get("minimum") is not None or policy.get("maximum") is not None):
        fail("fee_component_policy_shape_unsupported")
    seen, total = set(), ZERO
    rates = fixeds = ZERO
    for component in components:
        if not isinstance(component, dict) or not isinstance(component.get("id"), str) or not component["id"] or component["id"] in seen:
            fail("fee_component_identity_unproved")
        seen.add(component["id"])
        rate, fixed = num(component.get("percentage"), nonnegative=True), num(component.get("fixed_amount"), nonnegative=True)
        if rate > 100 or fixed != cents(fixed):
            fail("fee_component_terms_invalid")
        rates += rate; fixeds += fixed
        charged = cents(principal * rate / 100) + (fixed if principal else ZERO)
        raw = principal * rate / 100 + (fixed if principal else ZERO)
        treatment = component.get("vat_treatment")
        rounding_name, basis = component.get("vat_rounding", "half_up"), component.get("vat_basis", "rounded_fee")
        if rounding_name not in {"half_up", "half_even"} or basis not in {"rounded_fee", "unrounded_fee"}:
            fail("fee_component_vat_contract_invalid")
        if treatment == "exclusive":
            vat = num(component.get("vat_rate"), nonnegative=True)
            if vat > 100:
                fail("fee_component_vat_contract_invalid")
            tax_base = raw if basis == "unrounded_fee" else charged
            tax = (tax_base * vat / 100).quantize(CENT, rounding=ROUND_HALF_EVEN if rounding_name == "half_even" else ROUND_HALF_UP)
            total += charged + tax
        elif treatment in {"inclusive", "exempt", "not_applicable"}:
            if treatment == "inclusive" and not 0 <= num(component.get("vat_rate")) <= 100:
                fail("fee_component_vat_contract_invalid")
            total += charged
        else:
            fail("fee_component_vat_contract_invalid")
    if rates != num(policy.get("percentage")) or fixeds != num(policy.get("fixed_amount")):
        fail("fee_component_totals_conflict")
    return total


def reference(value):
    if (isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value).strip()
            or str(value) != str(value).strip() or len(str(value)) > 256
            or any(ord(c) < 32 or ord(c) == 127 for c in str(value))):
        fail("fee_reference_identity_unproved")
    return str(value)


def native_amount(value):
    if isinstance(value, dict) and value.get("currency") != "SAR":
        fail("fee_native_currency_conflict")
    result = num(value, nonnegative=True)
    if result != cents(result):
        fail("fee_native_principal_precision_invalid")
    return result


def policy_legs(order, raw, amount, key, party, as_of, report_end):
    """One-provider dated capture or bounded page estimate, independently read.

    A payment status alone does not establish a capture date. A complete native
    capture must bind its reference, full principal, currency and timestamps.
    More complex native descriptor combinations deliberately remain unsupported.
    """
    payment = raw.get("payment") or {}
    if not isinstance(payment, dict) or payment.get("split"):
        fail("fee_native_payment_shape_unsupported")
    methods = raw.get("payment_methods") or []
    if not isinstance(methods, list) or len(methods) > 1 or any(not isinstance(row, dict) for row in methods):
        fail("single_provider_native_tender_requires_independent_review")
    identities = [value for value in (raw.get("payment_method"), payment.get("method")) if value is not None]
    identities += [row.get("payment_method") for row in methods]
    if any(provider(value) != party for value in identities):
        fail("fee_native_provider_conflict")
    rails = {method_key(value) for value in identities} if identities else {key}
    if party == "salla" and (len(rails) != 1 or None in rails or "salla_generic" in rails):
        fail("fee_native_rail_requires_independent_review")
    rail = next(iter(rails)) if party == "salla" else key
    if any(value != "SAR" for value in (raw.get("currency"), payment.get("currency")) if value is not None):
        fail("fee_native_currency_conflict")
    plans = [reference(payment["plan_id"])] if payment.get("plan_id") is not None else []
    refs = [reference(payment[field]) for field in ("reference", "transaction_reference") if payment.get(field) is not None]
    for row in methods:
        if row.get("currency", "SAR") != "SAR":
            fail("fee_native_currency_conflict")
        if any(field in row for field in ("amount", "transaction_reference", "plan_id")):
            if native_amount(row.get("amount")) != amount:
                fail("fee_native_principal_conflict")
            if row.get("transaction_reference") is not None:
                refs.append(reference(row["transaction_reference"]))
            if row.get("plan_id") is not None:
                plans.append(reference(row["plan_id"]))
    if len(set(plans)) > 1 or len(set(refs)) > 1:
        fail("fee_native_reference_or_plan_conflict")
    plan = plans[0] if plans else None
    created_value = raw.get("created_at") or raw.get("date") or order.get("order_date_raw")
    created_day = stamp(created_value).astimezone(RIYADH).date() if created_value else date.fromisoformat(order["order_date"])
    captures = payment.get("captures") or []
    if not isinstance(captures, list):
        fail("fee_native_capture_shape_unproved")
    actions = raw.get("payment_actions") or {}
    if not isinstance(actions, dict) or any(not isinstance(actions.get(name) or {}, dict) for name in ("remaining_action", "refund_action")):
        fail("fee_native_actions_unproved")
    remaining, refund = actions.get("remaining_action") or {}, actions.get("refund_action") or {}
    if refund.get("refunded_transactions") or any(native_amount(container[field]) > 0
            for container in (raw, payment, refund) for field in ("refunded_amount", "refund_amount", "pending_refund_amount")
            if container.get(field) is not None):
        fail("refund_or_cancellation_basis_requires_independent_review")
    paid_signal = any(payment.get(field) is not None for field in ("paid_at", "paid_amount")) or payment.get("status") in {"paid", "captured"}
    if not captures and paid_signal:
        paid = {native_amount(container["paid_amount"]) for container in (payment, remaining, refund)
                if container.get("paid_amount") is not None}
        if (payment.get("status") not in {"paid", "captured"} or not refs or paid != {amount}
                or payment.get("paid_at") is None or amount <= 0 or raw.get("is_pending_payment") is True):
            fail("dated_native_capture_requires_independent_review")
        if remaining.get("remaining_amount") is not None and native_amount(remaining["remaining_amount"]) != ZERO:
            fail("fee_native_principal_conflict")
        status = raw.get("status")
        status = status.get("slug") or status.get("name") if isinstance(status, dict) else status
        if status in {"refunded", "restored", "مسترجع", "cancelled", "canceled", "ملغي", "ملغى"}:
            fail("refund_or_cancellation_basis_requires_independent_review")
        captures = [{"id": refs[0], "amount": amount, "captured_at": payment["paid_at"], "currency": "SAR"}]
    if captures:
        unique = {}
        for capture in captures:
            if not isinstance(capture, dict) or capture.get("currency", payment.get("currency", "SAR")) != "SAR":
                fail("fee_native_capture_shape_unproved")
            identity = reference(capture.get("id"))
            principal, captured_at = native_amount(capture.get("amount")), stamp(capture.get("captured_at"))
            if principal != amount or principal <= 0 or not created_value:
                fail("fee_native_capture_principal_or_creation_unproved")
            if not stamp(created_value) <= captured_at <= min(as_of, report_end):
                fail("fee_native_capture_time_conflict")
            value = (principal, captured_at)
            if identity in unique and unique[identity] != value:
                fail("fee_native_capture_identity_conflict")
            unique[identity] = value
        if len(unique) != 1:
            fail("fee_native_multiple_captures_unsupported")
        captured_day = next(iter(unique.values()))[1].astimezone(RIYADH).date()
        return [({"payment_method": rail, "plan_id": plan}, amount, captured_day, captured_day)]
    if order.get("order_date_inferred") and not created_value:
        fail("fee_policy_transaction_date_unproved")
    observed = raw.get("updated_at")
    last = stamp(observed).astimezone(RIYADH).date() if observed else created_day
    return [({"payment_method": rail, "plan_id": plan}, amount, created_day, last)]


def policy_sources(owner, read):
    """Read deterministic source buckets, so stray owner rows cannot set mode."""
    def bucket(*parts):
        identity = hashlib.sha256(json.dumps(parts).encode()).hexdigest()
        rows = read_rows(read, "mz2_provider_fee_policies_v2", {"_id": identity, "user_id": owner})
        if len(rows) > 1 or any(row.get("user_id") != owner for row in rows):
            fail("fee_policy_bucket_binding_conflict")
        return rows[0] if rows else {}
    mode_row = bucket(owner, "fee_source_mode")
    mode = mode_row.get("fee_source_mode", "legacy_settings")
    if mode not in {"legacy_settings", "mz2_policies"}:
        fail("fee_source_mode_unproved")
    policies = []
    for party in ("salla", "tamara", "tabby", "emkan", "paypal"):
        row = bucket(owner, party, "SAR")
        values = row.get("policies") or []
        if (not isinstance(values, list) or any(not isinstance(value, dict) for value in values)
                or row and (row.get("provider") != party or row.get("currency") != "SAR")
                or any(value.get("provider") != party or value.get("currency") != "SAR" for value in values)):
            fail("fee_policy_bucket_binding_conflict")
        policies.extend(values)
    return mode, policies


def legacy_terms(settings, method):
    terms = arithmetic.legacy_terms(settings, method)
    if terms[1] != cents(terms[1]):
        fail("payment_settings_fixed_fee_precision_invalid")
    return terms


def compute_fees(owner, orders, settings, read, *, as_of, period_end):
    as_of = stamp(as_of)
    report_end = datetime.combine(date.fromisoformat(period_end), time.max, RIYADH)
    reasons, bases, unknown = Counter(), Counter(), Counter()
    total = wallet_total = external_total = ZERO
    priced = principal_priced = 0
    if not orders:
        return {"known": ZERO, "total": ZERO, "complete": True, "evidence_complete": True,
                "reasons": reasons, "unknown_reasons": unknown, "bases": bases, "wallet": ZERO,
                "external": ZERO, "priced_orders": 0, "principal_priced_orders": 0,
                "principal_unpriced_orders": 0, "principal_complete": True}
    try:
        effective = effective_settings(settings)
        mode, policies = policy_sources(owner, read)
    except FeeGap as error:
        effective, policies, mode = settings, [], None
        setup_error = str(error)
    else:
        setup_error = None
    try:
        relevant = operational_relevant_orders(owner, read, as_of)
        state_error = None
    except FeeGap as error:
        relevant, state_error = set(), str(error)
    references = defaultdict(set)
    for order in orders:
        native_rows = arithmetic.native(order).get("payment_methods") or []
        for leg in native_rows if isinstance(native_rows, list) else []:
            if isinstance(leg, dict) and leg.get("transaction_reference") is not None:
                references[str(leg["transaction_reference"])].add(str(order.get("order_number")))
    legacy_groups = defaultdict(list)
    for order in orders:
        try:
            if order.get("user_id") != owner:
                fail("fee_order_owner_conflict")
            amount = num(order.get("total_amount_sar"), nonnegative=True)
            raw = deepcopy(arithmetic.native(order))
            if any(len(references[str(leg["transaction_reference"])]) > 1
                   for leg in raw.get("payment_methods") or [] if isinstance(leg, dict) and leg.get("transaction_reference") is not None):
                fail("fee_cross_order_reference_conflict")
            if state_error:
                fail(state_error)
            if str(order.get("order_number")) in relevant:
                fail("accepted_operational_statement_fee_requires_proof_review")
            if order.get("payment_fee_status") == "actual":
                total += documented_actual(owner, order, read, as_of)
                bases["corroborated_imported_statement"] += 1; priced += 1
                continue
            if setup_error:
                fail(setup_error)
            if str(order.get("payment_method") or "").strip().casefold() in {"waiting", "wating"}:
                unknown["payment_awaiting_collection"] += 1
                continue
            method = order.get("payment_method")
            party = provider(method)
            key = method_key(method)
            normalized_order = deepcopy(order)
            normalized_order["payment_method"] = key or method
            for field in ("created_at", "date", "updated_at", "date_updated"):
                if raw.get(field) is not None:
                    raw[field] = stamp(raw[field]).isoformat()
            normalized_order["_dashboard_fee_source"] = raw
            watermark = normalized_order.get("g47_salla_snapshot")
            if isinstance(watermark, dict) and watermark.get("source_updated_at") is not None:
                watermark["source_updated_at"] = stamp(watermark["source_updated_at"]).isoformat()
            if normalized_order.get("last_salla_direct_status_source_updated_at") is not None:
                normalized_order["last_salla_direct_status_source_updated_at"] = stamp(normalized_order["last_salla_direct_status_source_updated_at"]).isoformat()
            legs, wallet = arithmetic.tenders(normalized_order, as_of)
            governed = party and (mode == "mz2_policies" and party != "paypal" or any(
                p.get("provider") == party and p.get("currency") == "SAR" and p.get("status") == "active"
                and p.get("event_type", "capture") == "capture" for p in policies))
            if governed:
                arithmetic.no_return_signals(order)
                if arithmetic.currency(order) != "SAR":
                    fail("foreign_dated_fee_scope_unsupported")
                if legs is None:
                    legs = policy_legs(order, raw, amount, key, party, as_of, report_end)
                fee = ZERO
                for leg, principal, first, last in legs:
                    if first > report_end.date() or last < first or last > as_of.astimezone(RIYADH).date() or (last-first).days > 366:
                        fail("fee_policy_interval_unproved")
                    rail = method_key(leg.get("payment_method")) if party == "salla" else None
                    choices = [arithmetic.applicable_policy(policies, party, "SAR", rail, leg.get("plan_id"), day)
                               for day in arithmetic.days(first, last)]
                    if any(policy != choices[0] for policy in choices[1:]):
                        fail("fee_policy_change_requires_capture_evidence")
                    fee += policy_capture_fee(principal, choices[0], as_of)
                total += fee; bases["independent_dated_policy"] += 1
            else:
                mapped = deepcopy(effective)
                for item in mapped.get("payment_methods") or []:
                    item["name"] = method_key(item.get("name")) or item.get("name")
                if legs:
                    fee = ZERO
                    for leg, principal, _, _ in legs:
                        leg_key = method_key(leg.get("payment_method")) or leg.get("payment_method")
                        terms = legacy_terms(mapped, leg_key)
                        fee += arithmetic.legacy_fee(principal, terms, card=party == "salla")
                    total += fee
                    bases["independent_wallet_external_only"] += 1
                else:
                    terms = legacy_terms(mapped, key or method)
                    if party == "salla":
                        total += arithmetic.legacy_fee(amount, terms, card=True)
                    else:
                        legacy_groups[(str(key or method), terms)].append(amount)
                    bases["independent_legacy_settings"] += 1
            wallet_total += wallet; external_total += amount - wallet; priced += 1; principal_priced += 1
        except (FeeGap, arithmetic.Unproved) as error:
            reasons[str(error)] += 1
        except (TypeError, ValueError, KeyError, ArithmeticError):
            reasons["fee_input_shape_unsupported"] += 1
    for (_, (rate, fixed, vat)), values in legacy_groups.items():
        total += arithmetic.legacy_fee(sum(values, ZERO), (rate, fixed * len(values), vat), card=False)
    complete = not reasons and not unknown
    return {"known": cents(total), "total": cents(total) if complete else None, "complete": complete,
            "evidence_complete": not reasons, "reasons": reasons, "unknown_reasons": unknown, "bases": bases,
            "wallet": cents(wallet_total), "external": cents(external_total), "priced_orders": priced,
            "principal_priced_orders": principal_priced, "principal_unpriced_orders": len(orders) - principal_priced,
            "principal_complete": principal_priced == len(orders),
            "effective_settings": effective}
