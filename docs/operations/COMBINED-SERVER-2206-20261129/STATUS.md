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

## Evidence-only continuation: A7575 gates complete, private acceptance blocked

Checkpoint: 2026-11-29 21:23 UTC (2026-11-30 00:23 Asia/Riyadh). This evidence branch is never a deployment source. The candidate branch and its reviewed source are unchanged.

- Repository: AMASI-SA/AMASI-SA. PR2206 remains open, Draft and unmerged. Candidate `release/combined-fees-tiktok-permissions-20261129` is exactly `75753b753b24f1ef6acd1770b933df09a2a407ff`, tree `c6150a43986827a4a5d2452800d93a172ecbad46`; protected base J remains `0259a8174632e807fa41e4b7f576669f29629790`. Fresh connector and direct-ref reads agree.
- All35 exact-source workflows are terminal:34success,1 intentional TikTok Creator skip,0failure,0running. Last operational web46309209494/backend141491510603 completed successfully. Cards46309209836, four-platform46309209617, historical46309209645 and readiness46309209683 all succeeded.
- Current historical job141491510779 passed reference40/approved-baseline40/runtime40, regression681 plus48subtests, all164 financial JSON/read contracts and all156 exact empty-header read proofs. Four XML reports have zero failures/errors/skips. Immutable financial/history/executive pins and owner/projection/limit1/singleBatch/no-state-document read controls remain unchanged.
- Source compatibility remains verified:676 assisted tests plus23subtests,91 isolated mapper,27 bank staff-authentication tests, and70 tests across four frontend suites on governed Node22.23.2/Yarn1.22.22. These are synthetic/source checks, not private weekly acceptance.
- Readiness artifact15329188094 is the exact current-source artifact from46309209683. ZIP456665bytes, SHA256 `4d736abfb97fe4abc6688ff55566e26428321a8d34c1018d887ab30af3edb3ba`; its sole entry is release-intent-v5.json. Intent1592459bytes, SHA256 `be47972045a2030387896ffa817a35b5a732683ab4dd7a0cc848ba269ca32a34`. Both reviewer and root ran the unchanged official candidate loader successfully (exit0), matching A/J and complete Git-derived backend1458/control336 manifests. J-to-A contains no intent edit and retains J's exact intent bytes. Candidate runtime is `rg5-edc6049d5b740fcb4b2f09f901b8d11653286eb34a1e2a7cfdb6c3dcfacee25b`. This is not a frozen B or deployed runtime. Generated backend/release_identity.json is absent at source stage; import warning is not a failed candidate validation.
- The user explicitly authorized temporary copying of needed database documents inside the private project environment, followed by removal of unnecessary customer contact data. No full-document copy/export has yet completed. Prior financial UI slices were incomplete and ephemeral; they do not prove complete weekly counts, zero fees, candidate parity, or final net profit. No real record, amount, credential, customer identifier or connection string is included in this checkpoint.
- Current hard blocker: native screenshots show both the existing Mongo viewer and Emergent code-server tabs crashed with browser Error9. One reload of each remains blank/loading; supported browser calls fail before dispatch or with Emulation.setFocusEmulationEnabled timeout. The tabs remain in inventory and are preserved. Issue-report attempts themselves report that the affected page must remain open. No repeated reload loop, unrelated-tab closure, connection-secret extraction, financial mutation, or shared source update was performed.
- Capture design must preserve typed financial evidence and complete owner/date coverage. The existing diagnostic export is not lossless replay, and the draft independent oracle still cannot accept full net profit. In particular, generic customer_* redaction would wrongly remove financial customer_returns/customer_collections/customer_options and proof-linked customer collection IDs. Redact explicit unnecessary contact/credential leaves only; retain exact required financial/hash-covered envelopes privately, or mark their authority unsupported. Never manufacture snapshot/read completion, rehash redacted proof as original, or treat candidate cost totals as independent expected costs.
- Separate publication ownership: Issue2200 comment7262705444 (21:13:34UTC) records PR2218 publication `97330a03-1a3e-5175-8542-fe88cd9a0c65` reached the exact green label `Deployment finished`; official verification is pending and that owner's matching lease remains active. Its source d94d6a4/M0259 and intended runtime rg5-a938fc7776e0ac29e8bd234a4765a058828a42ed8729ddf9576de71cdec414a9 belong to that task. This supersedes the older actual inactive guard observation. Preserve the owner and do not repeat publication, clear/borrow its lease, or equate its success with PR2206 acceptance. PR2222 was still Draft/unmerged on latest read.
- Production changed by this task: no. PR2206 has created no B, protected merge, lease, prepare/prepublish or publication, and has not run terminal Mongo capture or posted private data.

Next safe actions: restore the existing authenticated Mongo/terminal surfaces; capture complete private typed financial inputs for 23–29 November2026 Asia/Riyadh and independently reconcile fees, ad spend, bank commission and net; rerun the candidate on the same evidence with mutation denial. Read actual current guard and current release-owner closure, then recheck both remote heads. Only after private acceptance may the still-matching final A artifact become an intent-only B; verify its single-file diff, all B gates and protected normal merge. Rehearse/prepare/prepublish under this task's own inactive-to-active guard transition, publish once, then require official verified=true/checks=3 followed by active=false and live TikTok/employee-permission opening. Do not use the older D39 comparison checkout or any superseded artifact.
