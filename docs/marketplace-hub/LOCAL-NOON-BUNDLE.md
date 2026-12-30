# Local Noon bundle comparison and transfer plan

Task #2677 / Draft PR #2680; follow-up to PM comments 8236305628 and 8236853840. Compared against the task branch at `a47565ac0baa5364377db98be4cfd829ccc58c55`.

Only the three local Python library files and their synthetic test module were inspected. The separate registration/account report was not read, copied or used as evidence. This document contains relative source paths, code hashes and generic behavior only. After coordinator approval, exactly the four files below were copied byte-for-byte to their same relative paths in the task checkout. Every destination was verified absent before copying and created exclusively. Source, destination and manifest hashes were then compared again, with identical results. The original checkout has not been modified.

## Stable source manifest

The same SHA256 manifest was checked before and after isolated execution. Every byte count and hash remained unchanged.

| Relative source path | Bytes | SHA256 |
| --- | ---: | --- |
| `backend/integrations/marketplaces/__init__.py` | 82 | `82de8f113b2d1630d327302b5c95e100e6278c8a116b1e0dad6932b60facfd4c` |
| `backend/integrations/marketplaces/core.py` | 8339 | `0ab2a8d79a302a7b985e7b07b34110bf890cfa4b5d0898aca1858bc00e15f3f8` |
| `backend/integrations/marketplaces/noon_statements.py` | 5669 | `eb9f794b1d88430b2a653fc45601018c97f39ce2dc2cb3372a57daae5dc225b7` |
| `backend/tests/test_marketplace_channels_v1.py` | 10916 | `2e167d5ea265be3e51d0a61b6d98a3b8e0cda5710d6ec8c3fc7733a476506f09` |

AST review found only standard-library imports and the bundle's own `core` import. Runtime imports are dataclasses, datetime, decimal, enum, hashlib, json, re, typing, csv and io. Tests add unittest. Package initialization in both the original import chain and the task checkout is a docstring. Top-level execution consists of definitions, constants, dataclass construction/decorators and the test clock; there are no network clients, database imports, environment/credential readers, filesystem operations or operational writers. The test runner's `unittest.main` is guarded by the usual main-module condition.

## Fresh execution evidence

The existing 20 tests were loaded directly from the original source with the task virtualenv's Python, using `-I -B`. Bytecode writes were disabled, dotenv loading was disabled, and a Python audit hook rejected socket operations and process creation. The code's AST import allowlist was checked again before import. No file was copied and no pytest cache was created in the original checkout.

Result: **20 run /20 passed /0 failures/errors/skips**, exit 0; **zero network/process attempts**; isolation enabled; before/after source manifest identical. This is fresh CPython evidence, independent of the earlier reported Pyodide count. It does not establish live seller authorization, official-export compatibility or an accounting-posting contract.

## Functional comparison

| Local bundle capability | Existing task branch | Distinct value or limitation |
| --- | --- | --- |
| Scoped product/SKU binding | `contract.py`, exact mappings, journey and `impact_evidence.py` already bind channel, seller, external order/package/line, variant, listing and options | The older `BindingIndex` binds only one SKU to a product within tenant/store/provider/account. It must not replace the branch's stronger exact-variant contract. Provider enum values also differ from the canonical Saudi channel IDs. |
| Inventory preview after reservations | Existing lab has one immutable net-available pool with CAS claims, component sharing, holds and restart evidence | The older helper accepts caller-verified available-to-sell, checks five-minute freshness/future skew, then subtracts a safety buffer once. It is not an inventory reader or allocator. Do not introduce a second balance, add Salla and ERP balances, or subtract safety stock twice. |
| Order-line preview and source identity | Existing native DTOs, staging, lifecycle validation and journey are broader and include cumulative counters and package identity | The older helper keeps one bound line and uninterpreted source status, without complete lifecycle/variant/package evidence. It must not become a staging or fulfillment adapter. |
| Readiness and handover advisory | Existing readiness separates store setup, secret reference, actual scoped order-read permission and last successful read; fulfillment preview separates handoff, fees, payment and platform execution | The older boolean readiness helper permits local preparation while account prerequisites remain unmet, but does not distinguish visible/saved handoff, selling eligibility and FBPI authorization. No live readiness should be imported from those booleans. |
| Noon Statement Detail CSV | No corresponding CSV parser exists in the task branch | This is the distinct reusable addition: bounded file/row parsing, account/partner/currency validation, signed source amounts, explicit unknown totals, source-file/physical-line identity and visible duplicate/unbound-SKU flags. |
| Settlement/effect reconciliation | Existing `settlement.py` checks exact snapshots, explicit per-line refunds, one economic effect/writer and cross-system aliases | CSV source rows are not reconciled effects. The parser neither posts nor deduplicates economic events across exports, and must not bypass the existing reconciliation authority. |

## Noon CSV contract and bounds

`preview_statement_csv(content, *, account, sku_bindings, expected_partner_id, max_rows=10000)` consumes bytes only. It requires Noon scope, a matching binding index, an explicit expected partner identity, UTF-8 with optional BOM, and required `id_partner`, `statement_nr`, `currency_code`, `total_payment` headers. Duplicate/empty headers, malformed row widths, NUL bytes, mixed partner/currency, missing statement identity and invalid decimal text are rejected.

The maximum file is **5 MiB** and maximum data-row count **10,000**. A caller can lower the row limit, but cannot raise it or use bool/non-integer limits. Money retains explicit signs and up to **six decimal places**, with at most 20 decimal digits; binary floats, nonfinite values, ambiguous separators and excessive precision are rejected. Aggregate source payment is computed under Decimal precision 38. Missing payment stays null; no VAT, fee sign, product cost or net profit is inferred from components.

