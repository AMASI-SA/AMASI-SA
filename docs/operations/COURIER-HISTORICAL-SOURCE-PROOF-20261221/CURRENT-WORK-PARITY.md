# Current work must agree across staff and courier screens

The staff list counted an unfinished native assignment after its authoritative
order status or carrier changed. The installed courier home already excluded
that row. Synthetic public HTTP reproduction: three current shipments plus one
contradictory old assignment produced staff four versus courier three. All three
status/carrier variants failed for this extra identity before the repair.

Staff `status=current` and directory current counters now reuse the actual
courier home/search projection. Eligibility is applied before pagination and
summary totals. Driver-bound unresolved original completions retain the same
policy; their restart payloads are never returned to a staff actor. Reads are
bounded and reject missing/duplicate assignment identity or exceeded capacity.

Excluded native rows remain unchanged and are returned as explicit review
identities with `review_required_total`, `review_required`, and
`current_source_complete=false`. Directory rows expose the corresponding review
count. This is current-work completeness only, not financial completeness.
The staff consumer must display the review notice before deployment acceptance.
No row is silently marked delivered, revoked, financially transferred, repriced
or deleted. Native delivered history, original fees, customer collections,
proof and money remain subject to their independent existing review rules.

Local actual HTTP tests first failed three cases, then passed 57 adjacent cases.
Expanded directory, review visibility, missing-source, history and pagination
checks passed 58; one additional real Mongo HTTP parity case is required in CI
and was not executed locally. Exact candidate CI and native review-notice
acceptance remain required. This slice does not resolve the separate financial
source completeness, owner executor correction or historical-count comparison.


The original parity source 2870e1eb7af4b1041b23bca30ee61a22a4ebd75c
passed exact CI 50846503684: 557 backend cases with no skips, 99 web suites /
1689 tests and a successful web build. This includes actual real Mongo HTTP.

The next current-work extension separates all-method customer remaining from
COD-only customer money. It sums the same authoritative per-order DTO used by
courier home; it does not call this cash received, courier custody or net balance.
Unknown values have an unavailable count, so consumers must show incomplete
rather than a complete zero. The original COD fields and delivered-history
contract remain unchanged. Actual HTTP RED: two missing new summary fields;
GREEN: 60 adjacent cases, with the real Mongo parity case skipped locally only.
An additional actual pending-completion privacy case passed: staff retains the
same current row and a pending flag but receives no courier replay payload,
proof reference, internal journal token or request fingerprint.

Staff consumer testing is in the separate native repository. Its six actual
transport/TSX cases first fail on the unchanged base, then pass with visible
review identities, legacy uncertainty, missing amounts, failed-read unknown
count and session-bound summary caching. Device acceptance and a signed artifact
of that exact later source are still required.
