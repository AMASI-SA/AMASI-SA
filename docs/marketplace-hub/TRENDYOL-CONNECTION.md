# Trendyol KSA connection readiness

For #2677 / Draft #2680. Reviewed 2026-12-30 against International/Gulf documentation. Seller registration alone does not authorize this application. No account values, credentials, screenshots or live calls appear in this delivery.

## Readiness

| Layer | Implemented now | Requires qualification |
| --- | --- | --- |
| Saudi order read | `TrendyolReadProvider.read_orders()` uses current Order V2, fixed official origin, SA header and native seller/country/currency checks. | The seller's International/Gulf API entitlement and a separately approved bounded live read. |
| Authentication | Explicit Basic authentication and seller-identifying User-Agent from privately resolved credentials. | Master-user API credentials for the correct supplier and environment. Registration is insufficient evidence. |
| Pagination | One bounded page per invocation; continuation binds the seller, date window, version and preview size. | Cross-page snapshot stability remains a provider constraint; failures never become simulated success. |
| Operational import | Privacy-safe native preview records, separate from synthetic data and operational stores. | Complete-order/package lineage, cumulative lifecycle counters, internal variant mapping, fulfillment ownership and accounting qualification remain unresolved. |

## Required seller-side authorization

The seller-panel master user opens **Account Details → Integration Details** to obtain supplier ID, API key and API secret. Stage and production credentials differ; stage requires IP authorization. API requests require Basic authentication and an identifying User-Agent. The public guide does not prove a granular read-only permission grant for a given account; confirm that entitlement before approving a live preview. [International integration authorization](https://developers.trendyol.com/v3.0/docs/getting-started-1).

The Saudi storefront is **GULF / SA**, not Turkey or UAE. Requests send `storeFrontCode=SA`; responses must independently contain Saudi order country and SAR currency. The published non-Saudi sample remains a rejection fixture, not live Saudi evidence. [Regional identifiers](https://developers.trendyol.com/v3.0/docs/5-regions-and-store-front-codes).

## Configuration and private fields

| Location | Fields |
| --- | --- |
| Account configuration | Numeric `seller_id`, `country='SA'`, aware `last_updated_after`, aware `last_updated_before`; optional `order_version='v2'` only. |
| Private server-side secret reference | `api_key`, `api_secret`. Never values in UI configuration, the account document, logs or GitHub. |

Both dates are mandatory and the provider-local preview window is at most 14 days; the broker may impose a narrower window. They become documented `startDate`/`endDate` milliseconds with sorting by `PackageLastModifiedDate`; no claim of a complete incremental update cursor is made.

The only endpoint is `GET https://apigw.trendyol.com/integration/order/sellers/{sellerId}/v2/orders`. Credentials are used as Basic authentication; the required User-Agent is formed from the validated seller ID and `SelfIntegration`. No arbitrary URL, old Order V1 path, token-exchange request, write operation or alternative provider fallback exists. Order V2 has been mandatory since October 2026. [Current order-read contract](https://developers.trendyol.com/v3.0/docs/2-get-shipment-packages).

## Preview behavior and evidence

The provider receives root's broker-managed `httpx.AsyncClient`, creates no default network transport and preserves its stop-check hooks. Explicit per-request timeouts, a two-megabyte body cap, a maximum 50-record preview and disabled redirects bound the operation. Authorization expiry, permission failure and rate/provider errors return fixed structured codes without provider bodies. Sanitized Retry-After metadata goes to the broker; this provider never retries or reauthenticates internally.

Page number, size, total, row counts and package identities are checked. Continuation is tied to the original seller/date/size binding, preserving filters and preventing an accidental switch to another scan. Package and order identities remain separate. An incomplete or inconsistent page is refused with explicit error metadata; it is never silently trimmed or marked complete.

Only permitted order/line fields leave the parser. Personal/contact/address data and raw bodies are omitted. Unknown status becomes null with a gap. Native quantity and unit price remain native observations; missing cumulative shipment/cancellation/return quantities stay null. Fulfillment is unproved and remains `unknown`, preventing a platform-held balance from becoming a merchant-stock claim. Color/size observations do not prove the internal variant. These records cannot authorize reservations, shipments, invoices, journals, settlements or ad spend.

All checks in `backend/tests/test_marketplace_hub_provider_noon_trendyol.py` use `httpx.MockTransport`. They exercise Basic authentication shape, SA targeting, bounded paging, scoped continuation, expired authorization, permissions, rate metadata, timeouts, privacy and malformed responses. Constructed SA cases are identified as synthetic; no authentic Saudi account response or successful live connection is claimed.

The actual default-provider→ReadBroker tests additionally prove duplicate reads count once, broker-only bounded retry, persisted authorization/permission states and per-channel stop before further HTTP. The fresh shared provider file passes 64 tests; no test calls a real provider.
