# AMASI profitability accuracy — review handoff

Task: improve profitability accuracy for AMASI AI Management, project ledger
[#2563](https://github.com/AMASI-SA/AMASI-SA/issues/2563), under Arafat's
delegation. This is isolated source work for the main conversation to aggregate.
It is not a deployment candidate or approval to perform financial operations.

## Source and scope

- Repository: `AMASI-SA/AMASI-SA`.
- Task branch: `codex/amasi-profit-accuracy-20261230`.
- Exact starting commit: `84ca1ddebde82cb04aa2b4f11d9303d18f052953`.
- Runtime changes: `backend/mezan_mcp/ads_decision_sources.py` and
  `backend/mezan_mcp/ads_decision_profit.py` only.
- New tests: `backend/tests/test_mezan_mcp_profit_accuracy.py`.
- Task documentation is confined to this directory. Shared project status,
  workflows, release records, guard, financial writers and other team paths are
  unchanged by this task.

The production branch advanced during this work. The recorded later observation
was `b3a5442b1bd5c7b1804ec22ac197799713f613d9`; neither modified runtime path
differed between the starting commit and that observation. Integration must still
reconcile the latest remote source and rerun checks. The user's original checkout
and its existing changes were not used as a source for the patch.

## Implemented behavior

| Requirement | Change and invariant |
| --- | --- |
| Exclude unconfirmed orders | Known unfinished/review and missing states cannot become confirmed through a saved policy override. Configured custom merchant statuses retain their policy. A confirmed candidate must still pass the native payment cohort guard. |
| Preserve cancellation/refund identity | Native terminal states take precedence over policy promotion and pending payment; their sales and profit are excluded from the confirmed cohort. |
| Distinguish cancellation from refunds | An explicit `refund_adjustment_present` fact controls product refund counts. A cancellation without refund evidence is not counted as a refund. The existing generic reconciliation gap remains for compatibility. |
| Retain frozen product/bundle detail | Consume native `cost_detail_cells`, `cost_detail_units` and retained applied costs. Preserve unit quantities and differing consumed bundle costs; never use current catalogue prices. |
| Avoid duplicate deductions | The verified whole-line `line_total` remains the sole goods-cost deduction. Resource, customization, packaging and displayed detail are breakdowns within it. |
| Disclose missing detail | Bounded, reconciled detail has its own completeness flag and gap. Missing or malformed detail does not invalidate a separately verified line total or become zero. |
| Preserve expense uncertainty | Actual shipping/payment proof, explicit VAT and historical actual goods remain required. Other direct/shared expense coverage is not invented. Strict profit, CPA and scaling remain unavailable when required evidence is missing. |

Native component rows expose financial values and existing product/resource IDs.
They omit native labels and grouping keys. Component values retain source
precision before aggregate rounding, as declared by
`cost_components_amount_basis`. Sub-halala unit costs are not rounded before
multiplying quantity. Packaging remains unknown when the frozen source has only
a generic resource/component kind; resource names do not establish packaging
identity. Legacy explicit packaging must be nonnegative and within the verified
line cost.

This change uses normalized native order status. It does not introduce a second
authority over raw Salla lifecycle/status conflicts or claim live reconciliation.

## Financial read diagnosis

The existing bounds remain unchanged:

| Reader | Bounds and coverage |
| --- | --- |
| Finance archive | 15 seconds, 32 MiB, 256 pages, 100,000 section rows. Small requested output does not bypass source admission. |
| Profitability decision source | 15 seconds, 16 MiB, 20,000 transferred rows, with owner-scoped projections. |
| Native order charge evidence | At most 100 selected orders, 4 MiB transferred, 2 MiB selected state, 4,000 rows, 160 reads, 8 seconds; also charged to the parent budget. |
| Selected/streamed finance sections | `selected_content_verified` does not certify a full aggregate. `complete_aggregate` remains false; streamed pages disclose `whole_root_verified=false`. Generation, authorization and integrity failures remain refusals. |
| New cost detail presentation | At most 100 native displayed cells; malformed/nonreconciling or explicitly partial detail cannot claim completeness. |

Diagnosis is based on code and synthetic local checks. It does not establish
current store coverage, successful reading of a live `profit_snapshot`, a
production latency target, or authoritative inventory valuation.

## Separation from #2672

Reviewed draft [#2672](https://github.com/AMASI-SA/AMASI-SA/pull/2672), head
`201f5d30fae71c151e70c572bfac6281aaa24d49`, source
`88ea6d54a2b1596f84823145027c92ca2d1f6043`.
Its bounded native fee-work index, charge export, inventory diagnostics,
transaction retry, authority reservation and workflow/release changes are not
reimplemented or modified here. The changed-path intersection is checked as part
of the handoff. No inventory cost is promoted from operational estimates.

## Verification and next action

See `STATUS.json` for fresh commands, results, hashes and remaining checks.
Tests use synthetic records only; no store data, secrets or live financial reads
are included in this report. Windows Python 3.13.15 and an owned disposable
loopback MongoDB 7.0.16 replica are local evidence. Repository CI uses Python 3.12
and MongoDB 8.0.26 and remains a separate integration requirement.

The AMASI workflow enumerates test files explicitly. The new regression file
must be added to or explicitly invoked by the main conversation's integration
CI; this task leaves the shared workflow owned by #2672 intact.

After reviewing the patch, the main conversation should reconcile current
production, add the new test invocation and run the affected CI on the exact
integrated source. Financial source completeness and any production acceptance
remain separate work. This task does not merge, publish, obtain a release lease,
refresh financial sources, execute advertisements or perform financial writes.

## Authorized checkpoint and review wait

The owner authorized the dedicated branch commit and non-force push, followed by
one sanitized `AMASI-PROFIT-DONE` entry in issue #2563, in
[this scoped instruction](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8230954303).
The exact committed SHA and remote-head readback are recorded in that entry;
this document is the source-evidence index created with the commit.
Local final verification passed 515 tests, including 54 new regression cases,
with zero failures, errors or skips. An independent review passed the 54 new
cases. The original JUnit digest and per-file counts are in `STATUS.json`;
raw local logs, packages and records are excluded from the commit.
After that single handoff, wait for the reply in #2563. The authorization does not
include a pull request, shared CI changes, #2672 edits, integration or release.
