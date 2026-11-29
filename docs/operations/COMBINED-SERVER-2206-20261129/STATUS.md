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

## Source-hardening checkpoint after 35ae7a4

The tests-only repair is remotely recoverable at `35ae7a453e7cd00a084bc4a4fd34b7d48e498f87`, tree `ea68b033d36b0e6546a6670075cae8484f9c4e50`. Its historical CI run `46293412701` / job `141441888377` succeeded: reference40, approved-read-baseline40, runtime40 and regression535 tests, with48 subtests and zero XML failures/errors/skips. Independent artifact replay verified identical164-key sets, all164 JSON strings and all164 read contracts. Actual44 empty statement-header reads equal11 cases ×4 budgets. Artifact15322948645 ZIP SHA256 `94903a2994993cbfafa6bcb1139ca71e2bd389a8010c15580d2f8153315cf3e8`; recorded Python3.11.18/Mongo8.0.12. This evidence belongs to35ae7a4; the following source changes require fresh CI.

Completed source fixes:

- TikTok observations require their exact canonical v1 proof, including advertiser/day/native currency/amount/timezone/observation/source flags and fingerprint. The validator binds the producer's documented decimal-to-float storage conversion exactly; it uses no epsilon, rejects one-step changed floats and positive underflow-to-zero, and preserves explicit zero/current-day observations. Existing intended-valid fixtures now use real canonical proofs; malformed fixtures remain negative.
- Native summary binding reads use a301st-row overflow sentinel. Funding evidence is scoped to the same authorized advertisers, including older integration identities after reconnect; canonical conflicts survive projection and cannot be hidden by another valid binding. No posting or catalog policy is changed.
- Summary valuation retains the explicit completeness of both bounded configuration reads. Truncation withholds all uncertified SAR values; a local FX/binding failure preserves another advertiser's verified positive or zero subtotal while the final total stays unknown. Unknown bank commission alone leaves known ad spend visible. The internal read-authority flag does not leak into the existing canonical dashboard response.
- Explicit CI test lists include the new proof mutation/producer-roundtrip and binding/valuation regression suites; the native test workflow installs its synthetic Mongo mock dependency. No test-only database version, oracle, baseline, read bound or runtime skip gate was relaxed.

Final local focused source review command (Python3.12, no production connection) returned208 passed/48 subtests across executive source parity, source proof, binding/valuation summary, multi-advertiser, native-spend and ad-cost suites. Earlier independently executed broader TikTok selection/sync/date/FX cohorts also passed. Governed Node22.23.2/Yarn1.22.22 permission Jest run returned26/26 across both dialog and service suites, including the saved-selection reopening regressions. `git diff --check` passed.

TikTok membership was traced through the inherited #2165/#2194 acceptance: all owner-authorized connected API advertisers are included automatically. The Operational Balances catalog subset is explicitly display-only; this repair does not silently reinterpret it or add a nonexistent TikTok `mezan_selected=True` requirement.

The separate #2208 owner recorded explicit newer platform success for its existing publish. This is not publication of #2206. Actual lease closure and current runtime must be reread before any shared workspace operation. Private weekly financial acceptance, final-source CI, final matching intent B, protected merge, publication and official verification remain pending. No real merchant values or identity records are included in this checkpoint.

## Cross-surface fixture completion after 65d40fc6

- Source checkpoint `65d40fc65d827903399a248b3591834b4459197d`, tree `06c3bd983a0d2c9e71575082e62fec27bc9b5ccc`, passed fresh historical CI `46294784347` / job `141446175806`. Independent replay again verified all164 exact JSON/read contracts,44 bounded empty header reads, zero failures/errors/skips. All164 response JSONs also match35ae7a4 exactly. Artifact15323512545 ZIP SHA256 `0af754467b36364ff090328d693699ea5c486d9558a8459f68283ab47f27e13f`.
- Four-platform, native TikTok and the other completed source gates passed. Card cadence run46294784558/job141446176861 instead exposed two Google cross-surface fixtures still using a skeletal TikTok proof:309 passed/2 failed. Reproduced locally before repair.
- Only the intended-valid TikTok fixture in `backend/tests/test_google_dashboard_spend.py` now uses the existing canonical proof builder and matching observation/source fields. All111 assertions are AST-identical, including28660.53 total, coverage and sync/cooperative equality. Production source is unchanged by this fixture completion. Google+proof suites124 passed; diff-check0. Fresh final-source CI is required rather than reusing65d readiness.
- A new actual read of the shared guard reported `active=false`. Public health confirms the separate #2208 runtime; this task still has not prepared or published. A temporary source comparison checkout was created outside `/app`; production source and financial records remain untouched. Private read-only weekly acceptance remains outstanding.

