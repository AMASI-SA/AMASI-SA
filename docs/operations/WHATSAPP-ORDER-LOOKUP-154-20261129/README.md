# Production sender-index metadata checkpoint

## 2026-11-30 — final guard closed; owner requested handoff

Mezan final official verify completed at01:14:13.705778UTC, exit0, verified=true/checks3, 772requests/round,897.209s and actual_status_active=false, exactM a067cdb/A7e6b5e299/runtime9de310. Our release window is closed and the authorized peer was notified. Owner reports platform publication complete; new2037b62/greenfinished03:47Riyadh observed, exact transient success toast not independently retained. Native stage activation/auth remains VERIFIED, but actual handset acceptance FAILED: ignored order queries/stale product responses and agent-bot error/admin assignment. Fresh bounded read-only diagnosis found3 buyer GET403, buyer overlay present, failed order-reference saved but no verified order, current bot scope alltrue and authoritativeContactInbox source numeric but outside optional-plus9665XXXXXXXX. Exact provider representation/normalization and historical denial conditions still need confirmation. No runtime fix, guard relaxation, live retry, credential/ledger mutation or customer data output.

Read HANDOFF-20261130.md and evidence/handoff-current-state.json. Evidence-only branch: never deploy it.

The owner approved the private order lookup, protected configuration/index
setup, merge and guarded publication. CSA source
`ffe83b1a1dc3c885b27961e956fd34788649ba1d` is already deployed and independently
healthy, with lookup OFF. Do not repeat the CSA updater apply.

The owner separately approved the metadata-only support request on29 November
2026. Emergent replied that production Mongo commands must use the app's own
backend connection; there is no separate index/command operator console.
The [official FAQ](https://help.emergent.sh/faqs) and
[export guide](https://help.emergent.sh/export-your-app) confirm that external
production database access is unsupported. The provider's suggested code is
guidance, not authorization or acceptance evidence.

## First stage: inspect definitions

The existing process-local startup lifecycle schedules one finite audit only
when `AMASI_WHATSAPP_SENDER_INDEX_AUDIT_ENABLED=1` and all three order lookup
flags remain exactly0. The default is OFF. A process retains its task handle
even after completion; no scheduler or retry loop is introduced. Shutdown
cancels an in-flight read before the application's existing DB client closes.

The audit uses the existing async backend connection and the MongoDB
`listIndexes` command with `maxTimeMS=1500`, a512-metadata-entry batch cap and
a3-second client deadline. It rejects an incomplete batch and closes only its
own metadata cursor, without a getMore loop. Driver `index_information()`
does not accept the maxTimeMS option. Failure, invalid metadata or timeout produces a bounded status
without changing web readiness. It performs no index/document/configuration
write, order query or explain operation and registers no HTTP route.

The single `wa_sender_index_audit` JSON log contains only:

- A fixed schema/status, elapsed milliseconds and total index count.
- The three reviewed constant names and missing/matching/conflicting states.
- A matching-definition count.

Matching compares exact ordered user/phone/date/order keys, the reviewed Salla
partial filter, non-unique/non-TTL/non-sparse/non-hidden options and simple
collation. Raw metadata, unrelated names/keys/options/partial values,
connection strings, namespaces, exception text and environment values never
enter the projection. A matching definition does not establish index build
completion, query-plan coverage, tenant binding or feature readiness.

## Verification and remaining work

Eight synthetic unit cases cover default/invalid flags with no DB access,
active lookup modes, asynchronous nonblocking scheduling, one bounded read per
process, conflicting definitions, raw-metadata/exception redaction, timeout
without retry, incomplete-cursor cleanup and shutdown cancellation. Their
storage boundary accepts only the fixed index-metadata command and closing
its own metadata cursor; it has no document or index-write API.

The wider release suites were attempted on Windows:98 tests,7 failures and76
errors, including POSIX directory-mode0777 rejection and WinError1314 symlink
privilege failures. That run is not release acceptance. No release guard was
weakened; fresh exact-source Linux CI remains required.

The first source candidate's Linux backend preflight passed. Its WhatsApp job
failed before test collection because adding a stdlib-only test under
backend/tests to pytest loaded unrelated spreadsheet fixtures requiring
openpyxl. The workflow now runs the eight metadata cases with unittest,
followed by the unchanged existing pytest boundary suite. No fixture, product
dependency or test was removed/skipped; acceptance must run on the corrected
source, and no obsolete candidate intent may be reused.

Before a production audit, inspect actual live lookup flags and use the
normal release gates. The prior frozen A/B pair remains unchanged; Production
has advanced through courier and statement work. This candidate starts above
`12ef59c513eab74c0efdb2aafb6a456171ad392b`, preserving those changes, and needs
a fresh source A / intent-only B, complete CI, actual adapter rehearsal,
prepare/prepublish, newer explicit Deployment Succeeded and exact verify3.
The earlier /app rehearsal at5fb3a2 is stale against origin. No new lease,
republish, audit flag or production Mongo call has occurred for this candidate.

Review the resulting production metadata before adding the three approved
indexes. Their creation, tenant/fixed-owner/HMAC parity, queryPlanner then
bounded executionStats/CPU proof and owner handset UAT remain separate gates.
No startup index creation or automatic feature activation is included here.

Current durable evidence is the
[owned paired checkpoint](https://github.com/AMASI-SA/AMASI-SA/pull/2199#issuecomment-7246177725).
Issue1006 rejects new comments above its2500-comment limit. Temporary private
URI/key cleanup remains incomplete under the recorded Windows approval-review
rejection and Preview terminal outage; protected scratch is outside source.
