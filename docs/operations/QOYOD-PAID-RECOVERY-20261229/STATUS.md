# Qoyod paid-order recovery — 2026-12-29

State: source checkpoint; not deployed; no new provider accounting write.

Repository: AMASI-SA/AMASI-SA. Task branch:
`codex/qoyod-prepaid-release-20261229`. Production source base:
`c24b5581e7a47770d9f1726d65bedff912aeb9c7`.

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

The original source checkpoint `c455877fed193ce9c43a144f63af3d8a55166f51`
passed the original frontend build, release-readiness, worker/manual-job UI and
isolated Mongo suite, payment freshness, memory bounds, security, CodeQL,
stock eligibility and Snapchat checks. Two broad integration checks were still
running or queued when production advanced through stock compatibility PR #2646.
Its source and regression coverage are preserved by carrying the exact Qoyod
blobs onto the new production base with a fresh linear source commit. The previous candidate intent is
superseded and must not be used for this combined source.

The owner explicitly prioritized this Qoyod release over the next preparation
and shipping releases after the already-started deployment finishes. The
preparation chat acknowledged and postponed its release. Delivery to the
shipping chat could not yet be confirmed because its ChatGPT loader timed out.
This task still owns no production lease and has not changed `/app`.

A fresh combined-source check passes 70 tests and 45 subtests, including the
preserved stock compatibility regression. The earlier merge checkpoint is
retained in Draft #2648 but is not a valid v5 source history: the strict guard
rejects its intent-file merge ancestry. A new linear branch supersedes it;
no frozen intent or production ref is rewritten. Disk exhaustion on C prevented
a safe local checkout, so the exact already-tested Git blobs are carried with
the GitHub object API. The only new content is this status record. A local pip
cache was preserved on D while attempting to recover system disk space.

Remaining: fresh linear-source CI/review,
a new governed v5 source/intent handoff, a fresh inactive shared guard, authorized
publication with explicit success and official verify3/inactive, then bounded
live recovery and per-order invoice/payment readback. Existing release identities
must not be reused. Production advanced during investigation; preserve all stock
changes and recheck its ref before integration. No unrelated checkout or lease
was changed.

Issue #1006 is full; this task-specific status and its Draft PR retain the
continuation checkpoint. Next safe action: finish affected checks on the exact
source checkpoint and inspect the current production/release state.
