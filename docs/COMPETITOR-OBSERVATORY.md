# Competitor observatory — phases 1 and 2

Tracking: #2673; isolated HTTPS integration review: #2694. The reviewed
49-path comparison is preserved at `fa1bbd0345f071cfd029e35d7f701ac0b961d2b7`
on production base `6f37b4b3328ced92c1c1654beacb3f3694894d15`. Subsequent
integration changes require final source/artifact qualification. Frozen release
decisions are recorded in the task and separate Ops branch. See
[HTTPS worker operation](COMPETITOR-OBSERVATORY-HTTPS.md) for current pairing,
authority and recovery boundaries.

## Change contract

An Arabic, responsive workspace provides source previews, source management,
public catalogue observation, image cards, list-specific rank comparisons,
history, internal alerts, favorites, candidates, and Arabic report exports.
Only complete, verified observations may be comparison baselines. First
observation means a baseline, rank movement is not sales volume, and absence
from a list does not establish stock availability or market launch date.

All data belongs to `competitor_observatory_*` collections, scoped by the
authenticated account. No operational, accounting, inventory, order,
advertising, messaging, or existing monitor writers are called. Collection runs
in a separate, explicitly configured worker; importing web routes cannot start
browser automation or schedules.

Real store identities, URLs, selectors, schedules, downloaded observations,
screenshots, and private acceptance evidence belong in an external configuration
directory. Public fixtures and CI use synthetic catalogues only. Configuration
is selected with `COMPETITOR_OBSERVATORY_CONFIG`; no real sources ship in code.
An explicit native-owner workflow approves only the minimal account-scoped
destination/schedule policy and enrolls a dedicated service verifier. The worker
keeps its private execution configuration and raw credential on its own host.

## Delivery sequence

1. Establish the independent branch and draft review surface.
2. Implement bounded collectors and safe destination validation with synthetic
   tests, and validate real source behavior privately.
3. Implement isolated persistence, durable round claims, complete-snapshot
   qualification, list-specific comparisons, history, and archive compatibility.
4. Connect authenticated routes, exports, the separate worker and responsive UI.
5. Run integrated permission, isolation, collector, comparison, scheduling,
   export, and frontend checks; record fresh evidence in the issue and draft PR.

## Acceptance evidence

The test matrix includes slow loading of more than 450 cards, failed batches,
duplicates, incorrect sorting, a product appearing in two lists, URL changes,
rank 863 to 64 producing +799, interrupted/repeated rounds, cross-account
denial, first-baseline behavior, missing observations, and mobile use.
Comparisons select a complete previous snapshot of the same list and sort,
with explicit yesterday-slot and selected-time alternatives and visible gaps.

Deployment and merge require the supervising review and coordination requested
by the owner. This change does not alter production or the existing monitor.

## Runtime configuration

`COMPETITOR_OBSERVATORY_CONFIG` points to an absolute JSON path **outside the
checkout**. There is no `.env` loading, implicit merchant seed, or fallback to
operational settings. Missing configuration leaves worker scheduling off; an
unconfigured web account receives an explicit observatory-only 503.
The private schema is version 1:

```json
{
  "version": 1,
  "timezone": "Asia/Riyadh",
  "schedule_times": [],
  "user_ids": [],
  "profiles": [
    {
      "id": "synthetic",
      "host": "catalog.example",
      "store_name": "Synthetic store",
      "allowed_hosts": ["catalog.example", "cdn.catalog.example"],
      "list_paths": ["/products", "/category/[A-Za-z0-9]+"],
      "sources": [{"url": "https://catalog.example/products", "scope": "Synthetic list"}]
    }
  ]
}
```

The real profile supplies verified public list paths, exact dependency/CDN
hosts, stable product-card selectors and its selected sorting protocol. Every
navigation and redirect is constrained to an approved list path. Subresources
are constrained to exact approved HTTPS hosts, public DNS answers are pinned,
non-read requests/downloads/service workers/WebSockets are blocked, and request,
batch, product and wall-clock limits are enforced. Unsupported or conflicting
sorting is reported explicitly. No authentication state is reused.

An explicit next cursor or pagination link must be received in the same list's
verified page chain before completion. A temporary DOM terminal marker cannot
override an outstanding next page. Delayed pages may finish within the batch
budget; missing pages remain incomplete. Absence of pagination metadata remains
distinct from an explicit pending page. Cursor values are retained only as
one-way page-identity hashes.
Even after the last response arrives, its complete received chain must agree
with the observed DOM count. Known API identities are deduplicated; when those
identities are absent, raw page counts provide a conservative check. A late DOM
append is awaited, and an absent tail cannot become a complete native list.

