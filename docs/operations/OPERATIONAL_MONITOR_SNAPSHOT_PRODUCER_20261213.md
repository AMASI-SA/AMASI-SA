# Source-independent monitoring snapshot publisher — 13 Dec 2026

This branch adds `operational_monitor_snapshot_publisher.py`, **not mounted or scheduled**. It only stages immutable, limited owner/category exception rows into `operational_accounting_monitor_items_v1`, then replaces the matching `operational_accounting_monitor_headers_v1` generation by CAS. It never reads or writes `operational_balance_states_v1`, `general_ledger`, invoices, bank transactions, provider, Salla or Qoyod endpoints.

Only a validated, owner-scoped independent producer may invoke it. A producer must verify original source, account opening cutoff/eligibility, actual financial effect per business event, proof source digest, ledger effect digest, pagination completeness and observation timestamp before setting both `source_complete` and `effects_complete` true. The 25 categories and statuses must match the saved reader in PR #2375 and full-refund evidence classifier in PR #2378. Pure effects comparator from PR #2376 is an upstream preparation step, not a posting route.

No finding is a new posting instruction. Unapproved driver receipt: `awaiting_approval`; documented Salla refund without known real bank/gateway funding: `awaiting_account_source`; confirmed but no proven posted effect: `not_posted`; unknown external source: partial/unavailable coverage with **null total**. Source unavailable skips publication and retains the last verified generation (with its prior `scanned_at`). No source read on ordinary finance pages or the new monitor request path.

Deployment prerequisites:
1. Owner/tenant source reader with independent signed scope and complete pagination.
2. Unique header index `(_id)` (Mongo standard) and immutable item ID index `(_id)`, plus bounded read index `(owner_id,schema,category,generation,sort_key DESC,source_id ASC)`.
3. Verified original Salla vs actual committed operational movement identity per effect and source evidence. Never equate refund action with bank debit.
4. Real database tests for generation race, item staging, stale publications and abnormal source volumes. The included tests use fake Mongo only; CI/runtime acceptance pending.
5. Feature-off by default; no production deployment, posting, manual retry or mutation from UI.

Historic/pre-opening refunds require their own opening proof and must never be introduced into current operational balances by this monitor.
