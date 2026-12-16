# ERP accounting source 2457 — candidate v1 contract

This task prepares source code only. Production, grants, database business
records, indexes, releases and financial balances have not changed. All new
mounts are independently default OFF. Existing original-order, order-period and
the provisioned grant bytes remain unchanged.

The actual server hook is present before the API snapshot, under
`MEZAN_ERP_FINANCIAL_SOURCE_ENABLED=0` by default. Opt-in also requires the
existing configured ERP source grant. Window discovery separately requires
`MEZAN_ERP_FINANCIAL_WINDOW_INDEX_READY=1` **and** an existing exact nonpartial
`erp_manual_receipt_approval_source_v1` index on
`user_id,approval_policy,at,_id`. This task creates that index only inside its
isolated Mongo CI fixture; no runtime ensure-index path exists.

## Financial order (fixed consumer contract)

`POST /api/internal/erp/financial-order`

- Request schema: `mezan-erp-financial-order-request-v1`.
- Response schema: `mezan-erp-financial-order-response-v1`.
- Request authentication: `mezan-erp-financial-order-request-auth-v1`.
- Purpose: `erp_financial_order_read`.
- Request keys: `schema,purpose,tenant_id,company,mezan_owner_id,salla_store_id,
  order_id,order_number,request_id,requested_at`.
- Scope is pinned locally, never selected by the response. `request_id` is a
  retained 64-character lowercase hexadecimal nonce. Time strings are aware.
- HMAC headers and exact-request-byte authentication follow the existing ERP
  convention, with this distinct schema, purpose and path. Signing the old path
  cannot authorize this path. Atomic nonce/rate admission uses the existing
  dedicated authentication metadata stores only.

The response has exactly `schema,purpose,key_id,request,source,observation,
result,observed_at,exported_at,signature`. `source="mezan"` and
`observation="canonical_order_with_original_salla_reconciliation"`.

A ready result has exactly `status="ready",canonical,basis,source_proof`.
`canonical` has these fixed keys:

```text
order_id, order_number, created_at, customer_source_id,
currency, total_amount, accounting_currency, exchange_rate_to_sar,
total_amount_sar, items, shipping_amount, discount_amount, tax_amount,
tax_percent, cod_fee_amount, cod_fee_tax_amount, cod_fee_total, cod_fee_source,
order_state, payment
```

- `items` contains 1–200 rows with exactly
  `id,sku,quantity,unit_price,discount_amount,tax_amount,total`.
- `order_state` has exactly `code,label`.
- `payment` has exactly `method,status,paid_amount,remaining_amount,
  is_pending_payment,receiving_bank_key,receiving_bank_name`.
- Every monetary value, quantity, rate and percentage is a decimal **string**.
  A genuinely unproved optional monetary value is `null`; a known zero remains
  a string zero. A zero synthesized by a legacy normalizer is never evidence.
- Required order total is positive. Required line quantity is positive; line
  unit price/discount/tax/total may be known zero. Optional line money can be
  `null` if it is not present in the original approved source; it is not guessed.
- `created_at` is aware. Original customer ID is optional; no names, contact,
  recipient details, product names, customer options, notes or engraving text.
- Original tax values are source audit evidence. They do not redefine the ERP
  receiver's separately governed customer-gross/VAT15 posting policy.

`basis` has exactly `policy,chosen_path,field_source,source_record_id,
financial_revision,reconciliation,items_path`. Constants are
`policy="canonical_invoice_total_v1"`,
`chosen_path="unified_orders.total_amount"`,
`reconciliation="mezan_salla_matched"`.
The policy marker describes the existing canonical customer-total contract:
`legacy_adapter.adapt` lifts the selected unified total, `normalizer.normalize`
assigns `SalesOrderDTO.total_amount`, and Qoyod's customer-first /
`match_salla_total` contract keeps that anchor. This source exports that original
anchor, not a newly selected maximum, newer total or recalculated tax policy.
`field_source` may be null when optional legacy provenance is absent; a matched
valid total does not require a nonexistent difference-approval record.

The total comes exclusively from the selected unified row; lines come from the
complete original order and are compared against available saved commercial
product fields. Paid/remaining facts come from the original source, so mutable
root payment flags created by a manual receipt cannot manufacture a second
capture. Canonical status code/label are treated as one bundle: a canonical
processing label without a slug returns `code=null`, rather than inheriting a
stale original `under_review` code. Original status is used only when both
canonical status fields are absent. Monetary-node currencies are checked before
using order FX; a foreign amount is never relabelled as the order currency.

