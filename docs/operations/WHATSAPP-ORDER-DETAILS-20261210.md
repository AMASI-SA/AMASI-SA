# WhatsApp order details — current Salla provider contract

## Owner scope and release ownership

On 10 December 2026 the owner requested the root fix for WhatsApp asking for an
order reference and then denying access to its contents. The owner subsequently
authorized merging and publishing Mezan, with the WhatsApp contribution prepared
for the other conversation's combined publisher.

The authorized operation reads customer-facing items, quantities, customization,
current stage, carrier and tracking for an exact customer-supplied order reference.
It does not establish buyer identity or permit sender discovery, contact/address
disclosure, model export, payment operations or order changes.

Production base J is `3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10` on
`hotfix/prod-snap-meta-final`. The corrected task branch is
`fix/whatsapp-order-details-light-20261210`, based on the original source
`ac21ba003209b1d091a5cda081d3ded94a7f01d1` with J's unchanged intent.
Mezan PR #2339 and its frozen intent-only B
`28d7a57b945f44b23ee18417244b65fbd503ee49` are superseded publication candidates:
they must not be merged or reused as the complete fix.

The paired WhatsApp contribution is CSA PR #272 on
`draft/v2-order-details-20261210`. Coordination remains CSA issue #271.
The existing combined WhatsApp publisher is not replaced. Its producer pin
must name the corrected governed source, as recorded in the new PR/CI evidence.

## Root cause and current provider reads

Salla's current order-details response is light by default and omits item and
shipment collections. The old expanded response ceased to be supported on
1 September 2026. The original candidate's single order GET and expanded
synthetic fixtures did not cover this boundary. A direct GET-only comparison
for the owner-supplied reference exposed this omission before merge/publication;
an empty projection did not prove that the order had no purchased products.

Official contracts:

- https://docs.salla.dev/5394147e0 — order header and light-response change.
- https://docs.salla.dev/order-items/list — dedicated order-item collection.
- https://docs.salla.dev/shipments/list — exact-order shipment collection.

The cached canonical order is only a provider-ID locator, with a 0.5-second
cache-read limit. The live reader verifies the provider ID and exact reference
using GET /orders/{id}. Cache absence uses one exact-reference query with a
unique complete result, followed by that verified header GET. A stale cached
provider ID returning 404 is resolved once by exact reference.

After verifying the header, the reader obtains:

- GET /orders/items?order_id=<verified ID>, including selected option values;
- GET /shipments?order_id=<verified ID>&per_page=30, concurrently with items.

The complete provider sequence has one four-second deadline; CSA allows six
seconds for its service request. Optional shipping has its own bounded timeout,
at most one second and half the remaining provider budget. Its task is cancelled
and drained when necessary. Shipping permission failure, timeout, malformed
identity or incomplete pagination cannot erase verified items or revive a stale
carrier/tracking value from the cached or embedded header.

Only a valid dedicated item list is accepted. The documented unpaginated item
response is supported; if pagination is present, it must prove completeness.
Shipment records must all match the verified provider ID and exact reference.
Collection IDs, pagination aliases, page counts and next-page indicators are
validated. Salla's observed empty pagination links array is accepted. Partial,
cross-order, duplicate or inconsistent collections are never presented as a
complete result. Cancelled/return shipments and conflicting active tracking
remain subject to the existing safe projection.

Every provider request uses the fixed Salla host and an existing encrypted
access token. There is no token refresh/persistence, provider write, redirect,
retry, fuzzy lookup or full-order scan. Responses are size-bounded and parsed
without duplicate JSON fields. No customer record is persisted by this reader.

## Signed application endpoint and response

POST /api/internal/whatsapp/order-details/by-number uses the existing scoped
stage HMAC over the exact body/path, a nonce claim, service rate limiting, a
fixed merchant and validated account/inbox/request fields. Request schema:
`amasi_order_details_by_number_request_v1`.

