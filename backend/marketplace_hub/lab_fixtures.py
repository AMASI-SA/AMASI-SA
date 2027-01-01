"""Runnable isolated lab fixtures through actual provider classes, fake HTTP only.

No account database, ReadBroker, private secret resolver or operational service
is imported. These constructed public-contract shapes cannot verify readiness.
"""
from __future__ import annotations

from copy import deepcopy

import httpx

from .contract import CHANNELS, ContractError
from .providers.amazon import AmazonReadProvider
from .providers.noon import NoonReadProvider
from .providers.trendyol import TrendyolReadProvider

LAB_SELLER_ID = "99999999"
_AFTER = "2026-12-29T12:00:00Z"
_BEFORE = "2026-12-29T13:00:00Z"
_OBSERVED = "2026-12-29T12:30:00Z"
_WAREHOUSE = "SYNTHETIC-LAB-WAREHOUSE-SA"
_MERCHANT = "STR-SYNTHETIC-LAB"
_ACCESSORY = "SYNTHETIC-ACCESSORY-PRODUCT"


def lab_balance_snapshot():
    """One labelled net-available laboratory snapshot, never operating stock."""
    return {"synthetic": True, "source": "synthetic_single_balance_authority",
            "generation": "synthetic-lab-balance-v1", "warehouse_id": _WAREHOUSE,
            "available": {"SYNTHETIC-SHARED": 1, "SYNTHETIC-EXTRA-RED": 10,
                          "SYNTHETIC-EXTRA-BLUE": 10, "SYNTHETIC-ACCESSORY": 10}}


def _shared_sku(channel):
    return "SYNTHETIC-SINGLE" if channel == "amazon_sa" else "SYNTHETIC-BUNDLE"


def _amazon_payload():
    lines = []
    for line_id, sku, price in (("SYNTHETIC-SHARED-LINE", "SYNTHETIC-SINGLE", "12.00"),
                                ("SYNTHETIC-ACCESSORY-LINE", _ACCESSORY, "3.00")):
        lines.append({"orderItemId": line_id, "quantityOrdered": 1,
                      "product": {"sellerSku": sku, "price": {"unitPrice": {"amount": price, "currencyCode": "SAR"}}},
                      "fulfillment": {"quantityFulfilled": 0, "quantityUnfulfilled": 1}})
    return {"lastUpdatedBefore": _BEFORE, "orders": [{"orderId": "SYNTHETIC-LAB-AMAZON-ORDER",
        "createdTime": _AFTER, "lastUpdatedTime": _OBSERVED,
        "salesChannel": {"channelName": "AMAZON", "marketplaceId": "A17E79C6D8DWNP"},
        "fulfillment": {"fulfillmentStatus": "UNSHIPPED", "fulfilledBy": "MERCHANT"},
        "proceeds": {"grandTotal": {"amount": "15.00", "currencyCode": "SAR"}}, "orderItems": lines}]}


def _noon_payload():
    items = []
    for line_id, sku, price in (("SYNTHETIC-SHARED-LINE", "SYNTHETIC-BUNDLE", 12),
                                ("SYNTHETIC-ACCESSORY-LINE", _ACCESSORY, 3)):
        items.append({"mp_item_nr": line_id, "partner_sku": sku, "mp_status": "MP_ITEM_STATUS_CONFIRMED",
                      "integration_status": "INTEGRATION_ITEM_STATUS_ACKNOWLEDGED",
                      "delivery_status": "DELIVERY_STATUS_UNSPECIFIED", "delivered_invoice_price": price})
    return {"next_token": "", "orders": [{"fbpi_order_nr": "SYNTHETIC-LAB-NOON-ORDER", "mp_code": "noon",
        "mp_order_nr": "SYNTHETIC-LAB-NOON-MARKETPLACE-ORDER", "mp_country_code": "sa", "customer_country_code": "sa",
        "merchant_code": _MERCHANT, "warehouse_code": _WAREHOUSE, "currency_code": "SAR",
        "order_created_at": _OBSERVED, "items": items}]}


