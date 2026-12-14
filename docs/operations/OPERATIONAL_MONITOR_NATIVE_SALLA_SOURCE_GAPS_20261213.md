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
- **Salla List Orders requirements (official docs revised Oct 8, 2026):** `per_page=30`; request page 1, then page 2, and so forth, **sequentially within the provider's 15-minute pagination cache**. Never jump to page N from a later invocation.
- Require a bounded `from_date` / `to_date` window (max 31 calendar days, not before operational opening), use no `expanded` mode. At most six 30-row pages per independent invocation. A window larger than six pages is flagged `window_requires_narrower_range=true`, and must be split into smaller date windows; no incomplete window is certified.
- All pages checked for identical total/pages and exact per-page count/unique identity; if any page is missing, repeated or modified, fail closed and preserve the previous saved monitor result. Even a fully paged date window is only a **partial financial-source observation**, not proof all paid orders were posted.
- Mezan local lookup is owner-scoped and bounded. Never output customer names, addresses, phone numbers, signed webhooks, tokens, financial amounts or raw orders; only the Salla source ID, order number and fixed review code.
- The source result remains `coverage=partial`, `count=null`, `financial_effects_checked=false`. Existing saved-monitor `orders` producer currently uses the signed Salla inbox. **Do not mount this native reader as a second competing writer for the same monitor category.** A future independent producer must merge, deduplicate and stabilize its findings with saved inbox and committed financial effects before publishing to that category.

## Required next step to label true missing accounting entries
- Independently enumerate eligible Salla **paid** orders, including native transaction/capture evidence and opening cutover. List membership alone is insufficient.
- Compare every expected accounting effect to the actual committed operational obligation/fact/movement under the same owner/generation. A signed webhook job marker is not proof of a booked ledger effect.
- Only then classify `not_posted` for a due journal, `partial_posting` for its missing effect, or `matched`. Handle refunds, provider fees, partial payments and bank/COD as separate legs.
- Complete candidate scan with authoritative pagination/replay consistency before claiming zero missing entries. Monitor downtime never blocks existing posting or reports.

Original developer reference: [Salla List Orders, updated 2026-10-08](https://docs.salla.dev/5394146e0). The source route is `GET /orders` and requires `orders.read`. The target date ranges must be selected and authorized by the eventual owner worker; no active scanning or schedule is installed in this candidate.


## Immutable source-audit storage — separate from financial monitor categories

A second, explicitly opt-in pure monitor writer has been added at
`backend/operational_monitor_native_salla_audit_store.py` with  owner-only
`stage_native_salla_source_audit`. It accepts **only** a fully paged bounded
daily source-window result from `collect_native_salla_day_windows`, and stages
the redacted source diagnostics into the separate collection
`operational_accounting_monitor_native_salla_audits_v1` using a deterministic
insert-only SHA-256 document ID. Owner, period, source digest, reason codes,
timestamps and allowed fields are strictly validated; free-form Salla labels,
customer data and financial amounts are not retained.

The source-audit writer is **not** a new ledger/accounting writer. It does not
write to `operational_accounting_monitor_headers_v1` (the existing merged
`orders` monitor producer), `unified_orders`, payments, suppliers, refunds
or operational balances. Its output is a partial **source synchronization
observation**, never a certified financial missing-entry count, and no
source-audit generation becomes a posted journal instruction.

The source-audit collector and staging function are currently **unmounted,
unscheduled and disabled by default**. A trusted owner-bound service invocation
is required to initiate each independent scan and to persist it. The current
PR contains no production run or actual store evidence.

Acceptance: synthetic unit tests, plus a disposable local Mongo replica-set
test (`test_mz2_monitor_native_salla_mongo.py`) that verifies isolation,
idempotence, immutable generations and writes only to the source-audit
collection. The CI workflow uses `127.0.0.1:27306` with no production database
fallback.


## Owner monitoring page — read-only cached native audit

The `orders` monitoring screen in the draft PR now has a **second, separate
saved-source section** labeled **«طلبات سلة التي لم تصل إلى ميزان»**, alongside
the existing signed Salla/payment inbox section. It is not a 26th accounting
category and it does not overwrite the `orders` producer.

- `GET /api/operational-balances/workspace/monitoring/orders/native-salla-gaps`
  reads only staged immutable source-audit documents, under the existing
  web-session owner authorization and `Cache-Control: no-store`.
- `operational_monitor_native_salla_audit_read.py` re-verifies owner,
  source-only classification, SHA256 fingerprint/generation, date window,
  source ID and fixed reason labels. A corrupted document produces
  `coverage:invalid_projection` with no fabricated zero/rows.
- At most **five** most recently saved audited windows and **25** displayed
  findings are returned. Same Salla ID across overlapping windows is shown
  once; other windows/items are explicitly marked as additional/truncated.
- The React section requests the saved audit **only when the owner opens
  the orders monitoring page**. Home, assets, ordinary financial reports,
  suppliers, other monitoring tabs and accounting writers never call it.
- The user interface says this is **source synchronization review**, **not**
  evidence of a paid/eligible journal. The total number of missing posted
  orders remains unknown; `count:null` remains mandatory.
- ASGI owner/non-owner, frontend navigation, fake-Mongo integrity, and
  isolated real Mongo acceptance suites are part of this PR.

No scan runs from this GET, and no background worker or production activation
exists. Source audit stages only after explicit authenticated owner-triggered
native scanning with the separate feature flag on. The existing financial
posting flow is unchanged.
