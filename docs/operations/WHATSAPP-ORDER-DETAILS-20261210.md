# WhatsApp order details — prepared paired source

## Owner decision and boundary

On 10 December 2026 the owner requested the root fix for WhatsApp asking for an
order reference then denying access to the contents, and preparation for the
next combined release. This authorizes this separate exact-reference read of
customer-facing items, quantities, customization, current stage and shipping.
It extends the earlier status-only policy only on the new details endpoint.
It does not establish buyer identity or grant sender discovery, customer/contact
or address disclosure, model export, payment operations or order mutations.

Source base: production branch `hotfix/prod-snap-meta-final` at
`3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10`; task branch
`draft/whatsapp-order-details-20261210`. Companion CSA branch:
`AMASI-SA/MEZAN-CUSTOMER-SERVICE:draft/v2-order-details-20261210`, based on
`bc029a74a3f021af13a629417364f9c8a4651fc3`. Combined release coordination is
CSA issue #271. The existing first-release publisher is not replaced.

## Behavior

`POST /api/internal/whatsapp/order-details/by-number` is a read-only application
operation. The request is authenticated with the existing scoped stage HMAC,
exact body/path, nonce claim, service rate limit, fresh current-message scope
and fixed merchant. Its schema is `amasi_order_details_by_number_request_v1`.

The cached order is only a provider-ID locator (0.5-second limit). Current
contents always come from an existing-token GET against the fixed Salla host.
There is no token refresh/persistence, provider write, redirect, retry, fuzzy
search or full-order scan. Missing cache uses one exact-reference query with
unique complete results and then the full order GET. The complete provider
sequence shares a four-second limit; the CSA request allows six seconds.

The response schema `amasi_order_details_by_number_v1` contains the exact order
reference, fixed stage/description, actual source-check timestamp, bounded
items with selected options, explicit completeness, carrier and tracking number,
and `order_changes_allowed=false`. No tracking URL, invented ETA, monetary
default, raw source record, customer object, contact/address, staff note or
credential is returned. Note/contact-labelled or identifiable contact/URL option
values are omitted and completeness is false. Legitimate customization such as
an embroidered name is rendered locally by CSA, never sent to a model.

A successful empty exact-reference provider result alone proves
`404 {"detail":"order_not_found"}`. Cache absence, auth/provider errors,
ambiguous results, generic missing routes and inconsistent identities remain
unavailable. `Cache-Control: no-store` applies to every route outcome.

## Integration and activation

The new independently selected flag is
`AMASI_WHATSAPP_ORDER_DETAILS_ENABLED=1`. It defaults to zero. The existing stage
owner, key and key ID must already be valid; sender discovery and the old
stage flags do not have to be enabled. Existing consumers and their exact
schemas remain unchanged. The companion CSA flag is
`v2_order_details_enabled: true`, accepted only for its evidence-composition
profile. Neither source change enables a running service.

Release owner sequence: review and integrate both exact source revisions,
complete the normal governed Mezan source/release protocol, deploy the backend
with the selected flag, verify its signed source read, then include the CSA
reader in the accepted combined image/worker and explicitly select its flag.
Keep all existing native ownership, message freshness, privacy, budget, history,
coaching, catalog, no-wait and receipt rules. Failure means an honest unavailable
reply; it must not fall back to an older broader endpoint. Reverting the new
flags disables this feature without a database migration or key rotation.

## Fresh verification

Local details suite: 30 tests and 58 subtests passed. Details plus preserved
stage/auth/sender/catalog/mount suite: 120 tests and 186 subtests passed.
The original mount source fails the explicit-details registration regression;
the new source passes. `git diff --check` passed. The CSA acceptance harness
also exercised its real HMAC client through the real FastAPI route and live
reader with only the native/cache/provider boundaries replaced by synthetic
fixtures: six tests passed, including stale-cache status replacement, cache
miss, exact missing, timeout, HMAC replay and option privacy.

Commands use the existing dependency set in
`.github/workflows/whatsapp-order-stage-boundary.yml`; that workflow now includes
the new route/projection/live tests. No real customer fixture or provider call
was used. Hosted exact-source results are recorded on the PR separately.

## Remaining operational evidence

This is source preparation. Production configuration, source publication,
governed release identity, OVH activation, and real signed/handset verification
remain with the combined release owner. No live system, balance, payment,
credential, message, schedule or release lease changed in this task.
