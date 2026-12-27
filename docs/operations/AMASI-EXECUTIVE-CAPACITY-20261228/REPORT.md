# Executive capacity diagnostic at source6317

The dense-week legacy executive response is unavailable in the native synthetic reproduction because the original cumulative budget correctly refuses it. Daily executive and weekly decision dashboard controls succeed. This is an availability boundary, not evidence that the budget guard is defective. No runtime, source checkout, release intent, CI, provider, production or financial state was changed.

Source: `6317feb5c46f9bfd6d1afc054b1c5a6be7ed9629`; tree `9806c21e50becab92d31ea1c8271a946a5b1bba4`. All 3,974 backend blob records in the D-only source copy were freshly checked byte-for-byte against canonical Git. This includes tests/fixtures and differs from the narrower governed runtime-source manifest count.

## Problem and Native RED

The original public MCP transport ran against real local MongoDB replicaSet27509 in original disposable UUID fixtures. Synthetic inputs were85 campaigns ×24hours ×7days=14,280 campaign-hours, each 24h window 2,040 < 5,000;2,500 month orders,600 selected-week orders,2,300 native lifecycle records and4 connected account-hour streams. `compare_previous=false`, `limit=2`, original5,000/read,20,000totalrows,16MiB and15s limits were unchanged.

| Public request | Base rows / bytes | Name-padding case rows / bytes | Outcome |
|---|---:|---:|---|
| Daily decision dashboard | 2,329 / 1,223,727 | 2,329 / 1,727,727 | success |
| Daily executive | 9,762 / 4,687,536 | 9,762 / 13,437,536 | success |
| Weekly decision dashboard | 15,578 / 8,143,966 | 15,578 / 10,243,966 | success |
| Weekly executive | 20,017 / 10,083,549 | 16,057 / 16,785,973 | original source_capacity refusal |

The two desired-availability assertions remain RED (`NATIVE-COMPOSITE-04`: exit1,2F). Rejections occurred at 5.83s and 4.27s; neither is a time-budget reproduction. The observed lastbatch counters include the batch that crosses the limit; no partial financial report is returned to the caller.

All consumed monetary data uses one owner-bound snapshot per call. All observed data find selectors are owner-bound. Original native cost-reader final state-header fences intentionally read fresh metadata outside the data snapshot, still charged to the same budget; this is not merging independent monetary datasets. Whole own-UUID database BSON fingerprints before/after all public calls match; original fixtures clean only their UUID databases.

## Paging and current available tools

The existing weekly dashboard's first/last campaign response pages return the same 85 global entities and the same 15,578 rows / 8,143,966 B source budget. They preserve global attribution coverage and deterministic first/last campaign order. Offset 84 still fails the weekly executive capacity guard. Thus output limit/offset does not page the required input union or make the composite fit.

A standalone monthly `mezan_business_profitability` call succeeds natively with 7,485 rows / 3,480,781 B and 2,500 confirmed orders. COGS and final netprofit remain null. The valid paging packets are independently offline-asserted; their enclosing phase05 pytest remains 1F because a separate business request incorrectly supplied unsupported `limit`. That strict-schema rejection is retained. Corrected business-only phase06 is 1P, 0FES. Separate requests have distinct snapshots and cannot be represented as a coherent atomic executive result.

## Cause and bounded design

The executive always loads shared order facts for selectedperiod plus today/yesterday/month-to-date, then builds the selected dashboard and all required financial summaries. Snap windows fix the5,000/read issue, but all rows and BSON bytes still accumulate in one DecisionDatabase. Separate financial-period reducers repeatedly load native account context/hour evidence. Existing cursor batch paging does not reset budget counters.

Reusing verified inputs inside one invocation can reduce repeated work but cannot guarantee this full old response. Even ideal deduplication leaves an analytical synthetic unique-input lower bound of2,500orders+2,300lifecycle+14,280 campaign-hours+639hours×4accounts=21,636rows, before ancillary proof/context. This is a source/seed lower bound, not a native measurement beyond the fail-closed limit.

The current safe route is separately scoped existing daily executive, weekly dashboard pages, business-period report and revision-pinned balances/rawledger reports, with each report's own coverage. A complete atomic dense-week executive needs a deliberate root contract decision. The bounded proposed path is an additive opt-in section/version contract, leaving the full-default legacy behavior unchanged, using canonical reducers, explicit requested/not-requested coverage and original budgets. Existing finance root cursors and charge generations do not certify an all-source executive ranking snapshot. A generation-backed complete report would need an explicitly approved extension of the existing native report infrastructure and full-source proof; no shadowcache/queue or duplicate reducer is proposed. No source patch was made.

## Risks and evidence limits

`PROBLEM.json`, `RED.json`, `RISK.json` and `DESIGN.json` contain exact source line references, retained failure history, risk matrix and next verification contract. Scope is Windows native Python/Motor/PyMongo with original synthetic auth/release fixtures; this is not LinuxCI, externalOAuth/JWT validation, current production weekly proof, or cold/P95 qualification. Inventory uses the original explicit-disabled coverage-gap contract during these financial capacity tests. No owner/resource/row/byte/time budget was disabled. Source13/production reconciliation remains root-owned; no conclusion here rewrites or accepts another SHA.

Initial diagnostic failures are preserved: phase01 observer sorting error; phases02/03 malformed synthetic lifecycle arrays where native dictionaries are required; phase05 invalid caller pagination argument. They are not source/capacity failures, and none is hidden or relabeled. Only synthetic data enters this evidence branch. Private live probe contents were not copied into any artifact.

The diagnostic author previously contributed the R11 port and Snap window change. This new capacity reproduction is not an independent acceptance review of those authored changes.
