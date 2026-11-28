# Assisted WhatsApp orders — continuation, 28 November 2026

Current production integration checkpoint:
[`ASSISTED-SALLA-PRODUCTION-20261128`](operations/ASSISTED-SALLA-PRODUCTION-20261128/STATUS.json).
The owner subsequently authorized tested merge/deployment. Production now uses
protocol **v5**; the intake branch and its earlier authorization below are
historical evidence, not a deployment instruction. The fresh integration
preserves the current production tree and adds explicit managed-page/merchant
bank-read boundaries. Source and runtime acceptance remain separate.

Status: TESTED locally; DRAFT / no operational activation.

Canonical work: [Mezan PR #2140](https://github.com/AMASI-SA/AMASI-SA/pull/2140)
and [CSA PR #104](https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/pull/104).
Owner's latest request authorizes implementation, normal commits/pushes and
synthetic verification. It does not authorize production merge/deployment,
real Salla orders, customer WhatsApp messages or payment/accounting writes.

## Intake evidence

The starting Mezan HEAD was `43ccf772672bae271304ed5f006b0fefbd5a3a4d`;
CSA HEAD was `03f72c412680cb09ac0a6bbab53dd245169a0c44`. Both remained draft.
Existing source already contained encrypted field/quote vaults with TTL
checks, signed preparation/confirmation/creation/checkout boundaries, one
Salla create intent, native checkout delivery ledgers, preliminary multiformat
bank evidence and a restricted staff review worklist/page. These were reused.
CSA #104 conflicted with newer main; CSA reconciliation preserves both
accepted conversation continuity and the private order/receipt hooks.

Mezan does not have `docs/STATUS.md`, `docs/TASKS.md` or `docs/HANDOVER.md`
at the starting source. The applicable persistent architecture and domain
acceptance documents were read; this checkpoint records this work explicitly.

## Implemented here

1. `options_action.py`, `order_options.py`, `/signed-order-options`:
   purpose-specific, default-OFF native reads using Mezan's own OAuth client.
   The private city is matched exactly to Salla country/city metadata; only
   public catalog/options/stock, eligible rate estimates, enabled payment
   enums, active bank IDs/names and opaque vault metadata are returned.
   No private buyer/recipient/address/location/engraving/IBAN is returned.
   Metadata pagination never follows supplied URLs, and one request has an
   18-second total deadline. All provider operations in this boundary are GET.
2. Signed private preparation now **requires** the options `vault_ref` and
   `vault_revision`. An intervening private address/city edit or stale source
   message refuses preparation before provider reads. The server accepts a
   nullable district ID and retains the privately collected district text in
   the address without inventing a provider ID.
3. Fixed both image-only bank evidence gates in quotation and creation.
   Validated image/file/text source-and-attachment pairs now use one shared
   validator; legacy verified image records remain compatible.
4. Bank reference recovery uses GET of the already-created Salla ID, with
   compare-and-swap repair of the same unpaid staff case. Unknown/review-status
   failures remain reconciliation cases; replays never re-create the order.
   Malformed optional amount/reference responses preserve the known Salla ID.
5. `/whatsapp-bank-review` now opens the authenticated original Chatwoot
   conversation using its stored account/inbox/conversation and a protected
   configured HTTPS origin. No raw receipt URL is proxied. The Mezan order
   link is returned only after matching the canonical Salla ID and reference.
   Old records without source account identity receive no guessed deep link.
6. The private shipping request suppresses only its HTTPX URL log records,
   using task-local context. This prevents postal-code query leakage while
   preserving ordinary/concurrent request logs and resetting on error/cancel.
7. Existing signed checkout reads now optionally report a verified online
   payment state (`pending`, `paid`, `partial`) after the exact canonical
   order identity, SAR total, payment method, paid amount and collection/status
   agree. Contradictory/missing evidence and bank transfers emit no such
   assertion. Paid/partial responses include no checkout link; this is a
   read-only conversation fact and never records or approves a payment.

The bank pipeline still creates `pending_payment`, then verifies the exact
active custom status **بإنتظار المراجعة**. A shared `under_review` slug or
**تم المراجعة** never qualifies. Receipt plausibility is not bank credit.
No new path confirms paid state, writes GL/Qoyod or enables fulfillment.

## Fresh local verification

- Python 3.13 task venv; no network/provider calls in tests:
  `PYTHONPATH=backend python -m pytest --noconftest backend/tests/test_salla_order_creation_*.py -q`
  — **658 passed** (including 18 payment-follow-up cases).
- Isolated actual canonical mapper:
  `PYTHONPATH=backend python backend/tests/run_assisted_salla_mapper_tests.py`
  — **24 passed**.
- Existing React/Jest runtime, actual worktree source:
  `WhatsAppBankReview.test.js` + `MezanV2NavigationShell.test.jsx`
  — **21 passed** (12 review-page and 9 navigation tests).
- `python -m compileall -q backend/salla_order_creation backend/server.py`
  and `git diff --check` — passed.

The bank integration tests execute staging → quote → independently persisted
customer proof → one unpaid creation → exact custom status → replay for image,
PDF, TXT and text. They also exercise ambiguous timeout, current status/paid
drift, no second POST and no available financial collections. The private-log
leak and file/text gate rejection were reproduced against previous behavior.
Options tests execute real encryption/readers with only storage/provider
boundaries replaced, including scope denial, source isolation, vault edit,
pagination/URL abuse and total timeout. These are synthetic source tests,
not live Salla/Chatwoot acceptance or a Mongo replica test.

Linux GitHub CI is required on the resulting pushed HEAD. The corresponding
PR checks supply exact commit/run evidence; older runs do not certify this
change. The synthetic workflow now includes every scoped test module, and
the existing navigation/build workflow explicitly includes the review page.

## Explicit remaining operational gates

- **Actual Mezan OAuth evidence remains unverified**, rather than presumed
  missing: this host had neither a connected browser nor the live backend
  environment/session. Owner-confirmed `orders.read_write` is accepted; do
  not ask to activate it again. Read the actual stored Mezan integration's
  `products.read`, `payments.read`, `shipping.read_write` (or read-equivalent)
  and, for exact geographical metadata, `metadata.read`. The latter is the
  documented scope for [countries](https://docs.salla.dev/api-5394228) and
  [cities](https://docs.salla.dev/cities/list). Capability output reports it
  separately. No default scopes or OAuth reauthorization were changed.
- Provision independently approved private receipt image/PDF processing,
  tenant-limited secrets, vault encryption/TTL indexes, current checkout host
  allowlist and Chatwoot staff origin/ACL. No real receipt is sent to a public
  model. A private inspector interface alone does not certify installed OCR.
- Verify Salla's actual bank-account selection field and real active bank
  beneficiary response in an explicitly authorized disposable staging order.
  Do not invent `store_bank_id`/`reference_id` payload fields from inconsistent
  examples. Staff must verify real bank credit separately.
- Run authorized staging creation/sync/link delivery and staff takeover/network
  acceptance. No real order/message or production flag was enabled here.
- **Production lineage requires a separate reviewed integration step.** At
  inspection, production was `6116371c13c1cad9e244b184966574980c34a5e8`,
  main `f28553315c0aea9855d46e1a2a5b53677338a241`, and feature/production
  merge-base `d6a6215058d37148d5541d51413b71fab0ca3d8a`. Production had
  4,893 commits absent from the feature, with 535 feature-side commits absent
  from production. Do not switch #2140's base and import this history blindly.
  Prepare a reviewed feature-only integration on the then-current production
  source after acceptance, with no force push/reset or overwritten work.
- The old Ads scope workflow failed independently at intake; newer main has
  an accepted guard-scope fix. Fresh CI must report its actual outcome.
  No advertising code/guard was bypassed or weakened in this continuation.

Keep both PRs draft until the relevant acceptance gates are satisfied.
Production publication requires the current canonical
[`PRODUCTION_RELEASE_PROTOCOL.md`](PRODUCTION_RELEASE_PROTOCOL.md): v5 source
A, intent-only B, governed reproducible build and clean-clone rehearsal before
any fresh operational lease. Shared `status`, `prepare`, fresh `prepublish`,
newer visible deployment success and exact three-probe verification remain
mandatory. No release lease was acquired by this continuation.
