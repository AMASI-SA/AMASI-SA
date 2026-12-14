# Monitoring source coverage inventory — 2026-12-14

**Review-only preparatory work for issue #2407.** This is a static contract,
not a deployed adapter, source scan, worker, ledger reconciliation, or posting
authorization. It is intentionally a separate stacked review atop draft PR
#2405 to preserve that candidate's tested SHA and pending owner-stage gate.

## Existing declarations

- UI taxonomy in `backend/operational_monitor_read_model.py`: **25**.
- Optional saved-source workers in `backend/operational_monitor_saved_worker.py`:
  **12**; candidate publication allowlist is independently required to match.
- Those 12 are `refund_sources`, `driver_receipts`, `suppliers`,
  `shipping`, `order_payments`, `orders`, `cash_receipts`, `drivers`,
  `settlements`, `returns`, `return_shipping`, `bank_transfers`.
- Without a saved-source worker adapter: **13**: `supplier_payments`,
  `inventory`, `pos_receipts`, `providers`, `gateway_fees`,
  `commissions`, `expenses`, `advertising`, `payroll`, `custody`,
  `taxes`, `fx`, `other`.

## Contract behavior

`operational_monitor_source_coverage.coverage_contract()` is a **pure,
code-declaration-only inventory**. It does not connect to Mezan, run workers,
read original Salla/provider/bank records, authenticate a customer, or
report a live state. It reports which optional saved-source adapters are
*declared in code* and refuses drift between the worker list and the bridge
allowlist. Every category has `certified_missing_count = null`,
`live_source_verified = false`, and `original_source_complete = false`.
Even a declared adapter means only an available partial-source scan
implementation, never a proven financial effect or zero outstanding items.

The 13 uncovered categories MUST remain transparently unconnected rather
than showing a fabricated numeric zero. Any future source adapter requires
independent owner scoping, original event provenance, approved payment or
supplier/inventory records, an exact committed effect identity when
classifying missing postings, and explicit `partial/unavailable` status
until independently complete coverage is established.

Unit tests enforce the initial 25/12/13 registry, no fictional count,
allowlist coherence and fail-closed drift detection. A future real adapter
must intentionally update its corresponding test and code gate and receive
its own review. No monitoring result can create or prevent journal posting.

## Scope and release block

- **No change** to accounting writers, posted records, financial balances,
  production flags, release-intent, schedules, or original receipts.
- This branch is **not** a source collector for any of the 13 categories.
- This preparatory PR is stacked on #2405 and does **not** approve its merge
  or deployment. Both depend on independent exact-head CI and the
  separately authorized owner-stage receipt preview acceptance.
