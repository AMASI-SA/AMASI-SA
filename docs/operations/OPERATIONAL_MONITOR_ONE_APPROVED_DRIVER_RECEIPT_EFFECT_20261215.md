# One approved driver receipt to original operational bank/POS effect

**15 Dec 2026 | Strict DRAFT | default OFF, read-only | #2407 source-effect gap**

## Precise original writer boundary

The existing `operational_driver_payment_review.py` accountant approval may create either:
- **bank_transfer:** one saved *operational* incoming bank movement linked to the approved driver-review fact; or
- **card_terminal (شبكة):** one saved *operational* POS receivable obligation linked to that same approved fact.

It does NOT itself prove an external bank deposit has cleared or that a **native Accounting V2 GL journal** was posted. Native V2 approved driver receipts follow a different financial path, and this new proof deliberately **does not certify them**.

The existing 25-category saved-source monitor currently displays approved driver receipt reviews as `approved_receipt_effect_not_checked`, rather than asserting a missing journal. The new standalone `backend/operational_monitor_one_driver_receipt_effect.py` is an **owner-only, one-review, explicit opt-in drilldown**; it does NOT modify the saved adapter, release a receipt, post money, rewrite historical events, or run in a worker.

## Original source identity and safety contracts

1. Flag `MEZAN_MONITOR_ONE_DRIVER_RECEIPT_EFFECT_READ_ENABLED=1` is required **only on a separately owner-authorized isolated staging process**. Default OFF returns immediately with no DB or owner-auth reads.
2. Require server-bound `owner_id`, independently obtained `bound_owner_id`, fresh owner authorization before/after, and one original `store_delivery_payment_reviews.id` ID.
3. Exact owner-scoped, 2-row-overflow-guard reads of the saved approved review metadata; a **bound approved** receipt selected by the same owner/driver/assignment/token; and the original sealed `operational_driver_review_events_v1` decision selected by its recorded `operational_event_id`. The receipt projection excludes image bytes, URLs, bank messages, phone and customer information. The decision metadata is checked against its original immutable seal and original decision→review→fact links.
4. Read the **existing canonical saved operational financial state** using `read_financial_position_state`; use the current `validated_review_facts` original validator, including its bank movement/POS receivable effect checks and the courier responsibility release proof. Do NOT reproduce or approximate the ordinary financial writer's accounting rules or treat a review status as booked cash.
5. Recheck owner permission and the same source/receipt/decision plus the selected saved state revision and matched effect on a second read. Any source change aborts. Bounded one-proof state processing requires no more than 1,200 saved approval facts or 3,000 saved movements; oversized/ambiguous results are review-required.
6. Output is a nonreversible opaque source digest and constant `verified_partial`/`needs_review` codes with effect kind. It never emits raw IDs, amounts, receipt attachment hash, bank account, customer identifiers, notes or downloaded bytes.

When one proof matches, `one_saved_operational_effect_verified=true` means ONLY that this original approved review and its saved operational bank/POS effect match in the inspected snapshot. It always keeps `one_native_v2_journal_verified=false`, `original_receipt_bytes_verified=false`, `external_bank_or_pos_settlement_verified=false`, `coverage=partial`, `count=null`, `original_source_full_inventory_verified=false` and `committed_gl_full_inventory_verified=false`.

## Tests and explicit gaps

- Synthetic focused tests cover bank vs POS saved effect, default-off, other owner, revocation, source/receipt/decision mismatch and changed snapshots, receipt cardinality >1, exact private-field projections and non-leaking public results.
- The independent **disposable real-Mongo** acceptance now invokes the **actual existing** `operational_driver_payment_review.review_payment` writer to approve one synthetic driver bank or POS receipt inside a fresh UUID-named localhost replica-set database, then reads it using the new **read-only** probe and the canonical saved operational state/effect verifier. Its original fixture writes are restricted to the disposable test database; it checks a deliberately tampered saved bank movement, a mismatched receipt digest, revoked/foreign owner, default OFF, and identical before/after DB fingerprints of every collection during the new monitor read. This is a genuine native **test fixture** but is still NOT an original-owner isolated-stage acceptance or actual external bank settlement; no test calls a production approval/payment API.
- A real authorized isolated stage must authenticate owner and review/journal read permissions, verify one original bank or POS fact and the source receipt/decision, check private before/after hashes for review, receipt, event, operational state, original financial ledger, bank and monitoring sources; verify cross-owner/permission revocation, no automatic worker, and flags reset OFF. External bank statement matching and native Accounting V2 receipt posting remain separately unverified.

**Hard block:** No merge, deployment, source scan activation, new FastAPI route, accounts/balance mutation, driver receipt approval, financial posting, retry/replay, worker startup or contact with original production owner database is authorized by this review. Preserve the already approved courier responsibility display-name fix and existing account/writer behavior.
