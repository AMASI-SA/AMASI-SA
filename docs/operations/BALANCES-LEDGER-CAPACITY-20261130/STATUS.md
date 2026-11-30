# BALANCES-LEDGER-CAPACITY-20261130

Status: source candidate prepared; exact-source CI, reviewed intent B and both publications pending.

## Exact-source CI follow-up — 2026-11-30

Draft PR #2226 targets the unchanged Production base
`a067cdbc09dea7bc4d87e4446635d2e04df304da`. The first source candidate was
`28a377e881b99a9c220552aec66d040409ff4ed8` (tree
`508f7617b524bf8c16004973d641d462a2325c08`). This follow-up changes one exact
notification projection expectation and this status document only; its runtime
source is identical. The new canonical source SHA will be recorded in Issue
2220. Do not use the first candidate's intent artifact for the replacement A.

The first candidate's local workflow-derived broad run finished with 7,290
passed, 151 subtests passed, 1,124 real-Mongo cases deselected, zero skipped,
one environment-specific failure and nine warnings, 624.90s. HEAD/tree and
tracked checkout were unchanged throughout. The remaining case,
`test_mobile_customer_refund_reads.py::test_status_enrichment_is_bounded_projected_and_conflict_is_explicit`,
requires a real PyMongo CommandListener; its mock fixture emits no wire find
event. Its source/helpers are unchanged from Production, and the real-Mongo
CI explicitly includes and requires this case. Do not alter that test or
production code to make a mock emit fake driver evidence. The initial local
collection attempt failed only because its external launcher lacked the
repository root on PYTHONPATH; the corrected run used
`PYTHONPATH=.:backend:backend/tests`, with no repository/fixture changes.

First-candidate CI: Operational Stock Eligibility passed 6,940 tests and 97
subtests without skips (656.47s). Release Readiness and all four protected
build/security contexts passed. Mobile Order Tracking had 353 passed, 68
subtests and one failure: its exact bounded notification projection expected
the old metadata fields. This follow-up adds only the two compact format
fields to that expected dictionary. The single-find, slice-of-11, 1,500ms,
no-aggregate/no-index-write, queue remainder and exactly-twelve-notices
assertions remain intact. The earlier Mongo7 InvalidBSON failure did not recur
on Mongo8.0.12. The final Operational Balance Backend group then passed 8,390
tests and 151 subtests (986.00s), followed by 111 durable demand-read cases and
16 shipping cases with 18 subtests. Its verified JUnit artifact contains zero
failures/errors/skips and proves the named refund CommandListener case passed
on real Mongo (all 13 refund-reader cases passed). All first-candidate
workflows finished: 19 successful, one notification expectation failure.
Replacement-A evidence will be recorded in Issue 2220; final source still
requires its own CI.

The Emergent UI obstacle has been resolved through the normal DOM controls
and keyboard activation. Manage/Secrets/Overview are available; the new write
flag is absent and remains default OFF. Baseline is the 100th publication,
finished Nov30 03:47 in the UI. No setting, source, lease or deployment changed.
No real financial retry was submitted. Production changed: NO.

Next: run CI on the replacement A, validate only its generated candidate
artifact, freeze intent-only B and require exact-B CI before normal merge and
the two serial official publications. Keep all post-B evidence in Issue2220.

## Source candidate for exact-source CI — 2026-11-30

All storage and reader repairs are integrated on the dedicated task branch.
The exact canonical source commit is recorded in Issue 2220 after publishing
this checkpoint. Reviewed Production base remains
`a067cdbc09dea7bc4d87e4446635d2e04df304da`. The tracked V5 intent is unchanged
from that base throughout this branch's history; no intent B exists yet.

The resumed review corrected three demonstrated issues before release:

1. Projected financial reads now validate the paged manifest and compact
   compatibility header together. Missing or contradictory format metadata
   fails with 503 before interpreting receipts, salary history, statement
   acceptance, notification queues or inventory. Scalar status/revision
   reads retain their original narrow capability. Legacy projection shapes
   and packet bytes remain unchanged.
