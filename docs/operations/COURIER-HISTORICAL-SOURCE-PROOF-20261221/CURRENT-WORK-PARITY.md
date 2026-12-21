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

Local actual HTTP tests first failed three cases, then passed57 adjacent cases.
Expanded directory, review visibility, missing-source, history and pagination
checks passed58; one additional real Mongo HTTP parity case is required in CI
and was not executed locally. Exact candidate CI and native review-notice
acceptance remain required. This slice does not resolve the separate financial
source completeness, owner executor correction or historical-count comparison.
