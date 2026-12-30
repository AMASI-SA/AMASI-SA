# Marketplace Hub #2677 — phase 1, synthetic staging

Branch: `codex/marketplace-hub-2677`. Base: `b3a5442b1bd5c7b1804ec22ac197799713f613d9`.
Production changed: **no**. No merge, deployment, provider connection or business write is authorized.

## Acceptance and boundaries

First checkpoint establishes `mezan.marketplace.staging.v1`: full order snapshots,
Saudi currency, exact channel/seller/order/line identities, aware UTC event time,
cumulative shipped/cancelled/returned quantities, optional money and variant identity.
An immutable cancellation survives duplicate, stale and later active snapshots.
No operational module is imported. No accounting amount or stock quantity is inferred.

Root owns shared contracts, storage, routes, server registration, permissions and navigation.
Independent writers own Amazon adapter/tests/docs; Noon and Trendyol adapters/tests/docs;
Arabic page/tests. One Draft PR receives successive checkpoints.

## Related work

- ERP [#462](https://github.com/AMASI-SA/mezan-erp-core/issues/462): Mezan remains
  operational event owner; ERP valuation and original invoice writers remain independent.
  Staging emits no operational event, reservation, invoice, journal or ERP draft.
- Competitor observatory [#2673](https://github.com/AMASI-SA/AMASI-SA/issues/2673):
  separate namespace; no scraping or rank/movement inference in the marketplace importer.
- Advertising intelligence [#2679](https://github.com/AMASI-SA/AMASI-SA/pull/2679):
  no ad-account, spend, campaign or attribution changes in this phase.
- Active inventory and Qoyod work is preserved in the original checkout; all new
  work is in an isolated Git worktree. Shared integration edits stay narrow.

## Verification and next action

First checkpoint: run `python -m pytest --noconftest backend/tests/test_marketplace_hub_contract.py -q`.
Checkpoint 1: `6fe923534340a011a26fa8e98d3f47b520020fdb`, pushed; 2 passed, exit 0.
Draft PR: [#2680](https://github.com/AMASI-SA/AMASI-SA/pull/2680).
Issue #1006 rejected the continuation comment with GitHub 403 (2,500-comment limit).
The same full checkpoint is recorded in [#2677](https://github.com/AMASI-SA/AMASI-SA/issues/2677#issuecomment-8231274463).
The exact SHA, result and PR URL are recorded in #2677 and the #1006 continuation ledger.
Next: persist isolated snapshots with atomic compare-and-swap, register authenticated
staging APIs and Arabic page, integrate provider fixtures, and execute the common
acceptance matrix separately for all three channels.

Seller authorization, current Saudi account permissions and real-account read
compatibility remain unverified. Synthetic fixtures never establish connection health.

## Checkpoint 2 — integrated staging in progress

All three adapters and their sources are present. Amazon uses the current official
Orders 2026-01-01 response shape inside an explicitly synthetic wrapper. Noon and
Trendyol use honest offline schemas; native Saudi account responses remain unverified.
Provider fixtures and core-generated shipment/return scenarios are identified separately.
See the three provider documents for current versions, permissions and contradictions.

Staging persists accounts, exact variant/listing mappings, snapshots and accepted/ignored
event fingerprints in three new Mongo collections only. One CAS commits an order with its
event receipt, across workers; retries cannot duplicate lines or reopen cancellations.
The Arabic page and API expose live-disabled status and unknown live totals explicitly.
Only the root modified server registration, page grants, App and navigation.

Fresh integrated adapter/core run: 143 passed before independent review. Eight regression
cases failed for the expected reasons (status without quantity evidence, option identity,
padded account identity, ignored-event fingerprint, platform warehouse separation).
After fixes the expanded core/storage suite passed 35 cases, exit 0. Full matrix,
permission routes, actual Mongo races, frontend frozen install/build and final review next.
