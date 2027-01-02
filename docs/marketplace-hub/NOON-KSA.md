# Noon KSA: phase-one evidence and offline contract

Reviewed 2026-12-30 for #2677. This document records public documentation, not granted seller permissions. `noon.py` performs an offline synthetic transformation only. `LIVE_SUPPORTED=False`; no HTTP transport, authentication exchange, webhook registration, catalog write, inventory write or financial operation is implemented or called.

## Official sources and access requirements

The [official seller help article](https://supportagent.noon.partners/portal/en/kb/articles/noon-api-platform) links to the new [noon API documentation](https://noon-docs.noonpartners.dev/docs/getting-started/intro). The documentation site is rolling; there is no single platform release number on those pages. Endpoint families below carry their own `/v1/` versions.

Seller-owned access uses a service account with project roles. Integrators must obtain seller-project access through OAuth instead of asking sellers to share key files. Available project roles and KSA program eligibility still require confirmation for the actual seller. [Getting credentials](https://noon-docs.noonpartners.dev/docs/authentication/getting-credentials).

The documented login exchanges an RS256-signed JWT made with the service-account key for a session cookie. A User-Agent is required. Keys and cookies belong in the approved server secret store, never in this module, browser storage, fixture or repository. No key file or session has been requested or used. [Authentication](https://noon-docs.noonpartners.dev/docs/authentication/authenticating-requests).

## Capability inventory

| Area | Evidence and phase-two prerequisite |
| --- | --- |
| Orders | FBPI `GetFbpiOrder` is documented as a read; the event contains an FBPI order reference used to retrieve details. Entitlement is unverified. [GetFbpiOrder](https://noon-docs.noonpartners.dev/docs/api-reference/fbpi/fbpi-service-get-fbpi-order). |
| Polling | `POST /fbpi/v1/fbpi-orders/list` is explicitly classified as a read. It is warehouse-scoped, uses unchanged date filters and continuation tokens, and returns up to 50 orders per page. The documented item and order identities must remain separate. The marketplace may be noon or Namshi, so a future reader must also verify marketplace and Saudi country fields. [ListFbpiOrders](https://noon-docs.noonpartners.dev/docs/api-reference/fbpi/fbpi-service-list-fbpi-orders.md). |
| Events | The portal lists `FBPI::ORDER_SYNC`, `FBPO::PO_SYNC`, and `RETURNS::REFERENCE_UPDATE`. Actual subscription rights, signature verification and full event schema require a separately approved integration. [Event types](https://noon-docs.noonpartners.dev/docs/developer-portal/event-notifications/noon-event-types). |
| Catalog | Updated for the catalog-preview follow-up: current FBPI product/inventory guidance explicitly permits manual creation or Content API `UpsertProduct`; pricing with `country_code=sa`, stock and content/QC are separate stages. The public API exists, but seller-project, category, media, offer and role qualification remain unproven. No native send is implemented. [UpsertProduct](https://noon-docs.noonpartners.dev/docs/api-reference/content/content-service-upsert-product.md), [FBPI product/inventory](https://noon-docs.noonpartners.dev/docs/fbpi/setup/product-inventory.md), [catalog qualification](CATALOG-CONTRACTS.md). |
| Price, stock, offers, returns | These have documented API domains. Actual schemas, role grants and KSA warehouse eligibility must be pinned before enabling a native reader or writer. [API domains](https://noon-docs.noonpartners.dev/docs/overview/api-domains). |
| Settlement, commission and advertising | An approved Saudi settlement/report definition and advertising API entitlement have not been established by this review. The existence of a generic reports domain does not prove financial settlement or advertising access. Keep values unknown and adapters disabled until official program documentation and grants are supplied. |

FBPI uses seller-held stock and seller picking/packing; FBN stores and fulfills in noon's warehouses. They cannot share an inferred stock balance. FBPI documents shipment/AWB operations and manual manifesting, which remain outside phase one. The overview contains conflicting descriptions of return responsibility; confirm the actual seller's return workflow before operational integration. [FBPI/FBN distinction](https://noon-docs.noonpartners.dev/docs/fbpi/what-is-fbpi).

The platform applies project-level main and burst windows; endpoint quotas must be read individually. Handle 429 with bounded exponential backoff and avoid retrying non-idempotent writes without proof. This phase has no outbound requests or retry loop. [Rate limits](https://noon-docs.noonpartners.dev/docs/overview/rate-limiting).

## Implemented synthetic seam

`synthetic_payload(scenario='baseline')` creates fresh data under `schema='mezan.noon_ksa.synthetic.v1'`, `synthetic=True`, `country_code='SA'`. This is Mezan's test schema, **not** a Noon wire response or sandbox account. The `order` object has `id`, timezone-aware `updated_at`, `status`, `currency='SAR'`, `fulfillment`, and `lines`. Each line carries its own `id`, `seller_sku`, optional variant/listing identities, title, integer lifecycle counters, decimal-string-or-null unit price, and name/value options.

`normalize(payload, *, seller_id, event_id)` returns the shared canonical envelope. Seller and event identities come from the trusted caller. Unknown status becomes `unknown`; absent money remains null, distinct from a known zero. Invalid currencies, timestamps, quantities, duplicate line IDs and impossible cumulative counters are rejected. This fixture schema requires explicit cumulative counters; their presence does not prove that an upstream provider supplies them.

Scenarios: `baseline`, `split_shipment`, `partial_return`, `cancelled`, `unknown_status`, `unmatched_variant`. Shipping and return counters in these cases are simulated input to the isolated staging service. They are not provider state updates.

Tests in `backend/tests/test_marketplace_hub_noon_trendyol.py` exercise the offline contract. Passing them proves validation and transformation, not successful authentication, full pagination, webhook delivery, shipping-label availability, settlement reconciliation or live KSA compatibility. Before phase two, obtain explicit authorization, pin the seller's native payload/schema and scopes, then add a limited read-only sandbox/account contract test.

## Published-schema read qualification

The separate `reads/noon.py` now exercises FBPI v1 GET/list request shapes and native response DTOs with an explicitly injected `httpx.MockTransport` only. Fixtures are **public-schema-derived**, with synthetic values; no literal published Saudi order example or seller response is claimed. Merchant, warehouse, marketplace, country, currency, native item IDs and opaque token types are checked. FBN is explicitly unsupported. Quantities, options, event sequence and cumulative lifecycle evidence remain gaps, so native DTOs cannot become canonical staging events. Terminal pagination semantics remain unproved. See [the read evidence matrix](OFFICIAL-READ-NOON-TRENDYOL.md).
