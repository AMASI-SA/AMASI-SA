# SALLA-STATEMENT-ORDER-REVIEW-20261129

## Current capacity follow-up (WIP, not a release candidate)

Branch: `codex/salla-statement-capacity-20261130`.
Reviewed base: `a067cdbc09dea7bc4d87e4446635d2e04df304da` (merged PR2223).
Its source/intent tree was independently checked; preserve all WhatsApp work.
Detailed continuation: https://github.com/AMASI-SA/AMASI-SA/issues/2220 and
the bounded current entry in repository ledger Issue1006.

PR2222 is already published and officially verified. Source
`22dd6e8b66b7dca4269472f8b86132da061800d5`, intent
`da362aabff18901baa286572cfa658c86999c034`, deployment
`e1dd2ea636df92e8b525662fcf19e4dab50107dd`, runtime
`rg5-22f2955c6db59c4408f4fb59e4108bf8a54312a23e4764eef555a31824e3eacc`.
Official verify exited0/verified3 after910.628seconds; actual own lease closed.
Full43195-byte stdout SHA256
`15d68a51096cc50f46d2da6e50e92842d22ec48a3f10fe8b73c852b6d651de77`
is byte-exact in durable private D evidence. Never repeat this release.

All11 existing saved Salla sources have confirmed owner authority, including
two previous approvals and nine further guarded source-only approvals. No
uncertain POST was repeated. Some UI responses exceeded their30-second budget;
explicit fresh approved=true readbacks confirmed their saves. No bank, refund
or financial transaction confirmation was performed. Customer/order/source
identifiers, amounts and private readbacks stay outside GitHub.

The one normal refresh started2026-11-29T22:57:18.461UTC and ended with
`operational_capacity_requires_archive`. It did not save a new financial
snapshot. The prior as_of21:34:16.800077UTC/459-order cohort remains in use;
the full stable cohort is retained privately. Do not claim matching or fee
acceptance, or that all original509 orders have resolved.

The source has multiple capacity rejection paths:12MiB owner head,64MiB raw
diagnostics,64MiB raw financial snapshot, and audit page/event capacity. The
store currently collapses them into the same409. The failing live branch and
byte sizes are not measured. Statement data is already in the packed maps;
there is no evidence for adding arbitrary fields or raising limits. A refresh
is not a write-free diagnostic: acquisition and claim_movement precede packing.

This follow-up adds bounded, sanitized fixed-stage scalar diagnostics
at the existing pure packing failure boundary, preserving limits, codecs,
history, monetary behavior and failure admission. Synthetic tests and an
independent review must establish those invariants. Exact live measurements
must precede any storage-format decision. The diagnostic implementation now
preserves the seven existing rejection stages and optional byte-only details
through the store failure, refresh health record and owner freshness reader.
Additional BSON measurement runs only after rejection, over five fixed fields,
with a16MiB aggregate encoding budget. Successful packing, packet bytes,
limits, history, monetary behavior, cancellation and commit admission remain
unchanged. Optional diagnostic failures preserve the original rejection.

Focused diagnostics/encoding/buffer tests:81 passed,0 skipped. Trace
integration: red2 failed/2 passed before the change; final6 passed in1.33s.
An independently identified optional-sanitizer error was reproduced red2
failed/4 passed and corrected. Independent read-only review found no remaining
material issue. The earlier combined run passed265 with10 explicit real-Mongo
fixture skips; the final integrated run with the dedicated local fixture and
exact-head Linux CI remain pending. The workflow now explicitly runs all three
diagnostic suites and rejects absent/skipped cases. No source A/intent B is
frozen; this diagnostic WIP is not storage-fix or release acceptance.

The authorized WhatsApp chat reports both phases complete, official final
verify exit0/verified3 and actual inactive at2026-11-30T01:14:13.705778UTC,
and has released its publication window. Its source remains revieweda067;
preserve all WhatsApp work and current live settings. This follow-up has made
no shared workspace, lease or Production changes. Next: preserve this verified
WIP on its task branch/Draft PR, run the final integrated local fixture and
exact-head Linux CI, then freeze a new V5 pair only when ready. Fresh actual
guard status remains mandatory before shared actions. Final completion still
requires actual capacity measurements, a storage root fix if needed, a
successful normal recalculation and same-case/cohort acceptance.

## Published source-approval follow-up (historical source note)

