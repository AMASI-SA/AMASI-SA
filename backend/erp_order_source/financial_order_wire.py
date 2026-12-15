"""Pure reconciled accounting-order protocol; no I/O and no posting policy.

Depends only on financial_wire's pure JSON/time/validation primitives. The
source tax is retained as audit evidence; the receiver owns its approved tax
and posting policy. A verified conflict is a diagnostic, never a zero invoice.
"""
from collections.abc import Mapping
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import hmac
import re

from . import financial_wire as common


FinancialProtocolError = common.FinancialProtocolError
canonical, decode, instant, wall, require, text = (
    common.canonical, common.decode, common.instant, common.wall, common.require, common.text)
SCOPE_FIELDS, HEADER_NAMES, HEX64 = common.SCOPE_FIELDS, common.HEADER_NAMES, common.HEX64
REQUEST_SCHEMA = "mezan-erp-financial-order-request-v1"
RESPONSE_SCHEMA = "mezan-erp-financial-order-response-v1"
AUTH_SCHEMA = "mezan-erp-financial-order-request-auth-v1"
PURPOSE = "erp_financial_order_read"
SOURCE_PATH = "/api/internal/erp/financial-order"
MAX_REQUEST_BYTES = 8192
MAX_BYTES = common.MAX_BYTES
MAX_ITEMS = 200
REQUEST_FIELDS = SCOPE_FIELDS | {"schema", "purpose", "order_id", "order_number", "request_id", "requested_at"}
RESPONSE_FIELDS = frozenset({"schema", "purpose", "key_id", "request", "source", "observation", "result",
                              "observed_at", "exported_at", "signature"})
CANONICAL_FIELDS = frozenset({"order_id", "order_number", "created_at", "customer_source_id", "currency",
    "total_amount", "accounting_currency", "exchange_rate_to_sar", "total_amount_sar", "items", "shipping_amount",
    "discount_amount", "tax_amount", "tax_percent", "cod_fee_amount", "cod_fee_tax_amount", "cod_fee_total",
    "cod_fee_source", "order_state", "payment"})
LINE_FIELDS = frozenset({"id", "sku", "quantity", "unit_price", "discount_amount", "tax_amount", "total"})
PAYMENT_FIELDS = frozenset({"method", "status", "paid_amount", "remaining_amount", "is_pending_payment",
                             "receiving_bank_key", "receiving_bank_name"})
PROOF_FIELDS = frozenset({"scope", "order_id", "order_number", "original_order_sha256", "source_revision",
    "observed_at", "complete_items", "original_tax_amount", "original_tax_percent"})
BASIS_FIELDS = frozenset({"policy", "chosen_path", "field_source", "source_record_id", "financial_revision",
                           "reconciliation", "items_path"})
CONFLICT_CODES = frozenset({"canonical_missing", "canonical_identity_conflict", "source_identity_conflict",
    "canonical_total_missing", "canonical_total_invalid", "canonical_currency_missing", "canonical_currency_invalid",
    "canonical_salla_total_conflict", "canonical_salla_currency_conflict", "canonical_items_missing",
    "item_identity_conflict", "item_financial_conflict", "financial_fields_missing", "fx_unverified",
    "canonical_changed", "canonical_normalization_conflict", "created_at_missing", "created_at_invalid"})
DECIMAL = re.compile(r"(?:0|[1-9][0-9]{0,14})(?:\.[0-9]{1,12})?\Z", re.ASCII)
SIGNED_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]{0,14})(?:\.[0-9]{1,12})?\Z", re.ASCII)
ORDER_ID = re.compile(r"[1-9][0-9]{0,19}\Z", re.ASCII)
CURRENCY = re.compile(r"[A-Z]{3}\Z", re.ASCII)


def _decimal(value, *, nullable=False, positive=False, signed=False):
    if value is None and nullable:
        return
    require(type(value) is str and (SIGNED_DECIMAL if signed else DECIMAL).fullmatch(value))
    if positive:
        require(Decimal(value) > 0)


def _percent(value):
    _decimal(value, nullable=True)
    require(value is None or Decimal(value) <= 100)


def _optional_text(value, maximum=200):
    if value is not None:
        text(value, maximum)


def _request(value):
    require(type(value) is dict and set(value) == REQUEST_FIELDS)
    require(value["schema"] == REQUEST_SCHEMA and value["purpose"] == PURPOSE)
    common._scope({key: value[key] for key in SCOPE_FIELDS})
    require(all(type(value[key]) is str and ORDER_ID.fullmatch(value[key]) for key in ("order_id", "order_number")))
    require(type(value["request_id"]) is str and HEX64.fullmatch(value["request_id"]))
    instant(value["requested_at"])
    return value