`source_proof` has exactly `scope,order_id,order_number,original_order_sha256,
source_revision,observed_at,complete_items,original_tax_amount,
original_tax_percent`. `complete_items=true`; `scope` is the four pinned scope
keys. Hash/revision/observation are retained from the existing complete, signed
original-order service observation composed server-side. Canonical financial
projection is read before and after that observation; changing financial facts
cannot be sealed as one consistent snapshot.

A conflict result has exactly
`status="conflict",order_id,order_number,code,observed`.
`observed` has exactly `mezan_total_amount,salla_total_amount,mezan_currency,
salla_currency`, each null when not proved. Fixed reason codes distinguish
identity, missing/invalid amount, currency, item, FX, changed-observation and
unresolved total conflicts. A conflict for one order does not invalidate a
different request. Service/binding/provider unavailability returns sanitized
HTTP503, never a partial `ready` order or a raw provider exception.

## Independent financial events (fixed consumer contract)

`POST /api/internal/erp/financial-events`, purpose
`erp_financial_events_read`; schemas
`mezan-erp-financial-events-{request,response}-v1`; request auth
`mezan-erp-financial-events-request-auth-v1`.

Request keys are `schema,purpose`, the four scope keys,
`kind,selection,request_id,requested_at`.

```json
{"mode":"by_id","event_ids":["<original-64-hex-id>"]}
```

The independent `_id_` lookup accepts at most 50 original IDs, without duplicates.
The response preserves their order and returns one result for every ID, including
fixed `event_not_found` diagnostics. Foreign-owner records are indistinguishable
from missing records. It does not require a discovery index.

Window selection is separately gated by index readiness:

```json
{"mode":"window_replay","window":{"from":"2026-12-15T00:00:00.000000+00:00","to":"2026-12-16T00:00:00.000000+00:00"},"limit":50,"cursor":null}
```

The fixed window is at most 31 days, ordered by original approval `at,_id` with
keyset pagination. Cursor HMAC binds key, complete scope, kind, window and page
limit, and expires after one hour. No offset, event-time global watermark or
order-created filter is used. The caller replays windows from its business
cutoff and deduplicates original identities/revisions: late commits and updated
historical evidence can occur behind an earlier page frontier. A final page is
**not** a claim of globally complete history.

The response has exactly `schema,purpose,request,key_id,source,authority,results,
coverage,observed_at,exported_at,signature`. `source="mezan"` and
`authority="original_employee_manual_approval"`.

Each result is either `status="ready",event` or
`status="diagnostic",source_record_id,code`. Diagnostics are fixed allowlisted
codes with no private source values. One bad event does not discard valid rows.

Coverage has exactly `mode,reason,next_cursor,replay_required,discovery_complete`.
`replay_required=true` and `discovery_complete=false` are mandatory in v1.
Reasons: `selected_ids,page_end,more,kind_unsupported,index_not_ready`.

First inspected producer: `kind="collection"`, original sealed
`employee_manual_receipt_approval_v1` **bank-transfer** approvals from
`operational_driver_review_events_v1`, including `queued/pending_accounting`
decisions. No bank-match or local worker-posted prerequisite. Event keys are
fixed by `financial_wire.EVENT_FIELDS`: original event ID and seal revision,
original order/review/assignment IDs, amount/SAR/FX1, driver party and merchant
bank destination, manual approval basis and actor. `approved_at` is original
`at`; `executed_at=null,time_basis="approval"` because no distinct executed time
was captured by this source. Receipt download tokens and URLs never leave Mezan.

The original writer (`operational_manual_receipt_review._post`) records an
incoming bank `kind=collection,allocations=[]` movement and may release a
noncash receipt-followup responsibility through `_release`. The driver role is
`receipt_responsible_driver`; this does not establish a Customer AR credit or
a courier cash remittance. The original immutable snapshot does not contain an
independent `receipt_hash`, `provider_evidence_id` or first-bank-payment link
that distinguishes it from the same transfer approved through bank processing.
Therefore the mounted producer currently returns the fixed per-decision
`transfer_identity_unproven` diagnostic, **not** a ready monetary event. A
signature proves the saved decision, not that another native receipt should be
created. Establishing the missing transfer identity needs separately proved
bounded source links; local worker posting remains unnecessary.

Sale/capture/remittance/credit/refund/provider_settlement/supplier_invoice/
expense and POS destinations are explicitly unsupported until independently
proved source projections are added. Collections and settlements never imply a
new sale or replay opening/historical order revenue.

The dedicated discovery index definition and query-plan evidence are CI-only
in this task. The source must not create an index automatically; a source
response limit alone is not bounded storage-read evidence.
