# Native V2 courier accountant approval → one sealed journal: independent monitor

**15 Dec 2026 | Strict review-only DRAFT | default OFF | no live financial access**

## Separate financial authority

The approved original `accounting_driver_payment_review.review_driver_payment` posts exactly one **native accounting V2 journal** in the same original owner transaction as an approved **bank_transfer** or **card_terminal** courier receipt. This is a different ledger path from the older **operational** approved review and the newer **employee manual ACK → worker** path (introduced by accounting #2446). Do not use their statuses or evidence gates interchangeably.

The native approved `store_delivery_payment_reviews` row carries `financial_handoff_status=posted`, original `financial_event_id` and `financial_txn_group_id`. The original decision in `mz2_shipping_native_events_v2` is sealed with its native deterministic digest and records the **review/idempotency key, owner, assignment/order, courier, exact amount, method, bound receipt reference, financial destination and journal group**. A linked `store_delivery_receipts` row carries the exact `financial_txn_group_id` and SHA-256 digest of the bound attachment.

The journal is sealed by the canonical `accounting_ledger_v2.read_bounded_verified_journal_v2` and `has_bounded_journal_reversal_v2` readers. Its **exact two legs** are:
- **Debit** to the verified destination: native bank main or a distinct native `pos_receivable` identity.
- **Credit** to original driver `store_driver / original driver_id / cod_receivable`.

The original bank transfer approval also links one `mz2_daily_movements` record marked `accounting_posted` with exactly the same event and journal group. POS approval **is a receivable, not a bank deposit**; a later POS-to-bank settlement has its own separate native journal and must not be counted twice.

## New independent one-record probe

`backend/operational_monitor_one_native_driver_receipt_v2.py` is explicitly unmounted, unscheduled and **default OFF** through `MEZAN_MONITOR_ONE_NATIVE_DRIVER_RECEIPT_V2_READ_ENABLED`. It never calls native approval, journal posting, financial refresh, worker, retry or replay; it has no FastAPI route.

It requires a fresh original owner authorization **before and after**, an independently obtained server-bound owner ID and exactly one original saved review ID. Reads are owner-filtered and capped at two rows for all source references, plus the bounded canonical V2 group/leg/audit and reversal reader. The original signed event is read privately in full solely to recompute its original seal. Receipt projections exclude attachment bytes and URL, customer/contact details, and bank images. The output exposes only an opaque source digest and constant status/kind booleans, never any original IDs, amounts, bank account labels, receipt references or source notes.

Before returning `one_native_v2_journal_verified=true`, the monitor must match original review, receipt, sealed native decision and its journal, original reviewer idempotency key, owner/order/courier/destination, exact amount in halalas, native journal timestamp and **two exact debit/credit legs**. For bank-transfer receipts it also checks the originally accounting-posted imported bank movement's source link. Native V2 journal reversal, invalid leg, wrong owner/status/reference, duplicate source, or inconsistent source/ledger read produces `needs_review` or an explicit fail-closed error. A second owner-authenticated read of original source, receipt, decision, bank movement and canonical sealed journal prevents certifying a changing snapshot.

Even a successful result remains `coverage=partial`, `count=null`, `original_source_full_inventory_verified=false`, `committed_gl_full_inventory_verified=false`, `external_bank_or_pos_settlement_verified=false` and `original_receipt_bytes_verified=false`. The source writer verified the receipt bytes originally; the monitor **does not** reread them. This proof establishes a single recorded journal at one observation time, not any merchant-wide completeness, payment provider settlement or direct confirmation with the external bank.

## Test, stage and release boundaries

- Focused synthetic tests cover bank/POS debit-credit identity, original review/receipt/decision seals, event/journal idempotency, exact amounts and timestamps, bank posting link, reversal and corrupt journal, disabled flag, duplicate original source, owner isolation/revocation, changing data and private data not returned.
- Dedicated **disposable real Mongo** acceptance tests invoke the **existing native original accounting reviewer** in a UUID temporary localhost replica-set database, then call the **new read-only** probe, capture all collection hashes before/after, test deliberate receipt/event/bank tampering, revoked/foreign owner, and default OFF. Fixture-only ledger writes are confined to the disposable test database and intentionally never run on production.
- The independent owner-stage requirement #2436 additionally requires private genuine original records and a verified isolated backup plus before/after native journal/audit and original receipt/bank/supplier/monitor source fingerprints, actual role denials and separate externally sourced bank reconciliation. This testing is **not performed** by a synthetic CI or metadata-only evidence validator.
- The approved accounting base including #2446 must be preserved. This observer never introduces a new writer or financial business gate, and the 25-category monitor remains **partial**, not an authoritative total of all missing postings.

**Hard block: NO merge/deployment, original production owner data access, financial posting/replay/retry, automatic flag/worker activation, bank account or ledger mutation under this review.**


## Strict read-only index precondition

The canonical native V2 bounded journal and **reversal** readers enforce fixed covered indexes on group/ledger/audit collections and never create them during a read. A review-only probe must report `needs_review` if the required original indexes are absent; absence of an index is **not** evidence a valid journal or reversal is absent.

The disposable Mongo acceptance now explicitly calls `accounting_ledger_v2.bounded_order_evidence_indexes_v2(db, install=True)` only in its UUID-named localhost test database, *before* generating its synthetic original native courier approval. The upstream original native shipping fixture installs ordinary V2 ledger indexes, which need not include the distinct bounded reversal evidence index. This test-only setup never changes the monitoring observer or the original accounting writer, nor does it contact or install indexes in the live owner database.

An independent stage operator must verify any existing indexes in a genuinely authorized clone and separately approve any schema operations outside this review; the monitor does not install them automatically. Never weaken the bounded reader, skip reversal checks or infer completed accounting from source approval merely to make a test pass.

## Final owner authorization after bounded evidence reads

The standalone observer rechecks owner authorization after both source/journal readbacks and their consistency comparison, immediately before returning the proof result. Its intermediate authorization check remains before the second readback, so an already revoked owner cannot start that second observation. Revocation during the final journal or reversal read must also reject the result, including bank and POS receipts. This is a read-only authorization check; it adds no route, worker, financial write or monitor activation.

Four deterministic synthetic regression cases revoke permission inside the final canonical journal or reversal read for both payment methods. They must reject the result and preserve all synthetic source records. These tests do not perform the independently required original-owner acceptance in #2436.