Detailed continuation: https://github.com/AMASI-SA/AMASI-SA/issues/2220.
Branch codex/salla-statement-source-approval-20261129, reviewed base
0259a8174632e807fa41e4b7f576669f29629790 (PR2218,28 successful checks,
10 conditional workflow skips). Preserve its13 changed paths and all prior
statement/payment/WhatsApp work. This follow-up is NOT ready to merge/deploy.

Phase1 PR2216 is ALREADY published and verified. SourceA2 b0874248289d766cc83be14090ae0b4aae8dc8ad,
intentB2 9aca4d38cd518f3abb7b36c59a4084570fb949b5, mergedM e144d6d7276bb90c57024a0b6d12b6b92e1f8f6f.
Runtime rg5-76f4e7c2d74ab85dd7350e6974e526d1ffd1712cd017f23420e40f78f9812f83;
single deployment125b6349-1e53-5c1c-9496-2779cdd56519 finished22:34Riyadh.
Official verify exit0/984.051s, verified=true/checks3/772 requests per round;
actual guard inactive20:02:07UTC. Never repeat that completed publish/verify.
Full stdout43236bytes SHA2560835f673e395cebe0c8e4d70f72949f133c035b8bdf9a9305a1cd6423bd5b898
is retained in durable server evidence; D holds summaries/hash/screenshots and
exact actual-adapter log. Full stdout transfer to D remains pending.

Live acceptance identified staff/legacy source approvals as prerequisite.
Two owner source approvals were confirmed; a further source remains unapproved
after safely reading an indeterminate retry. No bank/refund/financial
confirmation or refresh by this task. Merchant identifiers/amounts stay on D.
A pure synthetic reproduction proves updated_at-only order churn invalidates
the shared financial preview while all rows/counts/authority stay identical.
The source-only approval must use its own document/owner/actor/session/period
hash. Strict financial confirmation must keep its existing full preview.

WIP Frontend sends/validates the separate approval_hash, rejects missing or
malformed source tokens and binds the successful response to that same token.
Backend source/negative/replay/CAS tests:40 passed,0 failures/errors/skips,
exit0 (84.86s). New UI source-token/negative/response cases are included; local
UI validation and exact-head Linux CI remain pending. No new release intent, shared /app mutation/rehearsal,
lease or publication for this follow-up. Production changed:yes by the completed
phase1 only; no follow-up deployment. Next finish focused tests/complete source
checkpoint and exact-head CI before a NEW immutableA/B protocol if required.

## Historical implementation checkpoints

State: release source candidate; exact-head CI and new V5 intent pending.

Release source branch: `codex/salla-statement-release-2bd47-20261129`.
Preserved WIP branch: `codex/salla-statement-review-20261129`, Draft PR #2213.
Verified current Production base J: `2bd47afe3811f510fdcaac2901482e491bf0b7b4`.
The sections below record historical WIP and superseded release evidence; the
final adoption-above-2bd47 section is the current continuation state.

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

## Final source candidate above reviewed Production J

Current source adopts the complete reviewed task diff directly above exact
J12ef59, rather than importing the WIP merge's historic intent-file transition.
The WIP history remains remotely recoverable at9a2d5bfc33a25ae3c77b62fe12d891a0df4d4eee.
No release protocol or prior intent is weakened, reused, squashed or rebased.
The new candidate commit will be recorded by full SHA in Issue #1006 and its
release PR; a later B must change only release/release-intent-v5.json.

Final corrections also bind dashboard actual-fee acceptance to a staff file's
later owner authorization, with receipt/snapshot time bounds. Two synthetic
delayed-approval cases failed before the correction; the corrected selection
passed173 tests, exit0 (29.94s), including split/wallet and invalid authorization
metadata. Order recognition dates and exact source hashes remain unchanged.

Current verification before adoption: core/approval/employee/consumer/dashboard
150 passed, exit0 (171.73s); strict source/shipping/capture/open-cost fixtures558
passed without skips, exit0 (54.07s); exact lightweight policy28 commands/249
tests passed without web/DB dependencies; exact fee workflow310 passed without
sibling PYTHONPATH injection; frontend267/5 suites passed, exit0 (30.317s) with
durable output; supplier capability/negative no-write selection7 passed. Counts
overlap. The dedicated local synthetic Mongo is now a one-node replica set;
three previously environment-blocked snapshot families are running against it.

