# Executive TikTok subtotal display — 30 November 2026

## Scope and source

The owner reports that a positive incomplete TikTok subtotal appears in the
advertising card and contributes to the known portfolio and commission
subtotals, while the expanded executive advertising table shows a dash.
No customer records, account identifiers, screenshots or actual amounts are
included in this checkpoint.

This isolated follow-up began on protected merge
`5560fe3706ea78f8ae59b19565587abaf43ebe0c`. Its first source checkpoint is
`8dc171a53f4a00536c799e916a5ac5159a8bd491`, preserved in Draft PR2231 on
`fix/dashboard-executive-tiktok-partial-20261130`.

Production then advanced through the separate WhatsApp catalog PR2229 to
`e4dd3b1604cc80908788a8294bb1fb4b74369f32`, tree
`638a014f1bc59a1c3effc6ce211458f4ba9e5dc2`. All 25 upstream paths, including
its inherited release intent, are preserved. No path overlaps this five-path
display correction; no upstream dashboard, financial, guard or AGENTS instruction
changed. The current candidate must be assessed against this newer protected
base, not the initial source checkpoint's base.

The first integration used normal merge checkpoint
`3413ab929b778ba8e64107135ab95e7a2d4080c1`. Its code and 359 tests passed,
but Readiness46491306904 correctly rejected that commit at source classification:
`source A must change governed source without changing intent`. The tips had
identical intent bytes, but Git's full-history query included the merge itself.
That checkpoint is preserved at
`archive/dashboard-executive-tiktok-3413-20261130`. The source candidate is
therefore reconstructed directly above the current protected base, with the
same reviewed code and unchanged inherited intent. The history guard remains
unchanged; no failed artifact or superseded intent is accepted.

## Confirmed rendering defect

`AdvancedDashboard` passes its period-matched platform snapshot into
`AdsExecutiveBreakdownTable`. The table already displays a supported Google
known subtotal, but lacks the corresponding TikTok branch. It reads the null
full TikTok total and renders a dash, although the existing normalizer retains
the supported known TikTok subtotal. Its separate portfolio total can therefore
correctly include TikTok while the provider cell hides that same evidence.

The correction reuses `tiktokKnownIncompleteAmount` against the matched
snapshot. It displays a supported positive subtotal as available and incomplete.
It does not complete the full total, derive daily spend from hourly values,
calculate a replacement net, or change CPA/ROAS. Unknown or unsupported zero
stays unknown; a confirmed full zero remains numeric. Evidence from another
period must not enter the selected period's table.

## Financial distinctions and remaining live diagnosis

No backend financial calculation is changed. Missing full TikTok account/day
coverage can make the full advertising-bank fee total unavailable even when
the rates on observed account rows are known. Recognized fees remain included
once. Unknown advertising-bank fees alone do not reject an otherwise eligible
server-reported net; unknown full advertising spend still withholds final net.

An operational-balance Tabby estimate is distinct from an actual settlement
fee and from completeness. Its estimate label does not alone prove either
complete or incomplete merchant fees. The accepted per-order estimate rounds
each order's fee and VAT before aggregation, so a calculation using the displayed
percentage and aggregate principal is not an exact settlement reconciliation.

The browser runtime is unavailable. Actual TikTok missing account/day, source
proof, duplicate or valuation details have not been observed. Read-only live
diagnosis should inspect the same-period executive coverage and reason fields,
and, if needed, existing authorized saved sync-run errors. Do not replace missing
facts with zeros or run synchronization as a diagnostic read.

## Release boundary

PR2230 is merged and its owner-supplied actual Emergent terminal verification
is complete: deployment `7064f4c`, platform success
`2026-11-30T21:23:00+03:00` (minute precision), official verifier completion
`2026-11-30T18:48:20.341492+00:00`, `verified=true`, `checks=3`, `active=false`.
Source `0e36a8eb6191471b2cff0f98a53b2e13ac5761c1`, merge
`5560fe3706ea78f8ae59b19565587abaf43ebe0c`, and runtime
`rg5-8a226b7baeec44e425eedf72a7cd45ec7a2007fd5d55c5d41d25f3112d38847f`
match the reviewed release. Independent receipt-consistency review is GO.
This is owner-terminal evidence, not a direct agent browser observation.

This source correction does not modify shared `/app`, the protected branch,
the prior frozen source/intent, release leases or production records. No new
publication of this correction has been performed. The prior PR2230 publication
is complete and must not be repeated. Any later release still requires a fresh
guard check and its own reviewed source/intent and publication scope. The
inherited intent is not a reviewed intent for this new source change.

## Verification and continuation

Two rendered regressions first reproduced the exact missing TikTok label, with
no runtime error. After the correction, both complete modified suites passed
108 tests without failures or skips. An independent reviewer ran all 13 added
cases and approved the frozen three-file patch. Root then ran the integrated
selection of six suites: 359 tests passed, zero failures, skips or runtime
errors, exit 0. These counts overlap and must not be added together.

The selection covers the executive table, actual expanded profit card,
advertising card, normalization, final-profit eligibility and fee-completeness
contracts. `git diff --check` passes. `VERIFICATION.json` retains the exact
command, tested file hashes and evidence attribution. Tests used the existing
supported Node v24.22.3; the old Node22 cache path was absent, and its initial
pre-test launcher failure is recorded separately. No dependency installation or
release rehearsal was performed. After integrating the new protected base,
root repeated the six-suite selection: all 359 tests passed again without
failures, skips or runtime errors. All three source/test hashes are unchanged;
the 25 upstream paths and intent blob were verified intact. A source-only Draft
PR is a recoverable review checkpoint, not a merged or deployed fix; fresh CI
on the new combined source remains to be observed.

Private November 23–29 fee/net reconciliation and live employee statement
permission acceptance remain unverified from the original handoff. This display
correction does not certify them.
