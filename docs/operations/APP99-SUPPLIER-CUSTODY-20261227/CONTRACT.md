# App 99 supplier custody and physical evidence — limited review, no cutover

Based on Mezan stock source 60e8bb5014891efa4a3a67263ffc178d58cf6d5b and staff application 44c1e1e4ef199b83dfbfb891cc2e1b453834b4d4. This branch is isolated from release 2577. No endpoint, automatic worker, mobile permission, order, inventory or accounting writer was added.

## Existing handoff

The staff application closes the supplier session under /api/supplier-receiving-v1/sessions/{id}/close and reads its invoice. Re-read the persisted invoice through supplier_invoice_integrity.verify_persisted_supplier_invoice. Only closed, real, payable_posted invoices qualify. Treat ledger_txn_group_id and ledger_entry_ids as Mezan references. For mz2_supplier_invoice_v1 require an identical mz2_txn_group_id, verified journal and matching entry IDs. The prefix msiv2_ alone cannot distinguish legacy and v2.

Use the persisted line_number and piece_ids, never grouped display numbers. Product unit cost is product_unit_price_halalas / 100 SAR. Preserve service amounts separately. The session records supplier_receiving_history on each piece, not a warehouse admission. Exclude stock_service_only and non-chargeable lines. No automatic stock for order custody, invoice payments, or a physical inspection.

## Proposed narrowly scoped binding

inspect_existing is an internal read-only matching check for an authorized, consistent merchant snapshot. It cannot be called from App 99. One physical unit per immutable piece_id, no bundle, unit conversion, inferred variant or pooled quantity. A future eligible warehouse placement must use the existing inventory-v2/physical-receipts mechanism, with source_document_id equal to invoice.id, source_line_id equal to the persisted piece_id and the approved supplier. The line_number is a cross-check. This is a proposed convention, not an assertion that App 99 already creates those records.

Require explicit warehouse disposition, warehouse permission inventory.receipts.write, assigned warehouse, active location and scanned barcode, canonical product_v2_id and variant_id, approved preparation state and specifications. Without an explicit disposition, keep the piece in its order. No inventory entry for service work. The existing physical receipt starts PENDING_FINANCIAL_VALUATION. Do not adopt an already posted invoice through purchase_receiving_service, which posts purchase_payable. Before enabling any write, enforce exclusion from that adoption in the same transaction and ensure the custody transfer cannot be consumed or issued twice. An application-only check cannot provide this guarantee.

The warehouse proof uses mezan_inventory_receipts_v2.receipt_id, location_id, warehouse_id, recorded_by, quantity and operational_unit_cost. Require operational_physical_receipt and verified_pending against current occupancy. For a proven, still pending physical product the existing POST /api/inventory-v2/physical-receipts/{receipt_id}/supplier-return accepts source_return_id and quantity. Keep the source_return_id at origin. The recorded warehouse_location_events physical_supplier_return carries id, receipt_id, quantity, recorded_by and occurred_at. Derive the lookup key with the existing stable_id('physical-return', owner, receipt_id, source_return_id), then require the stored event. Never treat a computed key as proof. This route is not exposed by App 99. It cannot reverse standalone_inventory_purchase_receipt or adopted stock.

## Financial writer and credit boundary

Mezan remains the only AP writer for this cohort. ERP may stage a matched receipt draft only, never PI, supplier payable, stock posting or credit. No historical repost. An accepted supplier adjustment applies to inventory_purchases or exchange purchases only, not arbitrary msiv2 invoices. Native reversal is blocked by supplier_native_reversal_reconciliation_required. A physical return does not evidence a credit. Keep credit unproven until a supported, reconciled supplier credit references the original invoice, exact line/piece, physical return event, accepted credit reference, quantity, tax allocation, original ledger group/entries, credit journal and actor. Do not copy a supplier invoice into inventory purchases.

A later change of writer requires explicit owner selection of the cohort, cutoff and responsible writer. accounting_writer_transition currently supports legacy and v2 only. Before any ERP AP cutover, fence only that cohort in Mezan, drain and reconcile open sessions, partial payments, tax, credits and in-flight writes, record the last committed source references and verify replay and rollback. If the fence or reconciliation cannot be demonstrated, keep Mezan authoritative. Existing posted invoices stay with their original writer. No change to global writers, banks or Qoyod.

## Validation limits

Six synthetic unit tests exercise comparison only. No proof of actual App 99 warehouse receipt, return, credit or full ERP integration. No deployment. Production access and writes are out of scope for this branch.
