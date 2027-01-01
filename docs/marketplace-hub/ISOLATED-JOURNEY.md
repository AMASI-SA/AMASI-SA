# Isolated marketplace proposal journey

Task #2677 / Draft PR #2680. This laboratory joins the actual read-provider classes to exact product matching, lifecycle validation, impact estimates and one synthetic proposal pool. Every provider request uses a locally constructed `httpx.MockTransport`. No seller account, credential resolver, official connection state or operational stock/accounting service is used by the runtime fixture helper.

The laboratory is evidence of local integration behavior. It is not proof of seller authorization, a live Saudi response, fulfillment readiness, a purchasable shipping label or an approved financial posting.

## Runtime seams

`backend/marketplace_hub/lab_fixtures.py` exports:

```python
async def read_synthetic_fixture(channel): ...
def build_lab_input(channel, preview, *, revision=1, cancel_shared=False): ...
def lab_balance_snapshot(): ...
```

`read_synthetic_fixture` invokes `AmazonReadProvider`, `NoonReadProvider` or `TrendyolReadProvider` with fixed fake responses over `MockTransport`, including fake Amazon token exchange. The allowlist contains only the relevant documented read/authentication paths. An unexpected request fails locally. The helper never instantiates `ReadBroker`, opens a database, imports test modules or reads test-fixture files.

Its response has `mode="synthetic_native_read"`, `synthetic=true`, `authorization_proven=false`, `transport="httpx.MockTransport"`, the actual provider's `source_version`, native `gaps` and country evidence, and provenance `constructed_saudi_public_contract_shape_not_seller_response`. The synthetic credentials are local fixture values and do not appear in the returned DTO. No official-read readiness flag can be changed by this helper.

`backend/marketplace_hub/journey.py` exports the pure preparation seam:

```python
prepare_journey(
    channel, seller_id, native_preview, mappings,
    *, synthetic_enrichment=None, approved_context=None,
)
```

For a local laboratory read:

```python
native = await read_synthetic_fixture("noon_ksa")
prepared = prepare_journey(
    "noon_ksa", native_preview=native,
    **build_lab_input("noon_ksa", native),
)
```

The result contains per-order lifecycle, matching, hold reasons, impact estimates and `allocator_requests`. It never calls the proposal store or an operational writer. The caller may send the prepared requests only to the isolated `ProposalStore`; its owner/pool access controls and CAS allocation remain separate concerns.

## Native evidence remains visible

Each order in the preparation result returns both its whitelisted, value-preserving normalized `native_order` and the separately labelled `effective_order`. That result retains `native_source_version`, `native_read_complete`, `native_gaps` and `native_country_evidence`. A field-source map distinguishes `native`, `synthetic_enrichment`, `synthetic_canonical_status` and the derived `journey_identity_conflict` review flag. The HTTP runner may publish a smaller allowlisted view of this preparation result.

The sample shapes use Saudi country/currency and synthetic identifiers. Noon FBPI order quantity, aggregate status, lifecycle counters, options and unit price are not invented in the provider DTO. Delivered invoice price is not unit price. Trendyol's raw `Created` remains visible; the laboratory records an explicit, consistent `canonical_status="confirmed"` semantic transformation. Unknown fulfillment becomes merchant only in the separately labelled laboratory enrichment. Amazon's native known fulfilled quantities are preserved.

Enrichment is bound to the exact order/package and external line IDs:

```json
{
  "synthetic": true,
  "records": [{
    "external_order_id": "SYNTHETIC-LAB-NOON-ORDER",
    "package_id": null,
    "event_id": "synthetic-lab-noon_ksa-revision-1-cancel-0",
    "synthetic_revision": 1,
    "canonical_status": "confirmed",
    "fields": {},
    "lines": [{
      "external_line_id": "SYNTHETIC-SHARED-LINE",
      "fields": {
        "quantity": 1,
        "shipped_quantity": 0,
        "cancelled_quantity": 0,
        "returned_quantity": 0,
        "variant_id": "SYNTHETIC-BUNDLE-RED",
        "listing_id": "SYNTHETIC-noon_ksa-red-LISTING",
        "options": [{"name": "color", "value": "red"}, {"name": "size", "value": "large"}]
      }
    }]
  }]
}
```

This fragment illustrates the first line; the helper supplies the accessory line and remaining laboratory values. Only missing fields may be filled. A conflicting known native value, changed SKU, unknown line ID, ambiguous enrichment or inconsistent canonical status creates a hold. Raw native status is never overwritten in `native_order`.

The laboratory revision is an explicit synthetic sequence. It is not derived from `observed_at`, and Noon's creation timestamp is never treated as an update version. Without explicit synthetic event metadata, no allocator request is emitted. Incomplete lifecycle evidence prevents a matched request. A conflicting native identity with explicit metadata emits an empty-demand `held` request even though its lifecycle requires review; this lets the existing proposal store quarantine an earlier claim without releasing it. A standalone invalid lifecycle keeps the existing behavior of producing no allocator request.

