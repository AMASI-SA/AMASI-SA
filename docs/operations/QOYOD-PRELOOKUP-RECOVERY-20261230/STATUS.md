# Qoyod prelookup recovery — WIP

Task: complete the owner's paid-order recovery, using programmatic connections
and without native screen control. Repository AMASI-SA/AMASI-SA, current source
branch `codex/qoyod-prelookup-release-20261230`. Base J:
`dd4b5aca084ed99187708b92b8839b83a5753ad3` (merged stock PR #2665).
The earlier WIP branch `codex/qoyod-prelookup-recovery-20261230` remains intact at
`9498b57865a21acf95011a087176b8d4c660020b`. Its four runtime/test blobs were
transferred unchanged to this new branch above the latest production source;
all newer inventory, assignment and security source is preserved.

This source awaits current-base CI and is not yet ready to merge or deploy.
No intent B, lease, production change or provider financial write by this
checkpoint. The 36 focused tests were rerun successfully on this current base;
the exact runtime/test blob comparison with 9498b57 is empty. J..HEAD contains
no release-intent history. Earlier CI is not acceptance for this new source.

## Confirmed prior release

Qoyod PR #2656 was merged and published. Its original guard result was recovered
from `/app/.release-preserved/QOYOD-PAID-2656-R2/verify-20261229T210219Z.stdout`:
verified=true, checks=3, protocol=5, source
`141b0b9a86dc5770cd5da1661aac697427a5418c`, deployment
`87b3356bdf9e97bf3d5016f29bd14af7df3ff025`, runtime
`rg5-39a4fee6a38115091d863ba4d8f873bbb8209be0ad65812393e7f220103da4ae`.
Original stdout SHA256:
`9b8b4a2364ddeb46275298ac7a9c075fe6157a4afbb0f347e234fa3057dc27dc`.
It checked 788 public frontend requests per observation and closed its lease.
The newer original status reported an active foreign lease for
`pilot13-restock-2657`, prepared 2026-12-29T21:28:58.894664Z. Preserve that lease.
No manual financial admission has occurred while it is active.

## Gap reproduced

The retained comparison displayed 30 prepaid-method 404 review candidates.
The read-only interruption preview admitted zero of 264: 187 open locks,
51 insufficient lock evidence, and 26 insufficient start evidence. Counts are
selection evidence, not present invoice absence or proof that every order is paid.

A bounded authenticated production lock read found an in-progress automatic
lock with its own durable `reference_phase.stage=lookup`. Source inspection
confirms that the sender atomically changes this marker to `write_possible`
before its customer/product/invoice/payment write path. The existing-invoice
branch before that boundary only saves local markers and refuses a new send.

Added the synthetic regression
`InterruptedTest.test_closed_audit_can_review_fenced_prelookup`. It deliberately
uses a recent lock, a matching closed run and lookup marker, so elapsed age is
not authorization. The D task venv unittest run exited 1 with the intended
failure: `open_lock is not None`. No environment failure or provider call.

## Implemented WIP contract — not release ready

Admit only owner-reviewed prepaid interrupted attempts with a matching closed
run audit, no previous manual job or invoice/payment IDs, and the exact durable
lookup marker. Preserve complete owner-bound selection generation, current role,
idle cycle, fresh Salla payment/accounting, exact totals and live Qoyod lookup.

Added a narrow `expected_prelookup_lock` to the internal sender/acquisition seam.
One CAS must transfer old in-progress actor/lock/phase to a NEW actor/lock while
remaining in progress. Do not create an intermediate failed/free state and do
not manufacture an HTTP failure. Fence the old worker's write-phase transition
and finalization by changing lock_id. The leaf sender must reject the new option
unless prepaid, reviewed snapshot and expected total are present and both local
invoice/payment markers are absent, excluding the earlier payment-only branch.

Never admit write_possible, missing/mismatched marker, changed hold/run, active
cycle, partial/unknown/COD payment, prior jobs, or ambiguous acknowledgements.
Do not broaden the failed/no-lock recovery paths in this slice. Only an actual
saved invoice AND payment may resolve the quarantine.

The read-only design reviewer approved direct atomic transfer and identified
the earlier payment-only branch as requiring a leaf rejection. The implementation
adds that rejection, exact old lock/actor/start/phase CAS, new lock identity and
closed-run timestamp ordering. The focused original reference-review suite now
passes 36 tests (exit 0), including changed/missing phase, closed-run/timestamp
validation, recent-lock transfer, old worker finalization, stale review refusal,
mutually exclusive recovery options and leaf invoice/payment rejection.
The real sender was also paused inside its provider reference GET, then its lock
was transferred before releasing the GET. The old sender refused its write-phase
transition, every provider POST mock stayed unused, and the new unmarked lock
remained held (simulated crash after claim). `git diff --check` passes.
Seven disposable real-Mongo cases (two-reviewer, five CAS changes, paused real
sender) await CI. No production or provider transport was called.
Independent read-only implementation review of runtime 69fd215 found no blocker,
and independently checked both phase races, concurrent reviewers, changed CAS
fields and eight ID exclusions with simulated storage. That review does not
replace disposable-Mongo execution or a completed provider receipt.

Draft PR #2666 is open for original CI, not merge or deployment. Its first
source checkpoint c8f023b55e80fddc65f035a30cd6920a447b43e5 launched eleven
workflows; the isolated Mongo workflow 52757405993 was still in progress when
the paused-sender test was added. Do not transfer its results to a later SHA.

Next: add negative and concurrency cases, obtain independent implementation
review, then run isolated-Mongo and original CI evidence. The implementation is
WIP and must not be frozen as a release or deployed from this checkpoint.
Keep the original production tree untouched. Do not claim financial completion
from an admitted queue or a saved selection list.

## Owner resume and current release gate, 2026-12-30

The owner explicitly resumed sending after current publication completion, using
the browser/terminal programmatically without native screen control. The Mezan
connector still reports read-only and no Qoyod network access. The old Code
session disconnected; a fresh browser connection eventually loaded and a new,
isolated terminal was created. Other terminals and clipboard were preserved.

The original guard `status` returned exit 0, active=true, actor
`stock-review-2665`, prepared `2026-12-30T13:07:22.053704+00:00`, deployment
`dd4b5aca084ed99187708b92b8839b83a5753ad3`, runtime
`rg5-e42376adc1f0601e3ac22062ac5690b3cd43725dacde44a21bf8f95cba67a8ed`.
No verify, abort, lease modification, /app source change or financial send was
performed. Preserve this foreign lease and wait for its owner's original proof.

A separate read-only public health probe still observed the preceding Source
`9980e98112836d3e16416ae21b08d0e78581fbb7` / runtime
`rg5-ffc0172029acf1e5a061115b8398b37c33dc27f7b027c814e338cbcb829ce05a`,
with verified identity, critical hashes and frontend flags true. Build metadata
returned JSON and that same source. These reads do not replace original verify.

The automatic cycle was idle/complete, finished 2026-12-30T12:53:03.756Z,
next due 14:53:03.756Z. The retained paid-method selection still displays 30
404 review candidates plus three ordinary rows. One candidate's read-only plan
was prepared, but final send was not invoked and no manual job was admitted.
Selection, payment completeness and current invoice absence remain distinct.

The next operational action is to read the exact #2665 publication success and
its original three-check verify/inactive result, then recheck current release,
cycle and plan before one canary. Confirm its saved invoice AND payment before
bounded remaining admissions; never resubmit an uncertain acknowledgement.