The backend validates the signed request's scope fields and timestamp; proof
that the event is the actual latest, fresh, bot-owned native message belongs
to CSA's existing before/after native checks. Historical message IDs must not
be wrapped in a new timestamp and described as fresh-native acceptance.

Response schema `amasi_order_details_by_number_v1` is unchanged. It includes
the exact reference, fixed stage/description, actual source-check timestamp,
bounded items/options, explicit completeness, carrier/tracking and
`order_changes_allowed=false`. Contact/address objects, staff notes, raw
records, tracking URLs, credentials, invented ETAs and monetary defaults are
excluded. Contact/note-labelled or identifiable contact/URL option values are
omitted with an explicit incomplete marker. Legitimate customization is rendered
locally by CSA and is not sent to a model.

Only a successful empty exact-reference provider query proves
404 {"detail":"order_not_found"}. Cache absence, provider/auth failures, missing
routes, ambiguous identities and item-source failures remain unavailable.
Cache-Control: no-store applies to every route outcome.

## Integration and activation

Mezan uses the independent, default-off
`AMASI_WHATSAPP_ORDER_DETAILS_ENABLED=1` flag and the already configured stage
owner, key ID and key. Sender discovery and legacy stage flags need not be
enabled. No credential rotation or database migration is needed.

CSA uses `v2_order_details_enabled: true` in its evidence-composition profile.
The combined publisher must add this delta to the complete existing config,
preserving native ownership, freshness, privacy, budget, history, catalog,
coaching, no-wait and uncertain-send behavior. It must produce a fresh combined
profile digest, image/worker receipt and acceptance, without reusing an older
#267 publication receipt. Failure must give an honest unavailable response and
must not fall back to an older broader endpoint.

Release sequence: publish the corrected Mezan source through Release Guard v5,
verify the exact production identity, enable and verify the details handler,
then let the combined WhatsApp publisher integrate the pinned producer/consumer
pair and run fresh native/provider acceptance. Reverting the new feature flags
disables the feature.

## Verification evidence

The corrected local ten-file WhatsApp boundary suite passed 132 tests and
243 subtests. The existing sender-index/preflight unittest suites passed 20
tests. A second reviewer ran the same suites and verified 123 untouched
dependency/test files against exact source-A Git blobs. Local Python was
3.12.16; the official Python 3.11 / MongoDB workflow remains the hosted gate.

The updated real CSA signer -> FastAPI/auth -> live reader -> projection
acceptance harness passed nine tests. Its synthetic provider now uses the
current light header and dedicated item/shipment responses. Added cases reject
unavailable/partial item sources while preserving items when shipping is
unavailable. The original exact live-reader blob fails the new light-header
regression; the corrected reader passes it. These are synthetic contract tests,
not a substitute for the final fresh native-event acceptance.

The earlier 120-test/186-subtest backend run and six paired tests belong to
the superseded expanded-fixture candidate. Earlier CSA runtime/combined-peer
suite counts remain historical; they are not relabelled as fresh results for
this provider follow-up.

## Operational evidence and continuation

Source preparation and passing CI do not prove publication or activation.
Record the corrected source SHA, intent-only deployment SHA, actual merge SHA,
runtime release ID, guarded publish result and production probes in the PR
and CSA issue #271. Repository issue #1006 has reached its comment limit; the
task PR and #271 are the available durable continuation records.

An unsigned empty-body production probe should return the handler's exact
401 service_unauthorized with no-store, proving mount/auth rejection only.
A signed empty-body probe may verify configured HMAC/nonce/rate behavior by
returning 422 invalid_order_reference without inventing customer scope.
A genuine signed order-data acceptance must use the real CSA reader and a fresh
native event on OVH. A direct provider-reader diagnostic is separate evidence
and must not be reported as that native acceptance.

No customer data, secret values, raw provider responses or live credentials
may be recorded in commits, CI artifacts, PR comments or the release ledger.
