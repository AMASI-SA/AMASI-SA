# Noon handover evidence and one batch trip cost

Task #2677 / Draft PR #2680, PM acceptance request 8236305628. The separately recovered local CSV bundle is preserved at `55f30fcf9cb783bd15facebca8877bcc6f3abb56`; see [LOCAL-NOON-BUNDLE.md](LOCAL-NOON-BUNDLE.md). This additive laboratory uses the current fulfillment money/zero-effect helpers and imports none of that older library's readiness, inventory or order interfaces.

`backend/marketplace_hub/noon_handover_preview.py` contains only pure functions. No network, account records, database, actual export, credential resolver, inventory/shipping writer or accounting writer is used. All fixtures have explicitly synthetic seller/warehouse/shipment/batch IDs. `authorization_proven` is always false, every operational effect counter is zero, and a synthetic proof never upgrades official readiness.

## Public seams

```python
preview_noon_handover(approved_context, *, shipments=(), batches=())
snapshot_noon_shipment(
    approved_context, *, shipment_id, batch_id,
    shipment_fee=None, fulfillment="merchant",
)
build_noon_handover_demo()
```

`snapshot_noon_shipment` captures an immutable-by-value laboratory snapshot; it does not create a shipment. The preview never rewrites an input snapshot or consults a new default to replace its saved method. The fixed demo is suitable for an optional `noon_handover` field on the catalog GET preview. The coordinator owns any HTTP/UI integration; there is no new route or upload in this module.

## Four independent stages

The server-owned laboratory context must explicitly contain `synthetic=true`, `approved=true`, `source="synthetic_server_context"`, and a scope naming `channel="noon_ksa"`, `country="SA"`, `seller_id`, `warehouse_id` and `currency="SAR"`. A missing or unqualified context yields unproven stages and no financial preview.

Four independent fields become separate `stages` in the result:

| Input | Output stage | What the laboratory evidence means |
| --- | --- | --- |
| `visible_methods`: a proved list of `drop_off` / `pickup` | `handover_visibility` | These options were explicitly made visible in the synthetic context. No option is selected automatically. |
| `saved_default`: `{method, revision}` | `saved_default` | That explicit default was saved in the synthetic scenario. Revision is a positive integer; a bool is not a revision. |
| `selling_eligible`: bool or null | `selling_eligibility` | Eligibility is independently true, false or unproven. |
| `fbpi_authorized`: bool or null | `fbpi_authorization` | FBPI permission is independently true, false or unproven. This is a lab fact, not real permission proof. |

Showing both methods does not prove that either was saved. Saving a default does not establish eligibility. Eligibility does not establish FBPI authorization. Legacy readiness booleans, credential presence and a successful order read do not supply these new fields. Integer `1` cannot stand in for a verified boolean. Missing values remain unproven rather than becoming false or an approval.

`new_shipment_handover` reports the saved method/revision with `status="proved_synthetic"` only when all four stages support that laboratory selection. A saved method can still be shown while a new selection is held because that method is not currently visible. This is a planning status with operational authorization false, never a send/execute gate.

## Existing shipment snapshots

Every shipment record carries its own exact scope, `shipment_id`, `batch_id`, fulfillment model, `method_snapshot={method, default_revision}` and separately supplied `shipment_fee`.

The fixed example captures a Drop-off snapshot under default revision 1. The context then changes to Pickup at revision 2. The old record still shows Drop-off/revision 1 and the new record shows Pickup/revision 2. Inputs are deep-copied; changing the context cannot modify an existing record. If the same shipment ID is presented with conflicting method, batch or fee facts, it becomes held instead of choosing a newer default or charging both versions.

Merchant Drop-off and Pickup remain different explicit methods. No fee or batch trip is inferred from either method. Platform fulfillment is isolated: its parcels/fees never become merchant preparation or merchant batch costs, even when a caller supplies a platform fee or a batch transport amount. Unknown fulfillment stays held.

## Separate transport and parcel fees

A batch record has `synthetic=true`, the same exact seller/warehouse/currency scope, one `batch_id` and an optional explicit `transport_cost={amount, currency}`. This amount describes a labelled batch transport/trip cost independently of every parcel's carrier/shipping fee. There is no automatic split across parcels and no `transport_cost` field attached to each parcel.

