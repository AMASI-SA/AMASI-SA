# Supplier invoice custody and AMASI ERP

Work in progress on `codex/app99-warehouse-link-20261227` from Mezan `2364c6186b9d7c78938e2db895b367c15964e496`. The corresponding mobile change is on a separate task branch with the same name. This is a source contract for review. It does not certify deployment, an installed Android build, a live permission grant or ERP cutover.

## Employee actions

Keep the existing session close and invoice. A real posted invoice establishes the payable and the employee's receipt from the supplier. A physical location needs separate evidence. No inferred location, backfill or automatic putaway at close.

In the employee's own invoice history, scan an eligible piece, read its status, choose the movement, scan the physical location and confirm. The client has one added POST path under the existing My Products grant. There is no permission to reverse invoices or post a generic warehouse return. The server restores the actual actor, checks invoice visibility, supplier receipt permission, the existing accounting page and inventory receipts grants, warehouse assignment, inventory admission and the existing physical cutover rules. No grant or switch changes here.

The invoice subresource is `/api/supplier-receiving-v1/invoices/{invoice_id}/warehouse`.

- GET with `piece_barcode` reads a snapshot. The contract is `supplier_warehouse_v1`. A missing receipt returns `not_received` and a null receipt ID. A successful read does not guarantee write eligibility.
- POST accepts `piece_barcode`, `location_barcode` and `action`. Use `receive` once per physical unit. It stores a linked `operational_physical_receipt` and one location event. State becomes `held`. These are customer order pieces held outside saleable stock. Pending valuation does not authorize a second purchase.
- For a held piece supply the exact original `receipt_id` and the same location. `issue_to_order` releases one unit for its original order. `supplier_return` removes one unit back to its supplier. Both paths reuse the physical occupancy mutation. The events are `physical_order_issue` and `physical_supplier_return` respectively. Each is terminal for this receipt. Returned pieces are blocked at preparation and direct assembly. Replacement or a correction of a closed movement requires separate reconciliation.
- A repeated identical request reports persisted state. The other exit conflicts. A busy owner can return 429. Read again after an uncertain result before moving goods. No automatic write retry. Never total the replay responses.
- Exclude service-only stock, incomplete services, experiments, ambiguous product or variant links, unverified commitments, bundles and arbitrary prices or quantities. Normal pieces with no linked warehouse receipt keep the existing direct path. A standalone inventory purchase is outside this contract.

## Evidence for the ERP reader

| Meaning | Source fields and rule |
| --- | --- |
| Invoice and component | `owner`, `supplier_id`, `invoice_id`, `session_id`, `line_number`, `piece_id`, `component_id`. The product component is the invoice ID, piece ID and literal product joined with colons. One invoice may have many unit receipts. |
| Original unit | `order_number`, `order_item_id`, `unit_index`, `source_product_id`, canonical `product_id`, `variant_id`, `configuration_key`, `unit=piece`, `quantity=1`. Require one approved ERP item mapping and a 1 to 1 unit. A warehouse configuration key must not be inferred to be a purchase configuration. |
| Value | `currency=SAR`, `product_unit_price_halalas`, `net_amount`, `tax_amount`, `gross_amount` for this unit's product component only. The decimal amounts are in riyals. Services stay on their own financial components. |
| Putaway | `source_document_id=invoice_id`, `source_line_id=piece_id`, `receipt_id=receipt_event_id`, `warehouse_id`, `location_id`, `cutover_id`, `recorded_by`, `occurred_at`. Deduplicate by owner and receipt ID. Do not count the invoice approval as another putaway. |
| Exit | Keep original `receipt_id` and `component_id`. Deduplicate by owner and `exit_event_id`. Inspect `state`, `exit_operation_id`, `exit_actor`, `exit_at`. Only `returned` proves a physical supplier return. Issue to an order must not generate a supplier credit. |
| Financial source | `approved_by`, `received_by`, `financial_writer=mezan`, source `writer=legacy` or `v2`, `txn_group_id`, `ledger_entry_ids`. Keep references without mirroring AP. |
| Operational acceptance | Owner GET for a returned piece can report `operational_acceptances` when a stored owner acceptance, component, return fact, evidence document and amount agree. It does not create acceptance or a credit. The existing operational acceptance writer is blocked under active accounting. Absence of these references proves no credit either way. |

The reader may use the barcode identity from each original invoice line. Fail closed on inaccessible or contradictory evidence. Do not manufacture a hash, proof ID, item mapping, warehouse, return or credit. The existing standalone receiving-context contract and ERP draft deduplication remain independent.

## Writer and cutover

Mezan remains the sole financial writer for these invoices, including after a later ERP cutover for other cohorts. `erp_mode=draft_only`, `erp_payable_allowed=false`, `erp_credit_allowed=false`, `credit_proven=false`. A posted source invoice and its linked physical receipt cannot be adopted through the generic purchase approval path. This guard relies on the source ID or the linked physical receipt. It cannot recognize an unrelated manual invoice with invented references.

The native invoice reversal is still blocked by `supplier_native_reversal_reconciliation_required`. Financial matching requires an authorized original-group reversal or a linked credit journal with accepted amount, source line, actor and immutable entry IDs. A physical exit, inspection, payment, operational acceptance or warehouse scan cannot supply it. There is no new credit writer here.

The legacy/v2 selector cannot select ERP. To transfer **future** invoices, the owner must approve a bounded cohort and effective boundary first. Reconcile posted sources, unsettled returns and opening balances. Before enabling ERP posting, install and verify an exclusive source-side writer fence for the cohort, prove ERP idempotency and a single writer on replay, and verify rollback with both writers stopped for ambiguous transactions. Leave existing invoices with the original writer. Until those conditions hold keep ERP in draft mode. No global writer, bank or production setting is changed.

## Local verification

From the repository root with backend and backend/tests on the Python path and a disposable loopback MongoDB replica set, the following selection passed with 24 tests and 25 subtests.

```sh
python -m pytest -q backend/tests/test_supplier_custody_evidence.py backend/tests/test_supplier_warehouse_cycle.py backend/tests/test_physical_receipt_financial_adoption.py backend/tests/test_supplier_native_invoice_v2.py::test_real_concurrent_close_and_replay_commit_one_invoice_no_legacy
```

The fixture seeds synthetic scanned data before calling the actual FastAPI close. It exercises employee identity, five units on one invoice received in waves of two and three, replay, wrong receipt, cross-invoice access denial, mutually exclusive exits, corrupted exit evidence, injected transaction rollback, original ledger equality and generic adoption protection. Acceptance references use synthetic saved facts. This is not a live accounting or ERPNext acceptance test.

The mobile companion includes `node scripts/verify-supplier-warehouse.cjs` from frontend. Five checks passed. Local React rendering with simulated camera and transport also exercised confirmation, double tap, cancellation and readback after an uncertain result. No Android build or device was certified.

Next review the combined changes on staging with an authorized employee and the ERP draft reader. A live release, rollout, credit posting and any cutover remain outside this checkpoint.
