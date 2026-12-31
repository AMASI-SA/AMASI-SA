"""Constructed catalog evidence; no real product, account or accessible image."""
from copy import deepcopy

from .catalog_contracts import VERSIONS
from .catalog import listing_identity
from .contract import CHANNELS


def shared_catalog_source():
    return {"synthetic": True, "source": "synthetic_shared_net_atp", "generation": "SYN-CATALOG-ATP-V1",
        "already_net": True, "safety_stock_applied": True, "platform_inventory": False,
        "net_available_after_safety": {"SYN-SHARED": 9, "SYN-BOX": 3}}


def catalog_distribution_policy(products, contexts, source):
    """Explicit laboratory targets, never a commercial policy inferred by default."""
    return {"synthetic": True, "approved": True, "source": "synthetic_listing_distribution_policy",
        "generation": source["generation"], "targets": [
            {"identity": listing_identity(channel, product, contexts[(channel, product["product_id"])]),
             "quantity": product["preview_offer_quantity"]}
            for channel in CHANNELS for product in products]}


def catalog_inputs():
    products = []
    for product_id, kind, sku, variant, shared_units in (
        ("SYN-SINGLE", "single", "SYN-INTERNAL-RED", "SYN-RED", 1),
        ("SYN-BUNDLE", "bundle", "SYN-INTERNAL-KIT-RED", "SYN-KIT-RED", 2),
    ):
        gtin = "1234567890128" if kind == "single" else "1234567890135"
        products.append({"synthetic": True, "product_id": product_id, "kind": kind, "sku": sku,
            "variant_id": variant, "options": [{"name": "color", "value": "red"}], "brand": "SYN-BRAND",
            "title": "Synthetic red " + kind, "description": "Synthetic description",
            "images": [f"https://synthetic.invalid/catalog/{kind}.jpg"],
            "price": {"amount": "100.00", "currency": "SAR"},
            "identifier": {"type": "gtin", "value": gtin, "evidence_id": "SYN-GTIN-" + kind},
            "components": [{"component_sku": "SYN-SHARED", "units_per_product": shared_units}]
                + ([{"component_sku": "SYN-BOX", "units_per_product": 1}] if kind == "bundle" else []),
            "preview_offer_quantity": 1})
    contexts = {}
    for channel in CHANNELS:
        for product in products:
            seller, category = "synthetic-seller-" + channel, "SYN-CATEGORY-" + channel
            provider = ({"product_type": "SYN-PRODUCT-TYPE", "marketplace_id": "A17E79C6D8DWNP"}
                if channel == "amazon_sa" else {"country_code": "sa", "content_offer_separate": True}
                if channel == "noon_ksa" else {"storefront": "SA", "product_main_id": "SYN-MODEL",
                    "brand_id": 123, "vat_rate": 15, "list_price": "120.00"})
            contexts[(channel, product["product_id"])] = {"synthetic": True, "approved": True,
                "source": "synthetic_channel_context", "country": "SA", "contract_version": VERSIONS[channel],
                "scope": {"channel": channel, "seller_id": seller, "product_id": product["product_id"],
                    "source_sku": product["sku"], "variant_id": product["variant_id"], "options": deepcopy(product["options"])},
                "mapping": {"sku": "SYN-" + channel + "-" + product["kind"] + "-RED"},
                "category": {"id": category, "schema": {"synthetic": True, "complete": True,
                    "version": "SYN-SCHEMA-1", "required_attributes": ["material"], "immutable_attributes": []}},
                "attributes": {"material": "synthetic"}, "overrides": {},
                "identifier_evidence": {"synthetic": True, "status": "verified_synthetic",
                    **deepcopy(product["identifier"]), "country": "SA",
                    "channel": channel, "seller_id": seller, "product_id": product["product_id"],
                    "variant_id": product["variant_id"], "brand": "SYN-BRAND", "category_id": category},
                "provider_fields": provider}
    return products, contexts