For example:

| Component | SAR |
| --- | ---: |
| One trip for the batch | 10.00 |
| First parcel shipping fee | 2.50 |
| Second parcel shipping fee | 3.50 |
| Combined cost | **16.00** |

Repeating the same batch record three times and the same parcel snapshots twice still gives one trip, two parcel fees and 16.00. `batch_id` identifies the cost once within the exact scope; a repeated shipment ID cannot add another fee. A different batch is a different explicitly supplied cost record, not an inference about the same physical journey.

Conflicting amounts for the same batch make its transport/combined amount unknown. A known zero and an unknown amount conflict; the preview does not select zero. Missing batch records, missing parcel fees, wrong currencies, nonfinite/negative/float/excess-precision values and foreign seller/warehouse scopes never become zero costs. Explicit `0.00` remains a known zero. A Pickup snapshot does not automatically create a free or paid trip; missing cost evidence remains missing.

Input money uses the existing fulfillment contract: nonnegative finite decimal strings with at most two fractional digits and a 1,000,000,000 per-input limit. Proven aggregate totals may exceed that individual-fee limit without losing exact Decimal arithmetic. Inputs are bounded to 200 shipment records and 200 batch records. Source-provided signed six-decimal CSV amounts are a different contract and are not coerced into these costs.

Each batch exposes independent `transport_cost`, `shipment_fees`, and `total_cost` objects. A valid independent batch stays known when another batch is held. Summary totals become null when a contributing merchant batch is unknown, while `known_total_subtotal` clearly exposes only complete proved batches. Trip count describes distinct explicitly scoped synthetic trip records; a missing/foreign trip record leaves the total count null rather than inferring a trip from a shipment's batch assignment. With no merchant batches, totals and trip count remain null; they do not assert a known zero. Platform-only batches remain excluded. None of these costs proves profit, payout, refund, a bank match or an accounting journal.

## Fixed DTO for optional catalog embedding

`build_noon_handover_demo()` returns `mode="synthetic_noon_handover_demo"`, contract version `synthetic-noon-handover-v1`, zero-effect flags, `scenarios` and explicit release blockers. Every scenario has `{id, title, preview}`. The seven fixed IDs are:

```text
visible_only
saved_not_eligible
eligible_without_fbpi
default_snapshot
batch_cost_once
unknown_trip_cost
platform_isolated
```

Every nested preview has `mode="synthetic_noon_handover_preview"`, exact synthetic `scope`, `stages`, `new_shipment_handover`, `shipments`, `batches`, `summary`, `status` and fixed blocker codes. Shipment views expose their sealed method snapshot and one parcel fee; batch views expose the separate trip once. The entire DTO is deterministic and JSON-safe. It contains no private input fields, raw malformed money, account report or actual authorization result.

## Verification

The first feature check was RED because the new module did not yet exist. Subsequent targeted aggregation-limit and missing-trip-count regressions were RED before their corrections. The original transferred source and its 20 tests were not edited for this acceptance slice.

```powershell
$env:PYTHONPATH='backend'
$env:PYTHON_DOTENV_DISABLED='1'
.venv/Scripts/python.exe -m pytest backend/tests/test_marketplace_hub_noon_handover.py backend/tests/test_marketplace_hub_fulfillment.py backend/tests/test_marketplace_hub_settlement.py -q --noconftest -o asyncio_default_fixture_loop_scope=function --junitxml=.venv/marketplace-noon-handover.xml
```

Fresh focused result: **136 passed /0 failures/errors/skips**, including **37 new Noon cases** and 99 existing fulfillment/settlement cases. Focused cases cover the four independent stages, legacy-flag refusal, default/snapshot immutability, duplicate/conflicting shipments and batches, one trip plus parcel fees, wrong scopes/currencies, unknown versus proved zero, amount bounds, platform isolation, private-field allowlisting, deterministic fixtures and zero effects. An independent isolated demo invocation with socket/process audit guards made zero such attempts and imported no HTTP or database client. Coordinator exact-source CI and catalog HTTP/UI verification remain the integration gate; this pure laboratory does not prove seller setup, live FBPI grants or operational shipment/financial authority.
