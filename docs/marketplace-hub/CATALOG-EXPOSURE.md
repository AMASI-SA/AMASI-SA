# Existing offer exposure before catalog increases

Task #2677 / Draft PR #2680; PM request 8237171812. `backend/marketplace_hub/catalog_exposure.py` is a pure pre-planner analysis over the existing `synthetic_shared_net_atp` projection. It does not read inventory, add Salla/ERP balances, subtract safety stock again, reserve units, assign commercial quotas, publish listings or confirm a provider reduction.

```python
analyze_catalog_exposure(source, observations, requests, policy)
```

Every result has `mode="synthetic_catalog_exposure"`, `synthetic=true`, `authorization_proven=false`, `operational_effect=false`, zero system effect counters, and false allocation/reservation effect flags. The separate Noon handover acceptance remains unchanged.

## Inputs and exact identities

`source` is the same single shared net-after-safety snapshot used by the catalog preview. It must explicitly have `synthetic=true`, `source="synthetic_shared_net_atp"`, a generation, `already_net=true`, `safety_stock_applied=true`, `platform_inventory=false`, and `net_available_after_safety={component_sku: int | null}`. Unknown stock is not zero. A source that includes platform inventory or lacks the safety/net qualification is rejected.

`observations` has `synthetic=true`, `generation=source.generation`, a `complete` bool and a bounded `listings` list. Each listing has `synthetic=true`, `observed=true`, full `identity`, `components=[{component_sku, units_per_product}]`, and `quantity=int | null`.

`requests` are `{identity, components, quantity: int | null, eligible: bool}`. Full listing identity is channel, seller, internal product, native seller SKU, variant and sorted options, matching the catalog planner. The **native key is channel + seller + SKU**. Internal product/variant changes cannot create another exposure row for the same native listing.

`policy` is optional and defaults to unproved. A qualified laboratory header is `synthetic=true`, `approved=true`, `source="synthetic_listing_distribution_policy"`, `generation=source.generation`, and a bounded `targets=[{identity, quantity}]` list. These are explicit synthetic target ceilings, not inferred business allocations or reservations. A valid policy can contain a subset of requested targets. A missing/null/conflicting target blocks its listing's increase without invalidating a proved independent target.

`policy_proved` reports header/generation qualification only. It does not prove every target and cannot establish real marketplace permission. `observations_complete` similarly reports a qualified complete bulk, not that every row quantity is known. Row-level uncertainty remains visible in decisions/resources even when that bulk flag is true.

Each bulk is bounded to 200 observations/requests/targets; each product has at most 30 unique components and 20 unique option names. Quantities are strict nonnegative integers up to 1,000,000; component units are positive integers up to 10,000. Bool is not a quantity. The source has at most 100 components. Malformed source/request identities or unbounded bulks fail with a controlled contract error.

## Count existing exposure once

`preview_catalog_case` first calls `reconcile_catalog_observations` with the
entire observed map and published manifest. This collector takes no requested
products or channel contexts. It derives native identities from row bodies,
preserves extra listings and all conflicting versions, and normalizes option
and component order before deduplication. Only a synthetic manifest with the
same source generation and explicit complete flag can attest coverage; a map
covering every requested product is still incomplete.

The old BOM comes from the observed row and/or its snapshot. If both disagree,
both versions remain. A qualified manifest can provide BOM evidence for the
exact same canonical full binding when the observed view omits it; the current
requested product is never substituted. Missing unscoped old BOM remains
unknown. Combined evidence exceeding200 distinct records is rejected rather
than silently dropped. Invalid or unqualified evidence introduces uncertainty.

The fixed demo explicitly constructs its complete fixture universe with
`catalog_listing_evidence`; this is not a fallback for public callers. The
ordinary comparison with no supplied observations cannot infer absence.

All observed listings count before candidate increases, including unchanged listings, listings with unrelated content blockers, and listings absent from the current requests. Per component, existing exposure is observed product quantity × component units. Prices/images, change/no-change status and request eligibility do not erase an existing offer.

Identical native records normalize option/component order and count once. Conflicting quantities, full bindings or components under the same native key make that native listing's exposure unknown over the union of its components; they are not summed as independent listings. The same SKU in another seller or channel remains independent. If an uncertain record has no usable component scope, uncertainty extends across the source because its affected resources cannot be proved.

If every conflicting version is proved with quantity0, its stock consumption
is provably zero. The binding conflict still prevents accepting that native
draft, while independent channels retain their proved capacity. Any positive,
unknown or unproved version excludes this zero-consumption exception.

An explicitly observed quantity `0` proves zero/absence. A missing candidate row remains unknown even when the bulk is marked complete. The coordinator supplies explicit zero rows when absence is proved, plus every extra existing offer. With an incomplete or generation-mismatched bulk and no per-component completeness contract, unknown exposure can exist anywhere in the source, so all affected source increases are held. A complete bulk with a known component's quantity null affects only that component union.

## Validate specific positive deltas jointly

The theoretical limit of one option is the minimum of `net_available_after_safety // units_per_product`. This ignores other offers intentionally: it is a theoretical per-option bound, not an additional publishable amount for every product/channel.

For a request with known existing quantity, only `max(requested - existing, 0)` can add exposure. Known unchanged/reduction requests need no distribution policy. Neither a requested reduction nor a policy target below the existing quantity frees capacity: only a later proved provider observation can lower existing exposure.

