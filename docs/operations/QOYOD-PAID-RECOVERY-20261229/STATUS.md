EVIDENCE BRANCH ONLY — do not merge or deploy this branch.

# Qoyod paid-order recovery — 2026-12-29

State: deployment observed complete; original verify result and lease status unconfirmed; no new provider accounting write.

Repository: AMASI-SA/AMASI-SA. Task branch:
`codex/qoyod-prepaid-release-r2-20261229`. Production source base:
`5eefc853d014bc55f1243bab5b1af365966a4c8f`.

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

R2 checkpoint after owner interruption/resume: Production advanced through
PR #2654 to `5eefc853d014bc55f1243bab5b1af365966a4c8f`. Its three stock
source/test changes and its exact tracked intent are preserved by using it as
the sole parent of a new linear Qoyod source. The seven Qoyod functional,
test and worker-CI blobs remain byte-identical to source
`0c6b4336b9adbea16349cebcacae88e44c8bedfb`; prior intent-only B
`8c96a05b34a746e69dc674385cf76e2c9defd619` is preserved and must not be
rebased, rewritten or reused on the new base.

That previous B passed the original Frontend build, both Host 20/24 dispatcher
contracts, Backend preflight and both original clean-clone native adapter
rehearsals. Its broad operational backend check had one unresolved concurrent
driver-approval failure (`driver_payment_review_source_conflict`, card terminal),
with 9715 other tests and 173 subtests passing. No driver approval source or
fixture was changed by Qoyod. Treat the failure as unresolved until the fresh
combined exact-source check passes; do not silently call that old run green.
Fresh affected checks including the current paid-stock regression are running.

Next safe action: dispatch the original release-readiness workflow on this
source with explicit candidate base J above; use only its new original candidate
to freeze a sole intent-only B. Open the new Draft PR and run all final required
checks, including native rehearsals, before integration. No new lease or /app
change has been made by this task, and no accounting invoice/payment has been
sent by this task. Last Code access failed with 502 after reading the previous
owner's active stock-release lease. Fresh inactive status is required before
any shared workspace change/rehearsal. A newer successful deploy and official
verify3/inactive remain mandatory before any financial recovery write.

Current checkpoint: all final B checks passed; PR #2656 is ready and merged.
Production merge M is `87b3356bdf9e97bf3d5016f29bd14af7df3ff025`, with tree
`1138993a963adc940c8201a35190373156028f63`, exactly the reviewed B tree.
Parents are J `5eefc853d014bc55f1243bab5b1af365966a4c8f` and B
`05a05363b532459a6e9d33f2ab980d6ca27eaa08`. A/B remain immutable.
The original combined Operational Balance backend check passed 9716 tests and
173 subtests, then 115 durable checks and 16 preservation tests plus 18 subtests.
Both original Host 20/24 adapter rehearsals passed. Prior driver-concurrency
failure is green on this exact B. No source was weakened to obtain that result.

The stock-route-2654 deployment visibly finished at 22:56 Riyadh, with healthy
source 206a2b8de252801f321f6b42a041f1a00a836383 and all reported source/Frontend/
critical checks true. A pending original guard status call in dedicated Terminal
6 has now returned active=false. This task never cleared that other lease.
No /app source edit, own prepare or Qoyod financial send has occurred yet.

Next: fresh inactive status, tracked-clean check and exact origin M fetch in
/app, fast-forward without reset, original `cd frontend; REACT_APP_BACKEND_URL=
https://mezansalla.com yarn build` native adapter. Preserve native output and
prepare record under /app/.release-preserved/QOYOD-PAID-2656-R2. Only after
successful matching native rehearsal may this chat prepare its own lease,
prepublish, publish once, observe newer explicit success, and official verify3 /
inactive. Then bounded paid-only preview/admission and actual invoice/payment
readback. Do not perform financial writes before those gates.

This documentation checkpoint is on a separate evidence branch to preserve
frozen A/B and the exact Production merge tree. It is not a deployment source.

## Latest native and publish checkpoint — 2026-12-29 20:48 UTC

Supersedes the earlier next-action/status paragraphs above. `/app` was fast-forwarded to M `87b3356bdf9e97bf3d5016f29bd14af7df3ff025` only after original status active=false, tracked-clean checks and fresh origin fetch. Original native build first refused two untracked backend/__pycache__ files; they were preserved outside source at `/app/.release-preserved/QOYOD-PAID-2656-R2/backend-pycache-20261229T204426Z`, without deleting data or modifying tracked source. Original build then exited 0 at `2026-12-29T20:45:52.332049+00:00`, log `native-20261229T204443Z.log`, SHA256 `5ac582df17651a42c7e7eba789944a98bae6564fe452aa9ed3ebc88b694b1b1b` in that evidence directory.

