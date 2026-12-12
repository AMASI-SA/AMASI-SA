# Mezan 2 — independent operational accounting monitor (2026-12-13)

**Status:** isolated candidate branch; monitor **source producers are not installed**. Never advertise existing registered money as globally complete or call absent source evidence zero. This document is a producer contract for independent workstreams #2372 and #2373. Performance follow-up: #2374.

## Owner decision
- All existing successful operational accounting posting, idempotency, permissions, source acquisition, and write validation remain unchanged.
- Operational balances/report page reads use their recorded business ledger only. They must not invoke the monitor or block on missing transactions elsewhere.
- The monitoring UI sits under `/operational-balances?view=monitor`, loaded lazily, owner-only for first release. It reads **saved** findings only.
- No additional posting stage, no automatic retries, no writing to Salla, accounting ledger, ERP or Qoyod from the monitor.
- Existing genuine ledger corruption, overflow, unauthorized access, missing stored snapshot and capacity errors must **remain visible**. Hiding an external pending event must not conceal a real balance failure.

## Read-only API
- `GET /api/operational-balances/workspace/monitoring`: 12 small category headers.
- `GET /api/operational-balances/workspace/monitoring/{category}?offset=0&limit=25`: one bounded page of saved findings.
- Authentication: existing Mezan web session + real owner verification on every read. No extra refresh or service token in browser.
- Categories: `orders,suppliers,shipping,drivers,pos_receipts,cash_receipts,providers,commissions,expenses,advertising,returns,other`.
- All results explicitly include `read_only: true`, `source_reads_performed: false` for the summary. The section reader never calls financial posting.
- A missing or malformed header returns `coverage:not_connected|invalid_projection` and `count:null` — **never** zero.

## Producer contract (not implemented here)
- Collection `operational_accounting_monitor_headers_v1`, one owner+category header per committed generation:
  `owner_id, schema:"operational-accounting-monitor-v1", category, generation:<64 lowercase hex>, coverage:"complete"|"partial"|"unavailable", count:<integer of known findings>, scanned_at:<ISO UTC>, message?`.
- Collection `operational_accounting_monitor_items_v1`: `owner_id, schema, category, generation, sort_key, source_id, reference, source_type, status, reason_code, reason_label, expected_effect, recorded_effect_id, business_date, amount, currency`. Never store customer PII in published projection.
- Indices to create **only in an independently approved producer release**:
  `headers(owner_id, schema, category) unique` and `items(owner_id, schema, category, generation, sort_key desc, source_id asc)`.
- Producer must collect an authorized and complete source inventory, then commit all immutable item rows before publishing the new header generation (atomic visibility fence). Partial scans remain `coverage:partial` with unknown total; failures are `unavailable`. Preserve the previous verified generation with an explicit date if the new scan fails; never fabricate a healthy current scan.
- A source event may imply more than one accounting effect; compare **each expected effect** against existing **committed** operational movement, not task success flags. Preserve source watermark, input generation and provenance.
- `status` one of `not_posted, posting_failed, partial_posting, awaiting_approval, source_unavailable, needs_review, unmatched_receipt`. An unapproved driver/POS receipt is **awaiting_approval** not a missing posted journal. Do not retry a payment until already committed effects have been matched.
- No heavy source or historical scan in the HTTP read handler, finance shell, accounts, position or reports. Producer runs off their request paths and must cap memory, DB bytes, fetch size and clock time.
- If business source is ambiguous/incomplete/unauthorized, coverage is not complete. Never infer every order is eligible merely from list/header status.
- Only confirm `count=0` when a proven complete source inventory and comparison generated a committed zero-finding generation.

## Deployment boundary and acceptance
1. Test owner/non-owner/browser/mobile grants (non-owners 403), cross-tenant generation protection and malformed projections.
2. Test report/accounts open without any monitor endpoint or source producer; monitor can be unavailable without breaking balances.
3. Test all 12 categories, paginated items, no PII, partial scan and pending approval distinctions.
4. Deploy after production-read compatibility/security checks. UI shell may be merged independently; source adapters and any actual report decoupling are separate reviewed PRs.
5. Revalidate production branch and issue #2094 performance baseline before any publication. No merge or production activation in this candidate work.

### Known preexisting condition
The finance saved-read snapshot on 2026-12-13 returned `finance_mcp_capacity_exceeded` (paged root ~161MB vs 32MiB reader limit) and `current_for_revision=false`. It is a pre-existing capacity issue, **not fixed** by this new monitor and **not evidence** that financial reports are currently valid or complete.
