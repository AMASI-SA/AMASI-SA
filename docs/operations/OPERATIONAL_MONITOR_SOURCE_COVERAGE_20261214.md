# Monitoring source-coverage audit — review-only (2026-12-14)

This is a **stacked review**, not an active deployment. Issue #2407
tracks the 13 originally uncovered categories. Parent draft #2405 contains
the owner monitoring UI/receipt preview; draft #2408 adds the static source
coverage guard. The child supplier-payments adapter is NOT an accounting
writer and cannot start its own worker.

## Current source categories in this child candidate

- UI taxonomy: **25 categories**, in six navigation groups.
- **25 declared partial saved-source adapters** in the optional worker.
- **0 categories without a worker adapter declaration.** Every
  adapter remains PARTIAL, default OFF and source-limited; this
  is NOT proof of complete financial monitoring.
- Newly added 13th: **`supplier_payments`** (read-only,
  `backend/operational_monitor_saved_supplier_payments.py`).

The supplier-payment adapter reads only saved Mezan V2 `mz2_supplier_payment_operations`
metadata, owner-scoped by `user_id`, with bounded, indexed-read-friendly
cursor semantics. Its source statuses are:
- `pending` → **awaiting_execution**, no indication of a missing GL posting.
- `failed` → **needs_review**, explicit failed operation, not proof a
  bank payment or ledger debit was recorded.
- `recovery_required` → **needs_review**, ambiguous commit; a human must
  inspect prior effects before a retry.

The projection excludes supplier name, bank account, cash amount, request
notes, payment payload, secret error text, and any original ledger rows.
It reports `coverage=partial`, `count=null`, `financial_posting_performed=false`
even when the returned observed results are empty. It deliberately does **not**
classify succeeded operation markers as journal-missing entries. Full posting
coverage would require an authenticated native source/effect reconciliation,
which this monitor does not perform.

## Safety contract

`backend/operational_monitor_source_coverage.py` compares category
declarations, saved worker adapters, and monitor-only candidate allowlist,
but never reads the DB. Its counts are **code coverage only** and all
`certified_missing_count` values remain null. The 9 still-unconnected
sections must never display zero as a certified financial conclusion.

Tests are synthetic and cover owner isolation, bound read-only projection,
status classification, duplicate IDs, invalid states, redaction, and no
financial writes. This candidate does not schedule the worker. The existing
posting path, original provider/bank receipts, ledger balance, production
flags and release intent remain unchanged.

### Gates before deployment

This child PR must pass its **own exact-head** CI including finance-writer
boundary and current accounting release ancestry. Parent #2408 and its base
#2405 remain unmerged review drafts. Real owner staging receipt-preview
acceptance and before/after ledger-fingerprint verification are separate
mandatory steps. No merge, production deployment, worker activation or
journal posting is permitted by this document.

## Advertising source adapter (stacked review)

The 14th declared partial-source adapter is `advertising`:
`backend/operational_monitor_saved_advertising.py`. It uses the **existing
read-only local AdsManagerService** to compare saved Snapchat, TikTok and
Meta platform-reported spend against already posted `general_ledger`
advertising expense. It does not contact those platforms or post money.

It reads **seven completed Riyadh business days**, not today's incomplete
day; the report must use `observe_only` policy with all advertising
mutations disabled. Source currencies, FX evidence, local data freshness,
source-row limits and account/day alignment are governed by the existing
AdsManagerService contracts.

Only an explicitly aligned `drift` is labeled `needs_review` and it
**still does not prove an unposted journal**. Aggregate-period-only
differences, unavailable spend/ledger values and unverified source limits
are labeled `source_unavailable`. Matching providers generate no new
exception; all reported totals remain `count=null` because the source
inventory is not certified complete. No original campaign data, account
identifiers, tokens, advertising metrics or bank information are
published by this monitor.

With `advertising`, `gateway_fees`, and `pos_receipts` included, the **remaining 9 categories without
a declared saved-source worker adapter** are: `inventory`,
`providers`, `commissions`,
`expenses`, `payroll`, `custody`, `taxes`, `fx`, `other`.

The adapter exists **only in a stacked draft review**. No stage/production
worker has been activated and no full financial reconciliation is certified.

## Gateway payment fees — 15th partial saved-source adapter

