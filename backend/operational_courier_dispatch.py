"""One deferred base fee at an approved courier's first eligible status observation.

This is fee evidence only. It never proves a delivery time, COD, collection,
bank receipt or cash payment. Existing delivery readers retain those duties.
"""
from copy import deepcopy
from decimal import Decimal
from zoneinfo import ZoneInfo

from courier_shipping_policy import base_price, destination
from courier_cod_fee_rules import split_tax_amount
from operational_balance_store import digest
from operational_completed_shipping_admission import build_review_index, recorded_base_fee
from operational_delivery_evidence import _courier, _current_shipping, _instant, is_store_delivery_carrier
from operational_delivery_register import order_status

SCHEMA = "operational_courier_dispatch_fee_v1"
OUT = {"out_for_delivery", "delivering", "جاري التوصيل", "جار التوصيل"}


def source_event(data, setup, source, raw, state, owner, start, end, shipment_conflicts=(),
                 *, review_index=None, assignment_index=None):
    policies = [r for r in setup.get("contracts", []) if r.get("kind") == "operational_courier_tariff"
                and r.get("terms", {}).get("fee_recognition_status") == "out_for_delivery"]
    if not policies or state is None:
        return None
    if source.get("user_id") != owner or state.get("owner_id") != owner:
        raise ValueError("shipping_dispatch_owner_mismatch")
    oid = str(raw.get("id") or "")
    number = str(raw.get("reference_id") or raw.get("order_number") or "")
    facts = state.get("engine", {}).get("facts", {})
    if facts.get("dispatch_shipping:" + oid) or recorded_base_fee(state, oid, review_index=review_index):
        return None
    key, label = order_status(raw)
    if not ({key, label} & OUT or key == "delivered"):
        return None
    created = _instant(raw.get("date") or raw.get("created_at") or raw.get("order_date"))
    if created <= start:
        return None  # Historical expansion needs independent owner review.
    if (not oid or not number or not created <= end or
            source.get("order_number") is not None and str(source["order_number"]) != number):
        raise ValueError("shipping_dispatch_order_identity_invalid")
    updated = raw.get("updated_at") or raw.get("date_updated")
    if updated and _instant(updated) > end:
        raise ValueError("shipping_dispatch_future_status")
    # Native assignments earn through the driver's delivery evidence, not an
    # unrelated courier's dispatch tariff. Decide this before courier validation.
    from operational_delivery_assignment_index import has_active_assignment_for_number
    if has_active_assignment_for_number(data.get("store_delivery_assignments", []), number,
                                       owner=owner, assignment_index=assignment_index):
        return None
    current, shipment, waybill = _current_shipping(raw, source, require_delivered=False, require_label=False)
    if is_store_delivery_carrier(current):
        return None  # A missing native executor remains the driver reader's gap.
    party, carrier_key = _courier(setup, owner, current)
    if not any(r.get("party_id") == party and _instant(r["effective_from"]) <= end
               and (not r.get("effective_to") or created < _instant(r["effective_to"])) for r in policies):
        return None
    if ((shipment and ("shipment", shipment) in shipment_conflicts)
            or (waybill and ("waybill", waybill) in shipment_conflicts)):
        raise ValueError("shipping_dispatch_shared_shipment")
    rates = [r for r in setup.get("contracts", []) if r.get("party_type") == "courier"
             and r.get("party_id") == party and r.get("context") == "delivery" and r.get("status") == "approved"
             and _instant(r["effective_from"]) <= end
             and (not r.get("effective_to") or created < _instant(r["effective_to"]))]
    if len(rates) != 1:
        raise ValueError("shipping_dispatch_tariff_period_unproven")
    rate = rates[0]
    if (rate.get("kind") != "operational_courier_tariff"
            or rate.get("terms", {}).get("fee_recognition_status") != "out_for_delivery"):
        return None
    if (rate.get("kind") != "operational_courier_tariff" or rate.get("payment_mode", "deferred") != "deferred"
            or rate.get("terms", {}).get("fee_recognition_status") != "out_for_delivery"
            or rate.get("currency") != "SAR" or rate.get("confirmed_by") != owner or not rate.get("confirmed_at")
            or _instant(rate["effective_from"]) > created
            or rate.get("effective_to") and end >= _instant(rate["effective_to"])):
        raise ValueError("shipping_dispatch_tariff_period_unproven")
    address = destination(raw, source)
    amount = split_tax_amount(base_price(rate["terms"], address), rate["terms"]["vat_percent"], inclusive=False)["gross"]
    return {"schema": SCHEMA, "owner_id": owner, "order_id": oid, "order_number": number,
            "party_type": "courier", "party_id": party, "currency": "SAR", "amount": format(amount, ".2f"),
            "created_at": created.isoformat(), "recorded_at": end.isoformat(),
            "observed_status": "delivered" if key == "delivered" else "out_for_delivery",
            "recognition_event": "out_for_delivery", "payment_mode": "deferred", "component": "base_shipping",
            "shipment_id": shipment, "waybill": waybill, "source_carrier_key": carrier_key,
            "tariff_version_id": rate["version_id"], "contract_snapshot": deepcopy(rate), "contract_hash": digest(rate),
            **({"destination": address} if rate["terms"].get("pricing_mode") == "city" else {})}


