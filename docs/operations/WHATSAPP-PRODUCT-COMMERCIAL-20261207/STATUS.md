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

## Increment 2 — derived commercial cache

Previous exact source 7139658a95c80fe742cd950afca1a3935d6dbe54: all 11 GitHub workflows completed successfully; focused product facts run 47895116085 succeeded. Those checks do not accept the new source.

Added whatsapp_product_commercial_cache.py: one owner/day keyed atomic derived document, up to five selected product IDs in one indexed projected read. Same-day closed Riyadh windows, explicit history and common cohort provenance, monotonic history observation; stock independently refreshed on an existing observation for exactly the same identity scope, no upsert, no history recomputation. A later history publication preserves newer stock only for identical scope. Stock signal expires independently after 15 minutes. Invalid/expired/unknown remains unknown; no internal cost or stock quantity leaves the advisory, no discounts or provider availability authorized. Optional qualitative recent observed rate compares 7 days against preceding 23, not a demand forecast or proof of slow stock. No new scheduler, dependency, or per-message source scan. Twelve additional synthetic cache tests plus original ten. Focused workflow updated to run both; new CI and real-Mongo atomic pipeline acceptance pending.

Source discovery: existing dashboard_card_read_models.py / dashboard_card_builder.py has a saved top-products card and post-publication hook pattern for executive summaries. Top-products uses a financial cohort split and reports native sales-minus-product-cost (not all-in net contribution). Its dated-display job generation and eligibility_digest are per-period; the known_binding is not a common all-order revision. Do not manufacture common history provenance from three independent card jobs, nor pass these as the selected-status sold-products report. Existing native inventory worker uses source_projection then publishes aliased MCP pages; an internal unaliased projection can feed stock adapter only after authorized, successful native observation with exact identity scope. No extra full native stock build for WhatsApp.

Next: choose a single reviewed coherent producer using the native selected-status report inputs, with proven common source revision and bounded 90-day coverage, or independently labeled dated-display observations without cross-window comparison; verify paid/returned/discounted cohort for financial margin. Implement opt-in producer hook and TTL index using current authorized lifecycle, then signed read service and paired CSA integration. Real Mongo tests must verify concurrent history/stock publications, BSON projected numeric keys, expiry and no tenant crossover. No production changes. Issue #1006 has exceeded GitHub comment capacity; continuation retained here and draft #2329, CSA #229/#230.
