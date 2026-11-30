# WhatsApp status by supplied order number — 30 November 2026

## Current authority and scope

Task [#2224](https://github.com/AMASI-SA/AMASI-SA/issues/2224) is the backend
counterpart of CSA task #154 / Draft PR #173. The owner explicitly changed the
rule: a valid supplied order number returns its status regardless of whether
the WhatsApp sender is the buyer. This supersedes the earlier buyer-match
condition for minimal status only. The customer is not asked for identity or OTP.

Lookup priority remains current typed/caption/private-OCR reference, then a
previous reference in the same conversation, then sender-bound discovery from
the last 15 days when no reference exists. Sender discovery and private order
details/actions do not acquire the new by-number permission.

The owner reported that the handset test used another customer's order. The
metadata-only native probe classified the trusted numeric source as
`other_international_digit_shape`, with all three pinned provider-source
checks true. The latest message at probe time was outgoing and old; those
current checks are not a reconstruction of the earlier failure. No phone or
other customer identifier is copied into this task.

## Source and implementation

- Protected base: `a067cdbc09dea7bc4d87e4446635d2e04df304da`.
- Task branch: `codex/whatsapp-order-number-stage-154-20261130`.
- Separate endpoint: `POST /api/internal/whatsapp/order-stage/by-number`.
- Request schema: `amasi_order_stage_by_number_request_v1` with an exact order
  reference, fixed account/inbox, current conversation/message and request time.
- Existing dedicated service HMAC binds method, exact path, body, timestamp,
  nonce and key ID. The request time equals the signed timestamp and is at most
  60 seconds old. Durable nonce reservation and the existing limiter remain.
- The server selects the merchant. No client-selected merchant, phone, proof,
  private field or arbitrary lookup/filter is accepted.
- The new projection does not access the customer property. It emits only
  the seven fixed fields under `amasi_order_stage_by_number_v1`, with canonical
  Arabic status text and false tracking/ETA/action capabilities. Handled
  responses have `Cache-Control: no-store`.
- Only an actual absent exact order returns 404. Unavailable/stale source or
  invalid projection returns 503; service authentication fails separately.
- The route mounts under the already existing one-way stage feature flag.
  Default-off, catalog-only and legacy-only modes do not expose it. Existing
  buyer-attested and sender-discovery routes retain their old contracts.

No Mezan customer login, broader owner/mobile API, fabricated buyer identity,
phone normalization, database migration, provider write or financial change is
used. New modules are covered by the complete v5 backend runtime manifest;
the release protocol and old intent are unchanged.

## Verification checkpoint

The real FastAPI boundary suite passed **76 tests and 111 subtests** using the
existing isolated Python test environment. It includes the new status route,
legacy owner checks, sender discovery, source freshness, service auth, replay,
rate limits, exact fields, no customer-property access, and mounting modes.
The boundary workflow now triggers on and executes the new modules/tests.

The paired CSA acceptance harness passed **24 tests** against these real
routers and the new real CSA client, using synthetic storage/native/media
fixtures. It covers a different/missing buyer, typed/photo/prior references,
current-number priority, a fresh changed status on exact `وين وصل؟`, and no
buyer-verified-ledger promotion. Sender discovery stays owner-bound and limited
to 15 days. Hosted exact-source results must be recorded in the PR; these local
results are not deployment or handset acceptance.

## Release boundary and next action

Mezan #2223 publication, its three-round official verification, lease closure
and native stage activation are completed work. They are not repeated here.
The new owner policy needs this new backend contract: none of the deployed
WhatsApp service endpoints already permits by-number status. Existing
merge/deploy authorization remains recorded, but the earlier instruction not
to republish Mezan must be reconciled with this new required backend release
before changing production.

Next: publish the reviewed source as a Draft, pin its immutable SHA in the
paired CSA CI, finish exact-source verification/review, then produce the normal
v5 source-A/intent-B candidate only through the existing release gates. Keep
CSA Draft until the corresponding backend deployment is concrete. The current
LightNode access remains the owner's existing Windows SSH agent; no secret is
requested or copied.

No source was merged or deployed, no lease/configuration/feature activation
was changed, and no real WhatsApp/model/customer/provider operation ran during
this checkpoint. Completion still requires the real by-number status response
and exact follow-up without another number request.
