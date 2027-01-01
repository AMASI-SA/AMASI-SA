# Acceptance matrix

Statuses below describe source/test evidence, not deployment or corrected live
balances. Test counts from overlapping suites must not be added together.

| Requirement | Implementation and test seam | Current acceptance |
| --- | --- | --- |
| Reserve at pending review | Canonical source and durable entry/intent commit together; coalesced status updates and matching late versioned receipts retain eligibility while using latest lines; strict raw identity/quantity checks; pipeline and transition tests | Native path tested on real Mongo; initial unpaid/abandoned/unknown states excluded, shipping gates retained; live latency unmeasured |
| Mixed and partially stocked orders | Independent line planning, shared pool, valid partial allocations, missing-line exceptions preserving prior holds; pipeline/lifecycle tests | Native allocation tested; no whole-order release for a sibling mapping/payment/address blocker |
| Selected kit components | Existing frozen component plans/units, exact selected leaves, multiplied unit quantities, standalone/shared pool, shortage top-up, source-version amendments; `test_inventory_component_intake.py` and bundle suite | Native cases tested; unproven source/BOM/financial policy stays blocked |
| COD and incomplete address | Intake separated from shipping/payment readiness; outside-review unpaid/abandoned orders remain excluded | Native positive and negative paths tested; shipping gates retained |
| Physical/reserved/held/available | Existing operational projection and both reservation authorities; no new balance ledger | Existing projection/stocktake regressions and read-only dashboard tests |
| Exactly-once handoff/partial issue | Existing owner transaction, canonical revision fence, stable appended issue origins, mixed legacy/new batch partition and atomic rollback | Real transaction/concurrency/crash/replay/partial return cases tested |
| Cancellation/returns/exchanges | Release only unissued stock; original inspected-return HTTP writer; new immutable case-to-existing-replacement-order metadata link | Coordinator's integrated exchange/pipeline/source run48 passed. Exchange HTTP/profile cases15 and combined UI63 passed. Link never creates a second hold/issue/posting; unsupported quantity conversions require separate review |
| Prevent over-allocation | Owner-serialized last-unit test across orders, shared kit/standalone stock and source-fenced edits | Confirmed for Mezan's allocation authority. End-to-end upstream Salla checkout prevention across shared offers is not established by the read-only observer |
| Match Salla stock | Default-off bounded fixed-host GET-only observations with source/mapping/credential fences and explicit unknown quantities; existing mapping/plan rules | Mapped product/variant observer tests pass. Kit-parent/component/unlimited/unmapped scope remains partial until authoritative mapping/contract is reviewed; no live PUT/refresh |
| Historical orders | Owner-only snapshot coverage, original holds/issues/returns and correction candidates; capped/incomplete proof blocks a candidate | Preview only. Full last-48h/open-order movement export is unavailable through current connector; no historical correction approved/applied |
| Movement/error monitoring | Existing warehouse events plus reservation/component origins, current revision/queue errors, private GET-only integrity view | Real snapshot/no-write/owner-isolation and UI tests pass |
| ERP original-source compatibility | Existing pilot13 reader keeps original issue IDs, separates active/issued allocations and proves native-envelope/slice crosswalk with typed legacy-prefix origin; thin default-OFF source edge preserves exact evidence bytes | Local42-case reader/return selection and combined100-case native selection pass on actual Mongo; exact-head CI covers transport integration. v3 needs explicit ERP upgrade. Fixed13/500-query/4MiB bounds are not global history; unknown deploymentM remains held |
| Ten-second/five-minute targets | Durable version/token-fenced claims, intake priority, retries/restart catch-up, 1s poll, 300s review/observer cadence, receipt-basis-aware metrics | Synthetic timing/scheduling tested. Actual production SLO/backlog/replica/provider freshness still requires measured rollout evidence |

Checkpoint455f7828a66aee5233585714ef2c370355e0dd52 passed527 cases plus15
subtests and63UI cases on production-constrained Linux CI, including vendored
Pillow13.0.0+mezan.1. Earlier compatibility505 and current-driver511+1-failed
runs remain recorded. The latter failure was an unmet initial-acceptance
precondition after a403-second test Mongo DDL stall, established from its
original oplog; the exact transport exception is unknown. See
[verification evidence](VERIFICATION.md), PR2706 checks and #2703 exact-head
checkpoints for follow-up source fixes and independent review. Do not infer
new-head acceptance from an older passing run or sum overlapping selections.

Three unrelated monthly-financial HTTP tests fail identically on untouched
production0e42e04bd29ebad2734d4fc8abedffa865045391 and checkpoint455f:
both actual-Mongo runs10pass/3fail, with identical relevant source/test blobs.
They assume December2026 is current, but runtime uses January2027. Those
financial policies, amounts, clocks and tests were not changed; the hosted
job remains a reported failure, not a waived or green gate.
That historical failure was corrected upstream by PR2704's scoped fixture
clock/year-boundary tests, now integrated from6c357499. It is not an expected
failure allowance for the latest candidate; run its complete gate again.

Deployment, activation, historical correction and financial/provider writes
remain outside the current execution. The separate activation/correction plan
lists the remaining data, mapping, upstream ownership and approval gates.