The source is **existing owner-scoped statement metadata** in
`operational_provider_statements_v1` and the cached
`provider_statement_reconciliation.statement_summaries` review statuses.
The new read-only `operational_monitor_saved_gateway_fees.py` reuses the
original saved-statement metadata-hash and summary-count verification.

It reviews only **fee-bearing saved statements** with a missing, unresolved
or internally inconsistent saved review summary, plus statements whose
fee totals/currency cannot be verified. All fee money is validated as
exact signed cent amounts; expected relationships of `fee_net`,
`fee_vat`, `fee_total` and separate `payout_fee_total` are checked.
An explicit verified zero-fee statement generates no fee alert, but is
not evidence that other periods/providers have no fees. Unsupported
currency or missing subtotal evidence is `source_unavailable`, not zero.

The fee monitor reads no original Excel/CSV bytes, customer orders,
account identifiers, raw bank references or original GL entries. It does
**not** prove the fees have or have not been posted, cannot approve a
statement, and never re-posts a payment. It is a narrower perspective on
the SAME saved statement records already shown under `settlements`, not
a second charge or distinct monetary obligation. Results stay
`coverage=partial` with `count=null`. Complete fee accounting
requires an independent original fee-line-to-committed-GL check.

At the POS-receipt draft stage: **25 sections / 16 optional partial
source adapters / 9 without source adapters**. This code is still
review-only and default OFF. No stage or production owner-worker activation
has been executed.

## Driver-card-terminal POS receipts — 16th partial adapter

The added `pos_receipts` adapter reads **only** the existing
`store_delivery_payment_reviews` rows whose verified, saved payment method
is `card_terminal` and status is `pending` or `approved`, joined to
owner-scoped `store_delivery_receipts` metadata by assignment and receipt
token. It reuses the already-tested saved `driver_receipts` validation and
redaction, but excludes bank transfers from this specialized view.

- Pending with a correctly bound receipt → `awaiting_approval`.
- Pending with missing, conflicting or invalid receipt proof →
  `needs_review`.
- Approved but without an independently verified committed journal or
  actual bank/POS settlement effect → `source_unavailable`, **not**
  `not_posted`.

This is the **same original review record** that can also appear in the
driver-receipts category, with the same source ID. The two visual
categories are **not two receivables or two accounting payments** and
must not be summed as distinct monetary obligations. The review amount,
where shown, is only saved review evidence, not bank settlement proof.
The underlying receipt binary, token, customer details and bank account
never enter the public monitor projection.

The source scope does **not** include other banks' standalone POS
terminals, other shipping companies, or unimported payment transactions.
Those need their own audited original-source and posted-effect matching.
All counts remain `partial` and the certified count remains `null`
even if the observed saved slice is empty. The code remains default OFF,
without activation, approval, retry, re-posting or a new accounting writer.

**At the POS draft stage:** 25 UI categories, 16 declared optional
partial saved-source adapters, 9 without saved-source adapters:
`inventory`, `providers`, `commissions`, `expenses`, `payroll`,
`custody`, `taxes`, `fx`, and `other`.

## Internal stock-preparation receipt monitoring — 17th partial adapter

This draft introduces `backend/operational_monitor_saved_stock_receiving.py`
for **internal retained-stock preparation work orders**, based on two
existing Mezan operational collections:

- `mezan_stock_preparation_orders_v2` — only owner-scoped orders with
  `status=ready_for_receipt|received`, `source_type=stock_preparation_order`,
  `retention_mode=keep_in_inventory`, a verified assigned employee,
  `customer_order_id=null`, and customer shipping disabled.
- `mezan_inventory_receipts_v2` — only owner-scoped linked receipts for
  those exact work-order and line IDs, with `pending|posted|failed` status,
  quantity, and no original product/employee/supplier/customer text.

For each preparation line, compare the **requested quantity** in the
original internal work order to the **saved posted receiving quantity**
from the exact source line IDs. Deliberately do **not** use a cached
order quantity snapshot as independent proof.

- Order `ready_for_receipt` with remaining receipt quantity
  (including an in-progress `pending` receipt) →
  `awaiting_execution`; this is a **normal work queue**, not a missing
  financial journal.
- Saved failed receipt attempt → `needs_review`; do not automatically
  retry or consume stock.
- Order `received` with fewer posted receipt quantities than required →
  `needs_review` for source/state inconsistency, NOT an automatic
  inventory correction.
- Receipts exceeding required quantity or an order still `ready` with
  exact full posted receipt evidence → `needs_review` for consistency.
