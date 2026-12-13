# Recorded-only financial reports contract — 2026-12-13

This standalone backend module **does not change operational reports yet**. It is a proof-of-contract and isolated candidate for the owner-requested separation of **recorded accounting balances** from **external missing event detection**.

## Requested owner semantics
- The operational accounting UI must display what its journal/snapshot actually has (already recognized opening balances, cash/bank movements, confirmed receivables and payables). Missing Salla orders, external invoices, driver receipts or shipping charges that never reached it belong only to `إدارة المراقبة`.
- The operational reports must not call any monitor source scanner, Salla API, provider statement, WhatsApp, courier system, supplier invoice inventory or background job during an ordinary saved-balance read.
- "مكتمل 100%" means only **processing of received recorded balances within the validated snapshot**, not that every externally eligible business transaction has been booked.
- A missing or corrupt saved packet, mismatched owner, genuine ledger inconsistency, invalid monetary value, unverified currency conversion or missing required internal recorded component is a *real* accounting failure. Do not hide it or substitute zero.

## Candidate pure sidecar
`backend/operational_recorded_scope_projection.py::recorded_scope_projection`
- Accepts only an already authenticated and validated output of existing `operational_balance_service.report(state)`. It neither reads a database nor posts money.
- Computes recorded cash from bank/cash rows; confirmed recorded rights/payables from stored known receivable/payable fields; keeps advertising prepaid and employee custody separate. Never joins currencies or duplicates a party.
- Ignores external source-review issue codes for this limited *recorded-scope* calculation, but rejects known storage/ledger integrity failures and missing/invalid/ambiguous recorded monetary components.
- Never returns any missing-source count, no new accounting eligibility check and no monitoring writes.
- Synthetic unit tests and independent workflow must pass. **It is not installed into the existing financial report endpoint, navigation or financial posting.**

## Remaining acceptance before replacing any report display/availability
1. Run parity checks against actual `operational_balance_service.report(state)` + `operational_financial_position_core.build_financial_position` for representative saved snapshots, currency mixes, provider fees, customer wallets, stock, COD and partial returns.
2. Verify every displayed booked total has the correct stored entry basis, with no unavailable amount converted to zero, including wallet balances and foreign currency subaccounts.
3. Verify live integrity errors remain blocking, while purely external source omissions do not make received booked data look incomplete.
4. Change only report read/presentation after acceptance. Keep existing posting, reconciliation, double-entry/idempotency and financial writer paths unchanged.
5. Do not merge/deploy a fake "100%" completion flag based solely on this pure synthetic test.

This candidate is separate from monitor UI/worker PR #2384 and its base UI #2375. None of the above changes has been deployed to Amasi production.


## Opt-in owner preview, still not the normal reports page
A separate `GET /api/operational-balances/financial-position/recorded-scope-preview`
is now mounted on this **draft branch only** and returns **404 by default**.
It requires explicit `MEZAN_RECORDED_SCOPE_PREVIEW_ENABLED=1`, a current
authenticated owner browser session (never staff/mobile), the existing
integrity-checked stored financial snapshot, operational accounting still
active, a final recheck of snapshot revision and owner membership, and
`Cache-Control: no-store`. It reads no Salla/monitor/courier/supplier data
and never posts/retries.

The existing `/financial-position`, `/reports`, all recorded balances,
financial writer routes, and every current source-coverage warning remain
UNCHANGED. The preview is explicit and does not run while an ordinary report
is opened. It exposes `preview_only:true` and a scoped recorded-only 100%
statement, not a claim of global reconciliation. ASGI security and pure
calculations are tested separately from live financial posting.

**No production activation, no current report replacement, no claim that all
externally eligible Salla business events have been received.**