## Overlapping pages and resumable totals

The preparation seam accepts a bounded flattened collection of native page `records`. Its laboratory aggregation limit is **200 raw records**, independently of the unchanged provider/HTTP page limits. Two native pages of 50 can therefore be compared before counting their overlapping orders. A 201st raw record is rejected before aggregation. Enrichment is bounded to the same 200-record laboratory limit. This does not activate pagination or change any live read gate.

The complete identity is channel + seller + external order ID + package ID. Matching order numbers in different seller accounts, channels or packages remain independent. Within that identity, line and option order are normalized and equivalent decimal prices such as `12`, `12.0` and `12.0000` compare equally. An identical repeated external line ID is one line; its quantity is never added to itself. Distinct native values are not rounded into equivalence. Known versus unknown options/counters/money remain different evidence, not complementary fragments to be silently merged.

Identical snapshots become one order/request. Conflicting snapshots create `native_identity_conflict` for that order, retain normalized `native_versions` and `native_evidence`, and leave an independent valid order usable. Deterministic selection of the displayed conflict version makes the held request stable when page order changes. The existing event/revision identity is unchanged. The caller must supply explicit laboratory metadata for a newer held revision; replaying it then uses the proposal store's ordinary durable receipt.

The additive public `summary` contract is:

| Field | Meaning |
| --- | --- |
| `order_count`, `duplicate_records` | Unique prepared orders and discarded identical native snapshots |
| `units` | Total **listed quantity**, or null when any order's quantity/lifecycle/identity is unproved |
| `listed_gross`, `currency` | Listed quantity × proved unit price, displayed in SAR, or null if any contributing amount/currency is unproved |
| `known_units_subtotal`, `known_listed_gross_subtotal` | Explicit partial sums from independently proved orders; null if there is no corresponding proved contribution |
| `unknown_orders` | Orders whose listed units or gross are unproved; mapping-only holds remain separately counted as held |
| `held_orders` | Orders blocked by identity, lifecycle, option/mapping, context or other hold evidence |

Each order also exposes its own `totals`. An empty record collection leaves totals, subtotals, unknown count and held count null instead of asserting a known zero. Fifty missing prices still produce unknown gross/subtotal; an explicitly proved zero price can produce a known `0.00`. Source `gaps` are retained even when laboratory enrichment permits an inventory proposal.

Listed units differ from open component demand: a partially shipped line of quantity two, one already shipped, and unit price 12 has listed units **2**, gross **24.00**, and open component demand **1**. Passing that snapshot twice still yields these same values. Partial cancellation does not invent a net payout/refund adjustment.

The two-line unknown-option regression starts with one matched unit and a second matched line of two units. After cancellation of one unit on the second line, its options become unknown while the first line stays matched. The impact view can show that first line's partial requirement, but the complete order request must be `held` with no new demands. Actual Mongo tests prove that the previous one-plus-two-unit claim remains quarantined, including after restart/replay; no one-unit release leaks from the incomplete evidence. A separate proved order still receives its own claim.

## Exact matching and independent holds

Mappings are filtered by the exact channel and seller before matching. The identity includes seller SKU, external variant ID, listing ID and the complete option set. An internal product ID and valid component units are required. There is no SKU-only fallback for a missing variant or ambiguous options. Explicit synthetic absence evidence is required before treating missing external variant/listing IDs as an optionless product.

The approved context must name the same channel and seller. Each order is validated and estimated separately: an inconsistent order does not erase the requirements or estimates of an independent good order. Platform fulfillment is excluded from merchant component allocation. Unknown currency, fulfillment, counters, options or mappings remain visible as fixed hold codes.

`preview_impact` validates aggregate lifecycle before considering inventory or settlement. Shipping is an estimate from the labelled laboratory quote; it never purchases or prints a label. Initial settlement uses the labelled laboratory policy. Cancellation/return evidence does not fabricate refund, commission or payout adjustments, so the partial-cancellation settlement estimate becomes unknown.

## One last piece across three channels

Each constructed native order contains two lines of quantity one: a shared-item product and an accessory. Explicit laboratory mappings choose Amazon's single blue product, Noon's red bundle, and Trendyol's blue bundle. The shared products have color and size options; an alternate-color mapping demonstrates exact variant selection. The accessory has explicit optionless identity.

All three consume the same pool snapshot:

| Component | Synthetic net available | Used by |
| --- | ---: | --- |
| `SYNTHETIC-SHARED` | 1 | Amazon single, Noon red bundle, Trendyol blue bundle |
| `SYNTHETIC-EXTRA-RED` | 10 | Noon red bundle |
| `SYNTHETIC-EXTRA-BLUE` | 10 | Trendyol blue bundle |
| `SYNTHETIC-ACCESSORY` | 10 | Accessory line on every channel |

