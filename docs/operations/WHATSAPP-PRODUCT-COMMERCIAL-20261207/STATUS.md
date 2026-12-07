# WhatsApp product commercial facts — source-only milestone

Task: CSA #229 / #230 (commercial intelligence), Mezan companion; 2026-12-07.
Base: c6df3f9955e47d5800801062ed4ae320f1ffb713 (protected merge #2328).
Status: WIP / Draft. No production lease, deployment, provider calls, live data, customer traffic or writes to original financial or inventory records.

## Source assessment
- backend/product_costs.py legacy /product-sales uses all unified_orders in the date range, default quantity/price and cost matching. It is not a certified paid/net revenue cohort; do not use it to authorize discounts.
- backend/sold_products_report_v2.py load_sold_products and aggregate_sold_products reuse canonical costs, supplier invoices and historical authority; native report provides selected-status units and costs, not net revenue/profit or verified refund-adjusted quantities. Use completed existing report outputs, with trusted exact cohort coverage; no new report invocation during dialogue.
- backend/operational_inventory_projection.py is the physical inventory authority, independent of financial snapshot failure. Its product_id is Mezan identity, not Salla ID; match only via reviewed catalog mapping. The public MCP inventory view aliases IDs and is not a join key. Do not rescan warehouse records on chat.
- Existing #2325 economics contract and #2314 coupon execution remain separate. No additional discount permissions.
- Preserve current cost authority and report definitions. No duplicate product-cost or inventory engine.

## Implemented
Pure bounded offline adapter projects exact Salla/Mezan product identity, 7/30/90 closed Riyadh-day selected-status volume and reported cost, and fresh reconciled physical quantity (all observed variants, not saleability proof). Missing, duplicate, malformed, stale, unverified and inconsistent observations fail closed. Missing product rows do not imply zero. No internal source record, customer or warehouse/location identity is emitted. Numeric private projection is not model-facing. No net revenue, profit, inventory age or commitment inferred. No runtime wiring yet. Limits: up to 1000 product mappings and 20000 rows per native report/snapshot; 15-minute stock observation ceiling is provisional, not a new scheduler. Historical producer must attest same selected-status cohort across all windows and exact report coverage. No live access, refresh schedule, cache write, or signature route added.

## Verification
Ten focused synthetic unittest methods. Run from backend:
python -m unittest discover -s order_engine -p test_whatsapp_product_commercial_facts.py -v
Focused CI added. Exact-head CI and review required; local full-repo execution not established.

## Next safe action
Review the already existing scheduled/demand report completion producer and bounded inventory producer on current source; capture same-cohort, revision-bound output off the conversation path. Publish only selected product facts to an owner-scoped cache with per-product indexed reads; no full report scan on WhatsApp. Bind stock generation, history window and coverage to cache identity. For financial facts, use verified paid/refund/discount allocation and explicit currency/cost provenance; mark unknown until established. No inventory-age or velocity judgment from selected-status volume alone. Wire through existing approved HMAC/nonce scope after a separate contract review; allowlist nonnumeric model advisory only. Combined CSA R8 integration and provider coupon verification remain required. No publish without coordinated V5 guard and owner-authorized release.
