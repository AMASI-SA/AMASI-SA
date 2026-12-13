# Supplier item/service receiving monitor — workflow binding

Owner-approved requirement: Monitor an unreceived product or externally
fulfilled service only after a *customer order* has been assigned to a
preparation employee and its status moves to a known downstream status:
تم التنفيذ, جاري التوصيل, تم التوصيل (or verified equivalent).
تم المراجعة and قيد التنفيذ remain supplier-receiving eligible.

## Verified Mezan source linkage
- Preparation assignment: backend/mobile_reviewed_preparation_routes.py writes
  user_id, order_number, last_preparation_assignment with
  responsible_employee_id and batch_id to reviewed order workflows.
- These records are not customer order IDs: the collector must resolve an
  exact owner-bound order_number -> order_id from the actual saved order source.
  Duplicate or conflicting bindings cannot produce confirmed missing receipts.
- A supplier line has owner_id, order_id, order_number, item_id, supplier_id,
  kind (product or service), required_quantity, supplier_receipt_required
  and independently read original order_status.
- Accepted supplier item/service deliveries must come from their *actual
  confirmed receiving record*, not a supplier's print/export/checkbox.
  Required fields include accepted_quantity, state and stable acceptance_id.
- Employee assignment missing after downstream status is a separate
  order_has_no_employee_assignment observation, never a supplier-not-received
  accusation.
- No receipt gap while in reviewed/processing or for statuses not proven to
  belong to the downstream status set.
- A missing quantity is definitive only with complete orders, acceptances
  and assignment inventories. Otherwise it is review-only.
- Services use accepted service completion evidence, not stock receipt
  quantities.
- No accounting, inventory, Salla, supplier or fulfillment mutation.

## Remaining before activation
1. Identify the exact original per-item supplier acceptance/receiving storage
   for customer orders and services; warehouse stock-preparation receipt
   records are a separate workflow and are not interchangeable.
2. Implement bounded authenticated collectors with complete-page/owner/window
   evidence for workflow assignments, order statuses and supplier acceptances.
3. Connect immutable results to Monitoring UI and give item/employee/supplier
   navigation without personal customer data export.
4. Run final synthetic CI, real Mongo tenant/security and source parity tests,
   then obtain governed merge and production release approval.

The current pure adapters perform no live reads and do not assert production
alerts have started.