`lab_balance_snapshot()` labels the snapshot `synthetic_single_balance_authority`, supplies its immutable generation and warehouse, and returns a fresh object. The shared `ProposalStore` uses a single pool CAS for all complete order claims. Concurrent claims cannot allocate the last shared piece twice. An unchanged event is duplicate; a stale revision cannot replace newer evidence.

`build_lab_input(..., revision=2, cancel_shared=True)` cancels the shared line's one unit and leaves the accessory's one unit open. This is a true partial cancellation of the two-line order. The complete replacement claim releases the shared and variant-specific component once and retains the accessory. Repeating the cancellation cannot release a second unit. If the native cancellation counter was already known and disagrees, the helper refuses to overwrite it.

A newer held or platform-excluded revision does not free an older allocation. The proposal store preserves its existing claim as quarantined capacity until complete, proven replacement/release evidence is available. No unknown state can silently make the last piece available again.

## Inventory and accounting authority boundaries

The real inventory contracts remain outside this laboratory. `operational_inventory_projection.py` projects warehouse occupancy/receipt eligibility and active reservation/consumption evidence. Its available quantity is already net of those claims. `stock_component_consumption_service.py` owns actual reserve/consume/release transactions. Salla is a channel mirror, not a second source of available inventory. Typed product/variant/warehouse identity and unknown quantities must remain intact when a separately approved operational bridge is designed.

The laboratory pool is a labelled net-available synthetic snapshot. It neither reads nor subtracts operational reservations. The fixture/preparation modules perform no database writes; `ProposalStore` writes only `marketplace_hub_proposal_pools_v1`. The HTTP runner may also persist its isolated laboratory run/checkpoint record. No source stock, reservations, Salla, ERP, Qoyod, shipping purchase, journal or financial operation is changed. The returned effect flags remain false/zero.

## Verification

From the task checkout:

```powershell
$env:PYTHONPATH='backend'
.venv/Scripts/python.exe -m pytest backend/tests/test_marketplace_hub_journey.py -q --noconftest -o asyncio_default_fixture_loop_scope=function
```

Fresh focused result: **28 passed**, exit 0. Cases cover all three actual provider classes over fake HTTP, native-only holds, explicit enrichment provenance, exact variants/options, channel/seller scoping, lifecycle and native-overwrite refusal, independent good orders, platform exclusion, concurrent last-unit allocation, replay and partial-cancellation idempotence, and preservation of quarantined capacity. Protected business collections retain their sentinel documents; no official connection collection or credential is persisted by the laboratory path. This test file uses an isolated in-memory database for proposal integration; the separate real-Mongo proposal/control-plane suites provide database-specific CAS evidence. Root must rerun HTTP/UI integration and exact-SHA CI before reporting the combined candidate complete.

The PM follow-up in comments 8235602282 and 8236244927 adds `test_marketplace_hub_journey_pages.py` and `test_marketplace_hub_journey_pages_mongo.py` without replacing those original 28 cases. Before the runtime fix, the first new suite had **16 expected failures** at duplicate identity/missing summary. The initial real-Mongo suite had **7 failures /3 passes**: the existing partial-cancellation hold already preserved capacity and remains covered. The full-page bound and missing-price subtotal were separately demonstrated RED before their corrections.

Fresh combined journey result: **69 passed /0 failures/errors/skips**: original28, new pure28, and **13 actual Mongo cases**. Mongo uses the existing owned ephemeral loopback fixture and independent Motor clients; no operational URI fallback, mock database or provider network is used by the new Mongo suite. Its synthetic page checkpoint collection exists only in disposable test databases. Nine protected business collections retain their sentinel documents, official connection state remains absent, and proposal effect counters remain zero.

```powershell
$env:PYTHONPATH='backend'
$env:PYTHON_DOTENV_DISABLED='1'
$env:MARKETPLACE_HUB_TEST_MONGOD='<owned task checkout>/.venv/mongo-bin/mongod.exe'
$env:MARKETPLACE_HUB_REQUIRE_REAL_MONGO='1'
.venv/Scripts/python.exe -m pytest backend/tests/test_marketplace_hub_journey.py backend/tests/test_marketplace_hub_journey_pages.py backend/tests/test_marketplace_hub_journey_pages_mongo.py -q --noconftest -o asyncio_default_fixture_loop_scope=function --junitxml=.venv/marketplace-journey-pages.xml
```

The 13 real-Mongo identities comprise six overlap/restart cases (confirmed and partially shipped × three channels), three conflict/independent-order cases, three partial-cancel/unknown-option cases, and one channel/seller/package isolation case. They supplement the existing original and expanded Mongo matrices. Combined HTTP/UI/workflow and exact-source CI evidence remain the coordinator's final integration gate.
