# One saved supplier payment to sealed native V2 journal — independent review

**15 December 2026 | DRAFT, default OFF | never a release or finance writer**

## The original source and accounting contract

The existing `supplier_payment_service.py` is solely responsible for posting supplier payments and uses an original `mz2_supplier_payment_operations` record. A successful operation (`status=succeeded`) stores one `txn_group_id`, its original `supplier_entity_id`, the request's exact amount and bank account ID, plus the backend V2 status. The writer calls `accounting_ledger_v2.post_journal_v2` to post exactly two legs for the same payment ID: a **debit** to supplier payable and a **credit** to the named bank main sub-account. Source + journal + operation result are produced inside an authorized existing accounting transaction.

The optional, independent `backend/operational_monitor_one_supplier_payment_gl.py` performs a **one-owner, one-payment read-only diagnostic** that:
1. Requires exact server-bound owner identity, fresh authorization, a single owner-bound operation ID of the original `supplier-payment:<sha256>` shape, and an explicitly enabled stage-only flag `MEZAN_MONITOR_ONE_SUPPLIER_PAYMENT_GL_READ_ENABLED=1`. With the switch OFF, zero database or authorization reads occur.
2. Selects only a restricted projection of one original supplier operation: status, owner, source and group references, request amount and bank ID, result group/owner/supplier identity. **No original request notes, supplier names, bank messages or payment attachments are projected.**
3. Uses the **canonical** `accounting_ledger_v2.read_bounded_verified_journal_v2` and `has_bounded_journal_reversal_v2` original readers. A successful result verifies the native V2 immutable journal/audit, no reversal, original idempotency and supplier operation IDs, and exactly two ledger legs with their source-linked entities, expected sides and amount in integer halalas.
4. Rechecks owner authorization, original saved operation fingerprint and canonical ledger hash to detect read-time source/journal changes. Any missing/invalid/unavailable/reversed source or group returns `needs_review` or aborts; **never** invents a `not_posted` result or automatically retries a payment.
5. Emits only an opaque deterministic source hash and constant status/reason flags. It never publishes bank account, supplier entity, original payment amount, private IDs, audit proof, source notes or original documents.

A match proves **one** source operation is linked to **one** consistent sealed V2 supplier payment group at the checked moment. It does not prove any bank statement debit, complete provider transfer inventory, supplier balance reconciliation, complete supplier operation inventory, or a globally certified count of missing postings. `coverage=partial`, `count=null`, `bank_statement_or_balance_verified=false`, and `committed_gl_full_inventory_verified=false` always remain.

## Test isolation and release gates

- Focused synthetic unit tests cover exact supplier/bank legs, source amount/currency/identity, reversal, missing group/operation, changed source/journal, rejected other-owner/revoked owner, private data leaks, bounded query projection, default OFF and no writes.
- Disposable **local Mongo only** tests use the existing native V2 opening fixture to create an original synthetic supplier payment journal and operation, then verify success, tampered bank credit, foreign owner, permission revocation and default OFF; independently recorded fingerprints for original operation/GL/audit/account balances/monitoring collections must remain unchanged before/after the probe. Fixture writes are limited to a UUID temporary Mongo database on `127.0.0.1:27306`.
- The dedicated Mongo CI workflow invokes this test alongside the original supplier VAT/legacy expense acceptance, not as part of the production application.
- **Important:** the stricter canonical bounded V2 reader requires relevant indexes; isolated disposable test setup may install test-only indexes. Never install indexes or perform schema mutations to an owner production DB under this monitor task.
- Owner stage testing must be a separately authorized, private, read-only process with real original transactions, valid backup identity, immutable before/after source/GL/bank/monitor fingerprints and an actual server-bound owner session. The existing owner-stage acceptance task is #2436 and does not yet include a real payment test unless separately reviewed.
- This diagnostic is NOT attached to any FastAPI endpoint, monitoring UI, financial writer, on-startup worker or scheduler. Do not activate any environment flag on a production process to satisfy a test.

**No merge, deployment, payment retry, release activation, journal insertion, receipt approval or balance change is allowed without a separate owner review and all current exact-head acceptance results.**

## Exact Saudi payment-date to sealed effective-at reconciliation

The original supplier payment writer converts the approved `request.payment_date` business date to **00:00 Asia/Riyadh** and then to **UTC** for `effective_at`, before calling the original native V2 posting function. The V2 header stores a canonical fixed-width UTC ISO timestamp, while the saved `metadata.accounting_at` may carry an equivalent timezone-offset timestamp.

This independent monitor now checks both sealed group `effective_at` and original group `metadata.accounting_at` against the canonical UTC instant derived from the saved payment date. This prevents certifying a payment group whose amount and account happen to match but whose actual accounting date differs. A legitimate Riyadh midnight is 21:00 UTC on the preceding calendar day (at the current +03:00 fixed offset). Never compare the request date directly against a UTC calendar date, or rely on the host machine timezone. Missing/malformed dates or timestamps fail closed to `needs_review`, **not** `not_posted`. This check does not alter accounting periods, posting cutoffs or financial writes.

Extra tests cover valid Saudi/UTC conversion, wrong source date, stale group effective-at, mismatched or timezone-naive `accounting_at`, malformed metadata, and a deliberately modified saved payment date in a disposable real-Mongo source after a native V2 journal was created. Owner-data stage acceptance remains independent and unperformed.
