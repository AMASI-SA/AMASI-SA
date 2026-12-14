# Mezan 2 — independent operational accounting monitor (2026-12-13)

**Status:** isolated candidate branch; monitor **source producers are not installed**. Never advertise existing registered money as globally complete or call absent source evidence zero. This document is a producer contract for independent workstreams #2372 and #2373. Performance follow-up: #2374.

## Owner decision
- All existing successful operational accounting posting, idempotency, permissions, source acquisition, and write validation remain unchanged.
- Operational balances/report page reads use their recorded business ledger only. They must not invoke the monitor or block on missing transactions elsewhere.
- The monitoring UI sits under `/operational-balances?view=monitor`, loaded lazily, owner-only for first release. It reads **saved** findings only.
- No additional posting stage, no automatic retries, no writing to Salla, accounting ledger, ERP or Qoyod from the monitor.
- Existing genuine ledger corruption, overflow, unauthorized access, missing stored snapshot and capacity errors must **remain visible**. Hiding an external pending event must not conceal a real balance failure.

## Read-only API
- `GET /api/operational-balances/workspace/monitoring`: 25 small category headers.
- `GET /api/operational-balances/workspace/monitoring/{category}?offset=0&limit=25`: one bounded page of saved findings.
- Authentication: existing Mezan web session + real owner verification on every read. No extra refresh or service token in browser.
- Categories are the 25 registered types in `backend/operational_monitor_read_model.py`; additions must be identical to the `MONITOR_GROUPS` UI registry.
- All results explicitly include `read_only: true`, `source_reads_performed: false` for the summary. The section reader never calls financial posting.
- A missing or malformed header returns `coverage:not_connected|invalid_projection` and `count:null` — **never** zero.

## Producer contract (not implemented here)
- Collection `operational_accounting_monitor_headers_v1`, one owner+category header per committed generation:
  `owner_id, schema:"operational-accounting-monitor-v1", category, generation:<64 lowercase hex>, coverage:"complete"|"partial"|"unavailable", count:<integer of known findings>, scanned_at:<ISO UTC>, message?`.
- Collection `operational_accounting_monitor_items_v1`: `owner_id, schema, category, generation, sort_key, source_id, reference, source_type, status, reason_code, reason_label, expected_effect, recorded_effect_id, business_date, amount, currency, case_id, refund_reference, refund_scope, refund_source_type, refund_source_id, refund_source_label`. Never store customer PII in published projection.
- Indices to create **only in an independently approved producer release**:
  `headers(owner_id, schema, category) unique` and `items(owner_id, schema, category, generation, sort_key desc, source_id asc)`.
- Producer must collect an authorized and complete source inventory, then commit all immutable item rows before publishing the new header generation (atomic visibility fence). Partial scans remain `coverage:partial` with unknown total; failures are `unavailable`. Preserve the previous verified generation with an explicit date if the new scan fails; never fabricate a healthy current scan.
- A source event may imply more than one accounting effect; compare **each expected effect** against existing **committed** operational movement, not task success flags. Preserve source watermark, input generation and provenance.
- `status` one of `not_posted, posting_failed, partial_posting, awaiting_approval, awaiting_account_source, awaiting_execution, pending_settlement, source_unavailable, needs_review, unmatched_receipt`. An unapproved driver/POS receipt is **awaiting_approval** not a missing posted journal. Do not retry a payment until already committed effects have been matched.
- No heavy source or historical scan in the HTTP read handler, finance shell, accounts, position or reports. Producer runs off their request paths and must cap memory, DB bytes, fetch size and clock time.
- If business source is ambiguous/incomplete/unauthorized, coverage is not complete. Never infer every order is eligible merely from list/header status.
- Only confirm `count=0` when a proven complete source inventory and comparison generated a committed zero-finding generation.


## Complete monitor taxonomy — obligations and evidence owners

