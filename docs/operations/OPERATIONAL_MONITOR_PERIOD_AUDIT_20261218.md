# Operational monitor period audit

The owner identified June payroll items despite the November 1 Riyadh
operational start and requested the same check across all25 monitoring sections.
This audit distinguishes a dated current action from an undated source-integrity
incident. A source incident is not proof of an unposted monetary obligation.
An old invoice or order can have a valid current payment, refund or approval.
Creation date alone cannot exclude that action.

## Source contract and corrections

| Categories | Date authority and result |
| --- | --- |
| Payroll | EmployeeOS monthly due_date; previously no operational cutoff. Now exact active owner metadata, aware start converted to inclusive Riyadh day, through observation day. Before-start and future liabilities cannot become current overdue/status-conflict cases. |
| Driver receipts; POS receipts | Pending submission uses submitted_at; approval uses reviewed_at. New active-owner start/aware observation fence; an old submission approved currently remains. Unknown action date stays source_unavailable without amount or effect claim. Both views retain the same source identity. |
| Order payments | Native saved payment-evidence queue created_at is the review action, never a capture date. New operational start/observation fence. Missing/unzoned dates remain unknown. |
| Returns | Native case date for pending requests; refunded_at for an executed refund. New current-action fence preserves a current refund on an old case. |
| Return shipping | Native shipping obligation uses return-case creation date. New period fence; completion status does not invent a new obligation date. |
| Orders | Signed inbox event timestamp already had lower cutoff. Added observation upper bound, including page-consistent clock. Undated saved canonical-source incidents are retained separately. |
| Cash receipts; Drivers | Native delivery event occurred_at already had lower cutoff. Added observation upper bound, with one clock across all pages. |
| Bank transfers | Native sealed receipt movement_date already excludes opening day. Added current Riyadh business-day upper bound. |
| Suppliers | Existing receiving preview compares actual receiving approved_at against operational start and engine.as_of; preserves current receiving on an older source. No change. |
| Inventory | Saved receiving/readiness and source quantity/cost consistency, not a dated financial due queue. Do not drop an older piece still awaiting current receiving. No fabricated financial period. |
| Supplier payments | Saved unresolved native payment-operation status, not invoice creation. Native financial writer validates request.payment_date against cutoff and future. No date inferred from invoice age. |
| Advertising | Local saved account/day comparison over seven completed Riyadh days. Current December window is after November1. No provider call or financial write. Newly activated owners' overlapping comparison window is not a full operational-period certification. |
| Providers | Native local BNPL review over latest completed Riyadh week (December7–13 at audit time), after November1. Not full provider or general-ledger coverage. |
| Settlements; Gateway fees | Saved immutable statement metadata/review summaries lack row-level financial date inventory. Upload date is not a financial movement date; older statements may settle current claims. No unsupported blanket exclusion. |
| Expenses; Other/fixed assets | Saved legacy source-status/link inconsistencies, not certified missing current journals. doc_date differs from posting-attempt time. Historical documents with a current failed attempt must not be silently hidden. |
| Commissions | Saved accepted-fee arithmetic/source-identity consistency; native operational writer independently enforces event_date cutoff. Unknown commission never blocks proved principal. |
| Custody | Saved advance consistency; an older advance can remain open or be settled currently. No salary-overdue inference or date fabricated. |
| Taxes | Saved purchase input-VAT source consistency. Draft/unapproved sources lack an established tax-accrual date; no new liability inferred. |
| FX | Saved original advertising-bill FX snapshot arithmetic. Historical conversion evidence must not be replaced by today's FX rate or treated as a new journal. |
| All25 saved incident bridge | Existing engine issues are read-only, often undated/anonymous. Canonical-source-missing incidents arise before date evaluation in the financial source collector. Their original movement period is unproved; retain source-unavailable/review evidence rather than invent a date, zero count, or financial effect. |

## Actual data evidence and limits

Read-only aggregate analysis of the isolated, non-atomic December16 archive
found720 recorded operational salary days: minimum November2, maximum December16,
zero before the Riyadh start and zero in June. All21 EmployeeOS salary liabilities
in that archive predate the operational start. All31 driver/POS reviews in that
archive have current-period submission dates. These are archived evidence,
not fresh Live completeness or a claim that every source has been reconciled.

Fresh Live native financial metadata at revision18327 retains the November1
Riyadh start. MCP salary-day aliases omit the date keys, so that projection
cannot independently prove the fresh Live salary date range. Native salary-start
UI displays November1 as the proposed cutover day; approval/opening exclusions
were not changed. The default financial engine begins the following day until
an explicit, validated cutover-day policy is approved. Existing financial salary
days, openings, balances and writers are unchanged by these monitoring fixes.

Fresh Live monitoring now has partial results for all25 categories, including
advertising105 at a new worker observation. Partial results and undated source
incidents are not a certified missing-journal total. The preceding release2510
passed visible green publication plus official three-probe identity verification;
this date correction requires its own reviewed release.

## Verification in progress

The original payroll three-case regression, four driver/POS regressions and23
commerce period regressions failed before their respective fixes. Dedicated
payroll45, driver/POS94 and commerce/adjacent160 tests passed. The integrated
actual-Mongo worker-service file initially passed16 tests, including two cycles for both
payroll and shared driver/POS views, unknown-date preservation, current approval
of an old submission, and unchanged original BSON/indexes. Initial local async
runner setup failed before tests; using the workflow's explicit asyncio auto
mode passed. Full focused suite, original-owner two-cycle/all-page acceptance,
independent source fingerprints, exact-head CI and new A/B release remain
required before completion. No financial source, operational balance or release
guard/workflow capability boundary is changed by this patch.

Independent cross-review found that an empty signed-inbox/delivery cursor could
bypass period validation.21 focused regressions and one actual-Mongo regression
reproduced invalid/future context being reported as a partial empty observation.
Both collectors now validate the exact active owner/period before querying,
even with no events.135 focused/adjacent checks passed, then the complete actual
Mongo worker-service suite passed17. A separate cross-review passed139 payroll
and receipt checks. The preliminary integrated focused suite passed2001 and
the preliminary source completed two original-owner cycles/all25/allpages with
all446 raw BSON/count/index fingerprints unchanged. Final exact-source CI and
original-owner acceptance are repeated for the empty-cursor correction.

A read-only Live cutover-day preview displayed160 recorded/source reconciliation
messages and explicitly reported no balance changes. It was not approved and
cannot certify the fresh salary date range; the independently verified archive
range above remains separate evidence. No salary policy or recorded accrual was
altered to hide these reconciliation requirements.
