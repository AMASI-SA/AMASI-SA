# Monitoring data acceptance and activation — 15 Dec 2026

Task: MEZAN-MONITOR-DATA-ACTIVATION-20261215. Branch:
`codex/mezan-monitor-data-activation-20261215`.
Reviewed production base for the 16 Dec continuation:
`e4b16f71bb7cadb89c6975a3567136a25ed7d65f`.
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

The original-data observation acceptance has passed on immutable source
`099c1f7764f11ca5400f20a6fb8133c220e40da9`; retained evidence is private.
This acceptance covers the deliberately partial saved-source service, not the
separate native one-record, external-bank or original-receipt proof gates.

Finish the coordinated courier source, including the independently tested
request-deadline fixture correction, on the latest reviewed production lineage.
Include its production merge in this eight-path monitoring candidate and run
fresh exact-head CI. The courier chat owns the final combined code publication;
this chat owns the saved-service activation after its verified handoff. Freeze a fresh governed A/B pair before
changing the production workspace. Preserve all current financial changes,
reviewed security fixes, unrelated files and the original cloud editor/terminal.

The owner already authorized merge, publication and saved-service activation.
Follow the complete inactive-status, Linux adapter rehearsal, prepare,
prepublish, newer platform completion and official live verify3 protocol. First
publish the code with the saved service OFF. Only after that proof bind the
verified genuine owner, enable only the saved-source service in Live secrets,
repeat the guarded publication and inspect an actual saved cycle. Other native
probe and receipt-preview flags remain separately gated. No financial repair,
replay, provider/advertising action or bulk send is included.

## 16 Dec 2026 original-data continuation

The provider delivered the genuine full production database archive and index
manifest. Exact file size and SHA-256 match its authenticated delivery; manifest
collection/document/index totals agree. The archive reflects a short replica
export window, not a guaranteed atomic cross-collection instant. Private source
material, owner identity, credentials and expiring download links stay outside
Git.

The genuine-data acceptance source is
`099c1f7764f11ca5400f20a6fb8133c220e40da9`. The current integration branch is
`codex/mezan-monitor-owner-af4-20261216`, based on reviewed production
`af4a717629cf58e82c074aa7c7e097a345e90721`, including reviewed courier/test source
`ef2cad105dcd946e77d6405a18a0ba9c1972710e`. Confirm its natural production merge
and include that ancestry before the final monitoring PR. This branch carries
the reviewed production intent unchanged.
The saved-worker service and four-line runtime hook retain the accepted source
bytes. Exact current candidate CI and final production ancestry remain required;
historical checks do not certify a new Git head.

Restoration and genuine acceptance use an authenticated, private loopback Mongo
instance with TTL deletion disabled. No application or financial jobs are
started. Verification must compare every restored collection count/index with
the manifest, independently fingerprint original financial/source documents
before and after, run explicit owner-bound saved-monitor cycles, confirm
idempotence/cadence and actual owner/staff/revocation authorization, and read
immutable paginated observations without source reads. Status at this source
checkpoint: all446 collections,3,501,807 documents and1,147 indexes matched the
original manifest, and independent full raw-BSON/count/index fingerprints were
unchanged after the actual cycles. Two idempotent cycles, owner/staff/revocation,
foreign scope, pagination, mid-read revocation and outage retention passed with
zero outbound connection attempts. A separate minimal auth mirror preserved
original users; the full production login flow was not retested. Monitoring is
inactive. Current results are retained in #2436 and private durable evidence.

The original-data read exposed a missing scoped snapshot-session capability in
the supplier receiving comparison. Its existing original adapter and reducer
remain unchanged. The service now provides only owner-rechecked snapshot
sessions, unwraps them solely for bound source reads, rejects unrelated client
or session methods, and rejects monitor publication inside the source session.
Closed, out-of-transaction or foreign-scope sessions cannot be reused. Two
regressions failed before the fix; 46 service/saved-worker checks passed after
it. Nine synthetic native-replica service cases and the genuine original-data
read later passed on the accepted source. Fresh integration-head CI remains
required; synthetic tests alone are not original-data acceptance.

## Current integration and coverage boundary

Reviewed productionaf4a7176 contains Vite8.2.6/Rolldown1.2.19 from #2470, the
three on-demand fee-review UI files from #2474, and reviewed v5 intent #2477. The separate redundant8.3.7 proposal is closed
unmerged. Preserve the current patched dependency graph and release controls.
The cancellation fixture correction changes only a test and keeps the real
one-second outer request deadline,408 response, immutable sources, sibling
joins, lease cleanup and no-detached-work assertions. Independent read-budget
and Motor/wire suites retain the actual deadline-clamping checks.

The genuine archive produced partial saved observations for17 categories;
eight remain unavailable/unknown. Six gaps concern capacity or source integrity
(inventory, commissions, shipping, orders, cash receipts, drivers); advertising
and provider readers require interfaces outside the scoped saved-worker boundary.
Unknown results are never zero and complete financial totals are not certified.
Native one-record journals, original receipt bytes and external bank clearing
remain separately unperformed. Keep all source rows, amounts, identity, secrets
and private download links outside Git.

The shared cloud guard was inactive and tracked files clean. Only two new keys
were appended to ignored preview backend/.env in OFF/unconfigured state, with
all original bytes retained. This did not change Live settings or activate the
service. No release lease, production publication or financial write was started.
Canonical #1006 is at its comment limit; #2436, task PRs and durable private
checkpoints retain continuation. Recheck current state before every release step.

## Certified courier base for final source acceptance

The current service branch is
`codex/mezan-monitor-certified-shipping-20261216`, created directly from
reviewed courier production `2813b1316368b3a435314e3ac56d1af9f05c7b9b`
(#2481). That merge is tree-equivalent to its intent-only certificate and
preserves courier source `9ff5aa74b1b5da1c605a6233983b3ff75dfd3ffc`.
Exactly the eight monitoring paths from accepted source
`19c27bccd32ecce31c23d166f2d221361f519844` are transferred. Application,
worker, frontend, test and workflow bytes remain identical to that source;
only this documentation and the separately inherited release intent differ.

Source19c passed the genuine restored-data test and nineteen effective CI
groups, but its source-only merge was refused by the required automatic build
context on an uncertified staged base. Its artifact and private acceptance are
historical evidence, not the final deployment identity. No failed context or
writer boundary was bypassed. The new branch requires fresh exact-head checks
and a normal protected source merge. Final source A is the actual production
merge M, with its tree independently compared to the tested service head.
Original-data execution and after-fingerprints must then be pinned to M;
the independent before-fingerprints retain their true baseline source SHA.

The coordinated publisher freezes a new intent-only B from M and publishes
the combined code with the saved service OFF. Actual Live settings were read
through the cloud browser and the saved-scan enable flag was false. Only after
the publisher's newer platform success, official verify3 and inactive guard
handoff may this chat activate the fixed-owner service and inspect its saved
cycle. Earlier native/receipt switches and financial writers remain outside
this activation.
