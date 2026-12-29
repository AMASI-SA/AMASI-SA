# Qoyod paid-order recovery — 2026-12-29

State: source checkpoint; not deployed; no new provider accounting write.

Repository: AMASI-SA/AMASI-SA. Task branch:
`codex/qoyod-prepaid-recovery-20261229`. Production source base:
`57615f5507f16b1a48bc1583fecc695ccd4de1a5`.

The retained completed comparison can outlive its short invoice-absence proof.
The old review selector rejected it after that proof expired. A subsequent
failed or running display refresh also blocked both admission and execution,
despite retaining the same completed owner-bound generation.

The patch permits explicit review selection for at most 24 hours after the
original proof expiry, using only the retained completed, complete, untruncated
owner-bound generation. It does not update the proof timestamp, claim current
absence, or change the ordinary sender's eligibility. The worker still requires
the exact admitted generation. Current owner authority, idle automatic cycle,
paired interruption evidence, fresh Salla payment/accounting, exact amount,
atomic locks, live provider reference lookup and actual invoice/payment result
checks remain required. COD, ambiguous prior jobs and unproven locks remain held.

Changed seams: reference review admission, review worker generation lookup,
frontend review selector/copy, backend and frontend regression tests.

Verification completed before checkpoint:

- Two new backend regressions failed on the original source for the expiry and
  failed-refresh generation gates; an initial fixture omission was corrected
  before recording the intended failures.
- A direct Node selector assertion failed on the original source: a recent
  completed interrupted-order review candidate incorrectly returned no rows.
- The complete reference-review unittest module passes: 27 tests, zero failures,
  errors or skips, exit 0. This includes unpaid/partial/changed facts, unknown
  locks, wrong owner/generation, receipt mismatch and active-cycle protections.
- `git diff --check` passes.
- The affected HTTP/job/prepaid comparison set passes: 69 tests and 45 subtests,
  exit 0, with JUnit retained outside the checkout. This includes the 27 unit
  cases above; the counts are overlapping, not additive.
- Nineteen direct Node assertions pass for recent expired selection, its
  24-hour cutoff, malformed/incomplete proof, duplicate/truncated snapshots,
  COD, unknown payment, wrong status/reference and prior unknown outcomes.
- Existing background-worker CI now explicitly includes the reference-review
  backend regressions and frontend selector suite, including their path triggers.

Tests run against an isolated full tracked backend mirror on drive D because
the shared Windows system drive lacked space for a complete checkout. Runtime
files copied to that mirror are the exact task-worktree bytes. Test dependencies
are isolated outside the repository. No production environment or provider data
is included in fixtures or this checkpoint.

Remaining: original frontend suites and source CI/review,
a new governed v5 source/intent handoff, a fresh inactive shared guard, authorized
publication with explicit success and official verify3/inactive, then bounded
live recovery and per-order invoice/payment readback. Existing release identities
must not be reused. Production advanced during investigation; preserve all stock
changes and recheck its ref before integration. No unrelated checkout or lease
was changed.

Issue #1006 is full; this task-specific status and its Draft PR retain the
continuation checkpoint. Next safe action: finish affected checks on the exact
source checkpoint and inspect the current production/release state.