For a supported storefront whose native card renderer becomes slow on large
lists, a private profile can opt into `max_retained_cards` (30–500; default 0
disables retirement). Every card is recorded before its DOM element can be
retired. A WeakMap ledger distinguishes repeated reads of the same node from a
new duplicate product card. Completion additionally requires the entire captured
product-ID order to match the successful public API page chain for the exact
component category scope and best-selling sort, as well as terminal pagination
and no remaining loader. Missing or mismatched records remain incomplete; API
records never fill in unobserved cards. The default full-DOM path is unchanged.
Sampling after retirement uses independent public product and original-image
audits against the captured ranks; source identities and audit payloads stay
outside this repository.

The HTTPS identity is bound by the server to one native owner and approved
policy epoch. The external worker has no application database connection or
owner-selection argument. Staff access comes from the existing
`intelligence.competitor_observatory` browser-page grant: `read` permits reports
and exports, `write` permits source management, flags, internal acknowledgments
and archive import. A staff member remains bound to their server-stored owner;
the client cannot choose another account. Native-app delegations and advertising
review identities do not gain observatory authority.

## Separate worker

Use a dedicated virtual environment for the worker. Browser and HTTPS dependencies are
listed separately in `backend/competitor_observatory/worker-requirements.txt`.
Install a Playwright Chromium browser into that worker environment, or explicitly
configure a supported system-browser channel. Set `PYTHONPATH=backend`.

```bash
python -m competitor_observatory.worker check-config
python -m competitor_observatory.worker configure > /private/policy-descriptor.json
python -m competitor_observatory.worker once
python -m competitor_observatory.worker serve
python -m competitor_observatory.worker preview-serve
```

`check-config` performs no writes, network or browser work. `configure` exports
a minimal descriptor to a private file without database access or identity
issuance. `seed`, `--user-id` and `--manual-only` are rejected: the native owner
manages sources, and the server governs account scope and scheduling. `once`
consumes at most one server-selected collection task. `serve` and
`preview-serve` are independently supervised HTTPS consumers. None is launched
by `server.py`, module import or an existing scheduler. Both use a bounded
child with only the selected private profile and a minimal OS environment.
Neither the HTTPS service credential nor application/database/advertising
secrets enter the child. Cleanup is awaited on cancellation or lease loss.
Missing worker configuration returns an observatory-only 503. Invalid private
configuration also fails only the observatory namespace; application startup
and other pages remain available.
Operator commands run only after the selected release has passed the repository
release gates and the approved owner/service binding has been established.

### Separate-host configuration and preview queue

The web package retains the managed storage. The separate host uses its private
execution file, a downloaded approval descriptor and its own credential file.
The native owner uploads the minimal policy descriptor, explicitly approves
its revision and enrolls the worker-generated verifier descriptor:

```bash
python -m competitor_observatory.worker configure > /private/policy-descriptor.json
python -m competitor_observatory.worker preview-serve
```

Owner approval writes only that owner's validated destination/schedule policy
in `competitor_observatory_settings`. A worker cannot approve or enroll itself
and receives no native owner or staff authority.
Selectors, browser/execution limits, account allowlists, connection credentials
and diagnostic/interpreter paths remain private to the worker. The document
binds the minimal web-policy digest to an opaque full worker-configuration
revision. Changing an execution-only setting changes that combined revision
without exposing the setting. A worker derives authority from its private
configuration, rather than trusting a revision supplied by a web request.
The web router loads settings after
the existing owner/staff permission check and uses an immutable service instance
for the owner, digest and monotonic epoch. A bounded cache cannot substitute one
owner's configuration for another's. The default HTTP router never reads the
worker's private file. Missing, invalid or incompatible published settings
return an observatory-only 503.
The settings document is never returned as a public API response.

In queue mode, a web preview submits a URL to
`competitor_observatory_preview_slots`. Two fixed slots per owner bound pending
requests across web replicas. Two fixed leases in
`competitor_observatory_preview_workers` bound current preview-worker claims.
Each request, claim and result carries the owner, request nonce, configuration
digest and fenced lease identity. Slot/permit reuse, worker recovery or a
changed configuration cannot attach an earlier result to a new request.
Response size and request lifetime remain bounded. Expired or cancelled
requests release only their own claims. The logical deadline is at most 210
seconds from initial creation and retries cannot extend it.

