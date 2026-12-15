# Manual courier receipt acknowledgement ≠ financial posting

**15 Dec 2026 | Review-only, default OFF | approved accounting base `822e8097`**

## New approved original accounting contract #2446

The approved original `operational_manual_receipt_review.approve` records one authenticated employee/owner receipt acknowledgement with `approval_policy=employee_manual_receipt_approval_v1`. The original `store_delivery_payment_reviews` row becomes `status=approved`, `financial_source=manual`, `manual_approval_event_id=<original sealed event>`, and `accounting_posting_status=queued`. The original `operational_driver_review_events_v1` decision is durably inserted with `posting_status=queued`, `fact=null`, signed by `decision_seal`.

Later, the **existing** original `operational_manual_receipt_worker` may process this exact acknowledgement:
- `queued` — approval recorded; **no posted financial effect has been established**.
- `pending_accounting` — original worker attempted/held the financial posting or could not establish financial source. **Needs independent review**, never an automatic repost or a certified missing journal.
- `posted` — original saved operational bank incoming movement or POS receivable may exist and must be verified independently against the posted fact, source decision and responsibility release. Even if matched, this is **not an external bank settlement or a native V2 sealed journal**.

Native Accounting V2 receipt approvals and the historical older synchronous operational review path are independent; neither can be inferred from this manual decision status. A UI `approved` label is intentionally not equivalent to financial accounting completeness.

## New independent one-review observer

`backend/operational_monitor_one_manual_driver_receipt.py` is **not mounted** into FastAPI, accounting, finance reports, startup loops, or source-monitor worker. It is strictly opt-in through `MEZAN_MONITOR_ONE_MANUAL_COURIER_RECEIPT_READ_ENABLED=1` on an independently authorized isolated stage; default OFF performs zero auth or Mongo reads.

It requires exact server-bound `owner_id` and independently obtained `bound_owner_id`, fresh owner authorization before and after, and one explicit review ID. It reads a bounded projection of the original owner review, the exact owner-bound `manual_approval_event_id` decision including its **original signed source snapshot** (needed for the canonical `decision_seal` calculation), and only when the original status is actually `posted` reads the canonical owner financial state via `read_financial_position_state` and validates its source-linked effect through original `validated_review_facts` and courier responsibility release. Owner source/decision are reread after fresh authorization; a verified effect also gets a second snapshot/fingerprint consistency check. Missing/ambiguous or changed data fails closed.

**The original event read is private and bounded:** original snapshot may contain receipt URLs, staff notes or bank account identifiers that the immutable decision seal covers. The module DOES NOT return/log any of them or pass them to an LLM; only a constant status, opaque digest, and `coverage=partial`, `count=null`, `external_bank_or_pos_settlement_verified=false`, `one_native_v2_journal_verified=false` and no-write flags leave the isolated proof.

The module does not call the existing `approve`, `process_one` or `start_worker`, cannot create another receipt or monetary effect and does not retry queued work.

## Test and release boundaries

- Focused synthetic tests isolate the monitor's read, owner binding/revocation, event seal, original source fields, queue/hold/posted classification, bank/POS effects, changed source/snapshot, duplicate events, default-OFF and non-disclosing output.
- **Disposable real-Mongo acceptance** in `backend/tests/test_mz2_monitor_one_manual_driver_receipt_mongo.py` calls the existing original `approve` and `process_one` **only inside a UUID-named localhost Mongo test database** to create synthetic `queued`, `posted` bank/POS and `pending_accounting` scenarios, then verifies the independent read-only monitor left all source/GL/bank/monitor fingerprints unchanged. This is an original-writer **test fixture**, not an actual owner deployment or original bank settlement.
- Full exact-head CI, finance writer/current release-branch lineage and explicit owner isolated-stage with real original review, receipt, event, operative ledger, bank statement, source-movement and monitoring before/after fingerprints must all be independently verified. Missing actual owner-stage proof is a **release block** in #2436, even if every synthetic test succeeds.
- A partially observed 25-category monitor is never a complete merchant accounting system, never a certified count of missing entries and never permission to replay a queued approval or force financial posting.

**No merge/deploy, real-owner production data contact, new worker activation, financial writer/balance modification, receipt approval or journal replay is authorized by this code review.**


## Partial monitoring cards for approved driver and POS receipts

The existing default-OFF saved-source worker reads the original `store_delivery_payment_reviews` projection, **not** the event or bank ledger. The monitor-only `operational_monitor_saved_driver_receipts.py` now recognizes the new policy and shows a *partial* status:
- Original saved `approved`, `manual_approval_event_id` with valid digest shape, `financial_source=manual`, `accounting_posting_status=queued` → `awaiting_execution`. This signals only a saved source status, not an authenticated signed decision.
- Same manual approval in `pending_accounting` → `needs_review`. The ordinary accounting worker remains the sole authorized writer/retry mechanism.
- Manual approval marked `posted` and `financial_source=operational` → `source_unavailable` pending separate one-effect verification; never a certified successful posting from the status field alone.
- Inconsistent original status/linkage → `needs_review`; historical non-manual approvals retain the prior `approved_receipt_effect_not_checked` caution.

The POS receipt category shares the **same original review ID** and simply carries over `awaiting_execution`/review statuses. That second card is a second view, NOT a second receivable, journal or bank movement. The saved-source projection excludes receipt bytes/URLs, customer contact, free-form notes and bank details; no new workflow, source read, posting validation or financial balance refresh is introduced.


## Original receipt/bank provenance hardening — 15 Dec 2026

A manually acknowledged review's original signed `review_snapshot` also saves the **receipt reference** and the **selected bank account ID**, which are security- and accounting-significant even though the monitor never displays them. The one-record stage observer now reads both as owner-bound private scalar metadata and requires exact equality with the immutable decision snapshot, rather than accepting a changed source token or different receiving account because the order/amount matched.

The existing original `process_one` stores a `posting_result` with the **same event ID** and, only when `posted`, one matching original `movement_id` (bank) or `obligation_id` (network). The observer now matches these three identities to the signed event's selected saved operational effect; for `pending_accounting`, the original result must identify that pending event and must not claim any bank/POS effect. Any discrepancy becomes `needs_review`, never automatic retry or `not_posted`.

Focused tests additionally reject tampered source references and wrong event/movement/obligation IDs. Disposable real-Mongo negative tests alter only test data **after** the authentic original reviewer/worker created the source, then verify the observer reported review-required with unchanged before/after hashes for all collections. None of the private references, financial amounts, receipts or bank labels is returned in monitor responses.

**These safeguards do not replace independent original-owner stage/statement acceptance. Monitor and all native finance writers remain default-OFF/unchanged.**
