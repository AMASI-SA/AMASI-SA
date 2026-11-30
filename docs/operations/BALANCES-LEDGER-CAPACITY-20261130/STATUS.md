# BALANCES-LEDGER-CAPACITY-20261130

Status: WIP regression checkpoint, not a release candidate.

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
