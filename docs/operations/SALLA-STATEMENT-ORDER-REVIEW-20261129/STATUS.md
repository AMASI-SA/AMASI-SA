# SALLA-STATEMENT-ORDER-REVIEW-20261129

State: implementation in progress; not reviewed or deployed.

Task branch: `codex/salla-statement-review-20261129`.
Verified source base: `5fb3a2f646c74126a86354d22ca6f26cb7fec93a`.

## Controlling user decision

An order's presence in an owner-uploaded payment-platform statement proves
the principal listed for that platform. An independent capture timestamp is
not required for this statement basis. Use the order creation date for its
operational recognition and retain the statement/file date as separate source
provenance; never describe either as an observed capture time.

An order can be paid through multiple platforms and a customer-wallet share.
Each platform statement proves its own share, which can be less than the order
total. Wallet money must not become a platform receivable. Re-uploaded or
overlapping evidence must not duplicate principal or fees.

## Evidence and scope

- Read-only authenticated statement reviews and saved order/payment previews
  confirmed that the existing original-capture-date gate prevents statement
  principal from resolving some pending orders.
- Existing statement acceptance is primarily fee-only and requires an already
  recognized financial effect. This circular dependency is incompatible with
  the revised statement-first business rule.
- Private merchant evidence is retained outside Git under the user's D drive;
  customer data, order identifiers and amounts must not be copied into commits,
  issues, test fixtures or public logs.
- Preserve unmerged PR #2176 and current Production WhatsApp work. The broader
  dashboard fee work is not silently imported or overwritten.

## Acceptance criteria

1. A valid, unambiguous owner/order/currency-bound statement row can recognize
   its provider share without an original capture timestamp.
2. Two platform shares and a platform-plus-wallet order are reconciled without
   requiring either platform row to equal the complete order value.
3. Native financial facts, prior settlements, openings and manual records are
   preserved and matched as the same economic principal, never added twice.
4. Actual statement fees are applied only to their proved provider principal.
5. Conflicting identity, currency, overpayment, ambiguous overlap and refund
   evidence remain explicit exceptions rather than invented zeroes or payments.
6. The calculation and its replay remain bounded and deterministic. Ordinary
   report reads do not introduce source refresh or financial writes.
7. Focused regressions and adjacent financial/source/statement checks pass.

## Release and continuity

Production changed: no. No lease, release rehearsal, publish, financial
confirmation, source sync or backfill has been executed for this task.

WIP01 source checkpoint prepared. This is not merge or release acceptance.

Implemented: bounded saved-statement source reader; statement-backed principal
using order-creation recognition; per-provider split/wallet amounts; stable
claim identities and replay; actual fee cover and statement review state;
report/coverage/recovery/manual overlap/native guards; executive fee components.
Native capture timestamps are neither invented nor required by this new basis.

Fresh evidence:
- Baseline synthetic statement test failed because no claim was admitted.
- Core/source/review/statement fees/original-date/source-boundary checks:
  223 passed, exit 0 (96.64s).
- Combined new core/consumer/dashboard checks: 79 passed, exit 0 (23.31s).
- Additional dashboard neighbor run: 249 passed, exit 0; final expanded run
  remains to be integrated and rerun by the integration owner.
- No complete real-Mongo or frontend/deployment acceptance claimed yet.

