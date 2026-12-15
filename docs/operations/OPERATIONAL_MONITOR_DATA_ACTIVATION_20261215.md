# Monitoring data acceptance and activation — 15 Dec 2026

Task: MEZAN-MONITOR-DATA-ACTIVATION-20261215. Branch:
`codex/mezan-monitor-data-activation-20261215`.
Reviewed production/deployment base: `9d0e308475c98673ca2ea0e3a5492131af310dab`.
The exact checkpoint commit is recorded in the PR and #2436 after each push.

The owner requested original-data testing and monitoring activation. The prior
#2453/#2455 publication remains complete with official live verification 3/3.
This task has **not changed Production or enabled monitoring**.

## Prepared behavior

The saved-source runner now has a default-off service registered only in the
existing dedicated background process. Both the existing saved-scan switch and
a separate server-side owner binding are required. No owner is auto-discovered
from a request or a database's first user. Current active owner identity is
rechecked before and after source reads and before monitor writes.

A server-time lease prevents two replicas from scanning the same bound owner.
The cycle has a 120-second timeout, a 180-second lease, a 30-second initial delay
and a 15-minute cadence. Cancellation and failure release only the exact owned
lease; an expired holder cannot release another replica's lease.
The next due time is also reserved atomically using Mongo server time, so a
staggered replica cannot immediately repeat a completed scan during that period.

The scanner's database boundary allows only immutable item staging and header
publication in the existing two monitor collections. A third monitor-only
collection stores the worker lease and sanitized cycle status. Source/ledger/
bank/balance writes and unregistered database methods are rejected. Source
adapters, financial writers, existing page reads and receipt-preview flags
are unchanged. Failed or unavailable categories retain previous generations;
all saved-source findings remain partial, with uncertified totals.
Interrupted reads are recorded as unknown, never as an attested absence of
source reads. Completed read evidence survives a later coordinator failure.

The only shared-runtime change is a four-line opt-in task registration.
Its exact Git blob is pinned in the writer-boundary workflow. An independent
AST hash of the remaining runtime proves every existing job unchanged.

## Verification checkpoint

- Existing saved-worker baseline: 14 passed, exit0.
- New service initially failed collection because no scheduled service existed.
- Service and existing saved-worker checks: 43 passed, exit0.
- Every focused monitoring test: **1828 passed**, zero skips/failures/errors,
  exit0, Windows Python3.13.15. Timezone data was installed only in a task-private
  test-dependency folder; application dependencies are unchanged.
- Real isolated MongoDB service tests are prepared for actual replica lease
  exclusion, expired-holder fencing, revocation, timeout cleanup, idempotency
  and unchanged financial sources, including new/existing index compatibility.
  The eight cases use an independent, strictly loopback fixture. Execution/CI
  remain pending at this checkpoint.
- Original-owner dataset acceptance remains **NOT PERFORMED**.
- Follow-up interruption regression: after one actual source read, the initial
  service incorrectly returned source_reads_performed=false. The regression
  failed before the fix; failure/timeout/cancellation now keep this evidence
  unknown, with no raw exception text. Latest exact-head CI verifies the fix.

## Original data access

The owner's production Database Manager and authenticated application session
are available. The workspace database is a separate loopback preview database.
The managed production cluster rejected direct workspace connections with a
network timeout, without an authentication, DNS or certificate failure.
The Database Manager's selected-collection Advanced options exposes only
New document; the documented Download collection option is absent.

Emergent documents managed production export through the Database Manager or
support, with no external client connection or self-service Atlas backup access:
[database guide](https://help.emergent.sh/database-mongodb),
[full export guide](https://help.emergent.sh/export-your-app).

The owner explicitly approved sending the prepared full database export request
to Emergent support. It was sent from the account verified to match the project
owner; the private mail receipt is retained outside Git. No raw data, connection
strings, credentials, email identity or tokens are stored in this document.

## Next safe action

Finish real isolated-Mongo and exact-source CI verification of the default-off
service. Obtain the actual private export, record its provider provenance and
checksum, restore only into a separately owned loopback stage, and pin the
current reviewed source. Verify genuine owner/source evidence and before/after
financial fingerprints, two idempotent monitor cycles, owner revocation and
saved pagination integrity. Synthetic fixtures cannot substitute for that test.

Only after the required original-data acceptance may the already authorized
production activation proceed: record the actual authenticated owner binding,
perform a fresh governed A/B release for any reviewed source change, prepare,
prepublish, publish and require newer platform completion plus official verify3.
Then enable only the saved observation service for that bound owner, observe
its actual saved cycle, and retain sanitized proof. Native one-record probes
and receipt-preview flags remain separately gated; no financial repair/replay
or provider/advertising action is included.

Unrelated root Qoyod work, existing cloud editor/terminals and old release
artifacts are preserved. Canonical #1006 is at GitHub's comment limit;
#2436, the draft PR and the durable local checkpoint retain continuation.
