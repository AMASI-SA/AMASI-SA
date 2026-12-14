# Native Salla paid transaction → saved Mezan accounting effect review (draft)

## Purpose
User wants every order that was eligible to post but never reached Mezan to appear under monitoring, without a new entry gate, alternative writer or auto-retry.

The existing native Salla list-gap reader (#2389) finds original Salla order identities absent from Mezan, **but that alone cannot prove money was received**. The additional pure `operational_monitor_verified_paid_effects.py` classifies a *single authenticated and proven native provider capture* against its distinct **committed saved Mezan accounting effect**. It never reads Salla or Mongo itself, and never posts or mutates.

## Already-existing source contracts reused
- `operational_payment_evidence.normalize_payment`: actual provider vs bank/COD routing, paid/remaining, currencies, refunds/cancellations and split detection.
- `operational_provider_transaction_evidence.native_transaction_evidence`: exact native transaction reference, payment method, order binding, paid/captured status, amount, currency, and payment timestamp. **No** order-date fallback for a gateway capture.
- Existing operational `engine.facts["capture:<ref>"]` and `engine.obligations["provider:<order_id>"]`. A queued signed event or a writer's DONE marker is **not** a posted account balance.
- Historical opening/cutover rules remain unchanged; this is a source-monitor-only proof gate, never inserted into the current posting path.

## Safe status decisions
1. **Matched (no finding, partial monitor coverage)** only if both actual saved capture fact and corresponding provider receivable obligation have consistent owner-supplied original order, provider, SAR amount and identity. This verifies only that one effect, not all order sale/COGS/fees.
2. **Source unavailable/needs review** on missing original native transaction page, paid timestamp, wrong native order binding, conflicting amount, unknown provider, bank/COD, partial capture without existing-writer admission, refunds/cancellations, unknown currency/FX, preopening order, stale finance snapshot or any overlapping confirmed collection, provider order-page balance, split or allocated bank/statement movement.
3. **Not posted / partial posting** only if the independently authenticated owner worker has explicitly attested: original source binding, **complete native transactions for the order**, a valid saved financial snapshot at/after capture, **complete committed effect inventory**, **complete alternative financial path inventory**, and **existing writer eligibility** for this precise event. No flags may come from user input or a raw list response. If one actual component is already committed, only the other is `partial_posting`; no monetary double debit is permitted.
4. Even verified `not_posted` for one event returns `coverage:partial` and `count:null`. A per-order proof does not imply complete enumeration of all Salla orders. This module deliberately does not claim or post fees, VAT, inventory, returns, COD or supplier effects.

## Activation boundary
This module is UNMOUNTED / unscheduled / read-only. It does not receive traffic and does not write shared monitoring category findings until an independent, reviewed owner-bound source collector and **complete saved accounting effect inventory** can certify its input. No use of Salla GET or production Mongo in this PR. Proposed integration remains additive to source-audit #2389 and existing full monitoring UI #2384.

ADR-001 alignment: additive (1), disabled until reviewed (3), canonical normalization (4/6), single SSOT (9), idempotency (10), tenant bound (11), secrets never exposed (14).


## Separate owner-only native payment probe (disabled by default)
`backend/operational_monitor_native_paid_probe.py` adds a one-order
`read_one_native_paid_effect` function with its own
`MEZAN_MONITOR_NATIVE_PAID_EFFECT_READ_ENABLED=1` switch. It has no API
handler, scheduled task or startup integration. The existing Salla service
currently pauses the transactions collection. The probe returns unavailable
after owner authorization, before a store or finance read, with no finding
and no certified count. A flag does not override that pause. The following
read sequence only applies once the shared service permits these reads and a
separately authorized owner worker explicitly calls the probe.
1. Verifies the unique connected Salla merchant binding for the owner, both
   before and after the network read.
2. Uses the existing `call_salla` GET on `/orders/{id}`, and the existing
   fully paginated `_complete_pages` GET on `/transactions?order_id={id}`
   (up to three pages). Missing/ambiguous source proof does not create money.
3. Reads the current **integrity-checked financial report snapshot**, not a
   raw webhook status; runs the pure native capture matcher; then validates the
   financial snapshot revision and the authenticated owner again.
4. Returns **matched** if capture fact and provider obligation are both
   consistent, or a **review/unknown** case. It intentionally sets
   `committed_effects_complete=False`,
   `alternative_paths_complete=False`, and
   `existing_writer_eligibility_verified=False` because simply reading
   the current saved snapshot does not prove all other financial routes
   (statement, provider page, COD, manual collection, ad hoc charge)
   have been examined. It **cannot** return definitive `not_posted`.

Salla token service may rotate an OAuth token as part of authenticated reads;
no Salla order, account balance, ledger, refund, local store data or audit
category is written by this probe. No source-GET is invoked by the frontend
cached source panel. The actual owner account/probe credentials are never
returned to the browser; only fixed review codes are present.

## Cross-cutting matcher safety repair
The existing draft `operational_monitor_effect_matcher.py` also now requires
the **independently certified committed-effect inventory** to classify a
missing effect as `not_posted` or `partial_posting`. Its new optional
`recorded_complete=False` default prevents a partial ledger scan from
claiming true missing money. Original `source_complete` remains the
external-event enumeration certificate and is distinct from the recorded
inventory. These changes remain **monitor-only**, not additional gates on the
financial writer or normal balances.


## Existing provider-history, COD and original-source race safety

The independent classifier now invokes
`operational_monitor_provider_history_guard.review_for_prior_provider_effect`
**before** certifying a missing committed capture. The guard reuses
`operational_provider_history.late_payment_blocks` from the existing Mezan
financial writer when opening balances, pooled provider settlements, provider
movements, or previous provider-history decisions may overlap the order.

It also refuses a definitive missing label if a saved
`provider_statement_payment:<order_id>:<provider>` effect, COD collection
fact, COD receivable, pending/confirmed manual customer collection, or saved
customer return/exchange may already account for all or part of the principal.
Malformed saved openings, movements, returns or collections are treated as
**unknown**, never as an empty inventory. The guard itself does not alter the
existing writer and cannot approve a new posting.

Tests cover the actual canonical provider history implementation — pooled
unallocated payout, valid payout fully allocated to another order, exceeded
opening balance, and unallocated opening settlement — in the separate
dependency-pinned `operational-monitor-real-provider-history.yml` workflow.
The synthetic monitor suite remains independent of real API/DB packages.

The optional one-order native Salla reader also **re-reads the original order's
financial source fields** after downloading its transaction pages and verifying
the saved ledger revision. A concurrent change to original paid amount,
payment/cancellation/refund status, or payment references invalidates the
observation. Purely customer-display changes are not returned or retained.
For a single transaction, the probe also repeats the bounded transaction
read and rejects changed transaction identity, operation, status, amount or
reversal evidence. It verifies the ledger revision again after the last
remote read. This costs an additional order GET and bounded transaction
read **only when both the connector and optional owner worker permit it** and has no effect on ordinary financial reports or
posting paths.

No full merchant order inventory, production OAuth session or live Mezan
ledger has been queried in this development change. Per-order classification
still has `coverage=partial`, `count=null`; missing or uncertain accounting
effects stay under review until the independent current writer-eligibility
and complete alternative effect proofs are present.

## Continuation from consolidated monitoring candidate #2396

The monitor now checks explicit alternatives before all three decisions
(matched, partial, missing). These include an existing bank/cash receipt,
an unapproved customer collection, another order's paid-page reference,
a statement source event, a split tender including wallet legs, and
allocations against provider and credit subclaims. It checks the principal
and reversals against the original evidence even when both saved copies of
a provider report agree. Malformed nested rows, missing return or collection
inventories, null effects and a saved clock ahead of the observation require
review. Pooled settlements still use the original history check for proposed
gaps. No receipt, fee, or refund is created by this inspection.

The task branch is `feature/monitor-payment-proof-continuity-20261213`.
The continuation issue #1006 has reached GitHub's comment limit. The draft
PR tracks exact checkpoint hashes and validation. Production branches,
release intent, financial writers, feature switches and customer data are
outside this change.

## Principal and original source consistency

The monitor uses the existing pure `provider_order_page_balance` and
`confirmed_principal` helpers. A partial payment needs independent admission
and a positive remaining-action flag with the exact unpaid amount in SAR.
Conflicting currency, amount, payment status, timestamps, order identities,
pending refunds and cancellation evidence require review. No order update
or transaction read grants writer eligibility. Repeated reads detect changes
between observations but cannot guarantee an atomic cross-system snapshot.

The real provider-history workflow formerly targeted only the old #2389
branch. It now runs for the listed monitor paths on any PR base. The real
integration tests use synthetic data with the existing full and partial
payment planner and exercise the real connector pause without network access.

## Rechecking a previously flagged capture

A provider obligation identifies an order, but a replacement payment can have
the same amount. New missing and partial findings use the existing `case_id`
field to bind owner, order, order number, native transaction ID, capture
reference, provider, currency, amount and UTC capture time. The SHA-256 digest
supports identity comparison only. It confers no authorization or completeness.
The raw transaction ID is not published. A reference that cannot fit in a
saved effect key produces a source-unavailable result.

Rechecks consume owner-scoped stored rows. Unbound legacy provider-only
findings stay open. Legacy capture keys still require the exact reference,
amount, currency and order. The newer snapshot and the complete alternative
path proof remain mandatory for resolution. The merge preserves the original
case across unresolved generations and checks the case before removing an
open item. The isolated Mongo acceptance test follows an equal-value
replacement through a review generation and then a matching observation of
the original transaction. A partial projection never reports a certified zero.

## Immutable receipt overlap checkpoint on #2399

The current balance engine records individual provider_payment facts and
a provider_payment_registry for the order. The retained first-page total
alone is insufficient to exclude previous collections. A native capture
match now checks the registry, receipt identities, legacy claim links and
claim provenance even when that summary was lost. Incomplete, superseded,
wrong-order or page-backed claims cannot certify the native capture.
The 31 previously failing cases and one unrelated-order control pass in
the local 636-case focused suite, alongside nine real provider/bank tests.
The draft PR records the exact revision. No writer or runtime changed.
Next verify cumulative paid-page evidence independently of transactions.

## Independent cumulative order-detail comparison

The separate owner-only read_one_paid_page in operational_monitor_paid_page_probe
defaults off (MEZAN_MONITOR_PAID_ORDER_DETAIL_READ_ENABLED). There is no caller
in HTTP, scheduling, refresh, repair or posting. It is never called as a
fallback from the paused transaction probe. Only two authenticated GETs of a
single order detail are allowed. The normal transport can rotate OAuth tokens.
The probe rereads the scoped local order, merchant binding, authorization and
financial revision. It rejects changes to the evidence including refund_amount.
Optional audit_generation requires the owner-scoped stored source audit to
pass its existing integrity checks and contain the precise absent-order finding
before and after the comparison. That earlier observation identifies which
order to inspect. It does not establish current absence or payment.

The order-detail classifier uses the same provider and paid/due logic as
Order Details. It covers a full SAR balance from one online provider. A
missing local order, a conflicting local version, and an unverified
recording have separate review reasons. The comparison never fabricates a
capture, payment date or provider fee. It cannot emit not_posted, certify
a merchant count or close an existing capture finding. There are no new
monitor database writes, permissions or browser fields.

For a positive match the stored version must agree with the detail and pass
the existing fully_paid_order_page_payment reader. The checked snapshot must
cover that version. The receipt reader reuses the canonical registry and
verified_original_obligation, checks individual immutable receipt identities
and business dates, sums the receipts and reconciles the confirmed provider
claim. The first retained page can predate later receipts. Only reconciled
facts are excluded from the alternative-path scan. An allocation, orphan,
refund, competing claim, mixed tender or legacy reference needs separate
review. Lazily created optional return, exchange and collection arrays are
interpreted as in the store on the checked snapshot. Explicit nulls and bad
rows remain ambiguous. The stricter original capture gate is unchanged.

On the task branch of draft #2399, local focused pytest passed 708 tests,
real provider and bank parity passed 56, and 23 tests passed in a disposable
MongoDB 7.0.14 replica. Nine use real Mezan source discovery, saved audit,
operational refresh and receipt reads with a synthetic Salla transport.
Cases include a newly synchronized order, a subsequent payment increase,
foreign copies, corrupt audits and a concurrent ledger change. The stable
database contents before and after the monitor call were identical.
All commands exited 0. The PR carries exact SHAs and remote checks.

This is one-order principal evidence only. No activation, production reads,
report changes, release intent, writer changes or deployment. Complete
enumeration, mixed-provider and settlement allocations, and independent
posting eligibility remain open. Per-category source coverage remains 12/25
partial. Next check exact allocation links against confirmed receipts before
broadening what can be matched. Do not assume a cleared balance is unpaid.

## Saved direct settlement allocation checkpoint

The paid-page comparison can additionally reconcile direct, incoming SAR
bank movements explicitly allocated to this verified provider claim.
The canonical allocation total must equal the saved net amount plus actual
fees. A single movement may cover part of the order or all of it. Multiple
unique movements can be aggregated within the principal that had already
been recorded at their respective timestamps. Actual fees on a collection,
duplicate operation identities or bank references, stale movement dates,
credits, reversals, conflicting owners, currencies, providers or order links,
and shared allocations without a verified breakdown keep the case under review.
An unallocated pooled payout supplies no per-order settlement figure.

Only positively checked direct allocations can leave the remaining overlap
scan. The private result distinguishes allocated gross, recorded bank net
and fee. The pure classifier leaves bank_statement_verified false. This is never attestation
of external bank arrival and never changes the payment or balance. The
original dated capture classifier still treats settlement overlap as review.

On draft #2399 the isolated real movement tests exercise 100 = 97 + 3 and
50 = 47 + 3, including request replay, re-reading the same earlier
source-gap generation and comparing database contents. Local focused,
provider/claim and Mongo test totals are now 708, 92 and 25 respectively,
all exit 0. The PR records exact checkpoint SHAs and CI. No live calls,
merge, deployment, activation or writer changes. Next validate pooled
settlement allocation coverage and external evidence separately without
attributing aggregate fees to orders by assumption.

## Grouped provider payments, 2026-12-14

The paid-page monitor follows the connected set of explicit allocations that
contains the target provider claim. For example, a second payout on the other
order in a pair must not cause the other order to exceed its receipts. The
check uses each order's owner-bound immutable registry, dates, confirmed
claim, cumulative entry digests, alternative effects and available principal
at each payout. Only the target order has been independently read from Salla.
The remaining orders are checked against saved Mezan evidence. Credit links,
a separate reversal pointing at the payout, duplicate normalized bank
references, mixed providers, missing entries or unexplained money keep the
case under review. The scope is bounded at 256 connected claims and a
4-million-row overlap scan estimate. No prefix of an oversized scope passes.

For a 200 SAR payout with 194 net and 6 actual fee, the saved principal
shares 132.68 and 67.32 are reported on their respective orders only.
Net and commission on those orders are unknown. Pooled and direct legs may
coexist. No fee is prorated. No unallocated movement is attached by amount.
No bank arrival is inferred. The ordinary posting and report paths are unchanged.

Draft #2399 tracks the full commit. Local focused, actual provider and
isolated MongoDB acceptance ran with 708, 122 and 26 passes respectively,
all exit 0. The new end-to-end test uses a real Mezan movement, replay and
refresh in an isolated database. There are no production calls or activation.
Next verify an individual original bank statement row against the complete
payout net independently of the amount attributed to any particular order.

## Independent statement evidence for allocated payouts, 2026-12-14

Draft #2399 on feature/monitor-payment-proof-continuity-20261213. The new
operational_monitor_paid_page_bank.py reader is reachable only from the
unmounted, owner-only paid page probe. Both the existing order-detail flag
and MEZAN_MONITOR_PROVIDER_BANK_EVIDENCE_READ_ENABLED must be 1. They remain
off by default. A verified original principal and saved allocation are
prerequisites. The existing order, merchant, audit and revision rechecks
still apply. Each pass checks the stored active owner, movements and
settlements view grants, current bank and any saved provider binding.

Only the private probe can set bank_statement_verified. This refers to
the complete net of every payout directly allocated to this order. It
does not establish that the whole order was settled. A partial 50 SAR
allocation with 3 fee and 47 credited stays partial. A pooled 200 SAR
allocation with 6 fee needs a single credit of 194, regardless of the
individual shares. Net and fees per pooled order stay unknown.

The bounded read checks at most four relevant movements. It compares the
owner, active native SAR bank, explicit provider, normalized reference,
Riyadh business date, incoming amount, import metadata and preserved file
bytes. Reparse the original Excel file using the existing archive and row
checks with explicit currency and unambiguous fields. A linked waiting
receipt must match the originating row and its own fingerprint. It supplies
no second credit. A conflicting claim, missing file, unsupported format,
ambiguous date or changed evidence keeps the independent bank verdict
unverified. Only positive results are rechecked for stability. No raw
reference, filenames, descriptions or internal fingerprints are returned.
This is historical agreement with an imported file. It does not authenticate
the uploader's statement with a bank or establish live funds availability.

Local pytest --noconftest suites passed with 708 focused, 140 real provider
and 66 isolated MongoDB tests (exit 0). The real-provider file adds 18
original workbook cases, including two date cases rejected after regression
tests. The Mongo paid-page file adds 40 cases using real statement import,
bank receipt creation and synthetic Salla responses, including concurrent
changes, no-write checks, separate attempts and duplicate consumption.
No production change, transaction endpoint, user-facing route, activation,
posting, merge or deployment. Draft PR #2399 records the commit and workflow
results. Next reconcile receipts already linked to completed provider
settlement files. Preserve review for unallocated payouts and incomplete
alternative posting coverage before certifying any missing journal.

## Accountant-entered provider receipts, 2026-12-14

Draft #2399 continues on feature/monitor-payment-proof-continuity-20261213.
An accountant records the amount that actually arrived in the selected bank
account. The provider statement explains that remittance. Neither uploading
the statement nor rechecking the receipt should create another inflow.

The unmounted read_one_provider_receipt function is off by default under
MEZAN_MONITOR_PROVIDER_RECEIPT_READ_ENABLED. Pass the bound active owner,
a fresh permission callback and exactly one existing movement_id or
receipt_id. There is no search by amount and no Salla request. The check
requires no uploaded bank workbook. It reads evidence twice before returning
a positive result and discloses no order numbers, bank references, actors,
messages, original files or journal identities.

* For an account-level provider collection in the operational snapshot,
  recorded_on_account establishes a saved incoming movement. An empty
  allocation is normal. No order share, fee or settlement is inferred.
* For a saved native receipt, waiting_statement means the receipt exists.
  The accountant can enter a receipt directly or confirm a manual daily
  inflow. A later import can confirm the same daily row. An imported receipt
  can also originate from an explicit bank row with a verified binding.
* linked identifies an existing one-to-one receipt and verified original
  provider statement. posted additionally requires an intact, unreversed
  MZ2 journal. Rebuild the preview and compare the bank debit, fee and tax
  legs, provider credit, business identity, file, dates and sealed metadata.
  A second use of the file, settlement, bank reference or journal is a
  conflict. A later reversal keeps the receipt visible for review.
* The separate paid-page bank check can validate linked or posted imported
  receipts only when this additional reader is enabled. It checks every
  original per-order share against the existing allocation. Matching a net
  total cannot cover a shift between two orders. The bank evidence flag
  and the paid-detail flag remain independently disabled.

An isolated example uses two 5,250 SAR charges. Their original fees and
tax total 500, so the single incoming receipt is 10,000 and the provider
credit is 10,500. A saved unallocated receipt of 10,000 also stands alone
without any order, statement or journal. The two examples use separate
sources. The monitor never adds them together.

Scope is partial. Only sale-only, explicitly linked SAR statements with
up to 256 unambiguous orders and agreement between both original readers
can qualify. Refunds, adjustments, uncertain sources, unverified links,
missing bounded journal indexes and unavailable evidence remain for review.
This reader neither attests bank connectivity nor certifies missing postings.
No routes, new recording checks, writer changes, production actions, merge,
release operation or deployment. The PR tracks the full SHA and checks.
Next isolate statements with refunds and fee credits, and verify the signed
components before admitting additional formats.

Local verification completed with exit 0 for compileall, git diff --cached
--check and pytest --noconftest. Focused tests passed 708, real provider
tests passed 140 and isolated replica set tests passed 113, including 47
new receipt cases. The second-journal test reproduced an incorrect positive
before the file reuse check was added.

## Provider receipts with linked refunds and signed fees (2026-12-14 Riyadh)

Continuation of draft #2399 from `4c971b50ba5d154c2f1647437d17f97ece7f171a`
on `AMASI-SA/AMASI-SA` branch `feature/monitor-payment-proof-continuity-20261213`.
The latest PR handoff records the exact successor SHA, verification and CI.

The disabled receipt reader now accepts a limited set of SAR statements
with Tamara or Tabby refund rows. Both readers must reproduce each event
and the imported totals. A capture and a refund may share the same order
number. The importer counts distinct matched orders separately from lines.
The new refund reader verifies original recognition, the confirmed customer
liability, and each explicitly linked provider payment against three kinds
of sealed, unreversed journals on both reads. The statement does not
establish the payment channel. A conflicting execution, duplicate use,
unverified source or a missing link leaves a valid inflow recorded and the
settlement under review. A mixed file cannot verify gross allocations on
the order page.

For a synthetic Tabby deposit the calculation is 1,000 in sales less 23 in
refunds less 23 in new fees including VAT plus 2.30 in fee credits, giving
956.30 received. The close of the provider receivable is 977. The credits
are already included in the net fees of 20.70. The reader also checks the
signed credit legs, original source rows and sealed fee metadata. A second
fixture returns more commission and VAT than was charged in that file.

This proof covers up to 256 statement lines and 12 linked executions, one
refund row per order and one confirmed case per sale. Multiple payments
for that case must reconcile to the row on its Riyadh date. Further cases,
partial histories spanning statements, mixed channels, unsupported types
and legacy execution formats remain for review. No change to receipts,
posting rules, permissions, production data or activation. No release,
merge or deployment. Next test a single reimbursement spread across
multiple statements with explicit link totals and stable history.

The initial four mixed-statement examples all reproduced the old review
result. Additional tests exposed a second provider execution under another
ID, a mismatched Tabby transfer day and a second payment journal. After the
fixes, 13 targeted tests passed with pytest --noconftest on an isolated
replica set, exit 0. Compileall and git diff checks passed. Full acceptance
and any follow-up are recorded on the draft.

## One refund across posted statements (2026-12-14 Riyadh)

Draft #2399 continues from `5eb93f40e6b485e3b48f85239ffffe6b8099c597`
on `AMASI-SA/AMASI-SA` branch `feature/monitor-payment-proof-continuity-20261213`.
The PR handoff records the exact successor SHA and final checks.

The monitor follows posted refund executions to their explicit statement
links and validates each connected receipt, original file, line, fee and
unreversed settlement journal. Both directions of that lookup must yield
the same links. It reconciles all executed portions to a single confirmed
case and its original sale. Each receipt retains only its own deposit, fees,
refund amounts and execution count. A stable second read covers the entire
history, including the related receipt evidence. No order shares are inferred.

For a synthetic return of SAR 115, five executions (4, 6, 13, 42 and 50)
belong to four files. The four reports show 10, 13, 42 and 50 respectively.
Reassigning equal-sized executions to a different day fails verification.
A separate check reproduced an incorrect positive with different merchant
accounts on the same provider. Cross-file evidence now requires the same
nonempty merchant identity on the original statements.

The bounded read covers up to four statements, 256 lines per file and
twelve payments total. A single linked statement keeps its prior workflow.
Multiple files must all be posted. Missing, duplicate, changed, reversed or
over-limit evidence requires review. One recognized case per sale and one
refund line per order within a file remain the current limits. No receipt
creation checks, writer changes, live reads, activation, merge, release or
production changes. Next isolate multiple partial refund rows on the same
order in one file using stable source identities.

Two original cross-file cases failed on the previous revision. The new
isolated cases passed for Tamara and Tabby, including the four-file case.
Compileall and diff checks passed. The PR records final pytest and CI results.

## Posted voucher with no verified journal: review-only proof (2026-12-14)

The read-only `operational_monitor_provider_receipt_settlement._one_statement`
now explicitly reports `posted_receipt_journal_evidence_absent` when the
accountant's **already-posted** provider receipt and its preserved original
settlement source are verified, but no owner-and-operation-scoped native
journal group was returned for the posted draft. This is **needs_review**,
not a certified missing financial event or authorization to book it again.

The reader distinguishes the three separate pieces of evidence:
- `receipt_recorded: true` means the original accountant's receipt exists.
- `statement_verified` and `journal_verified` remain unconfirmed when
  required proof is missing; agreement of the net amount is not enough.
- A legitimately `waiting_statement` receipt or a draft marked `linked`
  is not misclassified as missing a posted journal.

Original ledger writes, ordering, eligibility and native posting rules are
untouched. A lost/failed database read is source-unavailable or review-only;
missing group in one isolated read does not certify complete merchant-wide
absence. The optional owner-scoped reader remains disabled, unmounted and
unscheduled. A synthetic isolated MongoDB test deletes the group or changes
its owner/operation and preserves the original SAR amount and merchant.


## Paged native provider bank receipt scan: preview only

The continuation branch of draft #2399 adds
`backend/operational_monitor_provider_receipt_paging.py`. It is **not mounted**
in HTTP, a scheduler or any financial workflow. The additional environment
switch `MEZAN_MONITOR_PROVIDER_RECEIPT_PAGING_ENABLED` defaults off and
requires the existing individual native receipt read switch before any scan.

Each explicit owner-authorized call reads at most **25** original voucher IDs
from a sorted owner-bound manifest (capped at **512** IDs). The list is read
again after the page's individually verified native receipt checks. A later
page must present the previous manifest fingerprint and its exact next
offset; a changed manifest, duplicate/non-string identity, out-of-bounds
continuation, over-limit source inventory or changed authorization returns
unavailable or fails closed. The manifest fingerprint is for comparison
only, **not** authorization, bank confirmation or proof of completeness.

`assemble_verified_receipt_pages` requires contiguous, nonoverlapping pages
from offset zero to the terminal page, identical manifest digests, and
recalculates every page's candidate findings. A missing page never silently
declares the last 25 receipts clean. The assembled result still states
`coverage: partial`, `count: null`, and
`eligible_for_independent_category_publication: false`.
No ledger account balances, native receipts, monitoring headers or existing
financial effect inventories are mutated. Results from separately requested
pages cannot establish an atomic cross-system snapshot or settle an old
missing-entry finding; those still require independently repeated exact
source and journal proof. Do not present the assembled sample as a completed
merchant-wide reconciliation or use it to overwrite unrelated monitoring
findings.

Focused isolated tests cover 40 receipts across two pages, a 25-receipt
boundary, changed source/evidence/owner/cursor proofs, unknown and empty
sources. Disposable MongoDB tests cover 26 receipts across two pages and a
new receipt arriving between pages. Test results must be verified for the
exact head SHA before acceptance.


## Owner-click-only settlement receipt preview route and UI

The draft includes an **owner-only optional GET** under the existing saved
monitoring API:
`GET /operational-balances/workspace/monitoring/settlements/receipt-preview`
with optional `offset` and a lowercase 64-character
`manifest_digest` continuation. Each response is `Cache-Control: no-store`.
The existing authenticated `mezan2` owner workspace check runs before
returning any preview status, and the native source reader also verifies
the active owner and journal-view permissions. A non-owner is rejected;
offset greater than zero without the manifest is an invalid request.
`POST` does not exist.

This is a **new and separate** owner GET, not part of the saved monitoring
overview or section read, and is never run by a page load. Three switches
must be explicitly opted into on the server:
`MEZAN_MONITOR_PROVIDER_RECEIPT_HTTP_PREVIEW_ENABLED=1`,
`MEZAN_MONITOR_PROVIDER_RECEIPT_PAGING_ENABLED=1`, and
`MEZAN_MONITOR_PROVIDER_RECEIPT_READ_ENABLED=1`. They **all default off**.
With the HTTP switch disabled, the endpoint returns unavailable without
reading native provider receipt source collections. It neither posts nor
updates financial or monitoring collections.

The frontend `ApprovedMonitoringCenter.jsx` mounts
`SettlementReceiptPreview.jsx` **only when the owner selects
"settlements"**. The preview initially shows an explicit button and makes
no API request until the click. When the feature is disabled, it displays
"not activated" without claiming the receipts are matched. A verified
page shows a partial-only list of review findings and an owner-bound
continuation cursor; it never changes the saved existing category results
or silently removes a prior exception. A changing manifest, missing or
invalid source, non-owner session, or over-512 manifest does not yield a
healthy zero. A visible zero on one page means only "no exceptions
observed on this page", not complete financial coverage.

This UI page uses an **explicit read action**; it does not mount a source
collector, background scheduler or immutable monitoring publisher.
No live production data, deployment, feature flag activation or ledger
posting was performed by this PR. Real owner session/route behavior is
checked with FastAPI + HTTPX against a disposable Mongo acceptance fixture;
frontend source wiring and on-click intent have structural unit checks.
A frontend bundle/build test and independently reviewed release gate remain
necessary before enabling it for the production owner.
