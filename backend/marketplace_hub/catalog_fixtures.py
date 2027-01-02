"""Constructed catalog evidence; no real product, account or accessible image."""
from copy import deepcopy

from .catalog_contracts import VERSIONS
from .catalog import listing_identity, plan_listing
from .contract import CHANNELS, identity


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


def catalog_listing_evidence(mode, universe, contexts, source):
    """Explicit complete evidence for the closed, constructed fixture universe.

    This factory is used by the fixed demo and its tests, never as a default
    source of observations inside the public comparison planner.
    """
    observed, listings = {}, []
    for channel in CHANNELS:
        for product in universe:
            context = contexts[(channel, product["product_id"])]
            binding = listing_identity(channel, product, context)
            parts = deepcopy(product["components"])
            limits = [None if source["net_available_after_safety"].get(row["component_sku"]) is None
                      else source["net_available_after_safety"][row["component_sku"]] // row["units_per_product"]
                      for row in parts]
            bound = min(limits) if all(value is not None for value in limits) else None
            availability = {"synthetic": True, "source": source["source"], "generation": source["generation"],
                "already_net": True, "safety_stock_applied": True, "product_id": product["product_id"],
                "variant_id": product["variant_id"], "available_to_promise": bound,
                "offer_quantity": product["preview_offer_quantity"], "components": [
                    {**part, "net_available_after_safety": source["net_available_after_safety"].get(part["component_sku"])}
                    for part in parts]}
            previous = {"synthetic": True, "observed": True, "exists": False,
                        "identity": deepcopy(binding), "components": parts}
            quantity = 0
            if mode in ("update", "unchanged"):
                desired = plan_listing(channel, deepcopy(product), deepcopy(context), deepcopy(previous), availability)["desired"]
                quantity = desired["quantity"]
                previous.update(exists=True, snapshot=deepcopy(desired), listing_status="approved",
                                provider_ids={"content_id": 123})
                if mode == "update":
                    previous["snapshot"]["price"] = {"amount": "90.00", "currency": "SAR"}
                    previous["snapshot"]["description"] = "Earlier synthetic description"
            key = identity([binding.get(name) for name in ("channel", "seller_id", "sku")])
            observed[key] = previous
            listings.append({"synthetic": True, "observed": True, "identity": deepcopy(binding),
                             "components": deepcopy(parts), "quantity": quantity})
    return observed, {"synthetic": True, "complete": True, "generation": source["generation"], "listings": listings}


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
