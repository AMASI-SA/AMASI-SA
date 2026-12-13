# Native Salla → Mezan: orders that never reached Mezan (partial monitor)

**Status: draft, unscheduled, feature-off. No live Salla API was called, no real accounting records were changed.**

The preexisting `operational_order_source_batches.py` checks identity/freshness within `unified_orders`. It cannot see a real Salla order that was never imported. The existing signed payment inbox similarly cannot detect a notice that never arrived.

This new candidate answers that source gap by **reading original Salla `GET /orders` pages first**, through the existing owner-linked `salla_integration.service.call_salla` service, and comparing them with owner-scoped `unified_orders` source IDs and order numbers. It only reports **source synchronization exceptions**:

- `salla_order_absent_from_mezan_source`: a Salla-native order exists, but a matching saved Mezan source row is not found. **Not** a proven missing financial journal; payment status/captured amount not inferred.
- `salla_order_local_identity_or_freshness_conflict`: native ID/number or local freshness conflicting.
- `salla_order_created_at_unverified`: original creation date could not be placed safely after the Mezan opening.
- Older original orders (before verified opening) are excluded from new-posting candidates. Later refunds on older orders belong in the separately implemented returns sources.

## Strict separation
- `MEZAN_MONITOR_NATIVE_SALLA_ORDER_SCAN_ENABLED` defaults **off**. Library has no HTTP route, cron, scheduled task, startup hook, or finance-report coupling.
- The trusted worker must pass its authenticated owner twice, before and after the native GET; a unique connected merchant binding is checked before and after the read.
- Salla uses existing `call_salla` (read-only GET; its OAuth service may rotate credentials). No POST, status update, payment, Salla order write, Mezan sync, refund, journal or financial effect occurs.
- 50 rows per native page, at most two pages per invocation; supports `next_page`, `expected_total`, `expected_pages` continuation, with exact row-count and page-total checks. Native mutations across invocations may still exist, so **no global source completeness** or 100% success may be claimed even after the last listed page.
- Mezan local lookup is owner-scoped and bounded. Never output customer names, addresses, phone numbers, signed webhooks, tokens, financial amounts or raw orders; only the Salla source ID, order number and fixed review code.
- The source result remains `coverage=partial`, `count=null`, `financial_effects_checked=false`. Existing saved-monitor `orders` producer currently uses the signed Salla inbox. **Do not mount this native reader as a second competing writer for the same monitor category.** A future independent producer must merge, deduplicate and stabilize its findings with saved inbox and committed financial effects before publishing to that category.

## Required next step to label true missing accounting entries
- Independently enumerate eligible Salla **paid** orders, including native transaction/capture evidence and opening cutover. List membership alone is insufficient.
- Compare every expected accounting effect to the actual committed operational obligation/fact/movement under the same owner/generation. A signed webhook job marker is not proof of a booked ledger effect.
- Only then classify `not_posted` for a due journal, `partial_posting` for its missing effect, or `matched`. Handle refunds, provider fees, partial payments and bank/COD as separate legs.
- Complete candidate scan with authoritative pagination/replay consistency before claiming zero missing entries. Monitor downtime never blocks existing posting or reports.
