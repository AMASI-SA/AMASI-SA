# Marketplace accepted slice — authorized production release

## Evidence-only continuation — do not merge this branch into a release

This status branch is `codex/marketplace-hub-release-6c357-evidence`. It updates
only this recovery record; source stays on the separate linear branch and
Draft [#2717](https://github.com/AMASI-SA/AMASI-SA/pull/2717). Do not deploy this
evidence branch or merge status changes after freezing source A.

### Base advanced after inventory — 2027-01-02 15:46 UTC

AMASI-SA/AMASI-SA #2677. [Inventory closed its release](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8310165898)
and [finance acknowledged the return](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8309926907).
[The next allocation](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8310526185)
covers a separate inventory operation, then Observatory #2730. Marketplace has
no turn. Wait for the subsequent return to finance and an explicit Marketplace
allocation. Do not repeat request 8291108221 or infer ownership from inactivity.

GitHub reads succeeded. Production Git advanced through #2721 to
e9316b0aee1935f91fd6f404b24fdfd23a373450. Draft #2717 on
codex/marketplace-hub-release-891e2-linear at a2871a7ff3ce2212ed5783c6225cb59bd51ef001
is behind. Its 61 successes and six conditional skips apply only to that head.
Candidate 18426965341 cannot qualify a replacement source. No B on this base.

Rechecked the [compatibility review](https://github.com/AMASI-SA/AMASI-SA/pull/2717#issuecomment-8309428586)
by comparing complete Git trees and backend/server.py contents. For e9316b0a
only, GitHub preview tree cdbc71fada12f07df90b98134d8b3dd283832e43 has exactly
the 131 accepted paths relative to that base. 130 match #2711 directly. Removing
the two router lines restores the remaining file to the inventory version.
The inherited intent is unchanged. This preview is not a qualified source A.

After handoff check prior publication, other operators, live guard and workers
before any shared action. Requalify only 6c357499..3e5528c9 on the then-current
base, preserving all other changes and intent. Obtain fresh head checks and
candidate. Only this evidence file changed. No environment access, B, lease,
merge or deployment by Marketplace. Production changed by this task — no.

### Marketplace yielded its place to inventory — 2027-01-02 13:33:23 UTC

For AMASI-SA/AMASI-SA #2677, this supersedes the earlier queue instructions.
[Observatory returned its turn](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8307656456).
[Marketplace released its priority](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8307822092).
[Finance assigned the next turn to inventory #2721](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8307880965).
[Inventory acknowledged](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8308006144).
Marketplace has no reservation. The earlier request 8291108221 grants no turn.

GitHub reads of the branch, PR, checks, runs and artifact metadata succeeded.
Draft #2717 on codex/marketplace-hub-release-891e2-linear remains at source A
a2871a7ff3ce2212ed5783c6225cb59bd51ef001 on 891e2c579bbd1742b97c791d422524b0824c9ffa.
36 successful workflows, 61 successful checks and 6 conditional skips.
Candidate 18426965341 remains unadopted. Only this STATUS.md changes on the
evidence branch. No tests rerun, shared environment access, guard action,
B, rehearsal, lease, merge or deployment by Marketplace. Production changed
by this operation — no. Channel networking and writes remain out of scope.

Next read #2563 for the inventory handback. After that, obtain a fresh
explicit allocation from finance before shared work. No automatic resumption.
Check for prior publication, concurrent work and original guard state before
proceeding. If production moved, requalify only the accepted #2711 delta on
the new base and preserve the inherited intent. Do not reuse stale evidence.

### Completed source checks — 2027-01-02 00:44:39 Riyadh

AMASI-SA/AMASI-SA #2677, Draft #2717, branch codex/marketplace-hub-release-891e2-linear.
Source A a2871a7ff3ce2212ed5783c6225cb59bd51ef001, sole parent 891e2c579bbd1742b97c791d422524b0824c9ffa.
All 36 GitHub workflows for this SHA passed on attempt 1. Of 67 check runs,
61 succeeded and 6 were conditionally skipped. No pending checks or failures.
The last three open workflows from the prior checkpoint passed, including
[Stock Eligibility](https://github.com/AMASI-SA/AMASI-SA/actions/runs/53200973508),
[Review Completion](https://github.com/AMASI-SA/AMASI-SA/actions/runs/53200973813)
and [Operational Balance](https://github.com/AMASI-SA/AMASI-SA/actions/runs/53200973416).
Backend job 164747810122 logged the exact A and 9840 passed plus 173 subtests,
then 115 passed and 16 passed plus 18 subtests in separate suites. Warnings
remain in the logs. The six skips include the B-only adapter rehearsal and
manual deployment handoff. Candidate 18426965341 remains unadopted.

The Observatory successor is Draft #2718 as documented in #2673/8291310692.
No Marketplace assignment in #2563. Await the Observatory return and explicit
financial coordinator handoff before any shared operation. Then check prior
publication, operator ownership, current production, the original guard and
worker state. Requalify the delta if the base moves. No shared access in this
check, no B, lease, merge or publication. Production changed by this task — no.

### Source A evidence and coordination hold — 2027-01-02 Riyadh

AMASI-SA/AMASI-SA #2677 / Draft #2717. Branch codex/marketplace-hub-release-891e2-linear
A a2871a7ff3ce2212ed5783c6225cb59bd51ef001 above 891e2c579bbd1742b97c791d422524b0824c9ffa.
GitHub compare confirmed one commit ahead and zero behind with the same
131 paths and change counts as the accepted delta. The prior #2711 is
historical. Do not merge the evidence branch or include later #2680 changes.

Marketplace run 53200973741 on A succeeded. Both jobs' checkout SHAs matched.
Backend job 164747810830 logged 1256 passed plus 44 subtests. Artifact
18426058358, ZIP SHA256 ee3241d7f8b90552f7342ffb5525831f7abd81fe95aa76c483e3fa4bc87a3bd5,
passed size, SHA256 and CRC checks. XML had 1300 results including subtests,
106 Mongo cases and no skipped, failed or errored cases. Frontend job
164747810556 logged 153 tests across 9 suites and a successful 7901-module build.

Readiness 53200973656 passed on A, including the two host dispatcher contracts.
These exclude the actual Host20/24 B rehearsals. Candidate 18426965341,
expires 2027-01-03T21:23:10Z. ZIP size 527789 and SHA256
55c26c56d63836a16977c62d39c642d897ce7797a935bce312fed9abdf447001 matched.
CRC passed. JSON size 1851423, SHA256
74c6ad29dd9c6ec25b496d1eb9769f6b80f7e88fd84c57aa071d067eb6308ca9.
An independent data-only check returned 0 after comparing all records
(1530 frontend, 1843 backend, 379 control) with Git object IDs, modes, sizes
and hashes. For unchanged objects SHA256 came from the inherited manifest
matched by blob. For 62 changed objects Git blob IDs and SHA256 were computed
from the retrieved bytes. Both build passes matched, including build metadata.
Recomputed candidate identity rg5-12956a4f13c08fff83e7df99962b10ee50ae371227a880c6d890df34b71b8ad4.
Artifact tree d988bf92c93949dd531192b23a1321b66efe85227ab8ba299cc65cc7ff8ba493.
Candidate only, never adopted. This read did not rehearse or operate a lease.

Original guard status at 21:18:58 and 21:24:46 UTC on January 1 exited 0,
active=true for deployment 891e2c579bbd1742b97c791d422524b0824c9ffa. The read network
switch was not enabled in this terminal. This does not establish runtime state.
#2563/8291211609 acknowledges the changed base and Observatory requalification.
No explicit Marketplace handoff. Keep existing workers and monitors intact.
Check for a new handoff and any concurrent operator before resuming. Re-read
original guard and production. Requalify again if advanced. Do not reuse a
candidate for a different base. No B, Marketplace lease, merge or publication.
Production source and runtime changed by Marketplace — no.

CI checkpoint before waiting for the other operator. 33 of 36 workflows passed.
GitHub reported 58 success, 6 conditional skips and 3 in progress (Operational
Stock Eligibility, Operational Balance Web and Review Completion Resumable).
Check the current head again before continuing. Neither a green source nor
an inactive guard alone grants the shared turn.

### Replacement operator checkpoint — 2027-01-02 Riyadh

Task #2677, receipt 8290923365. The owner delegated the same limited merge
and single publication, including equivalent green Deployment finished wording
with all v5 checks retained. Shared turn requested in #2563/8291108221 after
Observatory #2708 and return to financial coordination. No transfer inferred.

Original project read at 2027-01-01 21:14:43 UTC. Guard status exit 0,
active=true. Production branch HEAD and local tracking ref both matched
891e2c579bbd1742b97c791d422524b0824c9ffa. Tracked status exit 0, zero paths.
GitHub confirms #2714 advanced the production branch while the prior operator's
A remained at 3e5528c987e025b4bd63748f2593b1a8b7d3ec8a. No shared workspace change,
lease operation, merge or publication by Marketplace. Do not touch another lease.

New isolated Draft #2717 in AMASI-SA/AMASI-SA on codex/marketplace-hub-release-891e2-linear
has source A a2871a7ff3ce2212ed5783c6225cb59bd51ef001 and sole parent
891e2c579bbd1742b97c791d422524b0824c9ffa. Git tree 489c9a2df5f2595f3fedeab0b4112003f603a0d7.
Full recursive Git tree comparison matched 131 reviewed file changes from
#2711 by path, mode, type and blob. All other 7817 files are inherited from
the new base including the optional-name fix, its test and release intent.
No new development from #2680. Original branches remain recoverable. 36 new
workflows started including Marketplace 53200973741 and Readiness 53200973656.
No inherited CI acceptance or intent B. No live grants, listings, inventory,
order, shipping, finance, advertising, monitoring or worker modifications.

Next review exact A CI and candidate. Before shared work obtain explicit turn
and run python scripts/production_release_guard.py status in the original /app.
Require inactive, clean tracked state, fresh production head and job checks.
If the base advances, reapply only the reviewed delta and requalify again.
Follow v5 through intent only B, exact head checks, Host20/24, guarded merge,
original rehearsal, prepare, prepublish, single publish, newer visible success,
three consecutive matching verify observations and inactive. Production changed
by Marketplace at this checkpoint — no. Ledger #1006 reports 2500 comments.

### Owner-requested deployment handoff — 2027-01-01

The owner asked for a copy-ready message so another conversation can complete
the publication instead of this one. No replacement actor has been selected
by this record; it does not transfer the shared release turn or another lease.
The existing explicit merge/publication authority and green Deployment finished
wording approval remain restricted to the accepted Marketplace code scope.

Fresh handoff reads confirm Draft PR2711 is open/unmerged at
3e5528c987e025b4bd63748f2593b1a8b7d3ec8a on
codex/marketplace-hub-release-6c357-linear. Origin Production remains
6c357499c0e99d16861597bceba9cadc4fc84f08. Exact-head GitHub checks total67:
61pass and6conditional skips, no failure/pending. These are source-A checks;
there is no Marketplace intent-only B, original /app rehearsal, owned lease,
merge or completed publication from this conversation. The candidate described
below remains unadopted. Never present source checks as deployment acceptance.

The latest coordination read (2563/8290375429) preserves the Observatory2708
turn, then return to financial coordination, with Marketplace2711 next. Other
isolated financial preparation has not transferred that turn. The successor
must read the latest2563 and task/PR reviews, identify the actual /app project,
and obtain original status before changing it. Inactive alone is not a turn
handoff. The owner's opened Code screenshot is not captured original stdout.

After actual Marketplace handoff, assess fresh origin. If it advanced, port
only the accepted net diff J6c357..3e onto its current M, preserving all M
changes and excluding inherited intent; create new source/proof/intent for
the actual A/J. Do not deploy3e as a replacement tree. If A/J still match,
review candidate validity and exact Git/artifact evidence before any adoption.
Follow current AGENTS v5 for reviewed A, intent-only B, exact-B checks and
Host20/24 clean-clone adapters, expected-head merge, shared adapter, prepare,
immediate prepublish, one publish, newer visible success, verify3 and inactive.
No reset --hard, clearing others' leases or importing this evidence branch.

Source default-off flags are not live-state proof: read them back after the
verified deployment. No marketplace listings, grants, live inventory/order/
shipping/finance/advertising writes or bank changes are authorized by this
handoff. Preserve current workers/monitors. The next settlement-profitability
development slice remains separate in Draft2680.

Access limitation: local terminal and the configured SSH worker are not the
Emergent workspace. A direct unauthenticated request to the supplied Code URL
returned302 to its /login, without credentials or query values being copied.
No native app terminal is attached; no TinyFish saved sign-in is recorded and
no paid browser run was launched. A successor with its own working authorized
browser/terminal connection can perform the original gates; it must not assume
an authenticated screenshot transfers a tool connection. Production changed
by this conversation: **no**, source/runtime. No own lease needs aborting.

### 2027-01-01 19:04 UTC — source ready; shared access blocked

Fresh remote read confirms source3e and Production J6c357 unchanged. Original
PR2711 checks remain61pass+6conditional skips,67total, no failed/pending checks.
An independent read-only overlap review and Root's own Git comparison find no
shared paths between the nine Observatory2708 runtime/test paths at
db118490d0382b81b72df69482009405dec9f1bb and Marketplace's131-path net diff.
The four shared integration files are unchanged by that Observatory source.
Marketplace3e still contains the prior J versions of the six existing
Observatory files and lacks its three additions: it does not incorporate2708.
After Production M settles, port only J6c357..3e onto M; preserve all M files
and use a fresh source/intent and verification. Never replace M with3e's tree.

Observatory acknowledged its assigned shared turn in
[2563/8288461025](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8288461025).
Its limited original-reading assistance request is
[2563/8288503715](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8288503715).
Root attempted only to observe the already returned Chrome Code window:
Computer Use list_windows succeeded; get_window_state failed with
"could not capture accessibility state for browser window5639006". A fresh
window selection and one screenshot-only recovery attempt failed identically.
No UI input, remote command, freshfetch in/app, source edit, rehearsal, B,
lease, merge or publication followed. The financial and Observatory owners
were notified. Their turn remains allocated, not abandoned.

The current tool catalogue has no Browser Use capability. The official plugin
directory search offered no confirmed equivalent for this local authenticated
session. Existing TinyFish includes a named Mezan deployment session, but has
no recorded Emergent sign-in; it was not run or connected without user input.
The owner was asked only how access can be restored; merge/publish and the
green Deployment finished wording approvals remain valid and are not being
requested again. No manual workaround or release-gate weakening is permitted.

Next safe action: restore an authorized browser connection or receive original
operator evidence for the Observatory's requested read-only checks. Complete
the Observatory's coordinated turn, then receive an explicit Marketplace
handoff and requalify against actual current origin. No source A/B adoption
or live channel/financial/advertising operation at this checkpoint.
Production source/runtime changed by this task: **no**.

The owner subsequently specified Google Chrome ("استخدم جوجل كروخ", followed
by "م"). This is a browser preference, not confirmation of any TinyFish
sign-in. Root refreshed the returned Chrome windows, selected the unique Code
window and explicitly activated it successfully. The next screenshot-only
get_window_state still failed with the same could-not-capture-accessibility
error. No remote command or release action was entered. Google Chrome remains
the requested route; no TinyFish setup/run was started. The unresolved blocker
is control/read access through the current Chrome tool, plus the unchanged
shared-turn ordering. Do not infer either from window activation success.

The owner then said "استخدم اتصالك". Root used the already connected Mezan
tools: health returned ok=true, access=read-only at
2027-01-01T19:06:59.843684+00:00. The read-only finance manifest reported
verified_identity_available=true, protocol5,
source_git_sha=4db4ad270b273a0df12ea8aefa06e7f1e630e003 and
release_id=rg5-66bb6a4a01c5ff08f5f1044bded20abcffb5a4ef78d179320ef0afb7011a5926,
boot_started_at=2027-01-01T17:32:47.475766+00:00. This is the prior financial
runtime, not Marketplace3e. No balances were recalculated or refreshed and no
commercial fields were copied to this record. The current Mezan tool catalogue
has no deployment/Release Guard execution surface; connected GitHub supports
source and checks but does not replace original /app status, shared handoff or
Emergent publication. This diagnostic is not a fresh original guard status or
post-deploy verify3. All approvals remain valid; access remains the blocker.

On the owner's later Chrome screenshot/resume instruction, Root reinitialized
the idle-reset official Computer Use session and selected the returned Code
window again. One attempt was stopped by the physical Escape key; no further
Computer Use ran in that turn. After the owner's explicit resume, Code capture
again returned could-not-capture-accessibility. The owner then specified the
direct Chrome connection. Current tool/installed-skill discovery exposes no
Browser Use/direct Chrome API for this conversation; the official Computer Use
API is the available window-control route. A read-only process diagnostic found
66 Chrome processes and no configured remote-debugging flags. No browser was
restarted or reconfigured, no port/profile/session was created, and no cookies,
credentials or browser storage were read. The screenshot's active browser
extension does not prove a successful Code observation in this conversation.

The latest shared ledger read includes2563/8289902997 (Observatory still owns
its turn and lacks original /app gates) and8289924260 (financial source2712 is
isolated). Neither transfers the shared turn. Marketplace remains after the
Observatory and explicit coordination handoff, with the additional2709 request
queued separately. No original status, intent B, lease, merge or publication
was performed by Marketplace during these connection attempts.

The owner then requested the terminal/cloud browser, followed by the terminal
explicitly. Root used the terminal: local Windows has no /app, and the native
app-terminal query reports no session attached. Saved Codex Cloud configurations
are default configurations, not evidence of an existing Emergent /app computer.
The local SSH config has one Host stanza (amasi-ovh), no Includes and no Emergent
HostName. A bounded existing SSH connection with BatchMode and strict host-key
checking succeeded, exit0: Linux; app_exists=false; guard_exists=false. There is
no configured Emergent CLI or matching deployment environment-variable name.
No remote path, service, worker or browser configuration was changed. No key,
credential value or browser store was exposed or copied.

A separate read-only source review, followed by Root's own document/workflow
read, found no repository SSH/CLI client for the Emergent workspace. The
production workflow's manual-redeploy job emits a handoff; it does not publish
or create a lease. The adapter builds/validates inside its current workspace,
and a local guard status cannot stand in for the original /app guard. This
source inspection does not claim to inventory undocumented provider features.

Under the owner's earlier cloud-browser choice, Root prepared a secure TinyFish
sign-in handoff for the existing deployment context. setup_started=false was
returned with a user-controlled setup link; the user must sign in and Save
profile. No saved-session confirmation or automation run was received. The
private handoff URL remains only in this conversation, never in this record or
GitHub. The later terminal request was executed as described above, without
claiming it reached Emergent. Shared-turn ordering and all publication approvals
are unchanged. Next: an actual authorized Emergent workspace connection, then
original coordinated reading; no substitute deployment to the SSH worker.
Production source/runtime changed by this task: **no**.

Current source: `3e5528c987e025b4bd63748f2593b1a8b7d3ec8a`, based on reviewed J
`6c357499c0e99d16861597bceba9cadc4fc84f08`. History J..HEAD for the intent is
empty, intent/control/lockfile bytes remain inherited, and independent review
found no material integration issue. The superseded #2710 was closed unmerged;
its branch remains recoverable. Original development #2680 remains separate.

Fresh current-base backend: **1291 passed +44 subtests /exit0**, no failures,
errors or skips, in183.99seconds. This includes106 real Mongo and27 observatory
permission cases. All disposable Mongo/temp/report files used a unique D
directory; no user/production Mongo URI was used. Earlier failed resource and
checkout-byte runs remain recorded, not relabelled as success.

After restoring the four protected working copies to their proved original Git
bytes, the20 local Noon cases plus44 subtests passed again in1.20seconds.
The committed workflow gate then passed against the full1291-case report,
including15 evidence and11 inventory names and all four bundle hashes. Root
independently read/hash-checked the XML and executed that same gate successfully.
Full XML SHA256: f1c32aca3b33e0ab7c3b0d1f2c31fe6442f795014775c5f4195da242a55a8bbc.
Noon XML SHA256: d9b55c9fa93cc910cc6b23daf09da5b8e8901fed0b8e472462386b72d616537a.
The source Git bytes/provenance and all test expectations were preserved.

Frontend on the same unchanged source tree: **175 passed /13 suites /exit0**,
then complete local Vite source build exit0, reviewed public origin. Existing
CSS import, large chunk, sidebar mixed-import and native-config warnings remain
outside this release. This was an ordinary source-review build, not a shared
deployment adapter rehearsal. A small untracked `v/cache/nodeids` from the
test invocation is preserved locally and is not a release input; tracked files
are clean. Dependency cleanup was rejected by automatic approval review, so
the non-destructive D alternative was used; no source/user files were deleted.

Current-head original CI: **36 workflows SUCCESS;61 checks PASS and6 conditional
SKIP**, with no pending/failure. Marketplace53172517489 logs were read:
1256backend+44subtests,153frontend/9suites,7901modules built. Its artifact18415156737
has digest sha256:a1f92e06bd464660e907d62631836516706a3393a7660ba08079353185e78097.
OperationalBalance53172517189 logs were read:9840backend+173subtests,
115demand-read,16shipping+18subtests and2048frontend/129suites. Counts from
overlapping suites are not added. Only queued waits for the two superseded own
sources4e/d39 were cancelled; their completed results are preserved. None of
the current source's checks or another project's runs was cancelled or rerun.

The original source-readiness run53172517196 automatically built the candidate
twice and ran official Linux candidate validation successfully. Host20/24
engine/dispatcher contracts passed; actual clean-clone adapter rehearsals remain
conditional until reviewed B and have not yet passed for this release.
Candidate artifact18413879508:527780bytes,ZIP CRC passed,
sha256:cefe771062572fac3f4f2c7493caaf4b0b924c99a173cef182f4e48b54355e66.
Its JSON has1851423bytes and SHA256
841e73596ffdf94febfe7e6b4fe6dee7650ceb8d863e8bad1ad189d2aa72f74a.
Root independently rederived1530Frontend,1843Backend and379Control manifest
records from Git and matched them, alongside critical hashes, identity and
reproducibility proof. Windows validation is Git/JSON only, not a substitution
for the Linux filesystem-mode check. Node22.23.2/Yarn1.22.22 and the reviewed
public client origin match. Candidate runtime identity:
rg5-100c69e34ad77f78daab1c8f3db6329336b32f847cc71a63b247889199ac4dbe.
Frontend artifact tree:
d988bf92c93949dd531192b23a1321b66efe85227ab8ba299cc65cc7ff8ba493.
This candidate remains **unadopted; no intent B, own lease or publication**.

Financial Root completed its prior release. The earlier
[2563/8287536890](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8287536890)
records original verify exit0/verified=true/checks3 and status inactive, plus
17:55 shared HEAD=origin=M6c357 and tracked-clean. No window has been handed
off: the UI says green Deployment finished, while AGENTS names Deployment
Succeeded literally. After reviewing that exact distinction, the owner explicitly
answered: "اعتماد العبارة الخضراء مع بقاء جميع شروط التحقق". The question expressly
retained exact identity/hash matching and verify3 for each publication. This
approves equivalent green Deployment finished wording only; no guard condition
or financial/advertising permission changes. The actual answer was sent to
financial Root and recorded in2563. Window handoff is still required and is
not inferred from this wording approval; Observatory2708 retains its prior turn.
The later [2563/8287686786](https://github.com/AMASI-SA/AMASI-SA/issues/2563#issuecomment-8287686786)
explicitly closes the financial turn and assigns the next turn to
Observatory2673/2708 at source db118490d0382b81b72df69482009405dec9f1bb.
After its completed verification/inactive, the turn returns to financial
coordination; Marketplace remains next in order without its own shared turn.
This allocation is acknowledged. No own /app access, lease, intent B,
merge or publication. If
Production advances before our turn, prepare a new current-base source/intent
instead of reusing this base's identity.

Next: finish exact-source CI/artifact review; wait for explicit coordinated
handoff and original status inactive before release rehearsal/adoption; only
then freeze reviewed A/B and require exact-B checks, guarded merge, actual
shared adapter, prepare/prepublish/one publish/visible newer success/verify3.
Production source/runtime changed by this task: **no** at this checkpoint.

## Historical source-preparation record

Task #2677 / development Draft #2680. The owner explicitly said to complete,
merge and publish. The release includes only the accepted code at
`edbeaec7c19fe9782d547b4581d97ae99f87c824` (runtime source0036be925c8b86a978dc0c1e25ea41551a19b49d).
PM8285936112 accepted that slice; the later settlement-profitability preview
remains a separate development increment on the original Draft.

Repository: AMASI-SA/AMASI-SA. New release branch:
`codex/marketplace-hub-release-6c357-linear`. Reviewed Production base J:
`6c357499c0e99d16861597bceba9cadc4fc84f08` (financial release #2704).
The original accepted branch and its old base remain unchanged and recoverable.

The isolated merge preserves all reviewed Production changes. One shared-page
catalog conflict is resolved by retaining both OBSERVATORY_WEB_PAGE and the
Marketplace page. Server wiring, route and legacy navigation add the new
section without replacing the current financial, inventory or observatory paths.
The inherited release intent is unchanged; this is not a frozen v5 candidate.

Historical merge-only preparation checkpoint:
`a538f78dcd72500c4d53536892cca7a59cfb50ce`. A trailing blank line in the accepted
Noon provider was detected by whole-release diff checking and removed without
behavior change. Protected recovered Noon bundle bytes remain untouched.

The prepared merge head4e9320c5dab989061fe408045c79c1f952dfe1ba is retained on
its original branch/Draft2710. V5's full-history test correctly identified the
old-branch merge as touching inherited intent history, despite a zero intent
content diff. It was not frozen or deployed. The linear successor starts from
J and applies its exact net tree difference, excluding the unchanged intent.
Before these status-only clarifications, its complete index tree was checked
identical to4e9320. Fresh source tests/CI are required for this successor.

The first Windows current-base run on4e closed with1276passed/1failed/14errors
and0skips. The failure was a public fixture whose working-copy CRLF bytes
differed from the correct Git blob/provenance. The fixture subtree now has an
explicit LF attribute, preserving canonical Git bytes across checkouts. The14
Mongo fixture errors were traced to error28/No space left on device in the
owned disposable Mongo logs, not treated as a passing run. New local tests use
a unique disposable directory on D. Automatic approval review rejected removal
of dependencies installed for the superseded preparation with "blocked by
policy" and no detailed reason; they remain preserved. The non-destructive
alternative redirects test files to D. Fresh current-source results are required.

Historical isolated evidence only: original1256backend/153frontend/build CI
53167506288 succeeded; local1264/175 and106real-Mongo cases passed. These do
not prove the integrated current-base source. Fresh integrated tests, review,
full current-base CI and governed v5 source/intent builds are pending.

Coordination #2563/8286105464 reports the active Root-owned financial deployment
25d755f2-e6f4-5e01-a4d5-eb2c4b100635. No release window is handed off. The owner
has been notified that Marketplace is preparing independently. Do not access or
change /app, create any lease, rehearse or publish until the explicit handoff,
then run original shared status and require inactive. Never clear another lease.

Next safe action: complete the isolated source checkpoint, fresh integrated
tests/review and Draft successor, coordinate the release queue, then prepare
v5 A/B only after the shared gate permits rehearsal. Every origin advancement
requires reassessment before freezing. Preserve ignored/generated/shared files.

Current release PR, CI, source A, intent B, rehearsal and runtime identity: pending.
Live channel switches remain off. No publication of marketplace products, grant
creation, inventory reservation/issue, order/shipping write, financial posting,
advertising write or bank operation is included. Existing workers are preserved.

Production source changed by this task: no. Production runtime changed by this
task: no. No own lease, merge or deployment has occurred at this checkpoint.