## Production advancement after 436c09ca

- Source436c09ca passed the exact cards gate46295866601 and historical gate46295866779/job141449580108, including all164 JSON/read records and zero skips. At the last poll33 workflows succeeded, one was still running and one was conditionally skipped. Readiness artifact15323802524 was validated against436c09ca/J12ef59c5 but was never installed as B. It is now superseded for release acceptance.
- A fresh remote comparison found Production advanced normally to `2bd47afe3811f510fdcaac2901482e491bf0b7b4` through PR2214. Its7 changed paths are disjoint from this candidate's69; the new WhatsApp metadata-audit source, startup/shutdown hooks, tests, workflow, task records and existing reviewed intent are all preserved exactly.
- Prior candidate history remains recoverable at `archive/combined-2206-before-prod-2bd47-20261129`, exact436c09ca8618bbb906a614bb3ff234a881436da1. No intent B had been committed. A normal two-parent merge was inspected but rejected because full-history V5 validation would count its inherited intent transition in J..A. The rebuilt source is instead a normal linear child of newJ with the exact conflict-free merge-tree source plus this continuity note; the candidate ref replacement is protected by an expected436c09ca lease. The protected Production ref is not changed.
- The new A must pass fresh CI and private weekly reconciliation, then receive only its own fresh matching V5 artifact. The old436c readiness runtime must not be deployed.
- PR2214's separate operator had already advanced `/app` and was still responsible for its own rehearsal/publication/verification at the latest coordination read. The unified task must wait for that operator's completion and a fresh actual inactive guard before any shared `/app` or protected-release action. Do not clear or reuse another task's lease.
- Private reconciliation tooling remains outside the repository, accepts Mongo credentials only through non-echoing terminal input, and denies database writes. Merchant evidence and monetary amounts remain outside GitHub. Financial acceptance, final B/merge and this task's single publish/verify remain pending.

## Production advancement after 93aeb378

