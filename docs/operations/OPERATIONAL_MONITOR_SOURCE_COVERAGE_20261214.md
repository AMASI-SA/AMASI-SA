# Monitoring source-coverage audit — review-only (2026-12-14)

This is a **stacked review**, not an active deployment. Issue #2407
tracks the 13 originally uncovered categories. Parent draft #2405 contains
the owner monitoring UI/receipt preview; draft #2408 adds the static source
coverage guard. The child supplier-payments adapter is NOT an accounting
writer and cannot start its own worker.

## Current source categories in this child candidate

- UI taxonomy: **25 categories**, in six navigation groups.
- **14 declared partial saved-source adapters** in the optional worker.
- **11 still without that worker adapter**: `inventory`, `pos_receipts`,
  `providers`, `gateway_fees`, `commissions`, `expenses`,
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
`certified_missing_count` values remain null. The 11 still-unconnected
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

With `advertising` included, the **remaining 11 categories without
a declared saved-source worker adapter** are: `inventory`,
`pos_receipts`, `providers`, `gateway_fees`, `commissions`,
`expenses`, `payroll`, `custody`, `taxes`, `fx`, `other`.

The adapter exists **only in a stacked draft review**. No stage/production
worker has been activated and no full financial reconciliation is certified.