- Fully received order with matching saved quantities → no alert;
  the monitor remains `coverage=partial`, `count=null`.

Only opaque stock-preparation and line references enter the result.
Supplier names, assigned employee identities, product names, warehouse
barcodes, original receipt payloads, money amounts and ledger entries
are excluded. Reads are bounded to 200 work orders, 1,500 receipt rows
and at most 1,500 monitor findings; oversized/malformed sources fail
closed rather than truncating and calling the remainder zero.

**Important scope separation:** these are INTERNAL production-to-stock
work orders, explicitly NOT customer Salla orders or their
`تم التنفيذ / جاري التوصيل / تم التوصيل` stages. They do not certify
the supplier handoff status of customer order items or physical inventory
location contents. A separate verified customer-order component/operation
receiving adapter is required to flag a supplier item that was not received
after customer order processing advances. This implementation does not
create that customer-order adapter or change any existing readiness gate.

**Current stacked draft-code declaration:** **25 UI sections / 17 optional
partial source adapters / 8 still without adapters**:
`providers`, `commissions`, `expenses`, `payroll`, `custody`,
`taxes`, `fx`, `other`.

All monitor flags remain OFF. No financial writer, stock writer,
order-state transition, receipt approval, accounting posting, live
source scan, merge, or deployment has occurred through this draft.


## Customer-order supplier-piece receiving review (same inventory category)

A separate **review-only child** extends the existing `inventory` category
with `backend/operational_monitor_saved_customer_supplier_receipts.py`.
It does not add another UI category and does **not** change the 25/17/8
code coverage inventory. Two saved partial sources are combined strictly
(one internal stock-preparation source and one customer-order supplier
piece source); failure in either leaves inventory monitoring unavailable
rather than treating the other as the complete store inventory.

This customer-order path is limited to **materialized, saved supplier
bundle-leaf pieces** for a Mezan `order_review_workflows` with an
explicit `claimed_by` employee and stage `completed`, `delivering`, or
`delivered`. It reads the stored `mezan_preparation_pieces_v1`
`bundle_supplier_reference` identity and linked
`mezan_supplier_receiving_events_v1` final
`supplier_piece_service_recorded` event metadata. These are exact
existing source collection/field names, **not** a new workflow.

- Advanced assigned order + materialized supplier piece without a final
  matching saved receipt event or `received` marker: `needs_review`
  as a **potential supplier handoff discrepancy**, not a confirmed missing
  physical unit or accounting invoice.
- Piece marked `received` but no final event: `needs_review`.
- Final event present but saved piece status not `received`:
  `needs_review` for inconsistent event/status evidence.
- Piece marked received with matching final event but its
  `financial_invoice_created/liability_created` marker incomplete:
  `source_unavailable`, not a recommendation to post a new invoice.
- Matching markers do not create an alert; a completely separate original
  supplier invoice, receipt, and committed GL effect check is required
  before any financially conclusive claim.

**Coverage limitations:** This checks only materialized bundle supplier
pieces, not all custom-order items, unmaterialized supplier allocations,
legacy customer-order workflows, or external Salla status updates that
have not reached the saved local source. An empty saved slice cannot
certify that every customer order or supplier item was received. The
`claimed_by` gate intentionally excludes workflows without provable
assignment. `completed/delivering/delivered` here are Mezan saved
workflow stages, **not proof of physical delivery**.

Source results exclude customer/employee/supplier names, invoices,
original receipt images, payment details, and raw Salla payloads.
Reads stay bounded to 200 owner workflows, 1,000 materialized supplier
pieces, and 1,000 final events. Both sources remain `partial` and
`count=null`; no auto receiving, delivery status update, worker start,
stock consumption, invoice posting, or ledger edit is permitted.

## General expenses — 18th saved partial adapter (review only)

A new `expenses` source reader in
`backend/operational_monitor_saved_general_expenses.py` observes only
bounded, owner-scoped `financial_movements` with
`movement_type=general_expense`. The native financial writer records
`status=ledger_failed` on a reported journal failure and
`status=posted` on the source movement; after the journal write it may
record `ledger_txn_group_id`. These source states have distinct meanings:

- `ledger_failed` → `needs_review`, a **writer-reported failure**,
  not proof of a missing committed journal. Check the existing GL before
  retrying to prevent duplicate financial postings.
- `posted` with no saved `ledger_txn_group_id` →
  `needs_review` because the saved source marker lacks a group reference,
  not because the journal was definitively absent.
