# Prepaid retry — source qualification

## Approved dependency upgrade; fresh CI and native qualification required

Required Security Gate on source9f39062 reported six moderate findings for
glob14.0.6 through two ExcelJS/archiver production paths (three distinct
advisories). The preceding legitimate compatibility check and full Frontend
baseline518 suites/6051 tests passed. User explicitly approved glob15.0.5 and
fresh verification. Official advisory GHSA-ph72-6qx5-m2gq lists15.0.5 patched;
registry Node20||>=22 matches the governed/observed hosts. Existing minimatch
11.0.25 remains pinned. No repository dependency cooldown was found.

The approved resolution and exact-version compatibility expectation now use
glob15.0.5. Yarn1.22.22/Node24.19.0 regenerated the lock in a disposable copy in
managed temporary security storage; existing linked user node_modules was not
modified. The lock changes only glob and its dependency closure: path-scurry
4.1.8 replaces3.0.0, minimatch remains11.0.25, obsolete minipass7/lru-cache11
entries disappear. Both updated packages declare Node20||>=22. No audit
exception or policy change was made.

Fresh legitimate compatibility proof passed (exit0): exact versions, source
glob180 matches, ExcelJS XLSX round-trip and archiver ZIP. The strict production
audit and unchanged repository checker both passed (exit0):404 dependencies,
zero findings at every severity, zero blocking advisories, exceptions NONE.
Full Frontend regression is running locally against the isolated dependency
graph; fresh source CI, reviewed intent B, host checks and native rehearsal are
still required. No new publication approval is claimed for this source.

Original assessment, baseline and post-upgrade logs are retained in the managed
Codex Security standalone artifact collection for this checkout. Audit SHA256:
46de96f77ba20c36505f905dbbcc36b4da0050ede18d1633d6f8ec319e572056;
compatibility SHA256:
c42344b64b41a1fc9cbdd1ca717aec7aff5e15aac6453159cdfe65d726d690c8.
This checkpoint is not authorization to merge, publish or perform live writes.

Base: productiond80b525496f3aa34f2ac17969e793df43538080e, freshly fetched.
Branch: codex/qoyod-prepaid-on-d80-20261231. Root owns source writes.

New source qualification is required after#2688 advanced Main from7c to d80.
Imported the previous ten source paths from A77c5cc142b63fedd4bddaa6360163cdbfccb5b63
with exact Git blobs; the three newer Main fulfillment/option paths and current
intent were preserved byte-for-byte. Old#2687 A77/B842602f322e68ef5851d7dde26bdaecce1bcf996
remain immutable, recoverable evidence, not a publish candidate on this base.

Latest original shared guard was active for foreign owner codex-rose-2688,
Md80 / A07062cec2b4a1bd4e584162e3fb650ab508e260d, prepared22:50:07.686454UTC.
No lease reuse/clearing, /app materialization or new financial sends by Root.
The supplement launch was blocked by that gate before creating any process.
All work in this checkpoint is isolated local source/testing. The owner retains
the current publish/verification/handoff procedure. Standing user priority is
Qoyod recovery next after that current release; recorded in#2563/8237261912.

The previous math fix2678 is published and its original verify passed three
complete probes. Original44121B JSON is preserved outside Emergent, SHA256
8d4cca56846c04d4ed2caa45bcd7534eb64154f54386390c8baa6a176c75af73.
That completed2678 status was inactive; the newer2688 lease above now applies.
This work creates no release lease or live write.
Ten new invoice/payment pairs remain the confirmed manual task total.

## Change contract

- Surface known prewrite amount refusals as explicit per-order actions in the
  existing prepaid mode; ordinary bulk selection keeps its current boundary.
- Use the existing send_prepaid operation and existing refused-job CAS. Held
  unknown outcomes and reference-review jobs keep their current restrictions.
- Require a fresh read-only Salla payment result with exact paid==total,
  remaining==0, known currency and nonCOD before invoking the sender.
- Bind those facts to the reviewed current accounting snapshot and SAR target
  using the existing verification and sender fences. A changed fact refuses.
- Confirm invoice/payment receipts before reporting prepaid completion. If a
  matching old math hold is resolved, preserve any changed or unknown hold.
