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