| Group | Category | What monitor catches | Source-of-truth / status distinction |
|---|---|---|---|
| Sales | `orders` | Due sales/receivables/COGS effect absent or partial | Verified Salla original order + committed Mezan operational effect; eligibility already defined |
| Sales | `order_payments` | Confirmed original/supplementary payment unrecorded | Actual provider/bank/COD collection evidence, not order status alone |
| Sales | `returns` | Full/partial refund, extra order compensation or credit note without accounting effect | Refund action, documented case, confirmed effect are **distinct** |
| Sales | `refund_sources` | Full/partial refund observed/documented, but actual bank or gateway debited was **not chosen and proven** | Salla `refunded_transactions` is a hint, not payout evidence; `salla_refund_recorded` needs accountant review |
| Sales | `return_shipping` | Return shipping cost/driver payout due but missing | Return/shipping proof and existing tariff rules |
| Purchasing | `suppliers` | Approved supplier invoice / credit note due but not recorded | Approved supplier invoice ID and accepted cutoff |
| Purchasing | `supplier_payments` | Approved supplier payment/receipt not registered | Payment evidence, beneficiary and supplier liability |
| Purchasing | `inventory` | Confirmed stock receiving/cost-of-sales effect absent | Accepted receiving and valuation identity, independent of physical on-hand |
| Fulfillment | `shipping` | Shipping fee, COD carrier amount, carrier payable/receivable unrecorded | Verified delivered event + approved tariff/courier identity |
| Fulfillment | `drivers` | Driver delivery, COD custody, fee or settlement missing | Assignment/collection proof and committed driver effect |
| Fulfillment | `driver_receipts` | Driver's POS/cash receipt awaits supervisor approval | `awaiting_approval` **not** posting failure |
| Payments | `pos_receipts` | POS proof not approved, matched to bank, or recorded | Payment channel, receipt approval, bank statement |
| Payments | `cash_receipts` | Cash intake not settled into custody/bank/ledger | Received amount and proven collector identity |
| Payments | `providers` | Captures, refunds, supplementary payments, provider receivables absent | Provider payment evidence (not a gross order total) |
| Payments | `gateway_fees` | Confirmed transaction/statement fee, withholding or reversal not registered | Actual approved provider statement/fee terms |
| Payments | `settlements` | Platform statement approved but its settlement effects absent or partially posted | Approved statement generation and committed entries |
| Payments | `bank_transfers` | Executed transfer or bank receipt remains unallocated/unrecorded | Bank movement reference and source/destination identities |
| Expenses | `commissions` | Documented commissions (provider/carrier/driver/sales) unrecorded | Source confirmed fee due; no double count with gateway_fees |
| Expenses | `expenses` | Approved operational expense/disbursement missing | Original approved expense/custody receipt |
| Expenses | `advertising` | Closed advertising spend, prepaid funding, USD liability missing | Platform actual spend and bounded statement/currency evidence |
| Expenses | `payroll` | Payroll due, overtime, employee payable/payment missing | Approved salary period and paid receipt |
| Expenses | `custody` | Employee funds/advances/spending/return missing | Approved custody receipt/expense/settlement |
| Control | `taxes` | Accepted VAT/adjustment obligation missing | Approved tax documents; no invented tax calculation |
| Control | `fx` | Approved foreign currency conversion/rate difference not booked | Verified transaction conversion basis and real currency |
| Control | `other` | Adjustments, reversals or reconciliation receipts that don't fit above categories | Proven and unique approved effect identity |

### Refunds: key distinction requested by owner
An order can be **partially** refunded (e.g., only SAR 80 out of SAR 500) while the remainder stays valid. Salla may expose a refund observation while the merchant's accountant did **not** specify which real bank or payment platform paid it. Then the monitor shows `refund_sources`, with order number, amount, partial/full classification, source reference if provided, `awaiting_account_source` and a link to the *existing* Mezan refund execution/confirmation workspace. It never silently chooses the original payment method, makes a debit, or reduces the remaining order to zero. Account selection must be backed by an actual bank/provider execution reference.

After the actual source and receipt are attested, only the existing accounting writer may register it; the independent monitor later verifies the committed effect. A pending request is `awaiting_execution`, a driver receipt awaiting manager's approval is `awaiting_approval`, a proven committed effect missing from ledger is `not_posted`, and uncertain original sources remain `partial` coverage with no certified total.

Distinct financial-effects within one business document must not be deduplicated by order number alone. Never count the same provider fee in both `gateway_fees` and `commissions`; route by the existing effect identity. Global "100%" in ordinary reports means only the **recorded and internally consistent** report scope; it must not suppress genuine stored snapshot corruption or unsupported monetary values.

## Deployment boundary and acceptance
1. Test owner/non-owner/browser/mobile grants (non-owners 403), cross-tenant generation protection and malformed projections.
2. Test report/accounts open without any monitor endpoint or source producer; monitor can be unavailable without breaking balances.
3. Test all 25 categories, paginated items, no PII, partial scan and pending approval distinctions.
4. Deploy after production-read compatibility/security checks. UI shell may be merged independently; source adapters and any actual report decoupling are separate reviewed PRs.
5. Revalidate production branch and issue #2094 performance baseline before any publication. No merge or production activation in this candidate work.

### Known preexisting condition
The finance saved-read snapshot on 2026-12-13 returned `finance_mcp_capacity_exceeded` (paged root ~161MB vs 32MiB reader limit) and `current_for_revision=false`. It is a pre-existing capacity issue, **not fixed** by this new monitor and **not evidence** that financial reports are currently valid or complete.