Rows preserve the source's `net_proceeds`, `referral_fee`, `fbn_outbound_fee`, `noon_markup`, `noon_promo`, `shipping_fee`, `other_amounts` and `total_payment` independently. Optional order/item/AWB/SKU/fee identities remain optional. An unknown SKU is flagged instead of guessed. These statement amounts must not be coerced into the current nonnegative two-decimal fulfillment fee/refund fields or absolute-valued to invent an accounting direction.

The source identity uses account scope + file SHA256 + physical CSV source-line start. Re-reading the exact file is stable. Exact repeated source rows are **retained**, flagged and receive distinct physical-line keys; their payments are not silently discarded. Different or reformatted exports can overlap, so this identity is **not** economic deduplication across statements or a three-system posting receipt. Quoted commas, BOM and physical CSV line positions are preserved. `StatementPreview.can_post` is always false.

The parser's own docstring cites a Noon Statement Detail schema page. This review validates the local parser behavior; it does not claim that an actual current seller export has been qualified. The expected partner identity must be supplied by a separately approved source; a store/project identifier cannot be assumed to equal the export's partner identifier.

## Approved transfer and integration boundary

1. Recheck this four-file manifest immediately before any copy. A changed source is a blocker requiring a new comparison, not silent overwrite.
2. Preserve the four files byte-for-byte at their same relative paths in one independent source commit, keeping this legacy pure library isolated. The destination marketplace subpackage/test file is absent; the existing parent package initializer requires no change. Do not copy the account report, configuration, exports, screenshots, registration observations or any other local files.
3. Treat `core.py` as compatibility support for the retained tests and CSV parser. Do not register its readiness/product/inventory/order previews as new operational authorities or route inputs. Catalog/journey continues to use the branch's existing stronger contracts. A future bridge should select only the CSV addition and explicitly adapt its signed-money semantics.
4. Add the exact `backend/tests/test_marketplace_channels_v1.py` path to CI, because the current `test_marketplace_hub*.py` glob does **not** select it. Protect all 20 original unittest identities, with zero skips, rather than using a total count that unrelated tests could replace. Rerun them against the copied manifest and combine them with the existing Marketplace matrix before claiming integration.
5. Record the independent commit SHA and manifest in the existing task handoff. This is source recovery and offline parsing evidence only. No route, database collection, network client, secret loader, financial writer or live switch is part of this transfer.

No access/safety blocker was found for this constrained source-only plan. The coordinator approved and the agent completed the four-file copy; these files and this document are frozen for the coordinator's independent source checkpoint. The coordinator owns the copied-source test run, CI selection/name gate, commit and integration evidence. Open integration qualifications remain: legacy SKU scope is weaker than exact variant identity; the parser is not an official-export acceptance proof; file identity is not cross-export/economic deduplication; older readiness booleans do not prove grants; and no existing runtime authority may be replaced. No copied module has been registered as a route, readiness or inventory authority.

## Exact retained test identities

The module is `test_marketplace_channels_v1` under `backend/tests`. Class and method identities:

```text
ReadinessTests.test_dropoff_and_unavailable_pickup_do_not_block_data_preparation
ReadinessTests.test_pending_merchant_or_credentials_are_reported_for_each_provider
ReadinessTests.test_unknown_provider_and_blank_identifiers_are_rejected
ProductPreviewTests.test_binding_cannot_cross_tenant_store_provider_or_external_account
ProductPreviewTests.test_conflicting_sku_is_rejected_without_replacing_existing_binding
ProductPreviewTests.test_sku_matching_preserves_case_and_does_not_guess
ProductPreviewTests.test_inventory_preview_uses_available_quantity_and_preserves_zero
ProductPreviewTests.test_inventory_rejects_unknown_stale_future_unverified_or_foreign_inputs
ProductPreviewTests.test_order_line_preserves_money_and_scoped_identity
ProductPreviewTests.test_order_requires_binding_matching_currency_and_valid_money
NoonStatementTests.test_signed_components_and_decimal_totals_are_preserved_without_guessing_vat
NoonStatementTests.test_missing_total_is_unknown_instead_of_zero
NoonStatementTests.test_exact_repeated_rows_are_retained_and_flagged_with_distinct_source_keys
NoonStatementTests.test_unknown_partner_sku_is_visible_and_never_silently_bound
NoonStatementTests.test_bom_and_quoted_commas_are_supported
NoonStatementTests.test_duplicate_headers_missing_schema_and_bad_row_width_are_rejected
NoonStatementTests.test_foreign_partner_currency_scope_and_unknown_identity_are_rejected
NoonStatementTests.test_nonfinite_ambiguous_and_excessive_precision_money_is_rejected
NoonStatementTests.test_input_size_and_row_limits_are_bounded
NoonStatementTests.test_financial_preview_does_not_mix_accounts_in_source_identity
```

## Remaining Noon acceptance slice

The next additive synthetic preview should use the existing fulfillment/readiness authority and demonstrate four independent facts: handoff option visible, handoff saved, selling eligible, and FBPI application permission verified. None implies the next. A new default applies only to newly created laboratory shipment snapshots; it cannot rewrite an existing snapshot's handoff.

Batch transport to a drop-off point is a separate batch/trip cost, not the parcel shipping fee. Show each parcel fee independently and the trip cost once per labelled batch. Do not charge the same trip for every parcel. Missing trip or parcel cost remains unknown, including the aggregate; an explicit zero remains distinguishable. Any proposed per-parcel allocation needs a separately labelled policy instead of an inferred split. This additional acceptance behavior is not supplied by the recovered CSV library and is not claimed complete by its 20 tests.
