# MCP inventory purchases and recorded payments

## Authorization and rollout

Default behavior is unchanged: neither purchase scope is exposed unless explicitly enabled.

- Read: `MEZAN_MCP_PURCHASES_READ_ENABLED=true`, OAuth scope `mezan:purchases:read`, and active owner binding with `purchases_read_enabled: true`.
- Write: also set `MEZAN_MCP_PURCHASES_WRITE_ENABLED=true`, grant `mezan:purchases:write`, and set `purchases_write_enabled: true` in that exact binding.
- The existing MCP binding collection remains authoritative. An explicit operator-only `MEZAN_MCP_PURCHASES_OWNER_BINDING` fallback is supported only when no matching binding row exists, using schema version 1, exact issuer/subject/tenant/actor, and all three booleans above including `enabled`. Actor must equal tenant and be an active owner. Existing product grants do not imply a purchase grant.
- The authorization server must allow the new scopes. Reconsent the exact OAuth connection and refresh its tool list; do not assume server deployment alone has changed authorization.
- Disable the separate purchase write and read flags to remove these tools from discovery. This does not undo already-recorded native purchases or payments.

## Workflow

1. Read `mezan_inventory_purchase_context` with `section=status`, then `suppliers`, `supplier_categories`, `payment_accounts`, and `products` (SKU or exact Mezan ID). Follow pagination and respect `ready=false` and any incomplete sections. Native suppliers serve as the payable identity and native item/line costs serve as inventory costing. Do not create or guess accounting account IDs.
2. For a missing supplier, preview using exact company name and existing category IDs; reuse an existing matching active supplier. Execute only the confirmed digest. Supplier names are normalized and unique in the existing native directory; no parallel supplier table.
3. If the product is new, use the already-existing product preview/execute with hidden visibility. Read the actual persisted product and option identifiers before purchase. The inventory purchase context can read eligible hidden physical Salla items without un-hiding them.
4. Preview the purchase: nonempty supplier invoice/order reference, one line per exact option configuration and destination (if already known), quantity and merchandise unit price, summed actual line tax, optional HTTPS supplier product URL, and invoice-inclusive shipping/discount/payment fee in SAR. Allocation is proportional by merchandise value with exact cent reconciliation. The original line cost and allocated landed cost are separate.
5. Review the preview, including every line and native invoice totals. Execute with the same idempotency key, exact request, confirmation digest and explicit user confirmation. If an acknowledgement is lost, replay the exact same request; do not generate a replacement key or reference. An unconfirmed or already-duplicate reference is not authorization to create a second invoice.
6. If externally paid, query `mezan_inventory_purchase_payment_context` first. Allocate a matching previously recorded movement rather than recording it again. Otherwise preview and separately confirm a record of the payment already made using its exact source account, actual payment reference, date and amount. This is not a payment API or an instruction to pay the supplier.
7. The native purchase remains physically unreceived until the existing receipt workflow records the physical stock at the applicable location. Neither an invoice nor a recorded payment adds to available stock. This MCP surface does not introduce a stock/receipt writer.

Native operational state, invoice uniqueness, replay, audit, money constraints and CAS remain authoritative; the existing accounting cutover gate may prevent invoice and payment writes. The connector does not initiate orders, money transfers, Salla inventory writes, or ERPNext/GL posting, and does not create a second financial writer.

## Safe regression

`backend/tests/test_mezan_mcp_purchases.py` uses an isolated in-memory Mongo-compatible database and synthetic amounts/references for AMS13384's four option identities. It exercises discovery, denied write scope, supplier creation/replay, native invoice and landed costs, rejection of a changed digest and a duplicate supplier reference, recorded payment/replay, and allocation of a prior movement without any new cash effect. No production supplier, order, purchase, payment, GL, receipt, or catalogue quantity is modified. In-memory tests do not establish real Mongo concurrency or live OAuth authorization.