- Add rejection and concurrency/idempotency regression coverage, and preserve
  current rounding, duplicate and source-clock guards.

## Evidence and next step

Native UI and source establish the gap: prepaid-mode filtering hides retryable
rows, while generic retry-failed does not carry prepaid_only. Current send_prepaid
can rearm a definite refused job with a fresh request; no endpoint is missing.
Added a regression through the real job runner at the sender boundary for partial
payment. Against unchanged source it FAILED as expected: job status succeeded
instead of refused (1 failed,4.03s). This establishes the missing orchestration
precondition; it is not a claim of an observed production partial-payment write.

Root owns Backend and this status file. A bounded collaborator owns only the four
Qoyod order-table/client Frontend files and their tests. Existing dependencies
are linked read-only for local Jest; no package/lockfile or production source
materialization has changed. Node24.19.0 and the private task Python environment
provide the focused checks. Source is WIP and not a deployable A/B candidate.

WIP implementation now uses fresh settled facts, the real accounting snapshot
validator, existing pure SAR diagnostic and the original snapshot-fenced sender.
Unknown/open holds are blocked; a confirmed paid receipt may resolve only the
unchanged old amount hold. The Frontend exposes a separate per-order amount
retry, binds every durable ACK/poll to operation and order, and retains results.

Fresh local checks: Python -B -m pytest tests/test_qoyod_manual_send_jobs.py -q:
exit0,34 passed in4.18s. The formerly red partial-payment case is green.
Focused Jest client/page suites: exit0,53 passed in5.378s. git diff --check:
exit0. Tests isolate provider boundaries; these are not production receipts.
Independent review identified post-sender error classification, a hold change
during reference lookup, and legacy retry evidence under an old amount code.
All three are addressed: exact original read-only phase/error proof is needed
for a post-sender refusal; every POST composes the unchanged-hold check with
existing job/runner lease and authority checks; prior legacy retry evidence is
not admitted. Existing/concurrent holds are preserved on an unknown outcome.

New dedicated tests exercise real settlement/accounting validators and Mongo
CAS, with synthetic provider I/O. HTTP-boundary cases prove zero POST after a
hold changes during lookup and no second POST after a concurrent hold change.
Affected suites:136 passed plus91 subtests in15.34s, exit0. Missing/partial/
different receipts remain needs_review and cannot rearm; exact paid success
and refusal-only explicit retry are covered. Broader sender/client/currency/
status/customer suites passed177 tests in13.27s, exit0, with the repository's
synthetic key/API-origin fixtures and sibling-test PYTHONPATH. Initial missing
local test environment failures were preserved; no assertion was weakened.
Final independent review of22b4fedb reported no remaining blockers. The new
settlement suite is explicitly included in existing payment-freshness CI for
ongoing coverage. No release lease, merge, publication or financial write.

Previous exact B8426 had25 successful checks including all FOUR required checks,
native Emergent original adapter exit0 and CI host20.20.2/24.19.0 clean-clone
runtime proofs. One NONrequired Operational Balance job hit25min after its
9830 tests+173 subtests PASSED in1447.43s; the next demand-read step was cut after
27s. Original XML has9830 cases/0 failures/errors/skips and exact B/tree; the
unchanged original completeness validator exited0, independently verified.
No cancelled job is represented as green or silently waived.

This new source changes only that Backend job budget25 to40min so the unchanged
full suite and following demand/shipping/completeness checks can all finish.
No test list, assertion, fixture, skip rule, source guard or runtime timeout is
changed. All new source/intent identities, CI and native rehearsal remain to
be produced on d80; no prior A/B/RG authorizes this candidate. Fresh combined
Backend/Salla/receipt/lock/original-sender/currency/current-option checks passed
336 tests plus91 subtests in19.55s, exit0, synthetic process-only key/API origin.
Fresh client/page Jest passed53 in5.679s; diff check exit0. Imported code/test
blobs and all newer Main paths were verified exactly before documentation and
the single job-budget adjustment. Final independent integration review pending.
Next: source checkpoint/Draft, then new A/B qualification and exact publication
approval; /app rehearsal waits for the current foreign lease owner's handoff.
Any later publication requires its own exact reviewed A/B artifact and approval;
the owner's completed2678 authorization is not treated as a new-source approval.
