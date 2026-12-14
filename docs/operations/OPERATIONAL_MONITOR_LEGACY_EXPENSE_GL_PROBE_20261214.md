# One legacy general expense -> recorded general_ledger debit/credit group review

**Independent review-only monitoring; disabled by default; 14 December 2026.**

## Why the VAT/V2 proof does not apply

Mezan financial_movements_routes currently creates general expenses using the original
ledger_core.post_txn_group into the legacy general_ledger collection, whereas
the native supplier INPUT_VAT one-invoice proof checks accounting_ledger_v2,
its immutable audit, source digest and sealed journal. Do not conflate them.
A record carrying ledger_txn_group_id or a successful general_ledger existence
check does NOT prove that the expected debit and credit are consistent.

The new standalone backend/operational_monitor_one_legacy_expense_gl.py performs
an exact one-movement, owner-bound read using the existing saved
financial_movements and general_ledger contracts. It checks:

- A recorded posted general_expense source, matching the iter245 idempotency
  identity, total, paid and remaining amounts in integer cents (SAR).
- Every bounded legacy GL row belongs to the same owner, group and movement,
  is posted and not marked reversed, with the expected Iter-246d metadata.
- Exactly one expense debit to the original category, and cash (bank), employee
  custody or payable credits as applicable, with exact amount, entity, role
  and full balanced group (2-3 expected legs). No extra or missing leg.
- Identical bounded source and ledger snapshots on re-read, plus independent
  owner authorization before and after the query.
- No source/GL writes, receipt downloads, bank mutations, auto posting or retry.

A result with one_legacy_group_shape_matched=true means **only a recorded
legacy group shape and amounts matched the one saved expense during that read**.
It is NOT a sealed journal; sealed_journal_verified remains false, coverage
stays partial, and count/complete source/GL inventories remain unknown.
Reversed, missing, malformed or unavailable entries yield needs_review; they
must never be called categorically not_posted, and must never trigger a replay.

## Safety boundary

The opt-in switch MEZAN_MONITOR_ONE_LEGACY_EXPENSE_GL_READ_ENABLED is OFF by
default; only an isolated owner staging process may enable it. An exact server
owner/bound_owner identity and fresh server-side owner authorization callback
must be supplied; never copy IDs from a browser request as authority. The
module is not mounted in any API route, startup worker, scheduler, dashboard,
main writer or financial report. Public output is an opaque hash and constant
diagnostics, never financial amounts, bank/supplier IDs, employee details,
customer contact, receipt files or original document numbers.

## Release requirements

The standalone synthetic tests cover cash, partial/credit, employee custody,
wrong owners, revoked permissions, source/GL races, mismatch/reversal,
bounded reads and data redaction. Synthetic tests are **not** original-owner
stage acceptance and do not attest real bank/account side effects.

Obtain exact-head CI for the unified review PR, verify the approved accounting
baseline, and run a separately authorized isolated real-owner stage read with
independent source/GL/bank/balance/monitor fingerprints before/after, genuine
authorization-layer other-owner/403 and revocation, and source manifest/
pagination verification. If genuine owner material is unavailable, record
unknown rather than inventing complete financial reconciliation.

**Never merge, deploy, activate this flag or an existing monitor worker,
or change legacy/accounting_v2 writers, balances or journals through this work.**

## Separate original saved cash movement comparison (default OFF)

An additional switch `MEZAN_MONITOR_ONE_LEGACY_EXPENSE_CASH_MIRROR_READ_ENABLED` may be set to exactly `1` **only for the separately authorized isolated owner stage probe**, in addition to the main GL diagnostic flag. It is independently OFF by default. When enabled for an expense paid from a bank/cash account, the same one-expense inspection also checks the original `account_transactions` *double-write metadata*: the precise owner, original `peer_movement_id`, amount in exact SAR cents, account ID, outbound direction, expense transaction type and original document date.

- The bank-cash source query is owner-bound and capped at three transactions with a fourth-row overflow guard. Exactly one matching original saved transaction is required; missing, duplicate, tampered or conflicting transactions require manual review.
- Query projection omits receipt images, banking descriptions, customer data and any other unnecessary fields. The cash record is re-read after the second owner authorization check; changing data aborts the inspection.
- The GL leg proof is still independently assessed. A GL shape match plus cash source match means **only these two original *stored* effects matched at that read**; it does not prove settlement against an external bank statement, current bank account balance, original card capture, or full financial inventory.
- Credit-only and employee-custody-funded general expenses do not trigger the optional bank cash mirror read; custody cash account effects are not inferred.
- The result remains `coverage=partial`, `count=null`, `sealed_journal_verified=false` and `bank_statement_or_balance_verified=false`. A missing or mismatched saved cash mirror is `needs_review`, never a certified absent journal or authorization to replay.
- Synthetic tests exercise mismatched amounts/dates/direction, duplicates, oversized source, disabled mode, source changes, and no cash reads for custody. Disposable local Mongo acceptance verifies one matching GL/cash record and a deliberately mismatched cash amount, including before/after fingerprints of financial and monitoring collections.

**The new switch is not wired to a route, user dashboard, existing worker, scheduler or financial writer.** No production flag enablement or current owner database read is authorized by this review.