- `posted` with saved group ID → no metadata-only alert, but
  **does not certify matching committed journal legs**.

No original bank, supplier, employee, amount, receipt attachment,
general-ledger group, or source notes are returned by this monitor.
The source reader performs **no GL lookups** and cannot give an exact
merchant-wide count of unposted expenses, nor cover `operating_daily_expenses`,
`operating_prepaid_expenses`, or modern native expense rail sources that
are not stored in `financial_movements`. A separately reviewed exact
approved-expense-to-committed-journal comparison is required to classify
any definitive missing financial effect.

It runs only via the preexisting **default OFF** owner-bound saved-monitor
worker, no finance/web/report/sync path changes. The query has a 350-record
hard bound and 1500 ms read bound; an incomplete cursor or malformed
source fails closed instead of fabricating zero.

**Current draft-code coverage:** 25 UI sections / **18 optional partial
saved-source adapters** / **7 without one** (`providers`,
`commissions`, `payroll`, `custody`, `taxes`, `fx`, `other`).
This is not evidence of real production source completeness.

### Reconciled source-code lineage — clean review candidate, 2026-12-14

The historical stacked draft PRs #2405–#2415 were based on
`fc857990d91387d0a88869cdad3ef27ce767c8a6`, 16 commits behind
the subsequently approved `hotfix/prod-snap-meta-final` reference.

A fresh **review-only** integration branch
`review/monitor-unified-current-accounting-base-20261214` now has
**direct parent `962da517dd4da953900d609c8eb248ff45ee412c`**,
the verified newer accounting base. It reapplies **149 source-monitor
and test/documentation file changes** from the reviewed monitor stack.
The 20 changed accounting/base files and the new
`release/release-intent-v5.json` are preserved from the later base:
there were **zero path overlaps** between these two diffs.

This is an isolated code candidate, **not a release or a deployed system**.
The historical CI success of each old PR does not certify the new integration
head. Require full exact-head integration, focused monitor, finance-writer
boundary, release ancestry, browser, Mongo and security CI; **recheck the
production release branch for further advancement before any merge**.
The separate real-owner isolated-stage click-only receipt preview,
permission tests and independent before/after bank/GL/balance/monitor
fingerprints are not yet completed, nor is a separate owner approval.

Never bypass a newer-accounting-base CI failure or overwrite the
financial writer to force monitoring deployment. No production financial
posting, source scan, runtime flag change, or worker activation was made.


## Payroll liability review — 19th optional partial monitor adapter

New `backend/operational_monitor_saved_payroll.py` is a read-only
owner-scoped 350-row metadata projection of the **existing**
`liabilities` collection, limited to `kind=salary` and documented
`status=unpaid|partial|paid`. The native salary-obligation generator uses
Employee OS V2 contracts, but this monitor **does not recalculate salary
accrual**, generate obligations, or create payment entries.

- A **past-due** liability whose saved expected amount exceeds the paid
  amount → `awaiting_execution`, a payroll payment work queue, **NOT**
  evidence that a general-ledger journal is missing.
- Paid amount above expected, or advance deduction above recorded paid
  amount → `needs_review` to investigate source consistency.
- Saved status inconsistent with the native status computation from
  `expected_amount` and `paid_amount` → `needs_review`.
- Not yet due or fully settled according to saved markers → no alert;
  this does **not** verify corresponding bank payments or journal postings.

Amounts are checked as finite nonnegative exact cents and due dates as
canonical ISO dates. Owner and liability identities are validated,
duplicates and over-limit scans fail closed. The output contains only an
opaque source hash, due date, fixed review reason and status — **no**
employee identity/name, salary amount, bank account, attached receipt,
description, cash movement or GL source row.

Payroll remains **partial** with certified missing count `null` even
when the observed saved subset is empty. The legacy salary liability
source is **not** the complete modern employee payroll/finance ledger;
a future independent approved-payment-to-committed-journal check is
necessary before classifying any truly unposted payroll movement.
No new automatic payroll or financial writer condition is introduced.

This candidate is a stacked DRAFT child of clean new-accounting-base
PR #2417. Inventory of **declared adapters in code only**:
**25 UI categories / 19 optional partial adapters / 6 without adapters**:
`providers`, `commissions`, `custody`, `taxes`, `fx`, `other`.
No production worker, live source scan, journal posting, merge, or
original owner isolated-stage acceptance is included.