def make_request(*, tenant_id, company, mezan_owner_id, salla_store_id, order_id, order_number,
                 request_id, requested_at):
    return _request(dict(schema=REQUEST_SCHEMA, purpose=PURPOSE, tenant_id=tenant_id, company=company,
        mezan_owner_id=mezan_owner_id, salla_store_id=salla_store_id, order_id=order_id,
        order_number=order_number, request_id=request_id, requested_at=requested_at))


def _fresh(request, stamp, current):
    requested = instant(request["requested_at"])
    require(abs(requested.timestamp() - stamp) < 1 and
            -common.MAX_SKEW_SECONDS <= (current - requested).total_seconds() <= common.MAX_AGE_SECONDS,
            "erp_financial_request_expired")


def _mac(raw, key_id, stamp, nonce, secret):
    message = "\n".join((AUTH_SCHEMA, "POST", SOURCE_PATH, key_id, str(stamp), nonce,
                          hashlib.sha256(raw).hexdigest())).encode("ascii")
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def make_request_headers(raw, *, key_id, secret, now):
    common._key(key_id, secret)
    request = _request(decode(raw, MAX_REQUEST_BYTES))
    current = wall(now)
    stamp = int(current.timestamp())
    _fresh(request, stamp, current)
    return dict(zip(("X-Mezan-ERP-Key-Id", "X-Mezan-ERP-Timestamp", "X-Mezan-ERP-Nonce",
                     "X-Mezan-ERP-Signature"), (key_id, str(stamp), request["request_id"],
                       _mac(raw, key_id, stamp, request["request_id"], secret))))


def verify_request(raw, headers, *, key_id, secret, expected_scope, now):
    common._key(key_id, secret)
    require(isinstance(headers, Mapping))
    selected = {}
    for name, value in headers.items():
        require(type(name) is str)
        lower = name.lower()
        if lower in HEADER_NAMES:
            require(lower not in selected and type(value) is str)
            selected[lower] = value
    require(set(selected) == set(HEADER_NAMES))
    kid, stamp, nonce, signature = (selected[name] for name in HEADER_NAMES)
    require(kid == key_id and re.fullmatch(r"[1-9][0-9]{0,11}", stamp)
            and HEX64.fullmatch(nonce) and HEX64.fullmatch(signature))
    require(type(raw) is bytes and 0 < len(raw) <= MAX_REQUEST_BYTES)
    require(hmac.compare_digest(signature, _mac(raw, key_id, int(stamp), nonce, secret)))
    request = _request(decode(raw, MAX_REQUEST_BYTES))
    require(request["request_id"] == nonce)
    _fresh(request, int(stamp), wall(now))
    common._scope(expected_scope)
    require(all(request[key] == expected_scope[key] for key in SCOPE_FIELDS), "erp_financial_scope_invalid")
    return request


def nonce_claim_id(key_id, request):
    _request(request)
    require(type(key_id) is str and common.TEXT_ID.fullmatch(key_id))
    return hashlib.sha256((AUTH_SCHEMA + "\n" + key_id + "\n" + request["request_id"]).encode("ascii")).hexdigest()


