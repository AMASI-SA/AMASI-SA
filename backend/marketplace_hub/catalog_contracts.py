"""Reviewed public contract references, not native schemas or account grants.

No request client exists here. A documented API does not prove a category,
seller, GTIN assignment/exemption, media review, or ability to publish in SA.
"""
from copy import deepcopy

CONTRACT_VERSION = "synthetic-catalog-plan-v1"
VERSIONS = {
    "amazon_sa": "sp-api-listings-2021-08-01+ptd-2020-09-01",
    "noon_ksa": "noon-content-v1+pricing-v1",
    "trendyol_ksa": "international-product-v2",
}


def _source(url, title, version, country_evidence):
    return {"url": url, "title": title, "version": version, "country_evidence": country_evidence}


_CONTRACTS = {
    "amazon_sa": {
        "country_evidence": "official_marketplace_id", "marketplace_id": "A17E79C6D8DWNP", "region": "EU",
        "identifier_policy": "gtin_or_scoped_exemption",
        "sources": [
            _source("https://developer-docs.amazon/sp-api/reference/putlistingsitem", "Listings Items putListingsItem", "2021-08-01", "EU_and_marketplace_parameter"),
            _source("https://developer-docs.amazon/sp-api/reference/getdefinitionsproducttype", "Seller and marketplace Product Type Definition", "2020-09-01", "seller_marketplace_specific_schema"),
            _source("https://developer-docs.amazon/sp-api/docs/store-identifiers", "Saudi Arabia marketplace identifier", "public_reference", "SA_A17E79C6D8DWNP"),
            _source("https://developer-docs.amazon/sp-api/docs/troubleshoot-feeds-api", "Product identifier and scoped GTIN exemption", "public_guidance", "account_brand_category_evidence_required"),
            _source("https://developer-docs.amazon/sp-api/docs/listings-apis-faq", "Listings attributes, catalog and images", "2021-08-01", "image_changes_can_be_global"),
        ],
        "field_mappings": {"sku": "listing SKU path", "category_id": "productType plus marketplace schema",
            "variant_id": "PTD-defined variation attributes", "images": "PTD-defined image attributes",
            "price": "PTD-defined offer attributes", "identifier": "PTD-defined external identifier or exemption",
            "quantity": "merchant fulfillment availability; never FBA stock"},
        "unproven_fields": ["seller_category_json_schema", "listing_restrictions", "brand_gtin_assignment_or_exemption", "media_content_and_global_image_effect"],
    },
    "noon_ksa": {
        "country_evidence": "official_sa_pricing_separate_content", "marketplace_id": None, "region": None,
        "identifier_policy": "barcode_and_category_contract_require_evidence",
        "sources": [
            _source("https://noon-docs.noonpartners.dev/docs/api-reference/content/content-service-upsert-product.md", "Content UpsertProduct", "content/v1", "content_catalog_contract_not_country_offer"),
            _source("https://noon-docs.noonpartners.dev/docs/content/content-api.md", "Content API and partner SKU identity", "content/v1", "category_and_qc_requirements"),
            _source("https://noon-docs.noonpartners.dev/docs/fbpi/setup/product-inventory.md", "Noon catalog API/manual routes and country pricing", "content/v1+pricing/v1+stock/v1", "country_code_sa_pricing"),
            _source("https://noon-docs.noonpartners.dev/docs/content/guides/go-live.md", "Content completeness, image review and QC", "content/v1", "project_category_and_offer_qualification_required"),
            _source("https://supportagent.noon.partners/portal/en/kb/articles/single-sku-creation", "Portal SKU, GTIN/barcode and FBP/FBN", "public_guidance", "portal_is_not_api_authorization"),
        ],
        "field_mappings": {"sku": "skus[].partner_sku", "category_id": "category",
            "variant_id": "size and category attributes; not an internal variant identity",
            "images": "images[].url and sort", "price": "separate pricing/v1, country_code=sa",
            "identifier": "separate barcode mapping and category evidence", "quantity": "separate warehouse stock/v1; never FBN stock"},
        "unproven_fields": ["sa_project_content_and_offer_qualification", "seller_category_attributes", "barcode_mapping", "content_qc_and_media_approval"],
    },
    "trendyol_ksa": {
        "country_evidence": "official_storefront_sa", "marketplace_id": None, "region": "GULF",
        "identifier_policy": "barcode_required_no_public_exemption_contract",
        "sources": [
            _source("https://developers.trendyol.com/v3.0/docs/product-create-v2", "International Product Create v2", "Product V2", "SA_ar_and_storeFrontCode"),
            _source("https://developers.trendyol.com/v3.0/docs/product-update-approved-product-v2", "Approved product content/variant update", "Product V2", "SA_storeFrontCode"),
            _source("https://developers.trendyol.com/v3.0/docs/5-regions-and-store-front-codes", "Saudi storefront and VAT choices", "public_reference", "SA_GULF_vat_0_or_15"),
            _source("https://developers.trendyol.com/v3.0/docs/2-product-create", "Product V1 retirement notice", "V1_retired_2026-10-15", "legacy_contract_excluded"),
        ],
        "field_mappings": {"sku": "stockCode", "category_id": "categoryId", "variant_id": "productMainId plus category slicer/varianter attributes",
            "images": "images[].url", "price": "salePrice and listPrice", "identifier": "barcode",
            "quantity": "quantity on create; dedicated stock/price flow for changes"},
        "unproven_fields": ["seller_category_attributes", "brand_mapping", "image_dimensions_and_review", "content_id_and_immutable_slicer_attributes"],
    },
}


def catalog_contract(channel):
    if channel not in _CONTRACTS:
        return {"version": None, "country": "SA", "country_evidence": "unproven", "sources": [],
                "schema_status": "unproven", "authorization_status": "unproven", "field_mappings": {}, "unproven_fields": []}
    return {"version": VERSIONS[channel], "country": "SA", "schema_status": "unproven",
            "authorization_status": "unproven", **deepcopy(_CONTRACTS[channel])}
