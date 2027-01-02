# Public read-contract evidence: Noon and Trendyol

Task #2677 / Draft PR #2680, following the PM review at comment 8232236532. Reviewed 2026-12-30. This deliverable has **no default network transport**. Both clients require an exact injected `httpx.MockTransport`, use reserved `.invalid` hosts, omit credentials, disable redirects and expose allowlisted reads only. They are not registered as live providers or operational writers. Existing synthetic adapters remain separate.

## Evidence matrix

| Channel and operation | Public contract and fixture | Demonstrated | Remaining qualification |
| --- | --- | --- | --- |
| Noon FBPI v1 single order | [GetFbpiOrder](https://noon-docs.noonpartners.dev/docs/api-reference/fbpi/fbpi-service-get-fbpi-order.md); `noon/fbpi_order_schema.json` | The published response **schema**, instantiated with synthetic values, becomes a native FBPI DTO. Both Saudi country fields, SAR, merchant, warehouse, order and item identities are validated. | This is not a literal published Saudi response or authorized seller read. Quantities/options, source event identity and update sequence are absent; no canonical event is produced. |
| Noon FBPI v1 order page | [ListFbpiOrders](https://noon-docs.noonpartners.dev/docs/api-reference/fbpi/fbpi-service-list-fbpi-orders.md) | The documented read POST has fixed path/body scope, immutable caller date filters, maximum 50 rows, typed opaque token and nonadvancing-token rejection. Native order parsing is reused. | The public schema does not specify an authoritative terminal token. Every page says `completion_proven=False`, including an empty token or page. There is no automatic full-history claim. |
| Noon FBN | [FBPI/FBN distinction](https://noon-docs.noonpartners.dev/docs/fbpi/what-is-fbpi) | `get_fbn_orders()` refuses before any fake request. | No FBN read schema/warehouse grant was qualified. Seller-held FBPI inventory cannot stand in for platform-held FBN inventory. |
| Trendyol Product V2 status | [Product status read](https://developers.trendyol.com/v3.0/docs/product-filter-base-information-v2); `trendyol/product_status_v2.json` | Sanitized published response shape becomes a native status DTO. Barcode and typed status are checked. Fake request uses the documented V2 operation and SA header. | Response contains no country/currency. DTO says `country_evidence='request_context_only'`; no live Saudi connection, stock/price completeness or authorization proof is inferred. |
| Trendyol Order V2 | [Current package guide](https://developers.trendyol.com/v3.0/docs/2-get-shipment-packages); `trendyol/order_v2_non_sa.json` | Correct V2 request path, stable page filters, bounded window, explicit completion and distinct package/order identities are tested. | The public example has RO/TRY and is a **negative Saudi fixture**. SA/SAR positive parser cases are separately identified constructed test data, never official Saudi evidence. |
| Trendyol cursor stream | [Current stream guide](https://developers.trendyol.com/v3.0/docs/get-shipment-packages-stream); `trendyol/order_stream_non_sa.json` | Uses the documented separate `/orders/stream` path, opaque `nextCursor`, `hasMore`, fixed date filters, cycle/budget detection and duplicate-package rejection. | Its public example also retains RO/TRY and fails SA qualification. Stream completeness over fake pages proves protocol handling only. |

The [current Product V2 endpoint inventory](https://developers.trendyol.com/v3.0/docs/product-v2-api-endpoint) explicitly classifies product status as V2 even though that read path does not include `/v2/`. Order V2 and the cursor stream have their own documented paths. The implementation does not copy retired Product V1 payloads or invent a `/v2/orders/stream` endpoint.

## Fixture provenance and native DTO boundaries

Each JSON fixture wraps its response with `source_url`, review date, version, fixture kind, sanitization and country-evidence notes. Identifiers/titles are synthetic, personal fields are omitted, and original non-Saudi country/currency values are preserved where they are the reason for rejection. Schema-derived Noon fixtures are not described as literal published examples.

Noon `FbpiOrder` preserves FBPI, marketplace-order and item identities separately. Delivered invoice price retains its native meaning and is not relabeled as unit price. Unavailable quantity/options stay null; missing money and unknown statuses remain explicit gaps.

Trendyol `ProductStatus` carries the requested storefront separately from response evidence. `OrderPackage` retains the order number, package ID, supplier, raw package/line statuses, package modified time and observed color/size fields. A package is not a proven complete order snapshot; raw option labels are not a proven internal variant identity. Missing currency, price, options and lifecycle counters remain unknown. `canonical_event_supported=False` prevents claiming a complete staging mapping.

No tests authenticate, register webhooks, create sandbox orders, print labels, mutate catalogs, reserve inventory, post accounting, touch Salla or spend advertising funds. Financial/advertising grants and native reconciliation contracts remain unqualified.

## Reproducible check

From the task checkout:

```powershell
$env:PYTHONPATH='backend'
.venv/Scripts/python.exe -m pytest backend/tests/test_marketplace_hub_official_noon_trendyol.py -q --noconftest -o asyncio_default_fixture_loop_scope=function
```

Fresh result: **74 passed**, zero failures/errors/skips. Both new modules and the test module compile successfully. Positive schema/sample parsing, deliberate Saudi qualification failures, constructed SA parser cases, malformed responses, identity mismatches, unsupported markets/versions, date/page/cursor limits, sanitized 401/429 errors, redirect refusal and denied write/authentication operations are exercised. This is local fake-transport evidence; root must rerun the combined exact-SHA acceptance and CI before reporting integration success.
