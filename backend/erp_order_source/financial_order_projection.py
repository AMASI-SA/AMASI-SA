"""Selected Mezan invoice total reconciled to complete original Salla details.

All operations are in memory. Legacy adapt/normalize are reused as the existing
canonical total contract, with decimal checks before/after their float DTO.
Their absent-field defaults are never promoted to source evidence.
"""
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP, localcontext
import hashlib

from integrations.qoyod.legacy_adapter import adapt
from integrations.qoyod.normalizer import normalize
from order_currency import currency_code, money_decimal, _verified_rate_to_sar

from . import financial_order_wire as wire
from .period_reader import creation_time


ROOT_FIELDS = frozenset({"_id", "user_id", "order_id", "order_number", "total_amount", "currency",
    "original_currency", "original_total_amount", "exchange_rate_to_sar", "total_amount_sar", "accounting_currency",
    "currency_conversion_status", "currency_conversion_source", "order_status", "order_status_slug",
    "receiving_bank_key", "receiving_bank_name", "field_sources", "products"})
PRODUCT_FIELDS = frozenset({"id", "sku", "quantity", "unit_price", "price", "total", "total_price",
                              "discount_amount", "discount", "tax_amount", "tax", "amounts", "product"})
AMOUNT_FIELDS = frozenset({"price_without_tax", "price", "total", "total_discount", "tax"})


class ProjectionConflict(ValueError):
    pass