Original prepare succeeded at `2026-12-29T20:45:54.400635+00:00`, actor `qoyod-paid-2656-01a2c2da-8408-7bd0-a19e-74d6438559c1`, exact source A `141b0b9a86dc5770cd5da1661aac697427a5418c`, deployment M above, runtime `rg5-39a4fee6a38115091d863ba4d8f873bbb8209be0ad65812393e7f220103da4ae`. Original prepublish returned ready_to_publish=true, exactly these identities, protocol_version=5. Final Publish changes was clicked ONCE. Emergent observed Deployment Started Dec29 11:46PM Riyadh, event `267693af-f2f1-5b59-897c-4cb2dd01c362`; current stage packaging. This is not completion. Require newer explicit Deployment Succeeded and original verify --url https://mezansalla.com (three probes internally), then active=false before financial sends. No Qoyod financial invoice/payment write yet. Do not clear this actor's lease from another chat. A/B/M and all intent bytes remain unchanged.

Named Nabil chat acknowledged release ordering; its #2658 remains outside production until explicit Qoyod handoff. Named shipping chat confirmed #2654 verified and window handed off with active=false at 23:13 Riyadh. No broader messaging authorization inferred.

## Connection-only continuation — 2026-12-30 Riyadh / 2026-12-29 21:26 UTC

The user stopped Computer Use with physical Escape, then explicitly resumed with connections only (no screen control). No CUA call was made after that constraint. Frozen A/B/production M remain unchanged. No new manual Qoyod invoice/payment write has been performed by this task.

Observed Emergent UI before the stop: new GREEN `Deployment finished Dec 29, 11:59 PM`, new published build `460214c` rather than prior `dd82e3a`. Original verify was started ONCE in owned Terminal6, using the original guard with --url https://mezansalla.com and -B. Its wrapper captures stdout/stderr in `/app/.release-preserved/QOYOD-PAID-2656-R2/verify-<UTC stamp>.stdout/.stderr`, records exit/digest, and only after successful verify calls original status and writes `post-verify-status.json`. Last observed Terminal6 process was still python; final result and current lease status have NOT been retrieved. Do not infer inactive or clear the lease. Owned actor remains `qoyod-paid-2656-01a2c2da-8408-7bd0-a19e-74d6438559c1`, prepared at20:45:54.400635UTC, source A141b0b9a86dc5770cd5da1661aac697427a5418c, deployment M87b3356bdf9e97bf3d5016f29bd14af7df3ff025, runtime rg5-39a4fee6a38115091d863ba4d8f873bbb8209be0ad65812393e7f220103da4ae. Official verification checks390 public frontend files with cached/cache-busted variants, three complete observations; a health read alone does not replace it.

Direct public health and the connected Mezan financial manifest confirm this exact A/runtime is running, identity available, with boot2026-12-29T20:58:57.665410+00:00. Direct health had all critical hashes/backend source/control source/frontend verification flags true. That remains a separate limited observation, not the missing original verify receipt.

The existing automatic cycle (started2026-12-29T20:28:51.439Z) completed2026-12-29T21:09:42.858Z: status idle, phase complete, manual_requested=false,618 processed,7 reported sent,611 review,125 batches. Seven is an aggregate report, not a new manual-send claim or independently inspected invoice/payment evidence. Next due23:09:42.858UTC.

After cycle completion the new UI displayed30 prepaid-method404 review candidates. Read-only interruption preview of264 candidates admitted ZERO:187 open in-progress locks;51 locks do not prove pre-write termination;26 lack sufficient start evidence. None were cleared or rearmed. These are additional data/unknown-outcome barriers; the shipped selection-window fix does not override them. Retained full comparison remains the same19:17Riyadh completed generation; no new full scan after admission (and no admission occurred).

Connection findings: Mezan app-level policy already allows all actions, but its actual OAuth scopes contain mezan:read and mezan:finance:read, and no Qoyod write scope. Gateway health explicitly reports access=read-only and qoyod_network_access=false. Three bounded local reconciliation sample reads found no local invoice/payment ids, which does not prove absence at Qoyod. The configured SSH alias connected successfully to the separate ERP host, not the Emergent /app workspace; no service/data/configuration there was changed. Direct curl to the known Emergent code-server healthz succeeds200, but the normal workspace request redirects to /login (code-server password form). No browser cookies, password guessing, forged session or security change was used. Existing direct credentials for this endpoint are missing. Asked the user for an already-authenticated Emergent SSH/API connection or a local code-server credential-file path; required access remains pending.

Own native terminals:6 original verification;8 read-only diagnostic attempted but stopped at ModuleNotFoundError(dotenv) before connecting to any database;9 was an empty shell accidentally split from6, no command entered. Terminals1–5 are unrelated and must remain untouched. No direct DB query or financial mutation was executed by the failed diagnostic.

Next: obtain the authorized direct connection, read the existing original verify/stdout and post-status (do not repeat completed verification), establish the exact current lease result, then current-role/idle checks and a single existing safe404 review canary. Confirm actual invoice AND payment before bounded further admission.264 ambiguous locks require additional source/provider evidence or an explicit reviewed native recovery; never convert age or stale absence proof into permission to clear them. Nabil#2658 and the financial release have not been handed the production window yet.