def apply_events(state, events, start, now, issue):
    engine = state["engine"]
    facts, obligations = engine["facts"], engine["obligations"]
    review_index = build_review_index(state) if events else None
    for event in events:
        oid = str(event.get("order_id") or "")
        proof, root, charge_key = "dispatch_shipping:" + oid, "shipping:" + oid, "shipping:" + oid + ":base_shipping"
        if proof in facts:
            continue
        try:
            at, created = _instant(event["recorded_at"]), _instant(event["created_at"])
            version = [r for r in state.get("courier_tariffs", []) if r.get("id") == event.get("party_id")
                       and r.get("version_id") == event.get("tariff_version_id")]
            if len(version) != 1:
                raise ValueError("shipping_dispatch_tariff_invalid")
            version = version[0]
            contract = event["contract_snapshot"]
            if (event.get("schema") != SCHEMA or event.get("owner_id") != state.get("owner_id")
                    or not oid or not event.get("order_number") or event.get("party_type") != "courier"
                    or not start < created <= at <= now or event.get("currency") != "SAR"
                    or event.get("observed_status") not in {"out_for_delivery", "delivered"}
                    or event.get("recognition_event") != "out_for_delivery" or event.get("component") != "base_shipping"
                    or event.get("payment_mode") != "deferred" or version.get("payment_mode", "deferred") != "deferred"
                    or version.get("confirmed_by") != state["owner_id"] or not version.get("confirmed_at")
                    or version.get("currency") != "SAR" or version["terms"].get("fee_recognition_status") != "out_for_delivery"
                    or contract.get("kind") != "operational_courier_tariff" or contract.get("party_id") != version["id"]
                    or contract.get("terms") != version["terms"] or contract.get("version_id") != version["version_id"]
                    or contract.get("id") != version["version_id"] or contract.get("currency") != "SAR"
                    or contract.get("confirmed_by") != state["owner_id"] or contract.get("status") != "approved"
                    or contract.get("effective_from") != version["effective_from"]
                    or digest(contract) != event.get("contract_hash") or _instant(version["effective_from"]) > created
                    or any(r.get("id") == version["id"] and _instant(version["effective_from"]) < _instant(r["effective_from"]) <= at
                           for r in state.get("courier_tariffs", []))):
                raise ValueError("shipping_dispatch_event_invalid")
            key = event.get("source_carrier_key")
            aliases = version.get("keys") or []
            if (key not in aliases if version.get("identity_match") == "exact"
                    else not isinstance(key, str) or key.casefold() not in {str(k).casefold() for k in aliases}):
                raise ValueError("shipping_dispatch_carrier_invalid")
            price = split_tax_amount(base_price(version["terms"], event.get("destination")),
                                     version["terms"]["vat_percent"], inclusive=False)["gross"]
            if Decimal(event["amount"]) != price or price <= 0:
                raise ValueError("shipping_dispatch_amount_invalid")
            if recorded_base_fee(state, oid, review_index=review_index):
                continue
            if charge_key in facts or any(Decimal(str(obligations.get(k, {}).get("confirmed", 0))) > 0
                                          for k in (root, charge_key, "shipping-prepaid:" + oid, "shipping-completed:" + oid)):
                raise ValueError("shipping_dispatch_existing_charge_conflict")
        except (ValueError, KeyError, TypeError, ArithmeticError) as error:
            code = str(error)
            issue(code if code.startswith("shipping_") else "shipping_dispatch_event_invalid", oid)
            continue
        facts[proof] = deepcopy(event)
        facts[charge_key] = {"cost": format(price, ".2f"), "currency": "SAR"}
        if root in obligations:
            obligations[root] = {**obligations[root], "expected": "0.00"}
        obligations[charge_key] = {"id": charge_key, "kind": "shipping", "party_id": event["party_id"],
            "party_type": "courier", "currency": "SAR", "direction": "payable", "expected": "0.00",
            "confirmed": format(price, ".2f"), "business_date": at.astimezone(ZoneInfo("Asia/Riyadh")).date().isoformat(),
            "business_date_basis": "first_observed_fee_status", "recognition_event": "out_for_delivery",
            "recorded_at": at.isoformat(), "payment_mode": "deferred", "fee_component": "base_shipping",
            "actor_id": "operational_order_worker",
            "order_id": oid, "order_number": event["order_number"], "tariff_version_id": version["version_id"],
            "shipment_id": event.get("shipment_id"), "waybill": event.get("waybill")}
        review_index.record(event, obligations[charge_key])