## Accepted provider commission source consistency — 20th partial adapter

This child introduces the strictly read-only
`backend/operational_monitor_saved_commissions.py` source adapter.
It reads only the saved owner-state
`provider_statement_reconciliation.events` accepted-event map by the
existing `operational_state_pages.read_view` path. Its source is
**approved fee evidence**, separate from the `gateway_fees` adapter,
which observes statement metadata and saved **pending reviews**.

Each accepted event has an opaque event key, provider, kind, native
currency, source file hash, normalized row fingerprint,
`covered_event` link, fee net, fee VAT and fee total. The monitor:
- Validates bounded saved event identity, source provenance and exact
  signed-cent fee amounts;
- Flags malformed source/provenance or fee components as
  `source_unavailable`;
- Flags `fee_net + fee_vat != fee_total` as `needs_review`;
- Suppresses correctly formed accepted events **without** claiming their
  financial GL fee recognition is fully verified.

The monitor does **not** read original statement bytes or committed GL
journal legs and cannot conclusively label a provider commission
`not_posted`. Refund commission credits may legitimately be negative;
their signed values are not converted to sales or payment obligations.
No amount, order or employee ID, bank account, statement reference,
original receipt or provider payload leaves the sanitized output.
The accepted-state map is bounded to 350 events; an oversized snapshot
is marked unavailable, never truncated and treated as zero.

The pre-existing optional owner-bound saved worker remains **OFF by
default**, with no new schedule, approval, mutation, financial posting
or release request. Source coverage remains *partial with count null*,
even for an empty map. Complete commission accounting requires an
independently authenticated original fee-event-to-committed-GL check.

**Current review-only code declarations:** 25 UI categories / 20 optional
partial adapters / 5 categories without adapters: `providers`,
`custody`, `taxes`, `fx`, `other`. No production activation or
real owner isolated-stage acceptance was performed.

## Employee salary advances (partial custody subset) — 21st adapter

The saved `custody` category now has a deliberately NARROW source:
`liabilities` rows with `kind=salary_advance`, projected by the
read-only `backend/operational_monitor_saved_employee_advances.py`.
The preexisting salary-advance writer records cash-advanced
`expected_amount == paid_amount`, `status=paid`,
`advance_status=open` and `consumed_amount=0`; subsequent native
salary deductions increase `consumed_amount` and may set the advance
state to `fully_consumed`.

This monitor checks only saved source consistency:
- An ordinary open or partially consumed advance creates **no alert**.
- An entirely consumed advance whose saved state is `fully_consumed`
  creates **no alert**.
- Paid amount mismatching expected, overconsumption, unusual payment
  status, or a fully-consumed/open state inconsistent with consumed
  amount → `needs_review`.
- Unrecognized saved advance state → `source_unavailable`, never
  certified zero or automatic repayment.

The advance `due_date` is written with the cash-advance event and is
**not** treated as an overdue salary or repayment deadline. This
prevents a false missing-ledger alert merely because an employee has
an outstanding valid advance.

The optional worker reads at most 350 owner-scoped saved advance
metadata rows, strips employee identities, money, account names,
bank transactions and notes from findings, and returns an opaque
hashed advance reference. It does **not** verify that bank cash was
actually transferred or a committed GL posting exists. It never
repays, deducts, approves, posts, retries or modifies advances.

**Scope limitation:** This source is a subset of `custody`.
It does **not** yet cover independent employee cash custody, custody
transfers, custody returns or receipt-backed custody expenses. Those
need their own authoritative source/GL matching before the category
can be considered functionally complete.

**Current review-only code declaration:** 25 visible categories /
21 default-OFF partial adapters / 4 without any saved-source adapter:
`providers`, `taxes`, `fx`, `other`. These counts refer to code
declarations, not deployed monitoring or proven finance coverage.


## Explicit approved supplier INPUT_VAT — 22nd optional partial adapter

The `taxes` category now has a strictly narrow source reader,
`backend/operational_monitor_saved_input_vat.py`. It observes only
real owner-scoped `mezan_supplier_invoices_v2` documents with
`purchase_tax.treatment=INPUT_VAT` and `experiment_mode=false`,
according to the existing native `supplier_native_invoice_v2.py`
contract.