Final independent dashboard review covered owner/revision/currency/claim/
coverage checks, canonical-proof deduplication, financial importer scope,
wallet exclusion, per-provider actual fees and incomplete-profit masking.
The shared production snapshot owner-field issue was corrected; no second
conflicting snapshot wrapper was found. Existing financial and read-budget
assertions were preserved. New strict fixtures validate the exact three-platform
owner/uploader-or-approved-ID query and bounded projection/cursor.

Exact9a2d CI remains historical WIP evidence: one employee test retained an
obsolete five-provider fixture literal, now corrected and verified; the old
WIP merge history correctly fails the unchanged V5 source/intent transition.
New release-branch CI is required, including pinned Linux clean A/B builds and
retained candidate intent. Local cached frontend tests are not release builds.

User merge/publish authorization remains explicit. No Production runtime,
shared /app source, release lease, financial confirmation or source sync has
changed by this task. The Code IDE currently fails to load; user assistance
was requested to restore access while CI preparation continues. Actual guard
status has not been re-observed and must precede any shared source update or
rehearsal. Do not infer inactivity or touch another owner's lease.

Next safe action: push/adopt this exact source on the release branch and open
its review; require current CI and candidate-intent artifact with exact source
and reviewed base hashes. Freeze intent-only B without changing source A, verify
the reviewed B and isolated adapter routes, merge green reviewed source, then
complete the separately authorized publish with official verify3/inactive.
After freezing A/B, later status-only updates belong on a clearly identified
evidence branch that is never merged or deployed.

## Current adoption above reviewed WhatsApp merge2bd47

Production advanced to2bd47afe3811f510fdcaac2901482e491bf0b7b4 through reviewed
PR #2214 while the former release pair was completing its checks. Its seven
changed paths include the private sender-index metadata audit and startup/
shutdown hooks, tests, workflow, task documents and its reviewed intent. PR2214
had44 successful checks and no failed or pending check at review. The complete
upstream source/intent is preserved; no audit flag, index or lookup is activated
by this task.

Former immutable sourceA ed638c653c85994718a158b9457a4ca47f824259 and intentB
37b4d64b6ab414c5141e0d91eccc4368550d954f remain remotely recoverable. They are
superseded for publication and must never be merged/deployed over the new base.
Do not modify, squash or rebase either frozen commit. Historical A checks and
B adapter successes are not acceptance of the new release candidate.

This new branch applies the exact former source diff onto reviewed2bd47 as a
fresh source commit, rather than merging any old intent history. The39 feature
paths and seven upstream paths have zero overlap. Except this updated STATUS,
all38 adopted feature file blobs are required to be byte-identical to formerA;
all seven new-base file blobs, including the intent, must remain unchanged.
These checks and the new source SHA are recorded after committing/pushing in
the private preservation report and Issue #1006/new release PR.

No runtime behavior is rewritten during this adoption. The controlling user
statement-proof/split/wallet/actual-fee and owner-approval decisions, all source
guards and tests remain exactly as reviewed. Fresh current-source Linux build/
candidate validation and exact new-B CI still are required. Freeze a NEW
intent-only B after the new source A is committed; never reuse the older intent.
No Windows POSIX permission validation is claimed or bypassed.

The previous #2212 owner completed official verify3/exit0 and closed its lease.
Our own actual guard status was observed inactive before starting former-B CI.
A subsequent bootstrap precondition found shared /app already at2bd47 with
clean tracked source and454 unrelated untracked paths. It stopped before the
toolchain command or any source mutation. No shared source/rehearsal/own lease/
publish or financial action has been performed by this task.

The user explicitly authorized coordinating with the WhatsApp release task;
that task was asked to keep the reviewed base stable and coordinate one next
publication if its publish had not started. If it already started, its owner
must finish that same attempt/verify3/inactive before shared work continues.
Never borrow, close or reuse its lease. No new publication permission is needed
for our scope; the user's explicit merge/publish authorization remains valid.

Next safe action: verify preservation/static J-to-A contract, push this source
and open its replacement review; retain/validate a new exact-source Linux A/B
candidate intent, freeze only the new intent file, and require exact new-B CI/
isolated adapters. Re-fetch current Production and actual inactive shared guard
before merge/shared changes; preserve unrelated source and all454 paths. Then
matching actual adapter rehearsal, unique own prepare/prepublish, one authorized
publication, official verify3/inactive and live read-only statement acceptance.
Keep all later status-only checkpoints on the never-deploy evidence branch.
Production changed by this task: no.