def _trendyol_payload():
    lines = [{"lineId": 9000001, "stockCode": "SYNTHETIC-BUNDLE", "barcode": "SYNTHETIC-LAB-BUNDLE-BARCODE",
              "quantity": 1, "currencyCode": "SAR", "orderLineItemStatusName": "Created", "lineUnitPrice": 12},
             {"lineId": 9000002, "stockCode": _ACCESSORY, "barcode": "SYNTHETIC-LAB-ACCESSORY-BARCODE",
              "quantity": 1, "currencyCode": "SAR", "orderLineItemStatusName": "Created", "lineUnitPrice": 3}]
    return {"totalElements": 1, "totalPages": 1, "page": 0, "size": 1, "content": [{
        "orderNumber": "SYNTHETIC-LAB-TRENDYOL-ORDER", "orderCountryCode": "SA", "supplierId": int(LAB_SELLER_ID),
        "shipmentPackageId": 9000000, "currencyCode": "SAR", "shipmentPackageStatus": "Created", "status": "Created",
        "lastModifiedDate": 1798547400000, "lines": lines}]}


async def read_synthetic_fixture(channel):
    """Read a constructed KSA shape through real provider code, never real HTTP."""
    if channel not in CHANNELS:
        raise ContractError("unsupported_channel")
    calls = []

    def handler(request):
        calls.append((request.method, request.url.host, request.url.path))
        if channel == "amazon_sa" and (request.method, request.url.host, request.url.path) == ("POST", "api.amazon.com", "/auth/o2/token"):
            return httpx.Response(200, json={"access_token": "synthetic-lab-only-access-token", "token_type": "bearer", "expires_in": 3600})
        if channel == "amazon_sa" and (request.method, request.url.host, request.url.path) == ("GET", "sellingpartnerapi-eu.amazon.com", "/orders/2026-01-01/orders"):
            return httpx.Response(200, json=_amazon_payload())
        if channel == "noon_ksa" and (request.method, request.url.host, request.url.path) == ("POST", "noon-api-gateway.noon.partners", "/fbpi/v1/fbpi-orders/list"):
            return httpx.Response(200, json=_noon_payload())
        if channel == "trendyol_ksa" and (request.method, request.url.host, request.url.path) == ("GET", "apigw.trendyol.com", f"/integration/order/sellers/{LAB_SELLER_ID}/v2/orders"):
            return httpx.Response(200, json=_trendyol_payload())
        raise ContractError("synthetic_fixture_operation_unexpected")

    config = {"seller_id": LAB_SELLER_ID, "country": "SA", "region": "SA", "fulfillment_model": "FBPI",
              "warehouse_code": _WAREHOUSE, "merchant_code": _MERCHANT,
              "last_updated_after": _AFTER, "last_updated_before": _BEFORE}
    origins = {"amazon_sa": "https://sellingpartnerapi-eu.amazon.com", "noon_ksa": "https://noon-api-gateway.noon.partners",
               "trendyol_ksa": "https://apigw.trendyol.com"}
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(base_url=origins[channel], transport=transport, trust_env=False, follow_redirects=False) as client:
        if channel == "amazon_sa":
            async with httpx.AsyncClient(base_url="https://api.amazon.com", transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False) as auth:
                page = await AmazonReadProvider(client, auth_client=auth).read_orders(config,
                    {"client_id": "synthetic-lab-client", "client_secret": "synthetic-lab-secret", "refresh_token": "synthetic-lab-refresh"}, limit=1)
        elif channel == "noon_ksa":
            page = await NoonReadProvider(client).read_orders(config, {"session_cookie": "synthetic_session=synthetic-lab-cookie"}, limit=50)
        else:
            page = await TrendyolReadProvider(client).read_orders(config, {"api_key": "synthetic-lab-key", "api_secret": "synthetic-lab-secret"}, limit=1)
    return {"mode": "synthetic_native_read", "synthetic": True, "authorization_proven": False,
            "channel": channel, "records": deepcopy(page.records), "source_version": page.source_version,
            "complete": page.complete, "gaps": list(page.gaps), "country_evidence": page.country_evidence,
            "observed_at": _OBSERVED, "transport": "httpx.MockTransport", "request_count": len(calls),
            "fixture_provenance": "constructed_saudi_public_contract_shape_not_seller_response", "operational_effect": False}