def _plain(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if type(value) in (float, Decimal):
        return str(value)
    if type(value) in (str, int, bool, type(None)):
        return value
    if type(value) is list:
        return [_plain(item) for item in value]
    if type(value) is dict:
        return {str(key): _plain(item) for key, item in value.items()}
    return str(value)  # Mongo ObjectId; only selected identity fields reach here.


def financial_snapshot(row):
    if type(row) is not dict:
        return None
    result = {key: row[key] for key in ROOT_FIELDS - {"products", "field_sources"} if key in row}
    sources = row.get("field_sources")
    if type(sources) is dict and "total_amount" in sources:
        result["field_sources"] = {"total_amount": sources["total_amount"]}
    if type(row.get("products")) is list:
        products = []
        for source in row["products"]:
            if type(source) is not dict:
                products.append(None)
                continue
            item = {key: source[key] for key in PRODUCT_FIELDS - {"amounts", "product"} if key in source}
            if type(source.get("amounts")) is dict:
                item["amounts"] = {key: value for key, value in source["amounts"].items() if key in AMOUNT_FIELDS}
            if type(source.get("product")) is dict:
                item["product"] = {key: source["product"][key] for key in ("id", "sku") if key in source["product"]}
            products.append(item)
        result["products"] = products
    return _plain(result)


def financial_revision(row):
    return hashlib.sha256(wire.canonical(financial_snapshot(row))).hexdigest()


def _amount(value, *, required=False, positive=False, currency=None):
    if value is None or value == "":
        if required:
            raise ProjectionConflict("financial_fields_missing")
        return None
    node = value
    for _ in range(8):
        if type(node) is not dict:
            break
        if currency is not None and node.get("currency") is not None:
            if currency_code(node["currency"], default="") != currency:
                raise ProjectionConflict("canonical_salla_currency_conflict")
        node = node.get("amount") if "amount" in node else node.get("value")
    amount = money_decimal(value)
    if amount is None or not amount.is_finite() or amount < 0 or (positive and amount <= 0):
        raise ProjectionConflict("financial_fields_missing")
    result = format(amount, "f")
    if wire.DECIMAL.fullmatch(result) is None:
        raise ProjectionConflict("financial_fields_missing")
    return result


def _first(*values):
    return next((value for value in values if value is not None and value != ""), None)


def _discount_amount(amounts, currency):
    value = _first(amounts.get("discount"), amounts.get("discounts"))
    if type(value) is not list:
        return _amount(value, currency=currency)
    # The complete original order is already byte-bounded. An explicit empty
    # array proves zero; a missing entry/amount never becomes a zero discount.
    with localcontext() as context:
        context.prec = 50
        total = Decimal(0)
        for entry in value:
            if type(entry) is not dict:
                raise ProjectionConflict("financial_fields_missing")
            amount = _amount({"amount": entry.get("discount"), "currency": entry.get("currency")},
                             required=True, currency=currency)
            total += Decimal(amount)
    return _amount(total, required=True, currency=currency)


def _dict(value):
    return value if type(value) is dict else {}


def _id(value):
    if type(value) is int and value > 0:
        value = str(value)
    return value if type(value) is str and wire.common.TEXT_ID.fullmatch(value) else None


def _currency(value):
    return value if type(value) is str and wire.CURRENCY.fullmatch(value) else None


def _line(source, currency=None):
    if type(source) is not dict:
        raise ProjectionConflict("item_identity_conflict")
    amounts = _dict(source.get("amounts"))
    identity = _id(source.get("id"))
    sku = source.get("sku") or _dict(source.get("product")).get("sku")
    if not identity or type(sku) is not str or not sku.strip() or len(sku) > 200:
        raise ProjectionConflict("item_identity_conflict")
    return {"id": identity, "sku": sku.strip(),
        "quantity": _amount(source.get("quantity"), required=True, positive=True),
        "unit_price": _amount(_first(source.get("unit_price"), source.get("price"),
                                      amounts.get("price_without_tax"), amounts.get("price")), currency=currency),
        "discount_amount": _amount(_first(source.get("discount_amount"), source.get("discount"), amounts.get("total_discount")), currency=currency),
        "tax_amount": _amount(_first(source.get("tax_amount"), amounts.get("tax"), source.get("tax")), currency=currency),
        "total": _amount(_first(source.get("total"), amounts.get("total"), source.get("total_price")), currency=currency)}


def _check_products(products, lines, currency):
    if type(products) is not list:
        return  # Unproved legacy projection; complete original items remain explicit authority.
    used = set()
    for product in products:
        if type(product) is not dict:
            continue
        sku = product.get("sku") or _dict(product.get("product")).get("sku")
        if not sku:
            continue
        candidates = [(index, line) for index, line in enumerate(lines) if index not in used and line["sku"] == str(sku).strip()]
        if not candidates:
            raise ProjectionConflict("item_identity_conflict")
        amounts = _dict(product.get("amounts"))
        checks = {"quantity": product.get("quantity"),
            "unit_price": _first(product.get("unit_price"), product.get("price"), amounts.get("price_without_tax"), amounts.get("price")),
            "discount_amount": _first(product.get("discount_amount"), product.get("discount"), amounts.get("total_discount")),
            "tax_amount": _first(product.get("tax_amount"), amounts.get("tax"), product.get("tax")),
            "total": _first(product.get("total"), amounts.get("total"), product.get("total_price"))}
        for key, value in checks.items():
            if value is not None and value != "":
                known = _amount(value, currency=currency)
                candidates = [(index, line) for index, line in candidates if line[key] is not None
                              and Decimal(line[key]) == Decimal(known)]
        if not candidates:
            raise ProjectionConflict("item_financial_conflict")
        used.add(candidates[0][0])


def _state(row, original):
    code, label = row.get("order_status_slug") or None, row.get("order_status") or None
    if code is not None or label is not None:
        return {"code": code, "label": label}
    source = original.get("status")
    return {"code": _dict(source).get("slug") if type(source) is dict else source or None,
            "label": _dict(source).get("name") if type(source) is dict else source or None}


def _canonical_dto(row, original, lines, total, currency, shipping, discount, tax, created):
    state = _state(row, original)
    # "unknown" is only the normalizer's structural placeholder, never an
    # exported status or a payment/approval attestation.
    source = {"order_id": str(original["id"]), "order_number": str(original["reference_id"]),
        "currency": currency, "total_amount": total, "created_at": created,
        "order_status_slug": state["code"] or state["label"] or "unknown",
        "payment_method": original.get("payment_method"),
        "products": [{"sku": line["sku"], "name": line["sku"], "quantity": line["quantity"],
                      "amounts": {target: line[key] for key, target in (
                          ("unit_price", "price_without_tax"), ("discount_amount", "total_discount"),
                          ("tax_amount", "tax"), ("total", "total")) if line[key] is not None}}
                     for line in lines]}
    for key, value in (("shipping_cost", shipping), ("discount", discount), ("tax", tax)):
        if value is not None:
            source[key] = value
    adapted, _ = adapt(source)
    for key in ("cash_on_delivery", "cod_fee", "payment_fee"):
        if key in _dict(original.get("amounts")):
            adapted["data"]["amounts"][key] = original["amounts"][key]
    dto = normalize(adapted)
    if (Decimal(str(dto.total_amount)) != Decimal(total) or dto.currency != currency
            or dto.order_number != str(original["reference_id"]) or len(dto.items) != len(lines)):
        raise ProjectionConflict("canonical_normalization_conflict")
    for expected, normalized in zip(lines, dto.items):
        if normalized.sku != expected["sku"]:
            raise ProjectionConflict("canonical_normalization_conflict")
        for key in ("quantity", "unit_price", "discount_amount", "tax_amount", "total"):
            if expected[key] is not None and Decimal(str(getattr(normalized, key))) != Decimal(expected[key]):
                raise ProjectionConflict("canonical_normalization_conflict")
    # Legacy normalization exposes an aggregate display discount when the
    # disclosed header is zero. Verify that separate derived value under its
    # existing cent-rounding policy; the signed header remains original zero.
    dto_discount = discount
    if discount is not None and Decimal(discount) == 0:
        aggregate = 0.0
        for line in lines:
            if line["discount_amount"] is not None:
                aggregate += float(line["discount_amount"])
        if aggregate > 0:
            dto_discount = str(round(aggregate, 2))
    for key, expected in (("shipping_amount", shipping), ("discount_amount", dto_discount), ("tax_amount", tax)):
        if expected is not None and Decimal(str(getattr(dto, key))) != Decimal(expected):
            raise ProjectionConflict("canonical_normalization_conflict")
    return dto


def project_financial_order(row, observation, request):
    original = _dict(observation.get("original_order"))
    amounts = _dict(original.get("amounts"))
    observed = {"mezan_total_amount": None, "salla_total_amount": None,
                "mezan_currency": None, "salla_currency": None}

    def conflict(code):
        return {"status": "conflict", "order_id": request["order_id"], "order_number": request["order_number"],
                "code": code, "observed": observed}

    try:
        if type(row) is not dict:
            return conflict("canonical_missing")
        if (row.get("user_id") != request["mezan_owner_id"] or str(row.get("order_id")) != request["order_id"]
                or str(row.get("order_number")) != request["order_number"]):
            return conflict("canonical_identity_conflict")
        if str(original.get("id")) != request["order_id"] or str(original.get("reference_id")) != request["order_number"]:
            return conflict("source_identity_conflict")
        if row.get("total_amount") in (None, ""):
            return conflict("canonical_total_missing")
        try:
            total = _amount(row["total_amount"], required=True, positive=True)
        except ProjectionConflict:
            return conflict("canonical_total_invalid")
        observed["mezan_total_amount"] = total
        source_total = _amount(_first(amounts.get("total"), original.get("total"), original.get("total_amount")), required=True, positive=True)
        observed["salla_total_amount"] = source_total
        currency = _currency(row.get("currency"))
        if not currency:
            return conflict("canonical_currency_missing" if row.get("currency") in (None, "") else "canonical_currency_invalid")
        source_currency = _currency(_dict(amounts.get("total")).get("currency") or original.get("currency"))
        observed.update(mezan_currency=currency, salla_currency=source_currency)
        if currency != source_currency:
            return conflict("canonical_salla_currency_conflict")
        if Decimal(total) != Decimal(source_total):
            return conflict("canonical_salla_total_conflict")
        try:
            created = creation_time(original).isoformat(timespec="microseconds")
        except Exception:
            return conflict("created_at_missing" if not original.get("date") and not original.get("created_at") else "created_at_invalid")
        source_items = original.get("items")
        if type(source_items) is not list or not 1 <= len(source_items) <= wire.MAX_ITEMS:
            return conflict("canonical_items_missing")
        lines = [_line(item, currency) for item in source_items]
        if len({line["id"] for line in lines}) != len(lines):
            return conflict("item_identity_conflict")
        _check_products(row.get("products"), lines, currency)
        shipping = _amount(_first(amounts.get("shipping"), amounts.get("shipping_cost")), currency=currency)
        discount = _discount_amount(amounts, currency)
        tax_node = amounts.get("tax")
        tax = _amount(tax_node, currency=currency)
        percent = _amount(_first(_dict(tax_node).get("percent"), amounts.get("tax_percent"), original.get("tax_percent")))
        if percent is not None and Decimal(percent) > 100:
            return conflict("financial_fields_missing")
        dto = _canonical_dto(row, original, lines, total, currency, shipping, discount, tax, created)
        fx_row = {**row, "raw_by_source": {"salla_direct": original}}
        rate = _verified_rate_to_sar(fx_row)
        if rate is None or not rate.is_finite() or rate <= 0:
            return conflict("fx_unverified")
        amount_sar = format((Decimal(total) * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), ".2f")
        if row.get("currency_conversion_status") == "verified" and row.get("total_amount_sar") is not None:
            if Decimal(_amount(row["total_amount_sar"])) != Decimal(amount_sar):
                return conflict("fx_unverified")
        # Use the existing canonical normalizer's explicit COD source contract;
        # importing order_engine would execute its unrelated package globals.
        fee, fee_path = dto.cod_fee_amount, dto.cod_fee_source_path
        if fee_path is None:
            for key in ("cash_on_delivery", "cod_fee", "payment_fee"):
                if key in amounts and amounts[key] is not None and amounts[key] != "":
                    known = _amount(amounts[key], currency=currency)
                    if Decimal(known) == 0:
                        fee_path = "data.amounts." + key
                        break
        fee_net = fee_tax = fee_total = None
        if fee_path:
            node = amounts.get(fee_path.rsplit(".", 1)[-1])
            fee_net = _amount(node, required=True, currency=currency)
            if Decimal(str(fee)) != Decimal(fee_net):
                return conflict("canonical_normalization_conflict")
            if percent is not None:
                gross = (Decimal(fee_net) * (Decimal("1") + Decimal(percent) / Decimal("100"))).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP)
                fee_total = format(gross, ".2f")
                fee_tax = format(gross - Decimal(fee_net), ".2f")
        payment_action = _dict(_dict(original.get("payment_actions")).get("remaining_action"))
        payment_raw = _dict(original.get("payment"))
        paid = _amount(_first(payment_action.get("paid_amount"), payment_raw.get("paid_amount"), original.get("paid_amount")), currency=currency)
        remaining = _amount(_first(payment_action.get("remaining_amount"), payment_raw.get("remaining_amount"), original.get("remaining_amount")), currency=currency)
        payment_status = original.get("payment_status") or payment_raw.get("status")
        if paid is not None and remaining is not None:
            payment_status = "paid" if Decimal(remaining) == 0 and Decimal(paid) >= Decimal(total) else (
                "partially_paid" if Decimal(paid) > 0 else "unpaid")
        pending = original.get("is_pending_payment")
        result = {"status": "ready", "canonical": {
            "order_id": request["order_id"], "order_number": request["order_number"], "created_at": created,
            "customer_source_id": _id(_dict(original.get("customer")).get("id")),
            "currency": currency, "total_amount": total, "accounting_currency": "SAR",
            "exchange_rate_to_sar": format(rate, "f"), "total_amount_sar": amount_sar, "items": lines,
            "shipping_amount": shipping, "discount_amount": discount, "tax_amount": tax, "tax_percent": percent,
            "cod_fee_amount": fee_net, "cod_fee_tax_amount": fee_tax, "cod_fee_total": fee_total, "cod_fee_source": fee_path,
            "order_state": _state(row, original),
            "payment": {"method": dto.payment_method, "status": payment_status or None, "paid_amount": paid,
                "remaining_amount": remaining, "is_pending_payment": pending if type(pending) is bool else None,
                "receiving_bank_key": row.get("receiving_bank_key") or None,
                "receiving_bank_name": original.get("receiving_bank_name") or payment_raw.get("bank_name") or None}},
            "basis": {"policy": "canonical_invoice_total_v1", "chosen_path": "unified_orders.total_amount",
                "field_source": _dict(row.get("field_sources")).get("total_amount"),
                "source_record_id": str(row["_id"]), "financial_revision": financial_revision(row),
                "reconciliation": "mezan_salla_matched", "items_path": "original_order.items"},
            "source_proof": {"scope": {key: request[key] for key in wire.SCOPE_FIELDS},
                "order_id": request["order_id"], "order_number": request["order_number"],
                "original_order_sha256": observation["order_sha256"], "source_revision": observation["source_revision"],
                "observed_at": observation["observed_at"], "complete_items": True,
                "original_tax_amount": tax, "original_tax_percent": percent}}
        wire._result(result, request)
        return result
    except ProjectionConflict as error:
        return conflict(str(error) if str(error) in wire.CONFLICT_CODES else "financial_fields_missing")
    except Exception:
        return conflict("canonical_normalization_conflict")
