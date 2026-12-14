# Owner-stage one-effect financial readback evidence — offline structure review

**14 December 2026 | DRAFT only | companion to #2436 | never an authorization to deploy**

This is an **additional** strict metadata checker for real-owner isolated-stage *one invoice VAT* and *one legacy general expense* readback. The existing `operational_monitor_stage_evidence.py` checks owner-click provider-receipt pagination; it **does not** attest VAT or legacy expense source-to-GL. Keep the two evidence reviews distinct.

## What the new verifier does and does not do

`backend/operational_monitor_owner_effect_stage_evidence.py` is a pure, offline closed-schema JSON inspector. No network, production access, Mongo read, source fetch, file upload, browser login, feature flag change, worker activation or accounting write is present in it. It rejects missing/extra fields and unsafe claims, and checks structural consistency of **one** VAT/V2 journal proof and **one** legacy expense/GL proof, including an explicitly opt-in **one saved bank-cash mirror** only if the original expense is paid from a bank account.

**It cannot authenticate the submitted evidence.** Values such as `readonly_capture_attested`, `server_bound_owner_authenticated`, and `bank_paid_expense` are untrusted fields. Only an independently authorized reviewer, using a real owner session and separately verified original private stage captures, can attest that the booleans, source selection and hashes are true. Never take those fields from a client, an LLM assertion or this repository's own fixture. A syntactically valid handoff is **not stage acceptance, not external bank settlement, not a completed source/GL inventory, and not release approval**.

## Private stage evidence collection requirements

Before any probe, an independent stage operator must pin the **current full PR head and approved accounting parent**, compare their ancestry at the time of review, confirm source snapshot / backup identity and authenticate the owner's journal-view permission from the server. The stage must be separately isolated, and the production original database must not be contacted. Do not freeze or block the normal financial writer to make fingerprints stable.

The operator must privately calculate sorted deterministic SHA-256 content fingerprints and bounded row counts **before and after** for the following *14 actual collection names*: `mezan_supplier_invoices_v2`, `mezan_supplier_receiving_sessions_v1`, `accounting_journal_groups_v2`, `accounting_general_ledger_v2`, `accounting_audit_log_v2`, `financial_movements`, `general_ledger`, `account_transactions`, `accounts`, `operational_balance_states_v1`, `operational_balance_receipts_v1`, `operational_balance_operation_claims_v1`, `operational_accounting_monitor_headers_v1`, `operational_accounting_monitor_items_v1`. No full row content, IDs, contact data, balances, financial amounts, bank messages, signed PDFs, receipt images or hashes of individual sensitive documents should leave the private stage.

The independently approved stage operator then selects exactly:
1. **One genuine finalized native supplier purchase INPUT_VAT invoice** and compares its source and receiving session against the original immutable V2 journal using the existing standalone default-off probe. Evidence must indicate `one_journal_verified=true` with partial coverage and no writes.
2. **One genuine posted general expense** and checks its original legacy `general_ledger` debit/credit group with exact amount and entity shape. If it is paid from an account, explicitly enable the separate cash mirror **only in stage** and verify one original saved `account_transactions` cash-out row. The legacy result must keep `sealed_journal_verified=false` and `bank_statement_or_balance_verified=false`. A custody-funded or credit-only expense must not claim a bank cash mirror was checked.

The operator must test foreign-owner binding rejection and permission revocation in the *real authorization layer*. The VAT and expense standalone modules are **not HTTP endpoints**; do not invent `403` HTTP statuses for an unmounted route. The existing receipt-preview HTTP route has separate tests for 403. Require no raw evidence disclosure upon denial. Recheck source and GL after each probe, restore stage flags OFF, confirm workers/replay/financial writers were untouched, and check all 14 private collection fingerprints are unchanged. If a legitimate concurrent writer changes a fingerprint, mark the attempt **inconclusive**, not `monitor caused mutation` and not `PASS`.

## Closed JSON schema

The handoff must include *only* `schema`, `candidate_sha`, `accounting_base_sha`, `environment`, `synthetic_only`, `production_contacted`, `readonly_capture_attested`, `sanitization_attested`, `owner`, `flags`, `probes`, `immutable_before`, `immutable_after`, with `schema=mezan-monitor-owner-effect-stage-evidence-v1`. The nested field sets are defined exactly in the module constants `OWNER_FIELDS`, `FLAG_FIELDS`, `VAT_FIELDS`, `EXPENSE_FIELDS`. These are only sanitized result flags and collection digests/counts, **not a schema for exporting original source documents**.

For the expense proof, `bank_paid_expense` is a private operator assessment of the original source's payment method. If it is `true`, both `one_bank_cash_mirror_checked` and `one_bank_cash_mirror_matched` must be `true`. If it is `false`, both must be `false`. Never treat a saved bank-cash row as an actual bank statement deposit/withdrawal.

Local private CLI usage, only after the independent evidence has been collected:

```sh
PYTHONPATH=backend python -m operational_monitor_owner_effect_stage_evidence \
  --evidence /private/stage/owner-one-effect-evidence-sanitized.json \
  --expected-sha EXACT_40_CHARACTER_CANDIDATE_HEAD \
  --expected-accounting-base-sha EXACT_40_CHARACTER_ACCOUNTING_PARENT
```

Even a valid structure returns `structure_valid_manual_verification_required`, `real_owner_stage_independently_verified=false` and `deployment_authorized=false`. It never generates an approved release status. Duplicate JSON keys, unknown/extra fields, nonfinite numeric values, oversized inputs, changed/incomplete protected snapshots, switched-on workers, writing/replay claims, any "full inventory" claim or a mismatched one-record proof are rejected with **reason codes only**, without copying input values to logs.

## Immutable release gates

At the time of stage execution, recheck **18/18 exact-head CI workflows, approved accounting-base ancestry, immutable backup identity, all stage flags restored OFF, actual session authorization, independent before/after hashes, receipt-preview acceptance if in scope, and explicit separate owner release approval**. Code-level `1315/1315` tests or a passing disposable Mongo do not substitute for any real-owner stage check.

**Do not deploy either this independent checker or a monitoring worker automatically. Do not merge this review branch merely because its offline synthetic tests pass.**
