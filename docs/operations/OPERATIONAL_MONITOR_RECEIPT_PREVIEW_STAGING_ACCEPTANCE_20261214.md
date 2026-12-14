# Owner receipt-preview staging acceptance — 2026-12-14

## Scope and deployment prohibition

This is a **manual staging-only acceptance contract** for draft PR #2405 (which supersedes review-only drafts #2396 and #2399).
It does not authorize a production merge, deployment, activation, worker, or
financial repair. Obtain the exact full Git SHA from PR #2405 at test time;
do not substitute an older SHA's passing CI results. The current `hotfix/prod-snap-meta-final` release-target head must be rechecked
against the candidate at test time; never reuse an older CI result if that
accounting branch advances. No financial writer or balance schema may be
modified to enable monitoring.

The module exposes one **owner-click-only read-only GET** below the existing
Mezan 2 monitoring workspace:
`/operational-balances/workspace/monitoring/settlements/receipt-preview`.
The frontend has a six-group responsive navigation covering 25 categories.
Desktop uses a scrollable right sidebar; mobile uses a grouped top selector.
Only the selected category is mounted. Inside `settlements`, the saved alerts
and the owner-click source preview are **exclusive tabs**, not stacked panels;
returning to saved alerts must preserve their results.
This GET reads original stored provider receipts only after an explicit click;
a plain monitoring-page load does not start a source scan.

## Acceptance before any switch is enabled

1. Pin the candidate's exact full commit SHA and confirm focused monitoring,
   isolated MongoDB, provider parity, frontend Vite build and React DOM tests
   **pass for the same SHA**. Stock/tracking/Qoyod checks must be reconciled
   with the review branch; cancelled jobs are not passes.
2. On a separately isolated staging deployment, confirm the owner can open
   the monitoring page and see the new **معاينة سندات القبض** button while
   all preview switches are OFF. Clicking must return **unavailable/disabled**,
   not zero receipts and not a financial posting. Staff and foreign-owner
   sessions must receive 403; POST/PUT/DELETE must not be available.
3. Take independent **read-only** before-state fingerprints/row counts for
   MZ2 bank receipts, daily movements, settlement drafts, journal groups
   and entries, operational balances and existing immutable monitor headers
   and items. Keep them private on the staging host; never send customer
   details, full bank messages or secrets to browser logs or CI artifacts.

## Only within the isolated stage

Enable only these three stage-local, default-off switches:

- `MEZAN_MONITOR_PROVIDER_RECEIPT_HTTP_PREVIEW_ENABLED=1`
- `MEZAN_MONITOR_PROVIDER_RECEIPT_PAGING_ENABLED=1`
- `MEZAN_MONITOR_PROVIDER_RECEIPT_READ_ENABLED=1`

Keep all posting/repair/replay switches unchanged. The combined saved
settlement-generation preview is a separate feature and is **not** needed
for the per-page UI.

1. With the staging owner session, explicitly click the button. The current
   page must report `coverage=partial`, `count=null`,
   `financial_posting_performed=false`, and at most 25 inspected vouchers.
   Verified native receipt amounts may be shown; no whole-store count may
   be inferred. Empty findings on a page mean only no exceptions **on that page**.
2. Follow `next_offset` with the returned owner-bound `manifest_digest`.
   A changed source manifest or extra voucher inserted between pages must
   invalidate continuation. A single manifest beyond 512 vouchers must be
   unavailable rather than silently truncated. No other owner's voucher
   may appear. Previous saved shipping/refund/settlement alerts must remain. Verify the
saved-results tab is restored intact after visiting the source preview; on
mobile, the category selector must retain the chosen section without opening
all other categories or automatically requesting original receipts.
3. In a disposable staging fixture, revoke the owner role or journal-view
   permission **during** a source read. The GET must return 403 and disclose
   no partial voucher evidence. Test the original role again only with a new
   authorized request; never silently reuse a denied result.
4. Re-read the independent before-state sources and verify no receipt,
   bank movement, settlement, ledger group/entry, operational balance or
   immutable monitoring snapshot was inserted, updated, deleted or reposted.
   Browser response and logs must not contain bank source messages,
   private customer data, tokens, or `_verified_readings`.

## Fail-closed behavior and rollback

If the exact code SHA differs, permissions are ambiguous, the original
source is stale/too large, a manifest changes, or any stage ledger row
changes: **do not enable on production**. Set the three staging switches
back to OFF. Do not call a posting/recovery worker and do not delete or
reset original receipts to make the preview pass. Retain only a sanitized
acceptance result with SHA, timestamps, test status and reason codes.

A passing staged UI read still does not certify that the merchant's
full accounting has been reconciled. Production eligibility additionally
requires owner-authenticated release approval, unchanged production Codex
writer identity, separately governed deployment, and a post-deployment
read-only health check. None of those is performed by this document.


## Offline evidence structure check (does not authenticate stage)

The draft now includes `backend/operational_monitor_stage_evidence.py`, a
**purely offline** validator of a sanitized JSON handoff. It never makes
HTTP/database requests, opens a bank record, activates a feature flag, or
approves deployment. Its output deliberately says
`structure_valid_manual_verification_required`, NOT "owner accepted".

Only an **independent authorized stage reviewer** may collect the evidence
from a separately isolated stage after a real owner login. Do not create an
attestation merely by copying unit-test fixtures or GitHub synthetic evidence.
Do not upload any raw source receipts, customer data, session cookies,
bank messages, tokens, or fingerprint collection credentials to GitHub.

Run against a locally retained, sanitized evidence file:

```sh
PYTHONPATH=backend python -m operational_monitor_stage_evidence \
  --evidence /private/stage/monitor-evidence-sanitized.json \
  --expected-sha FULL_40_CHARACTER_CANDIDATE_COMMIT_SHA
```

Required schema: `mezan-monitor-owner-stage-evidence-v1`. It must contain
the exact candidate SHA, isolated-stage and real-owner/journal-view
attestations, staff/foreign-owner/revocation 403 test results, non-GET
rejection, explicit click-only GET activity, zero mutating HTTP requests,
all preview switches OFF before and after, preserved previously saved
alerts, fail-closed manifest-change/oversize tests and partial-only
receipt pages (at most 25 IDs per page, 512 in one manifest). The `count`
field remains `null` and both posting and full-source-inventory flags
are `false`.

An independent source observer must supply **before and after**, for each
of these eight collections, only `{sha256, row_count}`: bank_receipts,
daily_movements, settlement_drafts, journal_groups, journal_entries,
operational_balances, monitor_headers and monitor_items. Missing sources,
changed fingerprints even with unchanged row counts, inconsistent page
cursors, or invalid permission tests cause a **rejected** result. The
validator accepts only the documented metadata fields at every level; extra
raw receipt text, customer identifiers, bank messages, cookies, or session
data are rejected rather than silently ignored. It emits only reason codes,
not the data it received.

A structural pass **does not** verify the reviewer's signature, authenticity
of owner credentials, correctness of original source reads, the integrity
of the independent fingerprint procedure, full merchant financial coverage,
or release authorization. The separate human owner-session acceptance and
production release/backup identity gates above remain mandatory.
