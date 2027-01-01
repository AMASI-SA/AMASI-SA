# Acceptance matrix

Statuses below describe source/test evidence, not deployment or corrected live
balances. Test counts from overlapping suites must not be added together.

| Requirement | Implementation and test seam | Current acceptance |
| --- | --- | --- |
| Reserve at pending review | Canonical source and durable intent commit together; inventory-only worker and strict raw source line/quantity validation; `test_inventory_intake_pipeline.py` | Native path tested on real Mongo; live latency unmeasured |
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
| Ten-second/five-minute targets | Durable version/token-fenced claims, intake priority, retries/restart catch-up, 1s poll, 300s review/observer cadence, receipt-basis-aware metrics | Synthetic timing/scheduling tested. Actual production SLO/backlog/replica/provider freshness still requires measured rollout evidence |

The first compatibility profile passed 505 cases and 15 subtests. The first
broad current-driver profile passed 511 cases and 15 subtests with one failed
legacy nonmaterial-snapshot acceptance assertion. Its isolated rerun passed,
so the inconsistency remains under investigation and is not erased by the
rerun. Final evidence must resolve that failure before a green result is claimed.

Local current-driver tests use upstream Pillow 13.0.0 because the vendored
13.0.0+mezan.1 build is Linux-only. The dedicated CI workflow installs the
reviewed production constraints on Linux/Python 3.12. No hosted CI success is
claimed until the exact head's run completes.

Deployment, activation, historical correction and financial/provider writes
remain outside the current execution. The separate activation/correction plan
lists the remaining data, mapping, upstream ownership and approval gates.
