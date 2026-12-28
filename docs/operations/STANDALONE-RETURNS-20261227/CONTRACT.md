# AMASI ERP handoff · standalone inventory purchases

Candidate for isolated acceptance on `codex/standalone-purchase-returns-20261227`. Backend and web source checkpoint `8acc5cf1bb6f5806e4cc319e5ccd4d2664c3cf01` builds on the separate [customer-piece contract](../APP99-SUPPLIER-CUSTODY-20261227/CONTRACT.md). No live adoption, device rollout or cutover is asserted.

## Read model

Read `GET /api/operational-balances/inventory-purchases/{invoice_id}/receiving-context` with the existing owner permission. Require `return_contract=standalone_purchase_return_v1`, `invoice.receipt_tracking_version=1`, `financial_writer=mezan_operational`, `erp_mode=draft_only`, `erp_payable_allowed=false`, `erp_credit_allowed=false`. Reject missing or contradictory evidence. No MSIV2 invoice, employee service, imported opening or customer-order receipt belongs to this family.

Use the existing owner namespace and existing MZPR key for the receipt. Never generate a second key for a second reader. Use one approved mapping of the product and exact purchase configuration to one Native Item with unit ratio 1:1. A missing or ambiguous mapping blocks import. Do not derive identity from a name, date, unit price or list order.

| Evidence | Exact association |
| --- | --- |
| Receipt | `invoice.receipt_history[].id` is the batch. Each line carries `invoice_id`, `receipt_id` equal to that batch, `invoice_line_id` equal to `invoice.lines[].line_id`, `source_line_id` as the zero-based string within the immutable batch, and `proof_id` for the warehouse receipt. |
| Quantity and cost | Read original quantity, unit, warehouse and location on that line. Use the linked invoice line for configuration, price and tax. Inbound quantities never shrink on return. Read `net_received_quantity` for stock after exits. `returnable_quantity` is the documentary maximum, subject to fresh availability and reservation checks. |
| Return | Deduplicate by owner, `event_type=standalone_inventory_purchase_return` and `invoice.return_history[].id`. Require `source_type=standalone_inventory_purchase_receipt` and the full original binding above. Require original quantity, same unit, warehouse and location. Sum exits per proof, never above its quantity. Record the return against the original PR row. |
| Credit | A null `credit_id` means wait. Otherwise join exactly one `invoice.adjustments[].id` equal to that credit and `physical_return_id` equal to the exit ID. Match supplier, invoice, receipt, line, proof, location, quantity, currency, net, tax, gross and writer. Deduplicate by owner and adjustment ID. Reject divergent repeats and quarantine missing originals. |
| Finance | The exit has `financial_effect=none`. Its amounts are evidence for comparison. Only the accepted adjustment reduces the original operational obligation. The top-level read permits no posting. |

## Existing Mezan actions

Use the purchase receiving screen as owner. For completed invoices open all invoices and view receipt history. Keep the existing receipt preview and save sequence under `/inventory-purchases/{invoice_id}/receipts`. Every location mutation requires the current standalone admission controls.

1. Select one original batch line and quantity. Enter the actual outbound reference and date. POST under `/api/operational-balances/inventory-purchases/{invoice_id}/receipts/{receipt_id}/returns/preview` with request_id, expected_session_scope, reference, return_date, line_id, location_id and integer quantity.
2. Confirm the exit only after physical handover. POST the same command plus preview_hash to the sibling `/save`. The transactional revision fence, exact location comparison and immutable event commit together. Repeat the same ID and payload after transport uncertainty or reread before proceeding. Never substitute a new reference to recover a timeout.
3. On supplier acceptance compare the actual credit with the displayed SAR amounts. Send the existing `POST /api/operational-balances/supplier-adjustments` with a distinct stable request_id, expected_session_scope, invoice_id, accepted=true, kind=return, reference, business_date, physical_return_id, confirmed_values (net, tax, gross as two-decimal strings) and one line with original item, kind, variant if present, purchase_line_key and quantity. System computes values using remaining invoice amounts and allocates the residual cents on the final quantity. Stop on any mismatch. There can be only one pending credit per invoice. Unlinked cancellations are limited to units never received.
4. Read the context again. Validate the full chain before making any ERP draft. A replay yields the prior result. Stale evidence, reservations, a conflicting key, a second credit or mismatched tax block the operation. No bank matching, journal duplication, transfer of financial writer, automatic fulfillment or return of a quantity to inbound demand.

## Isolated replay

[Three synthetic API snapshots](example.json) come from the loopback FastAPI and replica set test. Replay each twice and assert one invoice reference, two receipt batches of 2 and 3, one exit of 1 against the **second** batch and one credit reference. Inventory goes from 5 to 4. SAR 71.88 stays unchanged on exit. The accepted SAR 12.50 plus 1.88 tax credit leaves SAR 57.50. ERPNext must remain draft-only, with zero posted stock or ledger effects. Do not construct missing request hashes or use array order to select the original.

Keep all existing invoices and their credits with their current writer. A future cohort requires explicit owner acceptance, an effective boundary, an exclusive writer fence and reconciliation before enabling ERP. If the rollout must stop, pause new work through existing controls, preserve committed evidence, reconcile pending credits and restore only a compatible reader. Never roll back by deleting events or reopening already credited quantities. A previous reader that ignores these exits must not resume writes.

## Integration on the shared-bin and landed-cost release

Select the receipt's exact proof_id in preview and save. The web client always supplies it. If more than one cost lot belongs to the invoice line in a batch, the server rejects missing or ambiguous proof. Use receipt_history[].lines[].unit_cost and total_cost for the immutable physical cost. Do not equate a supplier unit price with allocated stock cost. A credit continues to use documented invoice values and a separate explicit confirmation. Block mismatches, never manufacture a credit or infer a payment.

For cutover, agree an immutable per-owner snapshot of receipt and exit identities already included in opening quantities. Exclude those identities from subsequent movement imports. New movements require their own original reference and idempotency key. Quarantine missing, ambiguous or overlapping provenance until the owner reconciles it. No date, writer transition or live ERP submission has been approved.