Upstream advanced independently to
`a5de96f14c5fbd6d63e43aeac351ff23a04c2bb4` (courier accrual/notifications,
PR #2211). Its changed paths do not overlap this patch. Preserve and integrate
that reviewed source before release planning. PR #2176 remains an open Draft
at `5efcb1726c30b4650335a2c9fe2b0d356d255b79`; do not rewrite it.

Private WIP patch and test/download evidence are retained on D. The exact
remote checkpoint SHA, PR and CI state are recorded in Issue #1006 and the
private WORKLOG after pushing. Production changed: no.

Next safe actions: finish adversarial/manual/refund/packed-state checks,
verify dedicated real Mongo and frontend constraints, integrate newer reviewed
Production source, then review CI. Do not publish or perform a live financial
operation from this WIP checkpoint.


## WIP02 refinement

Prior remotely recoverable source: e26ce809b75c13f8d9d6a64f3f50602489022c36,
Draft PR #2213. Additional work protects frozen identities against malformed
or rejected statement/native re-observations; preserves known refunds;
includes other-provider captures in gross caps; keeps prior financial dates;
and preserves transactional order rollback. Full statement proof can replace
an uncollected COD label; competing proved non-platform receipts stay held.

Fresh verification before the final guard refinements: 453 operational/source/
fee/integration cases passed on dedicated loopback Mongo (447.65s, exit 0).
The original GitHub hydration read-budget regression was reproduced and fixed
without changing its assertion: exact workflow plus adjacent selection620
passed, 27 subtests passed, exit0 (324.45s). New combined core/consumer/dashboard
selection89 passed, exit0; three real source-to-engine-to-report cases cover
single platform, two platforms, and two platforms plus explicit wallet.

New regression files are now explicitly included in the operational and
dashboard CI workflows. The latest defensive refinements still require fresh
integrated validation and review. WIP remains Draft; do not merge or publish.
Production changed: no. No release lease or live financial action.

## WIP03 owner approval and CI compatibility

User explicitly authorized completing the merge and publication. This source
checkpoint remains WIP until the current CI failures and governed V5 release
checks pass; authorization does not make a failed check acceptable.

Latest verified remote checkpoint before these changes:
`c968ad0f002fae9ecebc630196992ff8aef15860`, Draft PR #2213. It preserves reviewed
Production `12ef59c513eab74c0efdb2aafb6a456171ad392b`, including the complementary
PR #2212 canonical payment-source projection correction and PR #2211 courier
work. Broader Draft PR #2176 and unrelated Emergent files remain preserved.

Added an owner-only, session/period/content-bound CAS approval for statements
uploaded by employees. Upload/read permission never becomes permission to post
principal. Owner-uploaded statements retain their existing authority. Source
approval itself never refreshes or posts balances. Frontend offers the owner
the explicit approval action with stale-session and idempotent retry guards.
Financial source scope remains Salla, Tabby and Tamara; review-only importers
remain outside principal recognition. Existing bank/COD receipts cannot be
duplicated by statement proof.

Fresh evidence: core/approval/source-projection/employee/consumer/dashboard
selection146 passed, exit0 (98.83s); the four final importer/COD/bank boundary
cases passed separately. Frontend267 tests in5 suites passed, exit0 (21.516s).
Owner approval plus prior employee access45 passed, exit0. These selections
overlap and are not additive.

Exact-c968 CI exposed missing sibling-test imports, a newly introduced eager
web dependency in a pure payment helper, strict fixture adapters which did not
model the new owner-scoped collection, and a real owner-field mismatch in the
supplier snapshot read capability. These are corrected without weakening
financial ownership, no-write or read-budget assertions. The lightweight
stdlib-only payment policy commands now pass249 tests across28 commands with
no web/DB dependency added. Fresh full integrated checks remain in progress.
The Frontend release check still requires a new reviewed A/B intent for this
new source; the previous Production intent is not reused.

No shared /app source mutation, rehearsal, lease or publication by this task.
The other release owner's latest Issue #2208 entry records an active owned
lease for12ef59; only actual shared guard status can authorize a later rehearsal.
The code-server connection currently times out; no guard state is guessed.
Production changed by this task: no. Private merchant evidence and test logs
remain on D, outside Git.

Next safe actions: complete fixture/source-boundary regressions and exact-head
CI; review the final source; freeze a new source A / intent-only B using the
pinned Linux toolchain; merge only green reviewed source; inspect actual guard
inactive before any shared source change or rehearsal; then perform the already
authorized publish and official three-probe verification. Never reuse or close
another owner's lease.
