# Operational Monitoring recovery — 2026-12-18

Task: `MEZAN-OPERATIONAL-MONITOR-RECOVERY-20261218`

Status: investigation checkpoint; no implementation or Production change yet.

## User contract

Cover stalled orders, receipts, supplier invoices, shipping, and the other
operational accounting sources in Monitoring, then correct the verified causes
of their posting failures. Independently proven order principal must not depend
on the availability of a separate commission calculation.

Monitoring must retain its read-only financial boundary. A justified accounting
repair uses the existing validated writer, complete source evidence, and the
required release gates; it must not invent payment, receipt, provider allocation,
opening, settlement, currency, or refund evidence.

## Baseline

- Repository: `AMASI-SA/AMASI-SA`.
- Source branch: `codex/operational-monitor-recovery-20261218`.
- Reviewed GitHub base: `49448dad91c97436bec1050f7b83fc27053f5d4b`.
- Initial connected-service Live observation: source
  `ab31b4690df82e358a7d1d2a289764bfbf248ef8`, protocol v5. This is distinct
  from the newer reviewed WhatsApp source on GitHub.
- Preserve the inventory and WhatsApp changes. The primary checkout contains
  unrelated Qoyod work and is not an edit target.
- The local Coordinator marker is absent. No board or durable peer task was
  created; ordinary isolated-worktree development applies.

## Confirmed investigation findings

- All 25 Monitoring categories have declared saved-source collectors.
- The earlier genuine isolated-original-data acceptance observed 17 partial
  categories and 8 unavailable categories. It did not certify complete
  financial coverage or an atomic original export.
- The saved worker deliberately publishes only partial evidence and catches
  category failures without replacing earlier successful generations.
- Several collectors reject over-capacity inventories instead of paginating;
  this is a hypothesis to reproduce, not an established cause for every case.
- The ready finance MCP copy currently fails its bounded-size check
  (`finance_mcp_capacity_exceeded`). This is a read-model failure and is not
  proof that accounting writers or new order postings have stopped.

## Ordered work and acceptance

1. Reproduce collector failures with the genuine isolated snapshot, using its
   read-only identity and strict loopback-only network boundary. Record only
   sanitized failure classes/reasons in repository evidence.
2. Trace every relevant stopped-source path and ensure it becomes an identified,
   paged Monitoring case with its actual reason. Correct demonstrated software
   defects while preserving tenant isolation, financial evidence, idempotency,
   and independent principal/commission effects.
3. Test the affected paths, complete category enumeration, source failure,
   revocation, paging, duplicate prevention, and before/after protection of the
   original financial collections. Unknown evidence cannot become zero cases or
   a false complete-coverage result.
4. Review normal exact-head CI and the unchanged financial writer boundary.
   If financial writer changes are necessary, review them separately from the
   monitor-only diff; never expand the boundary merely to combine changes.
5. Build the final package from its actual source merge, freeze an intent-only
   commit, and follow the complete v5 release protocol. Check the actual shared
   lease before touching `/app`; do not reuse the previous completed release.
6. Verify the new visible deployment, all three public identity/Frontend
   checks, and the fresh saved status of every category. Claim full monitoring
   only for scope whose source enumeration and evidence are actually verified.

## Continuity

Canonical continuation: own task section in GitHub Issue #2436. Issue #1006 is
at its 2500-comment cap and its opening body is historical. The completed
`MEZAN-MONITOR-SEPARATION-20261217` release is preserved and must not be replayed.
Keep future metadata checkpoints off a frozen source/intent pair.

Next safe action: inspect the current cloud release lease read-only; reproduce
and classify the eight original snapshot collector failures. No financial
posting, source-data repair, release lease, or publication has been performed
for this new task at this checkpoint.
## Reproduced baseline on original isolated data

The new checkout's 25 collectors were executed with the existing independent
read-only Mongo identity, an application network boundary admitting only
127.0.0.1:27316, and monitor writes denied. Result: 17 readable partial adapters,
8 unavailable. These are fresh observations on the pinned source, not inferred
from the historical acceptance report.

| Category | Reproduced software failure |
| --- | --- |
| inventory | Entire category rejected when customer workflow inventory exceeds one small batch |
| advertising | Protected DB adapter lacks attribute-style collection access used by native read service |
| commissions | Saved event inventory exceeds one small batch |
| providers | Same protected DB collection-access mismatch |
| shipping | Saved issue inventory exceeds one small batch before classification |
| orders | Signed inbox inventory exceeds one small batch |
| cash_receipts | Existing delivery source has order_id but no order_number; reader rejects its identity |
| drivers | Saved delivery job inventory exceeds one small batch |

Supplier receiving reads now succeed using the existing restricted snapshot
session support. Historical missing-client errors are not current failures.
Actual source inventories require multi-page publication and readback: raising
a one-page limit or slicing off later cases would lose known exceptions.