That contract requires an explicitly owner-confirmed purchase-tax
`amount_halalas` (positive integer), a tax accounting entity,
an original-source evidence-file ID and SHA256, SAR currency, and
`total_halalas = subtotal_halalas + amount_halalas`. The existing
native supplier-invoice writer sets `mz2_financial_contract` and
`mz2_txn_group_id` after posting.

The monitor performs ONLY saved-source consistency review:
- Missing/malformed original evidence metadata, currency or precise
  halala amount → `source_unavailable`.
- Conflicting invoice subtotal / input-tax / total values →
  `needs_review`.
- Explicit source approval still `draft|pending` →
  `awaiting_execution` as a source workflow queue.
- Invoice marked `payable_posted` but missing the saved native journal
  group link or approval timestamp → `needs_review` (NOT certified GL
  absence and NOT a retry instruction).
- Valid saved identifiers generate no issue, **not** a verified
  tax journal debit or complete source coverage.

The worker reads **no original evidence-file content**, supplier
identity/line items, bank entries, GL journal legs, tax returns, ZATCA
filings, customer PII, or proprietary tax documents. Its public result
contains only a deterministic opaque invoice hash and fixed reason;
amounts and original source references never leave the projection.
Up to 350 real source invoices are read, bounded by owner and 1500 ms;
source truncation or malformed data fails closed rather than reporting
a certified zero.

**Important limit:** This is ONLY supplier purchase INPUT_VAT. It does
NOT cover Salla output VAT, customer refunds, employee taxes, accrued
payable VAT, sales tax returns, ZATCA submissions, or original-to-GL
full reconciliation. Those all remain separate source tasks.

This remains default-OFF review-only code on top of clean accounting
candidate #2421. The declared code inventory is **25 UI categories /
22 optional partial adapters / 3 without adapters**: `providers`,
`fx`, `other`. No production worker, tax or financial posting,
source-data mutation, or real owner stage activation has occurred.


## Stored advertising USD/SAR conversion snapshots — 23rd optional partial adapter

The new `fx` category reader
`backend/operational_monitor_saved_advertising_fx.py` uses the
existing `liabilities` source for `kind=ad_account`, created through
the native `ads_currency_routes.compute_ads_amounts` and
`liabilities_routes` contract. It checks **saved original currency,
original amount, conversion rate used at bill creation, and resulting
SAR amount** — NO market/online exchange-rate call.

- Native USD ad-account bills store positive USD→SAR
  `exchange_rate_used`; a saved currency conversion that disagrees
  beyond a 1-halala tolerance with `original_amount × rate` is
  `needs_review`. The source is for historical original bill
  arithmetic; it is NOT the user's current exchange rate.
- Native SAR ad-account bills store `exchange_rate_used=0`, because
  no currency conversion applies. This is correct, **not a missing FX
  rate**. An unexpected nonzero SAR FX rate is flagged for review.
- Legacy or incomplete foreign-currency source snapshots, nonfinite
  values, unsupported currencies or absent USD conversion rate are
  `source_unavailable`; they never become zero-cost or missing
  journal assertions.
- A matching conversion source yields no alert, **not** proof that
  bank payment, ad spend, tax, commission or GL posting reconciled.

The adapter deliberately does NOT recalculate bank commission or
expected payable amounts: those may change independently of the
original conversion snapshot and do not establish an unposted
financial effect. Original rate and principal are never overwritten.

Only a bounded 350-row, 1500ms, owner-scoped projection is read,
and results contain hashed bill IDs plus fixed category reason labels.
Customer identity, provider account, payment account, source amounts,
exchange rates, ledger entries, source attachments and bank files
are not published. The existing default-OFF saved monitor worker
is the only caller; no finance write path is altered.

**Scope limitation:** this is a narrow ad-account payable USD/SAR
source consistency reader, NOT all Salla foreign-currency orders,
non-ad FX postings, bank FX settlements, realized gains/losses,
refund exchange-rate differences or historical committed journal
verification. All these require independent authenticated original
source and booked-effect matching before any definitive money claim.

**Current review-only code declaration:** 25 visible categories,
23 optional partial saved-source adapters, 2 without saved source
adapters (`providers`, `other`). No live production monitor or
complete FX accounting scan is authorized.


## Stored BNPL provider settlement/account review — 24th partial adapter

The independent `providers` category now reuses the native **pure
read-only** `bnpl.settlements_service.compute_settlement_for_provider`
for the three supported BNPL providers: Tabby, Tamara and Emkan. That
existing function computes a projection from **local saved** merchant
payment transactions, refunds, configured or saved official provider
fees, provider-linked accounts and recorded account transfers. It does
not issue live provider API calls or post ledger entries.

