# Monitoring source-coverage audit — review-only (2026-12-14)

This is a **stacked review**, not an active deployment. Issue #2407
tracks the 13 originally uncovered categories. Parent draft #2405 contains
the owner monitoring UI/receipt preview; draft #2408 adds the static source
coverage guard. The child supplier-payments adapter is NOT an accounting
writer and cannot start its own worker.

## Current source categories in this child candidate

- UI taxonomy: **25 categories**, in six navigation groups.
- **17 declared partial saved-source adapters** in the optional worker.
- **8 still without that worker adapter**:
  `providers`, `commissions`, `expenses`,
  `payroll`, `custody`, `taxes`, `fx`, `other`.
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
