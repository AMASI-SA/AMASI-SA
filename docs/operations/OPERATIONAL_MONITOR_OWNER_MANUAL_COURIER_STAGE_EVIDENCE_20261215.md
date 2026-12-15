# Manual courier receipt — independent owner-stage *metadata* acceptance

**15 December 2026 | DRAFT | standalone, offline, no original owner access | issue #2436**

This reviewer exists because the approved original #2446 receipt workflow has two **different** financial events: durable employee **acknowledgement**, then an **independently posted operational bank or POS effect**. A saved `approved` receipt means neither external bank clearance nor native V2 journal posting.

The new offline `backend/operational_monitor_owner_manual_courier_stage_evidence.py` extends the existing separate *three-financial-effect* owner-stage validators. **It does not replace, weaken or combine** the three earlier supplier VAT, legacy expense and native supplier-payment source-to-GL probes. It validates sanitized proof **structure only** for exactly two manual courier receipt cases, plus one explicitly optional third observation:
- **One original queued acknowledgement**: `awaiting_execution`, `accounting_posting_status=queued`, `financial_source=manual`, signed original decision, saved receipt and receiving bank reference parity, **no posted financial effect**. This is not an error and is never certified `not_posted`.
- **One original posted operational effect**: `verified_partial`, signed decision and original `posting_result.event_id` + exact bank `movement_id` **or** POS `obligation_id`, verified via the existing canonical `validated_review_facts` and courier-responsibility release. The effect kind is exactly `saved_operational_bank_movement_unmatched_statement` or `saved_operational_pos_receivable`. No native V2 GL posting, original receipt byte verification, provider settlement or external bank statement clearance is claimed.
- **Optional one original pending_accounting hold**: `needs_review` with the same saved decision and no bank/POS effect, if one genuine original source exists. If unavailable, `pending_accounting=null` is allowed, but the CLI reports `pending_case_included=false`. Never create or replay a financial job to fabricate one.

All fields are **untrusted self-reported operator assertions**. A passing structural schema does not authenticate the owner, the source backup, a signed original decision, its checksum, an original bank statement, the underlying receipts, or the `posted` effect.

## Required private evidence

An **independent, appropriately authorized owner-stage operator** must verify the exact current candidate head, approved accounting parent, immutable backup identity and tenant authentication, role/permission revocation, three one-effect historical records in the earlier checker, and these two manual receipt samples. The operator must select genuine preexisting original source records on an **isolated clone**; do not invoke the original `approve`, `process_one`, native source scanner, retry or worker in the owner's production database.

The manual reviewer schema requires one **before** and one **after** bounded SHA-256 digest and row count for each of **21 original source collections**: `store_delivery_payment_reviews`, `store_delivery_receipts`, `operational_driver_review_events_v1`, `store_delivery_collections`, `store_delivery_assignments`, `unified_orders`, `operational_balance_states_v1`, `operational_balance_receipts_v1`, `operational_balance_operation_claims_v1`, `operational_driver_bank_files_v1`, `operational_driver_bank_movements_v1`, `operational_driver_bank_imports_v1`, `mz2_daily_movements`, `mz2_daily_movement_files`, `accounting_source_files`, `accounting_journal_groups_v2`, `accounting_general_ledger_v2`, `general_ledger`, `accounts`, `operational_accounting_monitor_headers_v1`, `operational_accounting_monitor_items_v1`.

These are *original* collection names validated against the current accounting/courier writer source. A digest must be computed privately using deterministic full source ordering and independently verified content and row count. A changed hash indicates an **inconclusive** experiment, potentially due to a legitimate concurrent writer, not proof that the monitor posted money. Unavailable or incomplete original-source inventories are never zero.

The sanitized document must include exactly the `TOP_FIELDS`, `OWNER_FIELDS`, `FLAGS_FIELDS`, `PROBES` and snapshot fields from the code. It may contain **only** booleans, fixed status/scope strings, a selected bank/POS *category*, one global candidate/head SHA, an approved base SHA and SHA-256 digests/counts. Do **not** include raw receipt references, original financial account identifiers, customer names/phones, payment amounts, bank statement images/bytes, owner cookies, source snapshot rows or note text. If a collection is empty, the independent operator must privately verify the empty inventory; the checker does not authenticate its origin.

For a genuine original owner's acceptance, the stage operator additionally must prove authorization with the real server-side access layer and prove staff/foreign-owner/revoked-owner denial, before and after. An unmounted standalone module has no HTTP route, so do not invent a `403` HTTP response for its invocation. Verify production monitoring flags OFF, stage flags OFF after observation, no monitor worker started, no original receipt approval or posting triggered, and exact original financial writer/ledger integrity against before/after captures. The receipt-preview click-only HTTP acceptance is a **separate** contract.

## Private offline metadata-only command

```sh
PYTHONPATH=backend python -m operational_monitor_owner_manual_courier_stage_evidence \
  --evidence /private/stage/sanitized-manual-courier-ack-effect.json \
  --expected-sha EXACT_CURRENT_40_CHARACTER_MONITOR_HEAD \
  --expected-accounting-base-sha EXACT_CURRENT_40_CHARACTER_APPROVED_ACCOUNTING_HEAD
```

Even a passing metadata shape returns:

```json
{"status":"structure_valid_manual_verification_required","real_owner_stage_independently_verified":false,"deployment_authorized":false}
```

The actual output also includes `pending_case_included` and `reason_codes`. Duplicate JSON keys, oversized inputs, NaN, unexpected fields, missing or changed protected source snapshots, unsafe posting or flag states, a `queued` proof falsely claiming an effect, a `posted` proof missing the original result/effect identity, or a `pending_accounting` proof implying a completed journal must be rejected.

**This validator never connects to Mongo, HTTP, a bank, Salla, original owner records or the financial writer; never authorizes deploying or switching on an observer.** #2436 remains release BLOCKED until privately authenticated stage evidence and separate owner release approval. The 25 saved monitoring categories are partial by design; passing two manual examples is not complete reconciliation.
