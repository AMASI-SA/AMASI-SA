# Independent owner-stage handoff: exactly three one-record financial proofs

**15 Dec 2026 | DRAFT only | continuation of #2436 and #2442.**

The existing owner-stage metadata checker `operational_monitor_owner_effect_stage_evidence.py` validates exactly two review-only, owner-authorized, isolated-stage proof shapes:
1. One finalized native supplier INPUT_VAT invoice with its source-linked **sealed V2** journal debit.
2. One posted general expense linked to an exact **legacy general_ledger** balanced group, plus one exact saved bank-cash movement when funded from a bank account.

The newer supplier-payment monitor can also verify one successful original saved `mz2_supplier_payment_operations` payment against a canonical sealed native V2 journal, exact supplier payable debit/bank credit, original SAR amount in integer halalas, **and original Riyadh business date converted to the V2 UTC effective-at**. Its result is partial-only and does not prove actual bank clearing.

## What changed

A **separate versioned, purely offline validator** `backend/operational_monitor_owner_three_effect_stage_evidence.py` now checks metadata for **all three** one-record proofs; the original two-proof schema remains unmodified. The third proof requires `one_sealed_journal_verified=true`, `source_date_riyadh_utc_seal_compared=true`, `coverage=partial`, `count=null`, and `bank_statement_or_balance_verified=false`. Those booleans are **untrusted operator assertions**; even a structurally passing document is NOT proof they really happened.

The checker reuses all existing owner authorization, flag-off, original VAT and legacy-expense guards. It extends the independent before/after inventory to **15 source collections** by requiring `mz2_supplier_payment_operations` alongside the existing 14 invoice, receiving, native group/GL/audit, legacy movement/GL, account transaction/balances and monitoring collections. Before/after each contain only `{sha256, row_count}`, with no raw account IDs, supplier names, source transactions or bank balances. Any missing/changed/extra metadata, wrong owner permissions, incorrectly declared full inventory, switched-on production monitor or detected write/replay fails closed. Changed fingerprints indicate an **inconclusive observation** (a concurrent legitimate writer could be involved), not a finding that monitoring posted money.

Use only on a separately isolated and independently authorized owner staging clone of original data. An independent trusted stage reviewer must privately verify the environment, data provenance, backup identity, account/courier writers, the 15 SHA digests, owner session and revocation, one genuine source ID for each proof, no new receipt or journal during the read, and the original real bank statement separately. The stage reviewer must keep evidence/capture credentials and originals **out of GitHub and browser logs**.

## Private offline CLI (structure only)

```sh
PYTHONPATH=backend python -m operational_monitor_owner_three_effect_stage_evidence \
  --evidence /private/stage/sanitized-three-effect-evidence.json \
  --expected-sha EXACT_40_CHARACTER_MONITORING_CANDIDATE_HEAD \
  --expected-accounting-base-sha EXACT_40_CHARACTER_ACCOUNTING_RELEASE_PARENT
```

The sanitized handoff must use `schema=mezan-monitor-owner-three-effect-stage-evidence-v2`, and exactly the previously documented top/owner/flags fields plus `probes.native_supplier_payment` and the 15th before/after source collection. Allowed supplier fields are exactly `SUPPLIER_FIELDS` in the module. Full original payment/journal records, original IDs, dates, amounts, bank messages, receipt images, owner cookies and free text **are never permitted**.

Even if the schema checks pass, the CLI returns:
- `status=structure_valid_manual_verification_required`;
- `real_owner_stage_independently_verified=false`;
- `deployment_authorized=false`.

This is intentional. The validator performs **no Mongo, HTTP, account, Salla, financial writer, backup or authorization calls**. It cannot independently attest the truth or signature of submitted hashes and flags.

## Release restrictions

- 18/18 exact-head GitHub workflows, current accounting ancestor, original protected writer/receipt/release-intent SHA identity, verified backup, actual owner stage and cross-owner/revocation evidence, receipt preview acceptance if in scope, and explicit separate owner approval **remain mandatory**.
- The single VAT, expense and supplier-payment matches never establish full source-to-GL inventory, complete monitoring of 25 categories, zero missing journals, paid bank settlement or permission to replay.
- This tool is not wired to a production route, finance/report page, saved-source worker, scheduler or ordinary accounting writer.
- **No merge, deployment, feature-flag activation on production, journal posting/replay, financial balance mutation or original owner production DB contact is authorized by this work.**