The original signed inbox also records provider HTTP403 reads. That is a
separate acquisition/permissions reason; it is not commission arithmetic and
must not be bypassed or treated as proof of payment. Original dates, carrier
identity, payment allocation, and refund execution gaps remain independently
necessary evidence. No source/financial data was modified by this reproduction.

## Verified source-reading repair milestone (not release readiness)

- Restricted native read compatibility: attribute collection access stays on
  guarded collections; asynchronous cursor reads reauthorize before/after each
  row; pure aggregate stages reject writes, joins and executable expressions.
  Focused boundary suite: 42 PASS.
- Orders, delivery jobs, customer supplier workflows/pieces, saved shipping
  issues and accepted commissions now advance through bounded batches. Native
  delivery order_id is explicitly labeled when no order_number exists.
- Large partial queues use immutable sealed segments, keeping each original
  row-manifest page at 2,000 rows. Only after every row and manifest is staged
  does a single CAS replace the category header. Missing/tampered segments,
  stale generations and publication interruption remain unknown/preserve the
  preceding generation. Public pages remain 25 rows and owner scoped. No
  unproved complete financial coverage is introduced.
- Focused reader/source/segmented-publisher suite: **150 PASS**, including all
  large-queue pages, last case, cross-page duplicates, manifest corruption,
  interruption, privacy, and generation changes.
- Fresh read-only original-data probes: all eight previously unavailable
  categories now readable. Full 25-category service execution and independent
  after-fingerprint comparison remain to perform on the final source.
- Discovered transport policy: native Salla transaction/shipment collections
  are explicitly paused globally since the prior permissions incident. The
  archived integration declares transaction-read scope, which alone is not
  current successful provider permission. Cloud workspace lookup did not find
  a unique connected binding; no external HTTP, refresh, source write or policy
  change occurred. Bind the actual owner exactly before any capability probe.

Production remains unchanged by this task. Actual cloud guard was active for
another publisher; no /app update, lease change, rehearsal or publication was
attempted. Preserve all newer inventory/WhatsApp and unrelated Qoyod work.

## Full-service reproduction and second repair milestone

The first genuine full service attempt on source
`3f87a266acc7fe22f72505ee12acb0da3985fc5b` failed its unchanged120-second
budget while staging large queues one row at a time. This is **not PASS**.
Already published categories and invisible orphan staging were retained; no
financial/source write was permitted. A bounded, monitor-ITEMS-only immutable
staging capability now uses setOnInsert batches of at most2,000 rows and checks
the active owner/lease before and after each batch. Generic bulk writes,
financial collections, foreign owners and mutable IDs remain forbidden. The
120-second budget and180-second lease were not increased.

Every pre-existing saved operational incident is also classified into a
separate Monitoring category (unknown types stay in Other). Identified shipping
incidents use the existing shipping reader; anonymous incidents remain unknown
source cases. These saved incidents are **not** certified missing journals.
Specific known order holds now show their actual static diagnostic reason,
including source-read pause/denial, authentication, current paid basis and date
cutoff. Commission gaps explicitly remain separate from proven principal.
The incident inventory must be readable before a newer combined generation
can replace the preceding queue. No original incident or financial state is
changed. Focused second-milestone tests: **109 PASS**.

Cloud workspace diagnostics found the intended active owner but no integration
row for that owner in the workspace-configured database. This is not evidence
about Live bindings: workspace `.env` is not Live configuration. No external
Salla HTTP, token refresh or pause-policy change occurred. Use the authenticated
native Live settings page for the next current-binding observation.

## Genuine isolated service acceptance on0548

- Source `0548f78cb0cb245b3a061629c5b89054caecca2a`: actual existing
  owner-bound service completed all25 categories in32.79s, within the original
  120s/180s limits. All categories published partial generations; every saved
  public page, including all large queue tails, was read back independently.
  A second actual cycle retained identical generations and row/header counts.
- Independent read-only observer compared original raw BSON, row counts and
  index fingerprints for446 protected collections before/after: **unchanged**.
  Only the three existing monitor cache/control collections were writable.
  No Production connection or financial/source posting was used by the stage.
- Private acceptance summary SHA256:
  `ceff68b46a346442749821128228ff48ffb676bbeb50ba3da282258bf17876a5`.
  The genuine archive is not an atomic snapshot. This proves saved monitor
  behavior and no original-data mutation, not complete financial coverage,
  current Live inventory, external clearing, or payment posting eligibility.
- Exact0548 Linux focused CI:1882 PASS; one new driver-boundary unit test
  failed because that intentionally dependency-free runner has no PyMongo.
  Corrected that unit fixture to use a constructor spy; actual PyMongo remains
  exercised by real-Mongo and genuine original-stage execution. Corrected
  capability suite16 PASS. No dependency/CI workflow or runtime change for this
  fixture correction. Fresh exact-head full CI remains required.
- Native authenticated Live Salla settings confirms connected store and an
  existing transactions.read grant, without a shipping.read grant. That is
  declared scope evidence, not proof that a transaction/shipment GET succeeds.
  Existing global read pause has not been opened; no new access was granted.
