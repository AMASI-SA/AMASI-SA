# Source and verification record

Development began isolated on `codex/inventory-engine-2703`,
[original Draft PR2706](https://github.com/AMASI-SA/AMASI-SA/pull/2706), based on
production0e42e04bd29ebad2734d4fc8abedffa865045391. Exact subsequent
source/tree and CI identities are retained in PR checks/artifacts and #2703
checkpoint comments. No merge, production write, lease, rehearsal, deployment
or flag activation is part of this record.
Upstream production6c357499c0e99d16861597bceba9cadc4fc84f08 (PR2704) was
subsequently merged without conflicts. Its existing retry/read fixes and
deterministic monthly fixture tests are preserved; new-source verification
must cover this integrated base too.

The current review branch is `codex/inventory-engine-2703-current-prod`, linked
from #2703. Source b73bb26addd3cc8420c53eedaf379f821a86c399 has exact tree
3e36f05a2d3d3094f594f2af7a6a35fd4b7b5159, identical to eb0ab35a468252fad33aa2968dcf4e46b50dd501,
with production6c357499 as its direct parent. The old merge history changed
intent ancestry and was rejected before Vite by the release classifier.
The read-only unchanged `resolve_candidate_source_base` now passes; no guard
waiver/edit, intent regeneration, reset, force-push or publication was used.
Original source/branch/PR evidence remains preserved.

Exact eb0ab35a Linux inventory CI53169157501 passed765 native cases plus22
subtests and63UI cases, zero skips/errors/failures, on actual production
constraints. The integrated local suite passed271 plus35subtests. These are
content/source checkpoints, not automatic latest-head or deployment approval.

## Immutable hosted checkpoint

Source455f7828a66aee5233585714ef2c370355e0dd52:
[Inventory integrity run53152583043](https://github.com/AMASI-SA/AMASI-SA/actions/runs/53152583043).
Native job164594895744 passed527 tests plus15subtests with no skips/errors/
failures; UI job164594896111 passed63 tests. Both used the exact source SHA.
Native artifact18406189176 and UI artifact18406667495 retain the reports.
Linux/Python3.12 installed production constraints, including the vendored
Pillow13.0.0+mezan.1 wheel with SHA256
`ea78888af2159c414682c6a9979c2b0d2cf1499443371c7945714cb8096d93d1`.
This is evidence for that checkpoint, not automatic proof for later source.

## Follow-up source corrections

Checkpoint924db15e87f236c5b0b507d63e82ed54ff8f8537 / tree
f819bb9eb72e426e3af75a6e2a4454aecc1ce3be passed605 cases plus22subtests and63UI
cases in [run53158124452](https://github.com/AMASI-SA/AMASI-SA/actions/runs/53158124452),
with production-constrained Linux dependencies and zero skips/errors/failures.
All repository checks completed:69success,6conditionally skipped,1failed
financial job with the same three independently reproduced baseline failures
(9831pass/3fail plus173subtests). Stock eligibility passed7893 plus97subtests.
Review-completion's affected contract step passed1101 plus596subtests.
These overlap and are not combined totals. Follow-up ERP reader/service code
must obtain its own exact-head report, not inherit924db's success.

- Canonical legacy worker composition is byte-identical to the production
  `background_worker_runtime.py`. New inventory jobs compose separately in
  the existing managed child, with its parent-death supervision, heartbeat,
  cancellation and shutdown. Frozen monitor/finance boundaries and tests
  remain unchanged. Worker composition plus original monitor tests passed37;
  existing runner/team diagnostic checks passed6 locally.
- Eight supplier-deferral regressions exposed missing binding IDs in legacy
  allocations without frozen recipe demands. Compatibility applies only to
  marker-absent, demand-absent/empty legacy units, retaining existing physical
  provenance/lot/deduction checks. Native or frozen-demand units still reject
  incomplete/malformed evidence before writes. The expanded stock/component/
  bundle/deferral selection passed139 plus7subtests on actual Mongo/current
  drivers, including real exactly-once legacy consumption and native no-write
  rejection. This suite is now included in the dedicated CI selection.
- Independent review reproduced lost first reservation when pending review
  advanced to processing before worker execution. Durable pending-review
  entry now survives revision coalescing and pauses. Matching older versioned
  receipts can learn eligibility against a coherent current canonical order,
  without replacing current status, lines, quantities or source revision.
  Initial unknown/unpaid/abandoned orders do not enroll. Once an actual entry
  exists, payment/address changes do not silently erase the commitment; only
  explicit cancellation/refund or an approved release frees unissued stock.
  Fulfillment rejects outside-intake/disabled/cancelled/unknown reconciliation
  outcomes. Real-Mongo transition regressions and exact-head CI cover this
  correction; prior passing reports do not cover it implicitly.
- The actual Salla producer/repository also supports top-level status slugs
  and explicit review-native names on custom statuses. Seven real-Mongo cases
  plus two subtests verify these shapes, coalesced current quantities and known
  non-review parent precedence. Legacy ownership uses the canonical creation
  instant/timezone, not the producer's root display day. The old-cohort test
  proves a queued historical order leaves its original hold unchanged and
  the legacy handoff still issues once, without new lifecycle attribution.
- Joint ERP review found that the existing fixed-cohort reader rejected new
  partial-issue fields. Its conditional v3 compatibility now separates active
  and issued allocations, proves native-envelope/slice identity and retains
  positive legacy-adoption origins without creating physical events. Independent
  review also closed actor/time and individual-positive-quantity proof gaps.
  Actual-Mongo reader/raw-byte/return cases passed42; the combined native
  lifecycle/reader/return/exchange selection passed100. A thin independently
  default-OFF HMAC read edge reuses the same helper; it has separate tests/CI.
  The pure inventory wire was frozen at8af37eb61223af685696e89ca3741574570ca4cf;
  its82 tests plus original protocol regressions passed258. Original financial
  wire limits and modules remain unchanged. The final thin-edge selection
  passed35 actual-Mongo HTTP cases, including fresh owner/paused-control reads,
  durable nonce/rate controls, exact raw bytes, strict manifest types, source/
  profile drift, response-overhead413, unresolved409 and unavailable503. Inbound
  invalid/oversize headers/body remain401 before admission. All new code still
  needs its exact-head CI record. See [ERP contract](ERP-SOURCE-CONTRACT.md).

## Preserved Windows failure diagnosis

One broad current-driver Windows run recorded511pass/1fail plus15subtests.
Original test database oplog shows generation0/acceptedFalse/
component_intake_retry_required after an approximately403-second index DDL
stall, with zero component plan/unit mutations. Source-only refresh correctly
refused this never-accepted intent. A controlled test-transport failure
reproduced canonical syncedTrue, no accepted lifecycle, zero plans/units and
unchanged physical20. The original transport exception is not available.
Diagnostics and the test's explicit initial-acceptance precondition are kept;
the failed run was not erased or converted to success by a retry.

## Independently reproduced baseline CI failures

[Operational Balance run53152583171](https://github.com/AMASI-SA/AMASI-SA/actions/runs/53152583171)
recorded9831passed plus173subtests and three monthly HTTP failures. Separate
clean detached checkouts of production0e42e04bd29ebad2734d4fc8abedffa865045391
and exact455f each ran the entire13-case monthly HTTP file against actual
loopback Mongo/current drivers:10pass/3fail, zero skips/errors. The same three
nodes and messages failed in both; eight relevant runtime/test Git blobs are
identical. Tests assume requestedDecember2026 is current. Runtime obtains
the actual month, nowJanuary2027, and assigns late adjustments/rollover
eligibility accordingly. No financial amount, runtime clock, financial source
or original financial test was changed.

Failing nodes in `test_operational_driver_monthly_http.py`:

- `test_concurrent_closes_one_archive_one_cas_and_late_correction_stays_explicit`
- `test_rollover_closes_all_eligible_months_in_order_and_tampered_page_fails_closed`
- `test_archived_and_arbitrary_cross_month_statements_and_pdf_share_frozen_history`

The hosted financial job remains failed; baseline reproduction is a
classification, not a waiver or claim that every repository check is green.
PR2704 later corrected those test-clock assumptions and was integrated from
6c357499. The historical failing run remains evidence; the latest financial
gate has no expected-failure exemption.
Private local synthetic reports are retained under the coordinator's
`inventory-2703-monthly-regression` validation directory, outside Git.

## Remaining operational acceptance

Full same-window last48h/open-order source and movement export remains
unavailable through the connected reader. Bounded live physical aggregates
cannot establish incident-specific causes, approve historical corrections,
prove every kit-parent/component mapping or prevent every upstream Salla
checkout oversale. Actual receipt-to-reserve10s and reconciliation5min SLOs
need measured rollout evidence. All new flags remain OFF. Follow the separate
[activation/correction plan](ACTIVATION-AND-CORRECTION-PLAN.md) and owner review;
do not adjust live quantities or infer release approval from CI.
