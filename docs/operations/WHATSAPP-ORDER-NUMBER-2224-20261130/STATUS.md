# WhatsApp status by supplied order number — current-base reconciliation

30 November 2026. This is the fresh source A2 checkpoint above accepted
Production `c0e96b54fcbf1caba4d8cfea613d944a4588a40c`; it is not a deployment.

## Current authority and scope

Task [#2224](https://github.com/AMASI-SA/AMASI-SA/issues/2224) is the backend
counterpart of CSA task #154 / merged PR #173. The owner explicitly changed the
rule: a valid supplied order number returns its status regardless of whether
the WhatsApp sender is the buyer. This supersedes the earlier buyer-match
condition for minimal status only. The customer is not asked for identity or OTP.

Lookup priority remains current typed/caption/private-OCR reference, then a
previous reference in the same conversation, then sender-bound discovery from
the last 15 days when no reference exists. Sender discovery and private order
details/actions do not acquire the new by-number permission.

Standing merge/deploy authorization remains valid for this repair. The earlier
instruction not to repeat Mezan work refers to the completed #2223 publication,
official verification, lease closure and WhatsApp connection activation. It
does not introduce a new owner-approval hold for the newly required by-number
contract. The normal source, release, coordination and actual guard gates still
apply. [Current continuation](https://github.com/AMASI-SA/AMASI-SA/issues/2224#issuecomment-7278051996).

The owner reported that the handset test used another customer's order. The
metadata-only native probe classified the trusted numeric source as
`other_international_digit_shape`, with all three pinned provider-source
checks true. The latest message at probe time was outgoing and old; those
current checks are not a reconstruction of the earlier failure. No phone or
other customer identifier is copied into this task.

## Current source and preserved upstream work

- Protected base: `c0e96b54fcbf1caba4d8cfea613d944a4588a40c`, tree
  `e0e5d7648ecc5a296856ddccd41c48336a4718a4`.
- Task branch: `codex/whatsapp-order-number-stage-154-reconcile-20261130`.
- Old source A `7a7299ea94ba9d4a15dd69e532d3a9b34f610476`, old intent B
  `d14eee954b44706690f80947f5c9309fe5cca1f3` and PR #2225 remain immutable
  historical evidence. Their reviewed builds and CI are not fresh A2 acceptance.
- The old nine-file source delta has no changed-path intersection with the
  upstream advancement. All seven workflow/runtime/test files are carried
  byte-for-byte from old A. Only the two task status files are refreshed.
- Preserve every upstream balances/paged-reader file and the current base's
  exact `release/release-intent-v5.json`. Both #2226 rollout phases are recorded
  complete with official verification and closed own lease in
  [the balances completion](https://github.com/AMASI-SA/AMASI-SA/issues/2220#issuecomment-7269514257).
  Do not repeat either phase. Preserve the current paged-writer mode, including
  `OPERATIONAL_STATE_PAGES_WRITE_ENABLED=true`; this source preparation changes
  no runtime flag or configuration.

## Unchanged implementation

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
the release protocol and current-base intent are unchanged. The old frozen B
must not be merged, rebased, edited or reused on this new base.

## Current combined CSA counterpart

The installation candidate is the accepted combined source
`c71bb9154161cf44c91ad27695273b7b16afef5d`, tree
`3ac789cb19a15311815b1b950f008ff3082dfdd6`, from merged CSA PR #172. Its merge
`2d413be18bac297b2a1ed2c9fd4bd862bb420cb1` preserves PR #173's order repair and
the catalog work. Do not install the older standalone #173 bundle over it.
Independent CSA review verified the original successful CI logs and artifact
metadata for `15348397725`, including recorded receipt SHA256
`2cc75fd28096e62e3c9b830a2db46cd89d646a9645a5d3e0fc91dd5b8b2c7e65`, and image
`sha256:c777a7286dbce5ce26d33d0625c0b0f452cf121dc74c4d15831ad4e774c76bb8`.
The archive bytes have not been downloaded or unpacked in this session because
of the connector's 512 MiB cap; no archive-byte verification is claimed here.
The 59 runtime files plus 5 bundle files, 64 total, are derived from the accepted
exporter source and upload log. Installation must use c71's own receipt-bound
updater, which changed under PR #172 acceptance, and its original bundle
verification gates. Do not substitute the older updater or describe it as
identical.
Preserve the existing disabled catalog flag; installing the combined source
does not authorize feature activation. This backend source checkpoint claims
no durable bundle publication, host installation or catalog activation.

## Verification checkpoint

On the new c0-based working source, the real FastAPI boundary suite passed
**76 tests and 111 subtests**, exit 0, using the existing isolated Python test
environment. It includes the new status route,
legacy owner checks, sender discovery, source freshness, service auth, replay,
rate limits, exact fields, no customer-property access, and mounting modes.
The boundary workflow now triggers on and executes the new modules/tests.

The unchanged acceptance harness from an isolated exact combined CSA c71
checkout passed **24 tests**, exit 0, against these real routers and its real
CSA client, using synthetic storage/native/media
fixtures. It covers a different/missing buyer, typed/photo/prior references,
current-number priority, a fresh changed status on exact `وين وصل؟`, and no
buyer-verified-ledger promotion. Sender discovery stays owner-bound and limited
to 15 days. Existing pytest-asyncio and Starlette dependency deprecation warnings
remain visible; neither suite failed or skipped a case. Fresh A2/B2 hosted
results must be recorded in the successor PR. Historical CI and these local
results are not new deployment or handset acceptance.

The boundary command is the existing workflow's nine-file pytest selection,
run with `PYTHONPATH=.:backend python -B -m pytest -q -p no:cacheprovider`.
The paired command, from the exact CSA c71 checkout, is
`python -B acceptance/mezan_order_contract.py --mezan-source <A2-checkout> -v`.

## Release boundary and next action

Next: independently review and publish immutable A2 on the new dedicated
branch. Obtain its original governed candidate, validate all source/base/tree,
manifest, proof and identity fields, and create B2 changing only
`release/release-intent-v5.json`. Require fresh exact-A2/B2 checks and both real
Host Node 20/24 clean-clone adapter rehearsals. Preserve A2/B2 ancestry and do not
reuse the old candidate or frozen hashes.

Coordinate the next shared window in Issue #2200 and freshly read actual guard,
Production ref and shared preservation state before any shared mutation.
Completed peer windows are not reused as an active claim. No indefinite
peer-acknowledgment barrier or repeated owner-approval requirement is added.
Only after the normal merge and current-host governed rehearsal may this repair
create its own lease and perform its already authorized publication, followed
by newer explicit platform success, original official three-round verification
and inactive own lease. These are future gates for this new release; completed
#2223 and #2226 operations are not rerun.

No source was merged or deployed, no lease/configuration/feature activation was
changed, and no real WhatsApp/model/customer/provider operation ran during this
A2 preparation. Production changed by this task: **no**. Completion still
requires the real by-number status response and exact same-conversation
`وين وصل؟` follow-up without another number request.
