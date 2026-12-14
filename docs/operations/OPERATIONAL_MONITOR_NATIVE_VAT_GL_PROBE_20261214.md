# One native supplier INPUT_VAT → sealed V2 journal proof

**Review-only candidate | 14 December 2026 | Parent PR #2429**

## Purpose and verified original contracts

This adds a **separate, explicitly opt-in one-invoice inspection** at
`backend/operational_monitor_one_native_input_vat_journal.py`.
It does **not** modify or extend an accounting writer and is **not**
automatically called from an API, owner dashboard, source-scanner worker,
scheduler, login or finance report.

It relies on two **existing canonical READS**, rather than inferring a
posting from a source's `mz2_txn_group_id`:

1. `supplier_native_invoice_v2.verify_native_invoice`, which requires
   the original real supplier invoice, its closed receiving session,
   the sealed V2 journal, the original invoice digest and reversal checks.
2. `accounting_ledger_v2.get_journal_v2` and `verify_journal_v2`,
   to independently check the same committed V2 group and inspect its
   single `input-vat` debit leg. The leg must match the exact supplier
   purchase tax entity and positive integer halalas from the saved
   owner-confirmed `purchase_tax` contract.

The source document is selected with an **exact, owner-bound invoice ID**
and a restricted projection. A related receiving-session document is
read using its exact saved `session_id` and the same owner. The invoice
and session are re-read after financial verification; changed documents
or revoked owner authorization **abort**, never certify an old match.
The original invoice/session documents are bounded to 256 KiB of local
serializable material. The checked journal is restricted to 1,000 legs.

## Strict operator/authorization behavior

- The independent switch
  `MEZAN_MONITOR_ONE_NATIVE_VAT_LEDGER_READ_ENABLED` is **OFF** unless
  its value is exactly `1` in a separately isolated owner staging
  process. Never set it on finance, payment, customer service or
  production workers.
- The caller must provide a validated server-side `owner_id`,
  independently obtained `bound_owner_id`, a freshly checked async
  owner authorization callback and **one** invoice ID. These binding
  values must **never** be taken from a browser request body.
- When OFF, the module performs **zero DB reads or writes** and returns
  `source_reads_performed=false`.
- When ON, the result is either a verified **single original invoice
  tax debit within the sealed journal**, an awaiting source approval,
  or a conservative unknown/needs-review finding. Missing/corrupted/
  reversed/unavailable journals are **not** classified as confirmed
  `not_posted`; a competing or partly completed writer might exist.
- Outputs contain only a deterministic opaque source hash, constant
  diagnostic labels and `one_journal_verified`; they publish no
  vendor, employee, customer, invoice or bank details, tax amounts,
  original evidence SHA, group ID, financial secrets or document text.
  Original evidence attachment bytes are NEVER loaded.

## What a verified result means — and does not mean

`one_journal_verified=true` means the native checker accepted that
**one** invoice's saved source and receiving session, the original
committed journal/immutable audit/reversal proof, and a matching
`input-vat` debit from that source were consistent at this read.

It does **not** claim an atomic cross-source snapshot, global supplier
inventory completeness, all issued/pending invoices, purchase VAT
eligibility rules, the content of original tax attachment, output VAT,
ZATCA returns, tax filings, bank transfers, or a complete merchant
accounting reconciliation. The response always retains
`coverage=partial`, `count=null` and
`committed_gl_full_inventory_verified=false`.

## Test/release gates

The synthetic tests explicitly simulate the canonical native functions.
These tests prove callback gating, bounded original source selection,
read-only native API invocation, source/owner changes, journal-leg
amount and identity matching and fail-closed reports. They **do not
replace** a real Mongo-backed native journal acceptance.

Before any real use, run a separately authorized OWNER-authenticated
**isolated-stage** test with original owner source/GL rows and
independently verified pre/post collection fingerprints for
`accounting_journal_groups_v2`,
`accounting_general_ledger_v2`, `accounting_audit_log_v2`,
original supplier invoice/receiving, bank/account balances and
monitoring stores. Verify revocation and foreign-owner 403 through
the owning authorization layer and confirm all flags remain off in
production. Require current accounting-base lineage, all exact-head CI,
backup identity and explicit separate owner release approval.

**Hard block:** no PR merge, deployment, new router, preview flag
activation, worker scheduling, journal posting/replay, invoice or
VAT mutation, or production owner DB contact is authorized here.
