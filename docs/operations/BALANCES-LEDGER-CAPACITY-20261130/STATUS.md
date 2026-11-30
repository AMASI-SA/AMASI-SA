# BALANCES-LEDGER-CAPACITY-20261130

Status: WIP integrated storage checkpoint, not a release candidate.

## Narrow-reader follow-up checkpoint

Fresh latest format/scoped-reader acceptance: 135 passed and 61 subtests
passed, exit 0, 158.72 seconds (final-narrow-read-contracts.log outside Git).
This adds distinct concurrent commands (1000 - 48 - 1 - 2 = 949), committed
receipt replay without re-entering mutation, readers completing an old root,
exact provider fee evidence/absence, supplier own-scope inventory pagination,
real self-only/revocable employee statements and mobile statement review counts.
The report reader validates the immutable audit root without fetching audit
history, matching the previous narrow financial-report boundary. Full store
reads still validate every history page before any financial callback.

Existing immutable engine audit protection survives conversion even when that
audit stays inline. Identical committed page roots are reused without repeated
staging. Bounded ad_funding configuration stays inline for the existing
server-projected, fifty-binding source-freshness reader. A first mock-only
read test setup hit mongomock-motor.with_options returning a synchronous
collection; read fixtures now seed pages directly. Actual durable staging
continues to use the real Mongo integration tests, unchanged.

The large existing 336-file affected regression run is in progress; it has
reported two failures so far. Diagnose those before release. This milestone
is WIP, not final A, and no release intent is frozen. The shared official
guard has now returned active:false after the other owner finished; recheck
freshly before any shared mutation. No shared source/flag/lease or Production
action by this task. Next: finish this regression, resolve its actual failures,
then source A, one governed candidate build, reviewed B and exact-B CI.

## Integrated storage and bounded readers

The lossless immutable page tree is integrated with owner/revision CAS,
legacy actor/request ownership proofs, existing driver review transactions,
financial reports, projected reads, scoped inventory reads and the narrowly
authorized notification queue drain. All pages remain owner/path/hash bound;
partial staging cannot publish money, and old revisions retain their pages.
Neither monetary formulas nor the existing 12/64 MiB guards were changed.

New conversion defaults OFF behind OPERATIONAL_STATE_PAGES_WRITE_ENABLED.
Publication must first deliver read support with conversion disabled and pass
the official verification/inactive gate. Only then may a second reviewed
runtime activation enable new conversion. Existing converted states continue
to be readable and updateable when adoption is disabled. Do not roll back to
a reader without this format support after conversion has begun.

Fresh integrated command from backend (isolated test dependency path and
loopback Mongo replica set, no production fallback):

    python -B -m pytest tests/test_operational_balance_overflow_roundtrip.py tests/test_operational_balance_paged_mongo.py tests/test_web_extra_pages.py tests/test_provider_fee_statement_actual_sources.py --noconftest -p no:cacheprovider -q --tb=short --color=no

Result: 38 passed, exit 0, 43.17 seconds. Real isolated Mongo covers 48
successive payments with independent expected bank 952.00 from 1000.00,
concurrent replay, interrupted page staging and exact-once recovery, corrupt
page rejection before any callback, old cross-owner request protection,
transactional driver review/replay, and queue-only drain without acquiring
unrelated financial history. Synthetic codec checks exercise requests,
movements, root audit, financial facts, diagnostics and an oversized engine
audit event, including BSON Decimal128 and old-reader rejection.

Earlier affected checks: 31 employee/driver real-Mongo checks passed with no
skips; 67 overflow/visible-evidence/awaiting-history checks passed; 15 of 16
notification checks passed. The remaining notification explain test fails
with InvalidBSON in the local Mongo 7.0.16 server response; a disposable
baseline probe reproduced the same failure with the ORIGINAL projection.
Do not relax BSON validation or omit that check. Linux Mongo 8.0.12 CI must
pass it. Focused earlier runs are not final exact-source acceptance.

Remaining: concurrent distinct-command and narrow projected-format cases,
complete affected regression suite, exact-head CI/review, source A and
intent-only B, merge and serial V5 publication/activation. No PR/intent/merge
or publication exists for this WIP. Original user worktree and other task
branches are untouched. Issue 1006 is at 2500 comments; use the bounded
capacity continuation in Issue 2220 while retaining this task STATUS.

Read-only shared inspection found another task's active release lease
(codex-WHATSAPP-ORDERS-154-PR2223-active-20261130). Never borrow or clear it.
Official status must freshly be inactive before any /app mutation or
rehearsal. The preview backend database returned no active state; this is
NOT a production size measurement. Exact live overflow subtype remains
unknown; all existing capacity branches are reproduced synthetically.

Production changed by this task: NO. No financial operation, source approval,
sync, runtime flag change, lease preparation or publication was performed.
Next safe action: finish the listed format/consumer checks, then run the
affected regression suite and obtain exact-source CI before freezing V5.

## Core overflow prototype (not integrated for publication)

An immutable owner/path-scoped BSON page tree now passes all six overflow
roundtrips and twelve existing snapshot codec checks: 18 passed, exit 0,
3.77 seconds. Small legacy states keep their original representation. The
prototype stages hash-bound pages before the existing revision CAS, keeps
bounded leaf/index documents, validates ordered complete reads, and uses a
new packet version to fail closed in an old financial reader.

This is deliberately WIP. Narrow financial readers, the driver transaction
writer, cross-owner legacy movement claims, real Mongo interrupted/concurrent
commit evidence, corruption/cancellation tests and affected CI remain required.
Do not merge or publish this checkpoint. No existing stored state has been
converted. The actual remote status command is still awaiting its response;
another release operation may hold its operation lock. No lease was cleared
or borrowed, and no shared source was changed.

Repository: AMASI-SA/AMASI-SA. Branch: codex/balances-ledger-capacity-20261130.
Reviewed base: a067cdbc09dea7bc4d87e4446635d2e04df304da.
User explicitly authorized root repair, merge and publication, preserving financial history.

The existing capacity message covers the 12 MiB owner head, 64 MiB diagnostic
and financial packets, and an audit event/page which cannot fit. Exact live
overflow stage is still unmeasured; do not assert that the saved head alone
is responsible. Preserve every upstream source change and release identity.

Fresh regression evidence: six public prepare/stage/unpack scenarios reproduce
CapacityError for growth in requests, movements, top-level audit, financial
facts, diagnostics and a large individual engine audit event. All six tests
fail at the intended existing capacity guard. Command from backend:

    python -m pytest tests/test_operational_balance_overflow_roundtrip.py -q --noconftest -p no:cacheprovider --tb=short

Exit 1, six expected failures, 4.09 seconds. Tests use synthetic data and an
in-memory storage boundary. No real financial operation was submitted.

Acceptance: lossless bounded immutable page storage, owner/revision integrity,
old/new read compatibility, narrow financial readers, idempotent pending
command recovery, concurrent writers and interrupted publication. Do not raise
guards, truncate history, silently return zero balances, or retry ambiguous
financial writes. A storage change needs real isolated Mongo verification and
fresh affected CI before merge.

Production changed: no. No /app mutation, release lease, financial write,
source approval or publication by this task. An authenticated project/Code IDE
was opened through the permitted in-app browser; actual guard status and
read-only live size evidence are next, before any shared workspace change.

Next: measure the existing saved state and inspect the pure failed packing
boundaries; implement the tested lossless overflow path, preserve narrow
readers and writer capabilities, and verify before freezing a new V5 source A
and intent-only B. Publish only with the actual unique prepare/prepublish gate,
visible newer Deployment Succeeded and the unchanged official three-probe verifier.