def _binding(channel, sku, *, accessory=False, alternate=False):
    color = "red" if channel == "noon_ksa" else "blue"
    if alternate:
        color = "blue" if color == "red" else "red"
    kind = "SINGLE" if channel == "amazon_sa" else "BUNDLE"
    if accessory:
        return {"channel": channel, "seller_id": LAB_SELLER_ID, "seller_sku": sku,
                "variant_id": None, "listing_id": None, "options": [],
                "mezan_product_id": "SYNTHETIC-ACCESSORY-PRODUCT", "mezan_variant_id": None,
                "components": [{"component_sku": "SYNTHETIC-ACCESSORY", "units": 1}]}
    components = [{"component_sku": "SYNTHETIC-SHARED", "units": 1}]
    if kind == "BUNDLE":
        components.append({"component_sku": "SYNTHETIC-EXTRA-" + color.upper(), "units": 1})
    return {"channel": channel, "seller_id": LAB_SELLER_ID, "seller_sku": sku,
            "variant_id": f"SYNTHETIC-{kind}-{color.upper()}", "listing_id": f"SYNTHETIC-{channel}-{color}-LISTING",
            "options": [{"name": "color", "value": color}, {"name": "size", "value": "large"}],
            "mezan_product_id": f"SYNTHETIC-{kind}-PRODUCT", "mezan_variant_id": f"SYNTHETIC-INTERNAL-{kind}-{color.upper()}",
            "components": components}


def build_lab_input(channel, preview, *, revision=1, cancel_shared=False):
    """Supply explicitly labelled lab evidence, without rewriting native facts."""
    if channel not in CHANNELS or not isinstance(preview, dict) or preview.get("channel") != channel:
        raise ContractError("synthetic_lab_scope_invalid")
    if (preview.get("synthetic") is not True or preview.get("mode") != "synthetic_native_read"
            or preview.get("transport") != "httpx.MockTransport" or preview.get("authorization_proven") is not False):
        raise ContractError("synthetic_lab_read_required")
    if type(revision) is not int or not 1 <= revision <= 1000000000 or type(cancel_shared) is not bool:
        raise ContractError("synthetic_lab_revision_invalid")
    records = preview.get("records")
    if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict):
        raise ContractError("synthetic_lab_records_invalid")
    order = records[0]
    lines = order.get("lines")
    if not isinstance(lines, list) or len(lines) != 2:
        raise ContractError("synthetic_lab_lines_invalid")
    by_sku = {line.get("seller_sku"): line for line in lines if isinstance(line, dict)}
    shared_sku = _shared_sku(channel)
    if set(by_sku) != {shared_sku, _ACCESSORY}:
        raise ContractError("synthetic_lab_lines_invalid")
    shared = _binding(channel, shared_sku)
    accessory = _binding(channel, _ACCESSORY, accessory=True)
    edits = []
    for sku, binding, price in ((shared_sku, shared, "12.00"), (_ACCESSORY, accessory, "3.00")):
        native = by_sku[sku]
        fields = {key: deepcopy(binding[key]) for key in ("variant_id", "listing_id", "options")}
        for key, expected in (("quantity", 1), ("shipped_quantity", 0), ("cancelled_quantity", int(cancel_shared and sku == shared_sku)), ("returned_quantity", 0)):
            if native.get(key) is None:
                fields[key] = expected
            elif native[key] != expected:
                raise ContractError("synthetic_lab_native_lifecycle_conflict")
        if native.get("unit_price") is None:
            fields["unit_price"] = price
        edits.append({"external_line_id": native["external_line_id"], "fields": fields})
    patch = {"external_order_id": order["external_order_id"], "package_id": order.get("package_id"),
             "event_id": f"synthetic-lab-{channel}-revision-{revision}-cancel-{int(cancel_shared)}",
             "synthetic_revision": revision, "canonical_status": "confirmed",
             "fields": {"fulfillment": "merchant"} if order.get("fulfillment") in {None, "unknown"} else {}, "lines": edits}
    return {"seller_id": LAB_SELLER_ID, "mappings": [shared, _binding(channel, shared_sku, alternate=True), accessory],
            "synthetic_enrichment": {"synthetic": True, "records": [patch]},
            "approved_context": {"approved": True, "synthetic": True, "channel": channel, "seller_id": LAB_SELLER_ID,
                "shipping_quote": {"amount": "2.00", "currency": "SAR"},
                "settlement_policy": {"commission": "1.00", "tax": "0.50", "other_fees": "0.25", "product_cost": "5.00", "currency": "SAR"}}}