The added `backend/operational_monitor_saved_bnpl_providers.py` collects
only the latest fully completed **Riyadh Monday–Sunday settlement week**
to avoid mixing incomplete current-week source facts into comparisons.
The results remain `coverage=partial` and `count=null`.

Classification is deliberately conservative:
- Native `fees_complete=false`, missing/invalid settlement totals or
  unsupported account evidence → `source_unavailable`. A missing fee
  does **not** become zero estimated commission.
- An officially sourced positive local payable without a linked
  provider account → `needs_review` of the account link; if only
  **computed/configured** fee estimates exist, `source_unavailable`
  rather than a confirmed financial problem.
- A linked official-file provider whose **weekly** projected net
  payable minus saved transferred-out amount is negative by more than
  one halala → `needs_review` of possible settlement period overlap,
  **not** proof of excess bank cash, a duplicate receipt or an unposted
  journal. A computed-only negative projection is `source_unavailable`.
- A provider without an observed conflict creates no alert; this is
  never evidence that all payment events, refunds, official statements,
  bank transfers or GL entries were fully observed.

The monitor publishes **only** the supported provider name, fixed
completed-week dates, and safe static status/reason codes. Raw provider
transactions, source amounts, customer names, linked account IDs,
bank balances and bank transfer details never enter monitor findings.
The native reader returns at most three provider summaries and each
read has a 12-second timeout; no source refresh or financial write.

**Critical scope limits:** This covers only locally available BNPL
sources and the accounts the existing computation can read. It does
NOT prove actual bank settlement, original provider source completeness,
booked accounting legs or settled cash, and it does NOT cover other
payment platforms such as Salla cards/Mada/Apple Pay or independent
bank/POS terminals. The `gateway_fees`, `settlements`,
`commissions`, `providers` and `pos_receipts` sections may observe
**different aspects of the same underlying transactions**; their
case counts must never be summed to create multiple money obligations.

**Current review-only code inventory:** 25 displayed monitor categories,
24 optional partial saved-source adapters, 1 category not connected to
a saved-source adapter (`other`). Source implementation and passed
synthetic tests are NOT real owner-verified source coverage or
accounting-system deployment. All flags remain disabled by default.

## Saved fixed-asset purchase posting metadata — 25th partial adapter

The newly declared `other` category adapter is
`backend/operational_monitor_saved_fixed_assets.py`. It is a narrow
read-only view of the existing legacy `financial_movements`
original source, specifically `movement_type=fixed_asset`.
The same native financial movement POST code also handles
`general_expense` and `supplier_invoice`; the existing writer
initially saves a `posted` source status with no
`ledger_txn_group_id`, attempts to post the original journal
and writes the group reference after confirmed success. A reported
exception sets `status=ledger_failed`.

The independent source monitor reports only:
- Saved `ledger_failed`: `needs_review` to independently check the
  original journal effect BEFORE any retry. This marker does NOT prove
  an unposted or partially committed journal.
- Saved `posted` without a journal group reference:
  `needs_review` for missing linkage metadata, NOT an automatic
  journal replay or second asset purchase.
- `posted` with a saved group marker: no metadata-only alert.
  The actual committed GL group and legs are NOT verified here.

Only owner-bound, max 350-row, max 1500ms metadata reads are used.
Source amounts, supplier, asset invoice attachment, customer,
bank account, raw reference and ledger data are omitted entirely;
public output uses opaque asset ID hashes and fixed static reasons.
Truncated, malformed, duplicated or foreign-owner data fails closed.
The existing saved monitor worker remains disabled by default.

**Critical scope**: `other` has only this narrow fixed-asset source.
It does **NOT** cover every miscellaneous journal, manual adjustment,
revaluation, migrated opening, reversal, unusual COD action, or other
financial event. Source completeness and committed journal effect
reconciliation remain unknown with `coverage=partial` and
certified `count=null`. No financial writer validations were added.

**Current review-only CODE declaration:** 25 UI categories /
25 optional PARTIAL saved-source worker adapters / zero categories
without any worker adapter declaration. This does NOT mean the
original merchant sources are exhaustively connected or that
all 25 categories detect every missed entry. The owner real
isolated staging acceptance, original-to-committed-GL matching,
full monetary source reconciliation and production activation
remain separate unfinished requirements.