2. Freshness metadata hydrates only its selected coverage field, retains the
   row cap and existing deadline, and preserves saved gaps after externalizing
   coverage. Unrelated financial and request history remains unread.
3. Inline inventory reports bind their aggregation to the observed revision
   and check the revision again before returning. Concurrent conversion or
   removal returns 409 rather than an incorrect empty purchase history.
   Supplier scope and pagination remain unchanged.

New format regressions: 42 passed, zero skipped, exit 0, 4.89s. New inventory
revision regressions: 12 passed; the eight race cases failed before the fix.
Root's recovery-proof and context-diagnostics rerun: 49 passed, exit 0, 8.61s.
The relevant existing/new local group finished 153 passed, 17 pre-existing
environment skips (16 freshness-attempt and one employee Mongo case), zero
failures. The inventory group finished 21 passed and one existing employee
Mongo skip, exit 0, 6.79s. `git diff --check` is clean.

Three new actual-Mongo cases compare raw inline projections with paged reads
for valid, over-limit and malformed coverage, reject missing manifests, and
prove unrelated corrupt request pages stay unread. They use the existing
isolated replica-set fixture. This workspace cannot start Mongo: an attempted
combined local group finished 220 passed, 17 skips and ten environment failures
before the paged-Mongo scenarios. Those failures are NOT accepted or suppressed;
all ten actual-Mongo cases and the strict notification explain case must pass
on GitHub Mongo 8.0.12 before B/merge/release. No acceptance gate was weakened.

Independent review checked immutable staging, owner/revision CAS, driver
transaction claims/receipts, cross-owner replay proofs and scoped read paths.
No additional financial write or idempotency defect was demonstrated. The
full workflow-derived pure/mock run will run against this exact clean commit,
alongside actual CI; subsequent results belong in Issue 2220 to keep A frozen.

No PR, intent B, merge, own lease, flag change or publication exists at this
checkpoint. Production changed: NO. Code IDE remains available. The Emergent
Manage tab currently encounters a browser renderer crash after reopening and
reloading; no deployment action was attempted. Preserve the current workspace
and unrelated files, and resolve the official UI path before publication.

Next safe actions: create a Draft PR targeting `hotfix/prod-snap-meta-final`,
require exact-source CI and inspect the generated
`release-v5-reviewed-intent-candidate` artifact. Validate its run/head/digest and
external JSON against clean A with `load_candidate_release_intent`, then copy
the exact candidate into the tracked intent and commit intent-only B. Require
exact-B CI including both host clean-clone adapter jobs, then normal merge.
Do not add a tracked status/doc change after B. Record later evidence in
Issue 2220. Follow the unchanged two-phase OFF-then-true V5 protocol below,
with fresh guard checks, own leases and official verification each time.

## Resumed Linux verification checkpoint — 2026-11-30

Resumed the exact remote handoff `28a4cae3cc0a9b3b21139ebc012272e153e31026`
in an isolated Linux checkout. Production branch remains
`a067cdbc09dea7bc4d87e4446635d2e04df304da`. This checkpoint changes only
three existing test contracts and this status document; it is NOT source A.
There is still no PR, frozen intent B, merge or deployment by this task.

Fresh reruns reproduced seven stale projection expectations (six recovery
proof cases and one context-directory diagnostic case). Their expected field
sets now admit exactly the paged format metadata without changing response,
ownership or financial-state assertions. The exchange read-capability test
now admits only the three known actor/request immutable legacy-claim lookups;
scans, writes and another actor's claim remain forbidden. The financial source
allowlist is unchanged.

Verification uses a separate pinned test environment, dotenv disabled,
`python -B`, `--noconftest -p no:cacheprovider -q --tb=short --color=no`:

- Five pure/mock failure-reproduction suites: 142 passed, exit 0, 13.28s
  (previous fresh run: 135 passed, seven failed).
- Overflow roundtrip and snapshot codec: 32 passed, exit 0, 1.42s.
- Overflow, paged views, financial-position, employee/provider statement and
  source-freshness group: 136 passed, one real-Mongo case deselected,
  61 subtests passed, exit 0, 48.96s.
