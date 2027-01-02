# AMASI AI Management — advertising intelligence review

Task: delegated advertising intelligence work for [project #2563](https://github.com/AMASI-SA/AMASI-SA/issues/2563).

State: **REVIEW HANDOFF — 774 local native tests passed with zero skips; Draft PR #2679. CI still needs Main source/base reconciliation. Not a release candidate.**

- Repository: `AMASI-SA/AMASI-SA`.
- Branch: `codex/amasi-ads-intelligence-20261230`.
- Exact development base: `84ca1ddebde82cb04aa2b4f11d9303d18f052953`.
- A later read-only `ls-remote` observed production at `b3a5442b1bd5c7b1804ec22ac197799713f613d9`. These changes were not rebased/integrated onto it; that reconciliation belongs to the main conversation.
- Worktree: `C:/Users/amasi/.codex/worktrees/amasi-ads-intelligence-20261230/AMASI-SA`.
- Production changed by this task: **no**. No merge, release intent, lease, deployment, worker activation, provider call, campaign change or financial write was performed. On 2026-12-30 the user explicitly authorized committing/pushing this dedicated branch, opening a Draft PR, linking it to #2563 and preserving further in-scope milestones without another approval.
- Integration and publication belong to the main conversation. Preserve the user's unrelated original checkout.
- First remote source checkpoint: `d605486a530b6b86775ec1aef4236e9adee3cbcb`, [Draft PR #2679](https://github.com/AMASI-SA/AMASI-SA/pull/2679), [project handoff](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8230952027).

## Final integrated native verification

Tested source: **`aaace8f5f1ac0b0fddbbd7ecc508f83ba27784bc`**, Backend tree **`79ecd46e488da2aa08f282de7929246f2b2baf83`**. The coordinator's fresh 16-module run completed with **774 unique passed / 0 failed / 0 errors / 0 skipped**, exit **0**, in 213.61 seconds. Six existing deprecation warnings remain. Counts come from one run; earlier overlapping author/reviewer runs are not added.

The identity verifier independently matched all original 177 skipped identities exactly once in this final run, with no missing, duplicate, skipped or failed identity. Source was tracked-clean before and after execution. Input Git blobs and raw worktree hashes are recorded separately: this was a clean Windows checkout with normal Git text normalization, not a raw-LF clone claim. A separate independent scope review executed 155 cases on four exact Git-LF inputs from the same commit.

The final run includes the original 13 modules, the new 7-case cross-batch identity module and both native order-cost evidence/component modules. It covers exact native/FX combined spending and forecasts, account/provider isolation, unique attribution, missing proof, true zero controls, cost/VAT deductions once, and public MCP results which keep unproven product cost, profit and CPA null. The 101-order duplicate identity is rejected rather than counted twice. The exact command and environment versions are retained in `combined/source-receipt.json` inside the evidence ZIP.

Remote evidence: [NATIVE-VERIFICATION.zip](NATIVE-VERIFICATION.zip), **93,761 bytes**, SHA256 **`f433193bb276e3b5b4bb6034b886bfa4c132fc98b6411a5fdf9b1f7406031f0a`**. All 27 members pass CRC and declared SHA256 checks. The archive contains original JUnit, identity inventories/verdicts, run audit, source bindings, retained RED/first-failure evidence, independent scope proof, original/current CI diagnoses and Mongo cleanup receipt. Final combined JUnit SHA256: **`6e6f716cd5b076d928f74be5e8f6966d0ec35f182ca5353c890f1f48ce71c357`**.

The owned Mongo replica was closed after testing: one final database inventory contained only `admin/config/local`, with zero leftover fixture databases and zero extra drops. Native shutdown completed normally; owned PID/listener are gone and the unrelated server was left untouched. The task data directory remains outside the repository for audit; no service or background worker was installed.

## CI and Main integration boundary

The first scope failure is repaired by the explicit fifteen-path branch/repository/base/event profile. The current source's scope guard succeeded. At the latest source snapshot, 22 checks succeeded, 4 were conditionally skipped, 1 was neutral and 4 were still running. The `native-contracts` job was still running at that snapshot; no result is transferred from the earlier source's successful job.

Two checks remain failed because the production base advanced after this branch's reviewed development base:

- Frontend readiness stops before building: the current PR base `b3a5442b1bd5c7b1804ec22ac197799713f613d9` is not an ancestor of this branch; inherited intent/source validation refuses the advertising source delta. Do not waive the identity gate or create a release intent in this task.
- Operational Balance Backend stops before collection: the newer workflow selects `test_historical_shipping_preview_read_boundary.py`, which exists on the newer production source but not this older checkout. Do not delete or skip that selection to manufacture a pass.

The preserved initial- and current-source job diagnoses are in the ZIP; current causes were checked directly against original `aaace8f5` job logs and Git ancestry/file records. Actual current-source job links: [Frontend](https://github.com/AMASI-SA/AMASI-SA/actions/runs/52816788012/job/163492134923), [Operational Backend](https://github.com/AMASI-SA/AMASI-SA/actions/runs/52816787987/job/163492135869), [scope guard](https://github.com/AMASI-SA/AMASI-SA/actions/runs/52816788114/job/163492135389). Main must reconcile the reviewed source, its current production lineage and matching workflow inputs, then obtain fresh CI on that resulting source. This task does not merge Main, rewrite release identities or claim all CI is green.

## Native Mongo follow-up (2026-12-30)

The exact **177 previously skipped identities now passed with zero failures, errors or skips** on a detached, tracked-clean checkout of source `d605486a530b6b86775ec1aef4236e9adee3cbcb`. The identity verifier found exactly 177 unique original identities, with no missing or duplicate case. Original JUnit: SHA256 `8ae5ba924822dd9902968fdd5de4b51b44f79afd0e8cbcea1b70232c627ad0c5`.

The owned disposable MongoDB 8.0.12 single-member replica set uses a separate task directory and loopback listener, cache 0.25 GiB and oplog 64 MiB. No existing server or real data was used. The test-run audit allowed only the owned Mongo port and stdlib loopback IPC, blocked environment-file loading and external network/subprocess attempts, recorded zero denied attempts, and confirmed the test source remained tracked-clean. Test runner/fixture versions remain the local versions declared below; this is distinct from Linux CI.

A separate follow-up found canonical order IDs could repeat under different source order numbers across batches of 100. A bounded request-wide identity set now rejects this with the existing 409 conflict contract before duplicate costs/revenue can reach aggregates. Five source tests plus two native public MCP tests passed; the 101-order positive control preserves distinct saved text IDs and leaves unproven product cost, profit and CPA null. The first native assertion used a nested error shape instead of the existing MCP string error contract; that test-only correction and the first failure are retained. No public response shape was changed.

The original branch CI scope guard refused the first checkpoint because this dedicated branch had no approved profile. A separate exact branch/repository/base/event profile is being added with a complete-PR literal path list, preserving legacy/task grants and all original suites. Negative cases deny adjacent writers, authority, release and unapproved sibling paths. No broad directory grant or gate waiver is used. The final evidence ZIP is a single explicitly named data-only scope entry.

All source and verification milestones are saved under the existing authorization. The fresh combined-source result and cleanup are recorded above. Local native acceptance does not grant Main integration or publication authority and does not prove real-provider or production behavior.

## Review existing work first

Reviewed the current project record and production source, existing R2 attribution and R4 hourly proof, `11f3cc9837701449a90cc52da89af252062fed53`, and the inert 25-file next-stage patch recorded at `529a246bf0f885ec66d243d3321800a9ecb70eae`.

Existing order deduplication, inventory/scale gates, native Google exposure limits, and recommendation/causal-memory engines were reused. The separate Snapchat catalogue capacity, Meta synchronization, Google management, and financial/inventory follow-ups were not replayed or integrated. This patch does not replace their review.

## Prepared changes and acceptance evidence

| Requirement | Changed behavior | Evidence and limit |
| --- | --- | --- |
| Accurate combined Snapchat, Meta, TikTok and Google spend | Preserve exact native/FX amounts through account, platform and combined aggregation. Round each requested result only for display. Cap alerts and closed-hour forecasts use the exact amounts. | 14 precision cases: all four providers, identical external IDs across providers, two Meta accounts, saved FX, missing hours, explicit zero, cap boundaries and JSON compatibility. Eight corrected regression cases failed on the old aggregation before the fix. |
| Do not attribute the same spend/order to arbitrary parents | TikTok catalogue duplicates and missing/conflicting campaign or group parents invalidate certified spend/profit/scale. Keep each native amount once as known evidence. Apply campaign/group/ad filters to resolved identities. | 35 focused cases plus existing order-deduplication and profitability cases. Independent review also exercised native identity normalization and combined filters. |
| Explain hourly/daily/headline scope | Snapchat campaign workspace exposes the native scope of totals, daily and hourly series. Filtered campaign totals and account-wide series explicitly differ. Missing provenance remains unverified. | 13 public-reader seam cases and native chart/source regression tests. Numeric payloads are preserved. This does not create campaign-specific hourly facts or prove simultaneous snapshots/equal totals. |
| Evaluate recommendations using proven costs | Existing Snapchat outcome evaluator requires literal `cost_complete is True` for campaign/account/store in baseline and post windows. Missing/malformed proof remains inconclusive, retryable and absent from final learning judgments. | 42 new cases plus 17 existing cases; independent 59-case run. This proves product-cost completeness only, not final net profit after shipping/payment/shared expenses. |
| Keep profit/inventory requirements conservative | Existing attribution, actual-profit, verified physical stock and shared-budget scale gates remain in place. | Existing decision/inventory/exposure and native cost suites passed in the final combined run. Real-provider/production behavior remains unverified. |

Rounded displayed account/platform amounts can differ from a combined displayed total by a minor currency unit. They are presentation values; raw native/FX evidence is summed before rounding. No configured parent/child or shared lifetime limits are added to observed spend.

## Initial local verification (before native Mongo follow-up)

The final integrated run from the worktree's `backend` directory completed with exit **0**: **400 passed, 177 skipped, zero failures/errors**, and three existing deprecation warnings. Counts are from one run and are not the sum of overlapping author/reviewer runs. The 177 cases require a disposable native Mongo fixture not configured in this local run; none is claimed as passed.

```powershell
$env:PYTHONPATH='.'
& 'C:/Users/amasi/.codex/venvs/amasi-native-numpy246-20261227/Scripts/python.exe' -m pytest --noconftest -q `
  tests/test_mezan_mcp_ads_decision_marketing.py `
  tests/test_mezan_mcp_ads_identity_integrity.py `
  tests/test_mezan_mcp_ads_shared_precision.py `
  tests/test_mezan_mcp_snapchat_reporting_scope.py `
  tests/test_snapchat_decision_outcomes_v1.py `
  tests/test_native_ads_hourly_evidence.py `
  tests/test_mezan_mcp_ads_platforms.py `
  tests/test_mezan_mcp_ads_decision.py `
  tests/test_mezan_mcp_ads_inventory.py `
  tests/test_snapchat_platform_source_integrity_v1.py `
  tests/test_snapchat_account_hourly_chart_v1.py `
  tests/test_mezan_ai_ads_exposure_evidence.py `
  tests/test_amasi_ai_scope_profile.py `
  --junitxml=C:/Users/amasi/.codex/reports/amasi-ads-intelligence-20261230/integrated-final.xml
```

`--noconftest` avoids the repository's environment-loading conftest. No dependencies were installed. The final workflow adds the four affected test modules to the existing AMASI contract job and exact outcome trigger paths; no gates or allowlists were weakened.

Local runtime is Python 3.13.15 / pytest 9.0.3 / pytest-asyncio 1.5.0 / FastAPI 0.110.1 / Pydantic 2.13.4 / Motor 3.7.1 / PyMongo 4.20.3 / httpx 0.28.1. This is an existing test environment, not the workflow's Python 3.12 locked dependency installation. Exact-head CI and the newly authorized isolated native Mongo run have not completed at this checkpoint.

Three specialist agents implemented separate surfaces, then reviewed each other's changes. Independent checks reported no blocking finding in TikTok identity, exact aggregation, Snapchat scope or outcome completeness. The coordinator inspected the combined diff and executed the integrated run above.

Evidence directory: `C:/Users/amasi/.codex/reports/amasi-ads-intelligence-20261230/`. Additional author/reviewer identity/outcome XML files are in `C:/Users/amasi/.codex/outputs/`. Evidence hashes and patch files are preserved outside temporary directories in `C:/Users/amasi/.codex/artifacts/amasi-ads-intelligence-20261230/`.

Earlier diagnostics are retained: default Python could not collect missing FastAPI/httpx; the first precision test version included an unobserved future period and was corrected before the eight-case RED proof; one combined invocation used a nonexistent test filename and ran no tests; native source tests initially used the wrong working directory. These are environment/harness qualifications, not green product results. The corrected final run above uses the unchanged intended assertions and correct native working directory.

## Remaining work and exact next safe action

1. Review Draft #2679 and verify the evidence ZIP against the SHA above. The dedicated source and evidence checkpoints are authorized; no further GitHub-save approval is needed within this scope.
2. The main conversation should reconcile these bounded changes with fresh production, its current financial source and queued 25-file/CI preparation, preserve every unrelated source/release-intent record, and run fresh native Mongo and exact-head CI after that integration. The current CI source/base failures must be resolved there, not waived here.
3. Do not infer native/live acceptance from this local source run. No new intent A/B, lease, publication or business action is authorized here.
4. Aligned actual financial outcome scoring for Meta/TikTok/Google was not established as complete by this task. Their existing saved recommendations and observations remain distinct from causal profit proof. Final profit remains unknown with missing historical costs, attribution, expense or stock evidence.

No original source history, historical evaluations, flags, authorization paths or release guard was rewritten. This status is additive task documentation; the main conversation's canonical project status remains its responsibility.
