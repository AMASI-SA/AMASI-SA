# Saved monitor failure diagnosis — 18 December 2026

The live owner-bound worker completes its cycle and saves partial results for
24 categories, including orders, receipts, supplier invoices and shipping.
Advertising alone returns `source_unavailable` and has no saved generation.
The current coordinator discards the failure mechanism. The ordinary Ads
Manager UI loads, which does not establish that its saved-monitor path works.

This change retains a bounded diagnosis in the existing monitor coordinator
document: fixed schema, failing stage, fixed exception classification, and at
most six allowlisted repository-relative source locations with line numbers.
It never stores exception messages, arbitrary type/function/file names,
absolute paths, source records, credentials, customer identifiers or amounts.
The persistence boundary independently validates and copies that vocabulary.

Failed reads continue to preserve the prior generation. No failed result is
published as an empty queue. An unavailable saved incident inventory still
prevents replacement by a weaker source subset. Other categories continue.
Only the existing monitor control document receives the diagnosis; no new
database read, collection, route, financial writer or provider call is added.
The coordinator's `diagnostic_schema` establishes that this format actually ran.

This is a diagnosis increment, not proof that the advertising source or held
financial records have been repaired. After its governed deployment and official
verification, read the actual next worker result and repair the demonstrated
cause on a fresh reviewed source. Preserve the previous release identities.
Commission must remain independent of a proven principal payment; missing
payment, date, allocation, refund, settlement or shipping facts stay unknown.

Initial focused execution: 58 tests passed across failure diagnostics, saved
worker orchestration and scoped worker service. Wider checks and exact-head CI
remain required before merge. Production was not changed by this increment.