Preview/create/update requests accept `Idempotency-Key`; batch requests derive
distinct stable keys for each item. The client generates one key per action,
preserving it for transport retries. Concurrent or completed repeats of the same
owner/key/URL/configuration reuse the same result or safe error. Reusing a key
for a different URL returns 409, and a changed configuration fails closed. A
replay cache of at most 16 entries per owner retains completed outcomes for 60 seconds
without occupying the two active slots. A keyed request can finish after its
HTTP waiter disconnects, within its original deadline; keyless cancellation
releases only its own request. TTL indexes remove expired temporary results
even while web and worker processes are stopped; Mongo's TTL deletion is
eventual. Neither this cache nor preview mailboxes are observation snapshots.

`preview-serve` is a separate explicit HTTPS consumer. It requests tasks selected
for its authenticated owner and invokes the existing bounded browser-child
bridge. Its child environment excludes Mongo, application JWT and advertising
credentials. The command supplies its own Python interpreter only when that
worker role is launched. The web process starts no browser or background
consumer. The authenticated service endpoints remain confined to the observatory.

The preview consumer and daily `serve` process have independent supervision.
Neither `configure` nor `preview-serve` seeds sources, enqueues daily rounds or
starts the daily collector. After configuration and runtime checks, explicitly
add the approved lists through the native owner workflow and supervise the daily consumer.
No additional cron process is required. A launch before the first slot on a
Riyadh date requires an explicit idempotent initial round; missed previous dates
remain gaps. Restart policies and resource limits belong to the separate worker
deployment and must preserve all existing monitor services.

Injected tests without an HTTPS owner-control policy retain the local-child
compatibility seam. Controlled owners cannot use that fallback. The default HTTP router requires stored queue settings so
the UI receives bounded idempotent previews or an explicit failure. Existing
report, history and permission contracts are preserved. The approved runtime path still
requires technical review and a fresh source A, reviewed artifact and intent-only
B; a previously frozen source/intent identity cannot be reused for its code.

The scheduled slot is a Riyadh timestamp and remains distinct from the actual
capture time. The durable round identity includes account, list definition and
slot. A source-level lease prevents overlapping runs; publication of an accepted
snapshot is fenced by that same lease. Worker restart reconciles an already
published snapshot instead of recollecting it. Missing previous days remain
gaps, never fabricated historical observations.

## Comparisons and exports

The default baseline is the latest earlier accepted complete snapshot of the
same list definition and sort. Alternative baselines select yesterday's exact
scheduled slot or an aware selected timestamp. Missing slots never fall back
silently. A changed list URL/scope starts a new series; the old snapshots remain
available as labelled historical series, with no chart line joining definitions.

The report discloses actual current/baseline timestamps and gap per list.
`delta_rank = previous_rank - rank`; price changes require the same known
currency. Unknown ratings, review counts, prices and availability remain null.
The current catalogue has its own rank in each list. New/returning labels refer
to observed membership in that list, never a claimed market launch.

Excel output has an RTL worksheet, comparison context and formula-safe scraped
text. PDF embeds the bundled Arabic Noto font and uses Riyadh comparison times.
Exports refuse to silently truncate beyond 5,000 filtered rows; narrow the
source/filter when that limit is reached. Raw legacy archives are previewed for
schema, source definition, sort, completeness, timestamp and duplicate
compatibility. Import requires the exact account-bound server-stored preview.

## Verification and private source acceptance

```bash
PYTHONPATH=backend python -m pytest --noconftest -q -Werror backend/tests/test_competitor_observatory*.py
```

The Mongo concurrency test additionally requires
`COMPETITOR_OBSERVATORY_TEST_MONGO_URL` pointing to a local disposable test
service. It refuses other destinations and creates/drops only its uniquely named
test database. The dedicated GitHub workflow supplies that service and requires
zero skipped tests. Frontend tests exercise the real page and HTTP client;
an actual-Mongo integration fixture exercises the HTTP router with a separate
worker process and a synthetic browser boundary, including owner isolation,
worker restart, unavailable-worker expiry and stale-configuration fencing.
Synthetic mobile/desktop captures and PDF rendering are retained outside the
public tree. Fresh results and any environment limitations are recorded in
`docs/operations/COMPETITOR-OBSERVATORY-2673/STATUS.json`, #2673 and draft #2684.

Private source acceptance uses `scripts/competitor_observatory_probe.py` with
the external config/output directory. A successful preview does **not** prove
full collection. Readiness additionally requires terminal pagination,
load-more disappearance, actual best-selling sorting, and first/middle/last
product rank/identity/link/image matches against the visible source. Do not
publish these merchant identities, screenshots or observation payloads to CI,
GitHub comments or the repository.

The repository continuity ledger #1006 currently rejects new comments because
it exceeds GitHub's comment limit. Task-specific status and #2673 retain the
same checkpoint fields until a supervising conversation provides a new ledger.