An eligible positive delta needs a matching proved policy target, known components/source/existing exposure and a target that covers the full requested quantity. The complete set of eligible proved deltas is then compared with net source minus **all old exposure**. If a component is overcommitted, all candidate increases participating in that overcommit are held. Iteration order never chooses a winner, invents a split or silently clips a requested quantity. Unrequested/ineligible targets do not consume new exposure.

`allowed_ceiling` is the specific requested quantity when that complete increase is collectively safe. When a policy/capacity blocks an increase under the same proved binding, it is the known nonincreasing existing baseline or null. Conflicting request identities or a changed BOM/binding have no ceiling even at the same product quantity: the old exposure remains attached to its old components, and a new component cannot enter merely by calling quantity unchanged. It is not a reusable quota that permits another independent increase after this analysis. Independent components/targets continue to work when another component/target is unproved.

The coordinator calls this before the canonical planner, preserves images/prices/diffs even when quantity increase is held, then recomputes displayed additional exposure from only the plans actually accepted by that planner. It must retain the complete old exposure during that final recomputation, including unchanged or failed-channel listings. The helper is stateless; replay neither creates another listing nor accumulates reservations.

Replay receives the reconciled evidence once, preserves all extra/conflicting
rows, and overlays only a single proved identity/BOM with max(old, proposed).
It does not merge old views again as a new observation or confirm a scratch
reduction. A later independently supplied, complete and consistent observation
can prove the actual reduction to0 and restore one targeted positive delta;
repetition keeps that proposal singular. Inventory-generation compatibility
and upstream responsibilities are specified in
[INVENTORY-ATP-COMPATIBILITY](INVENTORY-ATP-COMPATIBILITY.md).

## Stable output

Each `decisions` row contains:

```text
identity
theoretical_limit: int | null
existing_quantity: int | null
requested_quantity: int | null
allowed_ceiling: int | null
blockers: list[fixed_code]
```

Each `resources` row contains:

```text
component_sku
net_available_after_safety: int | null
existing_offer_units: int | null
known_existing_subtotal: int
additional_offer_units: int
total_offer_units: int | null
remaining_units: int | null
```

`known_existing_subtotal` is explicitly partial when existing exposure is unknown; its zero cannot be interpreted as the unknown total. Additional units count only approved positive deltas. Total/remaining stay null if their old exposure or source is unknown. A proved existing overexposure can produce negative remaining units; it is not clamped into an invented available balance, and a proposed reduction does not hide it.

The final per-decision blocker vocabulary is:

```text
catalog_request_identity_conflict
catalog_requested_quantity_unproven
catalog_existing_quantity_unproven
catalog_existing_listing_conflict
catalog_existing_binding_conflict
catalog_exposure_components_unproven
catalog_request_ineligible
catalog_distribution_policy_unproven
catalog_distribution_target_conflict
catalog_distribution_target_unproven
catalog_distribution_target_exceeded
catalog_net_available_unproven
catalog_existing_exposure_unproven
catalog_exposure_capacity_exceeded
```

## Verification

The first new feature check was RED because the helper did not yet exist. A coordinator review then identified a same-quantity BOM-switch gap; its targeted regression was RED before the binding check was extended to unchanged/reduction requests. Fresh focused result: **35 passed /0 failures/errors/skips** in `test_marketplace_hub_catalog_exposure_unit.py`. The final unit source and test compile; independent pure invocation is guarded against network/process creation. There are no HTTP/database imports or existing-authority writes.

```powershell
$env:PYTHONPATH='backend'
.venv/Scripts/python.exe -m pytest backend/tests/test_marketplace_hub_catalog_exposure_unit.py -q --noconftest -o asyncio_default_fixture_loop_scope=function --junitxml=.venv/marketplace-catalog-exposure-unit.xml
```

Critical identities include:

```text
test_one_existing_unchanged_unit_is_not_reoffered_by_single_bundle_and_other_channels
test_reduction_does_not_free_capacity_for_a_new_offer_before_confirmation
test_missing_native_record_is_unknown_but_explicit_observed_zero_proves_absence
test_partial_policy_keeps_an_independent_proved_target[absent]
test_partial_policy_keeps_an_independent_proved_target[unknown]
test_unknown_shared_quantity_does_not_block_independent_components
test_identical_native_records_and_option_order_are_counted_once
test_conflicting_native_sku_is_one_unknown_exposure_not_two_listings[quantity]
test_conflicting_native_sku_is_one_unknown_exposure_not_two_listings[binding]
test_conflicting_native_sku_is_one_unknown_exposure_not_two_listings[components]
test_conflicting_native_sku_is_one_unknown_exposure_not_two_listings[unknown]
test_overcommitted_increases_do_not_choose_a_winner_by_iteration_order
test_unrequested_existing_listing_still_consumes_the_shared_source
test_unknown_exposure_preserves_a_known_existing_subtotal_and_unchanged_request
test_unchanged_native_quantity_cannot_switch_bom_to_an_unaccounted_component
```

The last-unit test supplies six candidate single/bundle listings across all three channels with one already unchanged Amazon single unit. Each theoretical limit is 1, while shared resource totals remain existing1/additional0/total1/remaining0 on replay. Other cases prove provider-confirmation boundaries, partial policy isolation, unknown versus zero, duplicate/conflicting native identities, component multipliers, ineligible-request isolation, generation binding and exact scope. The coordinator owns black-box catalog/HTTP/UI and exact-source CI verification for the integrated batch. This evidence does not authorize live publication or allocation.