- Source `93aeb3787464c580bc62b33616cb13bb99e7430d` above J2bd47 completed all34 workflows successfully; one conditional TikTok Creator workflow was intentionally skipped. Cards run46297514274 and historical run46297514803/job141454730248 passed. The historical gate retained all164 exact JSON/read-contract records, reference40, approved baseline40, runtime40 and regression535/48 subtests with no failures/errors/skips. Readiness run46297514648 produced artifact15324598585, archive SHA256 `79ea3cdfbbff53852f098782c8e582e3253b8a34b164e69f81276b0bd746441d`. It was not installed as B and is superseded for publication.
- Production then advanced normally through PR2216 to `e144d6d7276bb90c57024a0b6d12b6b92e1f8f6f`. PR2215 was closed without merging. New Production source b0874248289d766cc83be14090ae0b4aae8dc8ad adds statement-backed provider principal, owner approval, frozen claim/proof guards and associated consumers. Its40 changed paths overlap the unified candidate in seven files; four require explicit semantic conflict resolution rather than whole-file replacement.
- The previous candidate is retained remotely at `archive/combined-2206-before-prod-e144-20261129`, exact93aeb378. The next A is prepared in an isolated worktree above e144, retaining the current Production intent byte-for-byte and preserving both source changes. No B has been frozen or rewritten. A linear J-to-A transition avoids importing historic intent transitions; the protected Production ref is untouched by this task.
- A fresh actual Emergent guard read found `/app` at e144 and `active=true` under actor `codex-SALLA-STATEMENT-ORDER-REVIEW-20261129-2216`, source b087, runtime `rg5-76f4e7c2d74ab85dd7350e6974e526d1ffd1712cd017f23420e40f78f9812f83`. That owner must finish its same publication/official verification and close its lease. This task has not mutated shared source, borrowed or cleared the lease, prepared or published.
- Database Manager remains authenticated, but terminal clipboard access was denied before any actual Mongo query from this task. Private financial acceptance is still pending. Independently reviewed generic read-only helpers are retained on a clearly marked evidence-only branch that must never be merged or deployed; no merchant identifiers, amounts, records or credentials are stored there. The capture distinguishes failed reads from successful empty results. Capture success alone is not independent financial acceptance.
- Fresh exact-source CI, private week reconciliation, the matching new V5 artifact, intent-only B, protected normal merge, the single unified publish, live chart/permissions checks, official verified=true/checks=3 and subsequent active=false remain required.
- Integration review preserved both the new statement-principal/approval path and the unified native-wallet/actual-fee/effective-date path. The new Production statement basis and old candidate native split arithmetic retain their independently compared ASTs. Approved statement evidence takes precedence over the same native fee event; invalid frozen proof remains unavailable, with no tariff fallback. All disjoint source blobs from both sides are preserved, except the explicit continuity and test additions. Five registered synthetic cases cover precedence/no duplicate fee and missing or changed frozen authority; four assertions retain partial-coverage review diagnostics without weakening monetary expectations.
- The exact merged dashboard fee workflow selection passed417 tests in14.58s, and its separate account-FX command passed2 tests in1.76s. The independent focused review also passed328 tests, with overlapping coverage; do not add these counts together. The registered operational statement file passed62 tests. One separate real-Mongo integration test could not connect to the local dedicated27305 endpoint; current CI's replica-set gate remains required and no production connection or skipped acceptance is substituted. All four conflict resolutions and three automatic overlap merges received independent source review; this is not live financial or release acceptance.

## Exact e144 integration checkpoint and header-read scope

- The reviewed integration was pushed as `787781b8f43df38ff2c9c2e70c59273cd87061d9`, sole parent e144, tree `35ff9ec7f9dc055ec29a0aa535fd631902fe827f`. Cards run46301942233 and four-platform run46301942375 completed successfully. Readiness run46301942314 produced artifact15326336481 with archive SHA256 `51afc1fc06fd341332e62860be515cbf8661c37291993dd6a806aec52a3824b7`; local candidate validation independently re-derived its source manifests and passed. That intent was never installed as B and is superseded by the following test-contract source checkpoint.
- Historical run46301942353/job141468597457 completed reference and approved-baseline freezing, then failed27 runtime cases at the strict empty statement-header read assertion;13 cases passed. All79 captured runtime records had already passed exact financial JSON comparison before that assertion. The remaining85 requests and the final all164 gate were not completed and are not claimed as accepted.
- New Production e144 intentionally performs canonical actual-fee discovery across all captured pricing cohorts. Its empty header command has the same exact owner/id predicate, six-field projection, limit1, singleBatch and zero returned state documents. The former eleven-case admission list represented the older unresolved-Tamara-only lookup and was no longer the correct cohort scope. Independently deriving the fixed schedule from immutable05b159dc seeds gives156 exact empty headers in164 requests:152 bind fixture-owner,4 bind fixture-other; only the four empty-period and four permission-denied requests have no header. Mutations retain the first captured pricing order even when a later V2 cohort becomes empty.
- Only the test helper's fixed admission/owner mapping changes. No financial expectation function, original source digest, immutable reference, approved read baseline or general read tolerance changes. Exhaustive cohort tests and negative owner/predicate/provider/uploader/approval/revision/operator/projection/count/document cases preserve the strict boundary. The combined expectation and authority-read guard selection passed320 tests in two independent executions. All79 existing captured runtime records replayed successfully through the complete read+JSON assertion without altering the artifacts. Fresh source CI must still establish the full164 result and downstream gates.
- The isolated Emergent comparison checkout was verified clean on A787 and the reviewed private capture/oracle helpers were transferred by immutable object and hash. No terminal Mongo query has yet executed: secure credential entry remains blocked by browser clipboard access. The last actual shared guard remained owned and active under #2216. No B, protected merge, shared source mutation, prepare or publish has been performed by #2206.
