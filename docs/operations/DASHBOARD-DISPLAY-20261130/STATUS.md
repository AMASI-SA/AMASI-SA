# Dashboard display follow-up — 30 November 2026

## Scope and production boundary

This follow-up addresses two owner-reported display defects after the unified
release: the executive summary disappearing or temporarily losing its displayed
profit during recalculation, and TikTok hourly observations appearing while the
provider row says no data despite a known partial daily subtotal.

The isolated source branch is `fix/dashboard-refresh-tiktok-partial-20261130`,
based on protected merge `38cab85bfa403a5e96939d0b918f2f53f6d07032`.
Frozen unified source A, intent B and merge M remain unchanged.

The original unified publication is complete: deployment `e1ca7dd`, source
`3e04b1babd496bd50b97b86c0782ad1eb8adedf2`, runtime
`rg5-693e60647a2f472b2b93f3c28b08a41c83f1335c57b3a635fded2e75b871907b`.
Owner-supplied actual Emergent terminal output confirms `verified=true`,
`checks=3`, then `active=false`, completed at
`2026-11-30T15:44:33.317875+00:00`. The sanitized receipt is preserved on the
evidence branch at `0a4a22abe15ed8b461c559629944bac7527955a7`, in
`docs/operations/COMBINED-SERVER-2206-20261129/POST_DEPLOYMENT_VERIFY_E1CA7DD.json`.
The original once-only publication authorization has been consumed. This
follow-up does not authorize another publication or a lease operation.

## Source-proved causes

The executive card previously mounted only while a successful matching payload
or loading flag existed, so initial read failure removed the card. The saved
platform-spend callback also arrives before the executive calculation and its
canonical retry; combining that newer spend basis with an older executive
snapshot can temporarily withhold the previously displayed server-owned net.

The TikTok backend retains a known costed subtotal when full account/day coverage
is incomplete, and includes it in the portfolio's known subtotal. The frontend
normalizer drops TikTok's known-subtotal and availability metadata, and the row
has no partial-subtotal display branch. Positive hourly observations do not
establish complete daily account coverage.

## Acceptance contract

- Keep the executive card mounted through initial loading and read failure,
  with explicit pending/error state instead of fabricated financial values.
- During recalculation, retain a coherent last successful snapshot only for the
  same date range, financial filters and authorization scope; mark it as
  updating. Do not pair its profit with newer costs.
- Replace it atomically on a successful current response. A completed response
  that establishes unknown full spending or unknown payment fees must still
  withhold final profit. Do not recompute net on the client.
- Never retain another period, filter cohort or authorization scope's amounts.
- Show a supported positive TikTok subtotal as available and incomplete for the
  selected period, preserving null full totals and independent hourly values.
- An unproved zero known subtotal must not be promoted to confirmed zero; a
  confirmed full zero remains valid.

## Verification and continuation

TikTok normalization and row rendering are implemented and independently
reviewed. Two focused tests first failed for the intended normalization and
rendering defects. After the fix, the existing service, rendered-card and
manual-refresh suites passed all 190 tests with zero failures or skips on
governed Node 22.23.2. The full provider and portfolio totals remain null in the
partial fixture, and the original hourly observation is unchanged. Negative
cases cover absent/malformed/zero amounts, incompatible coverage, wrong dates
and confirmed full zero. `git diff --check` passed.

The executive lifecycle correction is implemented and independently reviewed.
Three deterministic rendered tests first reproduced early newer-spend leakage
during recalculation, retention failure after a failed refresh, and disappearance
after initial load failure. Additional red regressions identified late platform
evidence after the loader's bounded wait and an obsolete foreground error during
a background retry; both are fixed. A completed unknown result replaces an old
numeric profit. Authority denial and account/permission changes discard prior
amounts. Visibility cancellation is identified as paused rather than a failed
calculation.

The root independently ran the combined affected selection on the final frozen
files: **16 suites / 458 tests passed, zero failures or skips, exit0**, using
governed Node22.23.2 and the repository CRA/Jest resolver. This includes all eight
AdvancedDashboard suites, TikTok normalization/render/manual-refresh suites,
the unchanged financial eligibility and spend-merge helpers, transport cache,
authentication and card-hook tests. Component counts above overlap this combined
run and must not be added together. `VERIFICATION.json` retains file hashes,
commands, red/green summaries and review scope. `git diff --check` passed.

Fresh CI on checkpoint b1c7a7a2 exposed two inherited source-structure tests that
still required the literal old JSX binding `ProfitCard data={visibleData}`.
The new rendered refresh suite passed in that run. The two structural assertions
now require the scoped retained-data expression and its paired platform-spend
binding, while preserving every other prior assertion. No financial reference
or digest is changed. Independent review accepted this bounded adaptation.
The complete affected frontend cadence command then passed20suites/283tests
without failures or skips; the three backend source-contract tests passed.
These selections overlap prior coverage and are not added to the458total.
A new exact-source CI run is required; the b1c7 readiness artifact is not an
accepted release intent for the updated checkpoint.

One writer owns the executive lifecycle and its rendered tests; another owns
TikTok normalization, provider-row rendering and their existing tests. Root
owns integration, independent review, remote checkpoints and PR coordination.
No backend production code, commission policy, account selection, dependency, immutable oracle,
read bound, release intent, production setting or financial record is changed.

The exact live request failure code and the actual missing TikTok account/day
or valuation evidence have not been observed. Browser control is unavailable.
The private 23–29 November reconciliation and live employee statement-permission
acceptance also remain incomplete/unverified. These are separate from the
confirmed display defects and the accepted release-integrity verification.

Next safe action: preserve the final source checkpoint, open the reviewable
follow-up PR and inspect its fresh CI. A later release requires a new matching
V5 source/intent pair and separately authorized publication; the existing intent
is deliberately unchanged. No second deployment is implied. Customer records,
screenshots, actual monetary amounts, account identifiers and credentials remain
outside this repository.
