# Noon KSA connection readiness

For #2677 / Draft #2680. Implementation reviewed 2026-12-30. No seller account values, keys, screenshots or live calls are part of this delivery. Seller registration and application/project authorization are separate prerequisites.

## Readiness

| Layer | Implemented now | Requires provider/owner qualification |
| --- | --- | --- |
| FBPI order read | `NoonReadProvider.read_orders()` uses the documented read POST and native Saudi/merchant/warehouse validation. | Actual Saudi merchant and integration warehouse eligibility, account grant and approved live-read authorization. |
| Service-account authentication | Standard PyJWT RS256 signing and the documented session exchange; injected authentication HTTP client, bounded response, memory-only cookies. | A project-authorized service account and private server-side key provisioning. No key or account has been requested here. |
| Existing session | An explicitly provisioned private session can be used without an authentication call. An expired session returns `authorization_expired`. | Session must originate from the approved vendor authentication process; never a browser/UI secret field. |
| FBN | Refused with `contract_unproven`. | A separately documented and qualified platform-warehouse read contract. FBPI does not prove FBN access. |
| Complete synchronization | Bounded native page preview only, isolated from operational orders. | Terminal-token semantics, native update sequence, item quantities/options and ongoing update capture remain unproved. |

## Required seller-side authorization

For the seller's own project, an authorized administrator opens **User & Access → API Users → Add Service Account**, grants the intended project roles, then downloads the private credential JSON. The documentation does not establish a specific read-only FBPI role identifier; that grant needs explicit confirmation. Third-party integrators must use the documented seller-project OAuth delegation rather than ask sellers to share their keys. OAuth onboarding is not implemented by this provider. [Credential and project-access guide](https://noon-docs.noonpartners.dev/docs/authentication/getting-credentials).

The documented service-account flow signs a JWT with `sub`, whole-second UTC `iat` and a fresh `jti`, then exchanges it for scoped cookies. This provider uses exactly that flow through the injected authentication client and never silently changes authentication mode after failure. [Authentication flow](https://noon-docs.noonpartners.dev/docs/authentication/authenticating-requests).

## Configuration and private fields

Only field names are shown below. Values belong in the broker's approved private settings/secret reference, never GitHub, logs or the browser.

| Location | Fields |
| --- | --- |
| Account configuration | `seller_id`, `country='SA'`, `fulfillment_model='FBPI'`, `merchant_code`, `warehouse_code`, `last_updated_after`, `last_updated_before`. |
| Private credential reference: service account | `key_id`, `private_key`, `project_code`. |
| Private credential reference: preprovisioned session | `session_cookie`; optional aware `session_expires_at`. Selecting this mode never falls back to key authentication. |

Both date bounds are required and timezone-aware, with a provider-local maximum 14-day preview window; the broker may impose a narrower window. They map to the provider's **creation-date** filters, and returned creation times must fall inside that exact window. This is explicitly not a proven incremental update cursor.

Fixed destinations: `https://noon-api-gateway.noon.partners/identity/public/v1/api/login` for session authentication and `https://noon-api-gateway.noon.partners/fbpi/v1/fbpi-orders/list` for the read RPC. Origin, operation and paths cannot be changed by account configuration. No shipment, inventory, catalog, financial or advertising operation exists in this class. [Order-list contract](https://noon-docs.noonpartners.dev/docs/api-reference/fbpi/fbpi-service-list-fbpi-orders.md).

## Preview behavior and evidence

The provider creates no network client. Root's broker supplies the client only after its default-disabled global gate and account stop checks; existing request/response hooks remain intact. HTTP requests have explicit timeouts, no redirects and a two-megabyte response limit. Errors expose fixed codes; 401 means expired authorization, 403 means missing permission, and 429/5xx carry sanitized retry metadata for the broker. There is no internal retry, automatic reauthorization or simulation fallback.

No undocumented page-size parameter is sent. Noon can return up to 50 rows; a response exceeding the requested preview bound is refused rather than truncated and lost. The intended broker preview limit for Noon is 50. Opaque continuation tokens pass unchanged; a repeated token fails. Empty tokens never prove complete history, so `ReadPage.complete` remains null.

Returned records contain only order reference, status/currency/time/fulfillment and allowed line fields. Buyer, address, contact and raw provider bodies are excluded. Native quantities/options remain null; delivered invoice price is not relabeled as unit price. Missing order status stays null. Component, shipping and settlement effects require further evidence and remain previews without operational writes.

Validation is in `backend/tests/test_marketplace_hub_provider_noon_trendyol.py`. All authentication, cookie, page, authorization-expiry, permission, stop-hook, retry and data-boundary cases use injected `httpx.MockTransport` and synthetic credentials. No current seller authentication or live compatibility has been established.

Fresh local validation: 64 provider tests passed, including eight actual default-provider→ReadBroker cases across Noon/Trendyol; the unchanged fake-only read suite adds 74 passing cases. Full combined exact-SHA acceptance remains root's responsibility.