- Exchange read-capability contract passed with a mock Mongo client; this
  does not replace the real integration gate.
- Shipment scan growth passes unchanged on both current source and baseline.
  All five automation process cases pass on Linux; prior Windows priority
  expectations are not justification to change production code.

The Linux workspace cannot start Mongo under its process/filesystem controls.
No test was weakened; require the actual GitHub Mongo 8.0.12 workflows,
including the notification explain case, before release. Prior Windows broad
results remain historical, not exact-source acceptance.

Independent review found two real issues still being repaired: selected
readers can miss a broken paged-manifest/format-guard pair, and raw freshness
projection drops externalized automatic source coverage. Keep the release
blocked until fail-closed projected reads and bounded freshness hydration have
regressions and pass review. Preserve the scalar metadata fast path and scoped
archive capability. New projection metadata may require the exact test field
sets to be updated again as part of that repair.

Fresh read-only Emergent inspection showed official guard `active:false`,
the same Production source SHA and only unrelated untracked files. Those files
and other terminals were preserved; no `/app` source, flag or lease was changed.
Recheck the guard again before any later shared-workspace mutation/rehearsal.

Next: finish the two confirmed defects, rerun affected contracts, checkpoint
final source A, create a Draft PR and use its governed candidate artifact to
freeze intent-only B. Require exact-B CI and normal ancestry-preserving merge,
then the two serial V5 publications described below. Production changed: NO.
The exact pushed checkpoint SHA is recorded in Issue 2220 (Issue 1006 is full).

## User-requested conversation handoff — 2026-11-30 04:42 Riyadh

The user asked for a message to move continuation to another conversation.
Authorization remains: finish the root repair, merge and publish. Do not
submit/resubmit real financial movements, approve sources, run financial
syncs, delete history or stop unrelated user processes. No Production source,
runtime flag, lease or deployment has been changed by this task.

Latest verified runtime checkpoint is remotely pushed
`1e43c242ec431f10cb7e8015d81d219c3af9e6cc`, branch
`codex/balances-ledger-capacity-20261130`, repository AMASI-SA/AMASI-SA,
base `a067cdbc09dea7bc4d87e4446635d2e04df304da`. The next checkpoint changes
this STATUS only. Recover from the latest remote branch and compare Git status
before editing. There is NO PR, final source A, intent-only B, merge, exact-head
CI or release preparation for this task yet.

Use the isolated checkout:
`C:\Users\amasi\.codex\worktrees\balances-ledger-capacity-20261130\ميزان`.
The original OneDrive checkout has unrelated dirty Qoyod work; preserve it.
The other Salla capacity follow-up remains separate. Issue1006 is at2500
comments; capacity continuation is Issue2220, checkpoint comments7265824868
and7266090869, with the latest handoff comment added after this commit.

Latest fresh narrow result: 135 passed +61 subtests, exit0,158.72s. Command
from backend selects test_operational_balance_overflow_roundtrip.py,
test_operational_balance_paged_views.py,test_operational_balance_paged_mongo.py,
test_operational_financial_position_state.py,
test_provider_statement_employee_access.py,test_operational_source_freshness.py,
with --noconftest -p no:cacheprovider -q --tb=short --color=no.

Python (read-only use of an existing venv; do not install into it):
`C:\Users\amasi\.codex\worktrees\operational-balances-loading\ميزان\.venv\Scripts\python.exe`.
Use PYTHONPATH=.;tests;D:\codex-artifacts\balances-capacity-20261130\test-dependencies-pinned,
PYTHON_DOTENV_DISABLED=1, PYTHONUTF8=1, and both OPERATIONAL_TEST_MONGO_URI and
MZ2_TEST_MONGO_URI=mongodb://127.0.0.1:27305/?replicaSet=operationalprojection.
Add DEMAND_READ_TEST_MONGO_URI with the same loopback URI for demand tests.
Use python -B. Isolated dependencies are exact existing requests pins, not a
new app dependency. Test Mongo is owned by this task, PID29192, port27305,
data D:\codex-artifacts\balances-capacity-20261130\isolated-mongo-data;
ownership record isolated-mongo-owned.json is in that artifact directory.