def _result(value, request):
    require(type(value) is dict)
    if value.get("status") == "conflict":
        require(set(value) == {"status", "order_id", "order_number", "code", "observed"}
                and value["code"] in CONFLICT_CODES)
        require(all(value[key] == request[key] for key in ("order_id", "order_number")))
        observed = value["observed"]
        require(type(observed) is dict and set(observed) == {
            "mezan_total_amount", "salla_total_amount", "mezan_currency", "salla_currency"})
        for key in ("mezan_total_amount", "salla_total_amount"):
            _decimal(observed[key], nullable=True, signed=True)
        for key in ("mezan_currency", "salla_currency"):
            require(observed[key] is None or (type(observed[key]) is str and CURRENCY.fullmatch(observed[key])))
        return
    require(set(value) == {"status", "canonical", "basis", "source_proof"} and value["status"] == "ready")
    order, basis, proof = (value[key] for key in ("canonical", "basis", "source_proof"))
    require(type(order) is dict and set(order) == CANONICAL_FIELDS)
    require(all(order[key] == request[key] for key in ("order_id", "order_number")))
    instant(order["created_at"])
    _optional_text(order["customer_source_id"])
    require(order["customer_source_id"] is None or common.TEXT_ID.fullmatch(order["customer_source_id"]))
    require(type(order["currency"]) is str and CURRENCY.fullmatch(order["currency"])
            and order["accounting_currency"] == "SAR")
    for key in ("total_amount", "exchange_rate_to_sar", "total_amount_sar"):
        _decimal(order[key], positive=True)
    rate, total, sar = (Decimal(order[key]) for key in ("exchange_rate_to_sar", "total_amount", "total_amount_sar"))
    require((total * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) == sar)
    require(order["currency"] != "SAR" or rate == 1)
    for key in ("shipping_amount", "discount_amount", "tax_amount", "cod_fee_amount", "cod_fee_tax_amount", "cod_fee_total"):
        _decimal(order[key], nullable=True)
    _percent(order["tax_percent"])
    _optional_text(order["cod_fee_source"])
    require(order["cod_fee_amount"] is None or order["cod_fee_source"] is not None)
    items = order["items"]
    require(type(items) is list and 1 <= len(items) <= MAX_ITEMS)
    identifiers = set()
    for item in items:
        require(type(item) is dict and set(item) == LINE_FIELDS)
        text(item["id"], 200)
        text(item["sku"], 200)
        require(item["id"] not in identifiers)
        identifiers.add(item["id"])
        _decimal(item["quantity"], positive=True)
        for key in ("unit_price", "discount_amount", "tax_amount", "total"):
            _decimal(item[key], nullable=True)
    state = order["order_state"]
    require(type(state) is dict and set(state) == {"code", "label"})
    _optional_text(state["code"], 80)
    _optional_text(state["label"], 160)
    payment = order["payment"]
    require(type(payment) is dict and set(payment) == PAYMENT_FIELDS)
    for key in ("method", "status", "receiving_bank_key", "receiving_bank_name"):
        _optional_text(payment[key])
    for key in ("paid_amount", "remaining_amount"):
        _decimal(payment[key], nullable=True)
    require(payment["is_pending_payment"] is None or type(payment["is_pending_payment"]) is bool)
    require(type(basis) is dict and set(basis) == BASIS_FIELDS and basis["policy"] == "canonical_invoice_total_v1"
            and basis["chosen_path"] == "unified_orders.total_amount" and basis["reconciliation"] == "mezan_salla_matched"
            and basis["items_path"] in {"original_order.items", "unified_orders.products"})
    _optional_text(basis["field_source"], 80)
    text(basis["source_record_id"], 200)
    require(type(basis["financial_revision"]) is str and HEX64.fullmatch(basis["financial_revision"]))
    require(type(proof) is dict and set(proof) == PROOF_FIELDS and proof["complete_items"] is True)
    require(proof["scope"] == {key: request[key] for key in SCOPE_FIELDS}
            and all(proof[key] == request[key] for key in ("order_id", "order_number")))
    require(type(proof["original_order_sha256"]) is str and HEX64.fullmatch(proof["original_order_sha256"]))
    text(proof["source_revision"])
    instant(proof["observed_at"])
    _decimal(proof["original_tax_amount"], nullable=True)
    _percent(proof["original_tax_percent"])


def _response_mac(unsigned, secret):
    return hmac.new(secret, (RESPONSE_SCHEMA + "\n").encode() + canonical(unsigned), hashlib.sha256).hexdigest()


def seal_response(request, result, *, key_id, secret, observed_at, exported_at):
    common._key(key_id, secret)
    _request(request)
    _result(result, request)
    require(instant(exported_at) >= instant(observed_at))
    if result["status"] == "ready":
        require(result["source_proof"]["observed_at"] == observed_at)
    value = dict(schema=RESPONSE_SCHEMA, purpose=PURPOSE, key_id=key_id, request=request,
                 source="mezan", observation="canonical_order_with_original_salla_reconciliation",
                 result=result, observed_at=observed_at, exported_at=exported_at)
    value["signature"] = _response_mac(value, secret)
    return canonical(value)


def verify_response(raw, *, expected_request, key_id, secret, now):
    common._key(key_id, secret)
    _request(expected_request)
    value = decode(raw)
    require(type(value) is dict and set(value) == RESPONSE_FIELDS)
    signature = value["signature"]
    require(type(signature) is str and HEX64.fullmatch(signature))
    unsigned = {key: item for key, item in value.items() if key != "signature"}
    require(hmac.compare_digest(signature, _response_mac(unsigned, secret)), "erp_financial_signature_invalid")
    require(value["schema"] == RESPONSE_SCHEMA and value["purpose"] == PURPOSE and value["key_id"] == key_id
            and value["source"] == "mezan" and value["observation"] == "canonical_order_with_original_salla_reconciliation"
            and _request(value["request"]) == expected_request, "erp_financial_scope_invalid")
    _result(value["result"], expected_request)
    if value["result"]["status"] == "ready":
        require(value["result"]["source_proof"]["observed_at"] == value["observed_at"])
    current = instant(now) if type(now) is str else wall(now)
    requested, observed, exported = (instant(item) for item in
        (expected_request["requested_at"], value["observed_at"], value["exported_at"]))
    require(-common.MAX_SKEW_SECONDS <= (current - requested).total_seconds() <= common.MAX_AGE_SECONDS
            and -common.MAX_SKEW_SECONDS <= (current - observed).total_seconds() <= common.MAX_AGE_SECONDS
            and observed >= requested - timedelta(seconds=common.MAX_SKEW_SECONDS) and exported >= observed
            and (current - exported).total_seconds() >= -common.MAX_SKEW_SECONDS,
            "erp_financial_observation_expired")
    return value
