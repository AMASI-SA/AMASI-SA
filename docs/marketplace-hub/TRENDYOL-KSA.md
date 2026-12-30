# Trendyol Gulf / Saudi Arabia: phase-one evidence and offline contract

Reviewed 2026-12-30 for #2677. The source is **Trendyol International Marketplace v3.0 documentation**, not Turkey-only marketplace documentation. Documentation version `v3.0` does not mean every underlying product/order API is version three. `trendyol.py` is an offline synthetic adapter with `LIVE_SUPPORTED=False` and no outbound transport or provider writes.

## Saudi scope and authorization

The regional table identifies Saudi Arabia as GULF with `storeFrontCode=SA`; target storefront belongs in the request header. Do not default to Turkey, UAE or a seller's other country. [Regions and storefronts](https://developers.trendyol.com/v3.0/docs/5-regions-and-store-front-codes).

The integration guide documents Basic authentication using supplier ID, API key and API secret from seller integration details, plus a required identifying User-Agent. Stage credentials differ from production and stage access needs IP authorization. These credentials are unprovisioned here; no connection test has run. Store future secrets server-side and keep them out of browser forms, fixtures and logs. [Getting started](https://developers.trendyol.com/v3.0/docs/getting-started-1).

The Gulf FAQ describes Saudi SAR pricing, merchant packing/labeling, and no regional FBT at the time represented by that page. It also describes payouts separately from selling currency. These FAQ statements must be reconfirmed for the seller's current contract; European/Polish FBT and Turkish finance assumptions are not Saudi capabilities. [Gulf section of the FAQ](https://developers.trendyol.com/v3.0/docs/4-frequently-asked-questions).

## Capability inventory and version traps

| Area | Verified documentation and open grant |
| --- | --- |
| Product/listing/price/stock | The old Product V1 endpoint page declares V1 invalid from **2026-08-10** and directs implementers to Product V2. Do not copy its otherwise still-visible endpoint table into a new live client. Pin the current Product V2 schema and seller-specific quotas before implementation. [V1 migration warning](https://developers.trendyol.com/v3.0/docs/1product-integration-api-endpoints), [linked Product V2 best practices](https://developers.trendyol.com/v3.0/docs/copy-of-1-product-services-best-practices). |
| Orders | The package guide makes Order V2 mandatory from **2026-10-15**, documents `/integration/order/sellers/{sellerId}/v2/orders`, and recommends cursor streaming for large synchronization. The order number is different from the package identity; partial cancellations and splits can create new packages under the same order. Its examples mix country/currency contexts, so they are not approved KSA fixtures. [Order package guide](https://developers.trendyol.com/v3.0/docs/2-get-shipment-packages). |
| Notifications | The international webhook guide documents authenticated notifications, country routing and at-least-once delivery. Repeated notifications are expected. A future integration needs verified authentication, replay handling and a read-reconciliation mechanism. No webhook endpoint or subscription is created here. [Webhook model](https://developers.trendyol.com/v3.0/docs/1-webhook-model). |
| Returns | A dedicated Gulf return integration section exists; return creation is a write requiring explicit operational approval. Customer returns must not be inferred solely from package `Returned` status. [Gulf returns](https://developers.trendyol.com/v3.0/docs/1-create-a-return-request-1). |
| Shipping, labels, cancellation, splitting | International order services document these capabilities, but seller grant, applicable carrier and regional label contract remain unverified. No mutations or label fetches are implemented. [Order integration services](https://developers.trendyol.com/v3.0/docs/2-order-integration-api-endpoints). |
| Finance, commission, settlement and advertising | The reviewed Gulf FAQ points to Seller Center finance/reports and promotional tools. It does not establish an approved KSA financial or advertising reporting API contract. Native settlement, ad spend, campaign writes and automatic accounting remain unsupported in this phase. [Gulf FAQ](https://developers.trendyol.com/v3.0/docs/4-frequently-asked-questions). |

The limits page has new service-group quotas effective September 2026. Quotas vary with seller tier and multiple endpoints share a group. A future client must use the correct service/version and bounded rate handling rather than assuming one global requests-per-second number. [Service limitations](https://developers.trendyol.com/v3.0/docs/6-service-limitations).

## Implemented synthetic seam

`synthetic_payload(scenario='baseline')` creates a fresh object under `schema='mezan.trendyol_ksa.synthetic.v1'`, `synthetic=True`, `country_code='SA'`. This deliberately uses a Mezan schema instead of relabeling a Turkish or European example as a Saudi shipment. `order` contains `id`, aware `updated_at`, status, SAR currency, fulfillment and lines with stable external identities, SKU, optional variant/listing, title, cumulative counters, decimal-string-or-null unit price and options.

`normalize(payload, *, seller_id, event_id)` returns the shared canonical order event. It rejects non-SA data, an unmarked/native response, another channel's schema, invalid quantities/timestamps, duplicate line IDs and impossible lifecycle counters. Money missing from the source stays null; new or absent statuses stay `unknown`. It does not invent native package merging, line-option mappings or return counters.

Available scenarios are `baseline`, `split_shipment`, `partial_return`, `cancelled`, `unknown_status`, `unmatched_variant`. These are local simulations only. The paired offline tests prove those transforms and rejection boundaries. Live grants, authenticated reads, native Gulf identity/package mapping, cursor completeness, webhook verification, label rendering and financial reconciliation require separate phase-two acceptance after authorization. No sandbox order or production call was made.

## Published-shape read qualification

The separate `reads/trendyol.py` now tests Product V2 status, Order V2 pages and the separately documented order stream through an explicitly injected `httpx.MockTransport` only. The [Product V2 status example](https://developers.trendyol.com/v3.0/docs/product-filter-base-information-v2) supplies a positive native DTO case; `storeFrontCode=SA` is fake-request context, not attested response-country evidence. Current Order V2/stream examples retain their RO/TRY fields and fail Saudi qualification. Constructed SA variants in tests are labeled synthetic. Native package/line IDs stay distinct; counters and canonical variant mapping stay unproved. See [the read evidence matrix](OFFICIAL-READ-NOON-TRENDYOL.md).
