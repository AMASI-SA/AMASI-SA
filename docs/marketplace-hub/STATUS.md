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
Checkpoint 2: `264b12a8e587bdb108d5d916c95996cf52aaa0ba`, pushed; 155 passed, exit 0.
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
After fixes the expanded core/storage suite passed 35 cases, exit 0.

## Final local acceptance — 30 December 2026

- **226 backend tests passed, zero failures/errors/skips**, including 9 real Mongo
  cases. Runtime test versions match the scoped requirement pins; Python 3.13 Windows.
  Command: collect `backend/tests/test_marketplace_hub*.py` with PowerShell
  `Get-ChildItem`, then `python -m pytest --noconftest <paths> -q
  -o asyncio_default_fixture_loop_scope=function --junitxml=<local-report>` with
  an explicit owned `MARKETPLACE_HUB_TEST_MONGOD` and REQUIRE_REAL_MONGO=1.
- Adapter cases: Amazon 37; Noon/Trendyol 83 (41 each plus one registry case).
  The common parameterized staging/HTTP/real-Mongo cases include **11 separately
  identified cases per channel** in the same run. Cross-channel, tenant and lifecycle
  cases are additional. Provider-specific results are synthetic, never live acceptance.
- Real MongoDB 8.0.12, own ephemeral loopback listener and disposable per-test
  `marketplace_hub_synthetic_<uuid>` databases. Eight separate Python processes per
  channel proved one persisted order/line/receipt. Cancellation races, restart reads,
  shared components, partial returns and protected sentinels passed. Fixture terminated
  only its owned process and dropped only its test databases.
- Test binary obtained from the official MongoDB Windows 8.0.12 archive over HTTPS,
  reading the mongod member with HTTP Range and ZIP CRC verification (not a claim
  of validating the entire 784,913,965-byte archive). Extracted executable SHA256:
  `bcedfd096af9c15f9c046aa83011f0d32b33d57c08a80426e87afc70a0abc67e`.
- **73 frontend tests / 9 suites passed**, zero skips, independently reviewed on
  `yarn install --frozen-lockfile --non-interactive` (exit 0). React/DOM 19.2.8,
  axios 1.23.0, react-scripts 5.0.1, Node 24.19.0 / Yarn 1.22.22. Includes 22 new
  page/real-route tests and 51 existing navigation/guard/operational-route regressions.
- Full local Vite 8.2.6 source compilation passed (7,891 modules, exit 0), using only
  the loopback review origin. Existing global CSS import/chunk-size/dynamic-import
  warnings remain; no unrelated CSS/dependency cleanup. This is not a release build.
- Browser inspected the actual compiled App and Arabic page against the local HTTP
  review fixture: Amazon partial shipment, Noon duplicate replay, Trendyol cancellation
  then old update, exact options/mappings and all three independent channel cards.
  Salla stayed uninspected; unknown live totals remained unknown. Synthetic auth/memory
  storage in this browser fixture does not prove production login or provider access.
- Independent root-contract review exposed/fixed status evidence, normalized account
  IDs, immutable option evidence, receipts for ignored events and platform warehouse
  separation. Independent HTTP review exposed/fixed return of the already shipped
  portion after cancellation of the remainder; cancellation quantities remain fixed.
- `compileall` for the new package/fixture and `git diff --check` passed.

CI workflow `.github/workflows/marketplace-hub.yml` runs the complete acceptance
with a disposable Mongo service, checks exactly 9 real cases and zero skips, and
checks the Arabic page plus source compilation on Linux. Remote exact-SHA outcome
will be reported in #2677/PR #2680; no remote success inferred from local results.

Coordination notices were posted to ERP #462, observatory #2673 and advertising
PR #2679. No shared project writer, balance, reservation or journal was modified.
All material source is checkpointed on the task branch; full checkpoint SHA and CI
links are recorded in #2677. #1006 remains blocked by GitHub's comment limit.

Next safe action: review the Draft PR and official capability gaps; seller-specific
native read qualification is a separate authorized phase. No intent-only release
commit, merge, lease, /app mutation, deployment, provider call or business write.
