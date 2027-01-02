# Marketplace accepted slice — authorized production release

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
