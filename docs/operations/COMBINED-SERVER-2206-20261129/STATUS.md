# Unified server release #2206 — repair checkpoint

## Scope and immutable intake

- Owner-authorized scope: repair and review the combined payment-fee, TikTok reporting and employee statement-access release; reconcile 2026-11-23 through 2026-11-29 in Asia/Riyadh read-only; create matching V5 intent B, protected merge and one publication only after acceptance.
- Repository: `AMASI-SA/AMASI-SA`.
- Task branch / PR: `release/combined-fees-tiktok-permissions-20261129` / #2206.
- Intake A: `4ee5adc41a63c3ee9abd3e3d6a951c65b96647f3`.
- Last verified protected branch J: `12ef59c513eab74c0efdb2aafb6a456171ad392b`.
- This is a WIP source checkpoint, not intent B or deployment approval. The exact checkpoint SHA is recorded in PR #2206. Canonical issue #1006 is saturated; the task record and PR retain the continuation record.

## Verified initial failure and scoped repair

The two dashboard/card source-contract failures share the same executive reducer change. Preserve the original reference SHA and `f5cee5a805a89be37057afd1f573b62b7500c884e73f1fa11123dfbcfe1302e3` digest. The new normalizer removes only the exact reviewed incomplete-TikTok masking edits before checking that original pin; current synchronous/cooperative reducer AST equality remains required. Independent behavior and mutation tests distinguish verified zero, partial spend and unavailable portfolio spend.

The current-A historical run contains 39 financial failures and four denial responses, rather than a complete 164-request runtime replay. The independent extension derives from the immutable `05b159dc4183f14adc7c370bfbd8014d8858e6b8` fixture and historical JSON only; it never imports a current calculator or consumes a candidate result as an oracle. The frozen reference and approved read baseline remain unchanged.

| Synthetic cases | Count | Explained effect |
| --- | ---: | --- |
| Connected TikTok accounts without sufficient native-currency/source proof | 22 | Full spend and final profit remain unknown; retained order fees and proved Meta commission remain visible. |
| Known manual Google spend with unproved bank allocation | 10 | Bank commission becomes unknown; known spend, payment fees and profit remain numeric. |
| Other-owner and catalog-mutation metadata | 7 | Additional completeness/review fields; no financial value change. |

Only three historical total-fee values change numerically: 4.88→3.16, 6.26→4.54 and 2.58→0.86. Each removes two unproved synthetic TikTok commissions of 0.86. The original known order-fee subtotal is unchanged in all 39 cases. These values are synthetic fixture amounts, not merchant data.

The additional eleven statement reads are exactly one empty owner-scoped header lookup each, with exact filter, projection, database, limit=1 and singleBatch=true. Unexpected commands, absent instrumentation, duplicate reads or returned financial-state documents fail. There is no general read-count tolerance or full-state allowance.

Employee dialog regressions cover all five provider choices and reopening saved Emkan/PayPal selections, preserving revision/session checks and preventing repeated saves.

## Validation at this checkpoint

- Executive contract review: 16 passed; original source pin retained.
- Independent expectation/read suites: 322 passed; independent reviewer additionally ran 174 and 151 focused cases successfully.
- All 164 immutable expectations derive successfully; all 43 retained current-A runtime JSON records match exactly. This is not a substitute for fresh complete MongoDB runtime evidence.
- Integrated local command over permission, historical fee/read, source, native proof, binding summary and effective-date suites: 237 passed / 48 subtests (Python 3.12). Some additional source-proof/summary hardening remains separate WIP in the working checkout and is not claimed as complete here.
- Full runtime adoption requires the unchanged CI Python 3.11 / MongoDB 8.0.12 run and all 164 runtime records with exact read evidence, no skips or failures.
- Frontend permission Jest execution and current-source CI are pending. No B artifact has been accepted.

## Live operations and remaining gates

- A fresh Emergent read found another owner's active lease: actor `codex-SALLA-STATEMENT-PROOF-2208-20261129-12ef59`, deployment J, source `a5b17adf26b57f099d864f13a9dfa700de382f9b`, runtime `rg5-6ef2ae1b4843ff70a6114da9969fc0292ce3f37181215e31c0bdf54d7e6257a5`.
- The #2208 owner separately recorded one publish request at 2026-11-29 17:54 UTC. The unified coordinator has not clicked publish, altered `/app`, prepared, cleared or reused that lease. Do not repeat that pending request.
- Actual Production Mongo connection was established through the management form without exposing connection values. The week reconciliation is still pending; connection success does not establish financial acceptance.
- No merchant/customer/statement contents or actual amounts belong in this repository, its issue comments or CI artifacts.
- No production or financial writes have been performed by this task. A separate owner's pending publication is not acceptance of #2206.

## Next safe actions

1. Complete review of narrowly identified native-proof precision and TikTok summary cost-coverage issues; verify intended account-selection membership against its saved contract.
2. Run fresh CI on the new source; resolve concrete failures while preserving immutable oracles, bounded reads and #2208 source changes.
3. Complete private, read-only weekly order/payment-leg/policy/statement/advertising reconciliation and compare the candidate result for the same Riyadh interval.
4. Re-read remote candidate and protected HEAD, and the actual Emergent guard. Do not change `/app` until the existing lease owner closes its lease.
5. Only after acceptance, obtain the governed artifact for the final A and create B changing `release/release-intent-v5.json` alone. Verify B CI and use the protected normal merge, preserving A/B ancestry.
6. Rehearse the merged exact source, prepare/prepublish under this task's own lease, publish once, require new explicit success, official `verified=true`, `checks=3` and subsequent `active=false`.