The 336-file broad run started BEFORE the last narrow-reader changes and is
therefore NOT exact-head acceptance. It has now FINISHED:8333 passed,26 failed,
151 subtests passed,12 warnings, exit1,2233.29s. Its parentPython22684 and
pytest36956 are finished; Mongo29192 remains available. Read
affected-regression.log, affected-regression.xml and the extracted
affected-failures.json in that same private artifact directory, then reproduce
failed cases fresh on the latest source. Fifteen failures are ImportError for
hydrate_view because the old module was cached before that helper was added;
the later135-test fresh run already passed those provider paths. Remaining
groups: six recovery-proof projection expectations, one context-diagnostics
projection expectation, the exchanges read-allowlist, one shipment-scan growth
check and two Windows child process priority expectations. Do not blindly
broaden source authority or weaken checks; diagnose against current source and
baseline where appropriate. The focused log is final-narrow-read-contracts.log. Earlier notification
explain InvalidBSON was reproduced on ORIGINAL code against local Mongo7.0.16;
keep strict decoding and require the Linux Mongo8.0.12 CI case to pass.

First next action: collect those failures and fix/retest only genuine remaining
regressions. Then checkpoint final source A, run a single governed candidate
build, review/freeze intent-only B and run exact-B CI before normal merge.
GitHub CLI C:\Program Files\GitHub CLI\gh.exe is authenticated as AMASI-SA;
the connector lacks workflow dispatch. The existing release candidate workflow
is mezan-production-release.yml, ID330739464, accepts workflow_dispatch input
candidate_source_base_git_sha=<fresh reviewed Production J> on the task ref.
Artifact name: release-v5-reviewed-intent-candidate. No workflow was dispatched
by this task yet. Governed toolchain supports Linux only; Windows files use
mixed CRLF/LF, so review candidate hashes against Git blob bytes and do the
real configured adapter rehearsal in /app. Do not weaken validators.

Emergent is accessible through the authenticated IN-APP browser, project
Salla-Analytics. Retained tabs:4 app.emergent.sh/chat and6 Code IDE at
https://vscode-f5e6b93a-68a2-4155-84ad-e55b4fa936d3.preview.emergentagent.com/?folder=/tmp.
Use CUA only for UI and its terminal; no SSH session exists. Our terminals
are2,4,6; avoid peer terminals1 and5. Terminal4 contains the official status
result active:false after the WhatsApp owner finished; this is historical,
not authorization to skip a FRESH status before /app mutation/rehearsal.
Terminal6 is idle. Use paste then Enter and verify the next snapshot; typeText
is too slow for long commands. Preview .env Mongo returned no active state,
which is not a Production size measurement. Live overflow subtype remains
unknown. A database viewer was opened and closed without entering credentials
or accessing live financial rows. Secrets UI showed the new flag absent;
no setting was changed. The latest OTHER task publication visible was03:47.

Read root AGENTS.md: current protocol is V5, stricter than the old pasted V2.
Use fresh official status, preserve unrelated /app files, never reset --hard
or clear/borrow another lease. Production is origin/hotfix/prod-snap-meta-final
only. Rehearse configured yarn build, own prepare, immediate prepublish, newer
explicit visible deployment success, unchanged official verify --url
https://mezansalla.com (three internal probes), then inactive status.

New writes MUST remain OFF for the first read-support publication. Only after
its full verification/inactive gate may OPERATIONAL_STATE_PAGES_WRITE_ENABLED
be set to true in live runtime configuration and the same reviewed code
republished under a second own prepare/prepublish/verify cycle. Existing paged
states must stay readable even if adoption is later disabled. Never downgrade
to an old reader after conversion. No real financial retry by the agent.

## Earlier checkpoint details (historical; resume state above takes precedence)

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
