# ERP source contract and bounded reader

Refs Mezan2703/2706 and ERP462/463. This contract describes source evidence;
it grants no deployment, credential, cutover, stock valuation, financial
posting or Submit permission. All inventory switches remain OFF. The thin
service edge uses the jointly reviewed fixed-purpose contract; its presence
does not activate the existing connection for this purpose.

## Existing authority and read boundary

Mezan owns reservation, release, physical issue/receipt and inspected-return
effects. ERP reuses its original Native destination and existing idempotency
registry. It must not call a Mezan writer again to obtain export evidence.

The existing owner endpoint is
`GET /api/inventory-v2/stocktakes/movements?handoff=pilot13&originals=true`.
[Router](../../../backend/inventory_stocktake_routes.py) and
[reader](../../../backend/inventory_pilot_handoff.py) require a fresh active
owner and the fixed thirteen base products. The current path uses owner JWT;
it does not automatically accept ERP Source HMAC or financial OAuth.

One Mongo snapshot pins every query to `atClusterTime`. Each query admits at
most500 documents; the read/original rereads and final evidence envelope have
a4MiB budget, query maxTimeMS4000 and total snapshot deadline20s. Overflow
returns413, unapproved/contradictory proof409, unavailable snapshot503.
There is no silent truncation, fallback, general product selector or cursor.
Source fingerprints and canonical ExtendedJSON preserve original BSON types.
An envelope hash is evidence integrity, not posting or valuation approval.

Repeated complete bounded snapshots plus immutable IDs/content hashes discover
late records within the selected cohort without a date-only cursor. This does
not guarantee unlimited historical coverage, all variants/components, global
last48h/open-order enumeration, or a complete valuation stream. Respect every
coverage/held/unknown field. `absence_is_zero` and `posting_authorized` remain
false. The separate integrity dashboard is an operational audit, not this
original-evidence export.

## One physical effect, multiple evidence views

| Source | Original proof / identity | Destination rule |
| --- | --- | --- |
| Reservation/amend/release | Existing direct holds, component units and warehouse events; physical delta0 | Mezan commitment only; no ERP stock debit |
| Legacy direct issue | Consumed original reservation allocation; `customer_return_restock.issue_id(hold,index)` | One issue origin; `stored_mongo_event=false` describes derivation, not absence of physical proof |
| New direct issue | Original `inventory_issue` event plus `issued_allocations` and `issue_operations` ranges | The aggregate envelope and its slices describe the same effect; never debit both |
| Component/kit consumption | Original component unit `_id`, `consumption_id`, consumed allocations, frozen bundle leaves and custody/process time | Preserve exact leaves/quantities; no invented component warehouse event or second parent-product issue |
| Inspected return | Committed `customer_return_restock` event, `original_issue_id`, case and receipt/location proof | Credit only the corresponding original issue once; inspection/financial case alone is insufficient |
| Purchase receipt | Original receipt/lot, operation/batch and source-line provenance | Read the persisted effect; do not replay purchasing/receiving to mirror it |

Stable direct issue identity remains
`stable_id("inventory-issue", str(hold._id), allocation_index)` from
[customer_return_restock](../../../backend/customer_return_restock.py).
[issued_history](../../../backend/inventory_reservation_lifecycle.py) keeps
indices append-only across partial handoff, amendments, cancellation and
returns. A current active remainder is separate from already-issued history.

For lifecycle rows, `issue_operations.allocation_start/allocation_count`
crosswalk to the original native event and unchanged per-slice IDs. Reader
`issue_origins` validates owner, reservation, batch, exact original slices,
positive quantities, physical delta, executor and timestamp ordering. The
`native_issue_envelopes` entries are provenance only and explicitly have no
additional physical effect. ERP effect identity is owner+original_issue_id;
the aggregate event is an alias/provenance reference, not another debit.

When an actual legacy consumed row first becomes a v1 row, the same existing
owner transaction captures `legacy_issue_origin`: original reservation
identities, prefix range/hash and nullable original consumption/source
context. This adds no physical movement. The reader compares its copied
consumption context and original prefix. Cancellation alone does not convert
an untouched legacy consumed row. Missing native operations on an already-v1
row do not prove adoption; a missing/ambiguous prefix, event or crosswalk is
unresolved, not reconstructed history.

## Conditional schema and current-source proof

Legacy-only output keeps helper `pilot13-v1` and private
`amasi-pilot13-private-originals-v2` with the original IDs/collection set.
Selected lifecycle rows/native issue envelopes use helper `pilot13-v2` and
private `amasi-pilot13-private-originals-v3`, `lineage_contract.version=1`.
The latter adds22 source-file pins, including the lifecycle implementation,
and bounded projected `unified_orders` for only the selected order numbers.
No raw order, customer, payment or credential fields enter that projection.

`current_sources` separates the current canonical revision/time/cancellation
and reservation fence from historical issue versions. Currentness requires
matching revisions/times and explicit matching cancellation booleans.
Missing cancellation is null, not proof of false. A newer cancellation does
not undo a committed historical issue or prove an inspected return.

ERP251's existing ordinary-source validator accepts private-v2/21pins and
fully-consumed `allocations`. It must explicitly support v3/22pins,
`issued_allocations`, operation ranges, positive adoption proof and the
current-source projection before accepting these rows. Keep its legacy
guards; do not synthesize a fully-consumed reservation from an active row.

## Existing supplier/receipt contracts

G47 [approve_and_receive](../../../backend/purchase_receiving_service.py)
is a Mezan financial and physical writer. Its preparation freezes an exact
operation/revision/request; the owner transaction receives/adopts all invoice
lines, updates moving-average costs, posts the sealed inventory/VAT/AP journal
and supplier liability, and finishes approval. A draft purchase invoice is
persisted but has no stock/financial effect. It is not a pure preview.

`approval_operation_id = stable_id("purchase-approval",owner,invoice_id,revision)`.
Receipt/lot identity is `stable_id("purchase-receipt",operation_id,line_id)`;
source provenance is purchase_invoice/invoice_id/line_id. The same operation
is the journal idempotency key; liability identity derives from that operation.
Permissions, exact supplier, safe-active opening, account/VAT/period mapping,
previous authoritative cost, warehouse/configuration/scan/capacity and full
receipt prerequisites remain authoritative. ERP reads the resulting originals;
replaying approval would risk another financial/physical operation.

Standalone [compile_receipt](../../../backend/operational_inventory_purchase_receipts.py)
is read/calculation only for an existing tracked operational invoice. Its
preview does not prove receipt. The save path rechecks configuration,
quantities and preview under `operational_owner(profile="purchase_receiving")`
and revision CAS, then writes the original receipt batch, physical proofs,
occupancy and placement events. It does not create AP/PI or GL. Context declares
financial_writer=mezan_operational, erp_mode=draft_only and no payable/credit
permission. Proof valuation remains pending and fulfillment ineligible until
its separate financial prerequisites are met.

Standalone batch identity derives from source+owner+request_id. Physical
proof/receipt/lot identity derives from source+owner+batch+compiled-line index;
physical source_id is the batch, and source_line_id is the compiled index,
not the invoice-line ID. Landed-cost cent allocation may split one invoice
line into several lots; preserve every original proof ID. See
[physical placement](../../../backend/operational_opening_inventory.py).
Declared operational cost is not authoritative native MWA valuation.

[Physical financial adoption](../../../backend/operational_physical_receipts.py)
preserves total physical quantity; it is not a second receipt. Supplier custody
is a separate lane with already-posted supplier-invoice prerequisites and
explicit Mezan/draft-only/no-ERP-payable declarations in
[supplier_warehouse](../../../backend/supplier_warehouse.py). Do not use a
generic adoption or ERP receipt to recreate its supplier debt.

The committed standalone DTOs have distinct identities; do not create fields
that the original writer never stored:

| Persisted source | Exact identity/status and links | Current fixed13 export |
| --- | --- | --- |
| `mz2_inventory_purchase_receipts_v1` batch | `_id=id=digest([SOURCE,owner,request_id])`, schema inventory-purchase-receipt-v1; persisted result.status=approved, result.receipt_id/result.batch_id=batch; no status=committed | Limited helper source_lines projection only, not a full original batch/result.invoice |
| `mezan_inventory_receipts_v2` lot proof | `_id=id=receipt_id=lot_id=digest([SOURCE,owner,batch,cost_lot_index])`, status=posted, source_id=batch and source_line_id=cost-lot index; financial_effect=none, pending valuation | Full original proof for selected lots |
| Placement warehouse event | `_id=id=receipt_id=lot proof ID`, event_type=standalone_inventory_purchase_receipt; no stored status/financial_effect/source_id | Full selected original; same receipt effect as its proof, not an additional receipt |
| Supplier purchase-return warehouse event | `_id=id=digest([RETURN,owner,request_id])`, event_type=standalone_inventory_purchase_return; receipt_id=BATCH, proof_id=original LOT, source_line_id=cost-lot index, invoice_id/invoice_line_id separately; no stored status=committed or source_id | Full selected original; original-lot/source validation still required |

[Purchase returns](../../../backend/operational_inventory_purchase_returns.py)
insert the original event and reduce only the referenced lot in the same owner
transaction. Request/preview hashes and accumulated returned quantities fence
replay/over-return. The physical return has financial_effect=none and
financial_writer=mezan_operational; its net/tax/gross fields do not themselves
prove a supplier financial credit. That credit is separately linked by
[supplier adjustments](../../../backend/operational_supplier_adjustments.py).

The full receipt batch, its complete invoice/result, and the financial
operational invoice in inventory_purchases are not exported by this reader.
Minimal purchase_parties/source_lines projections are not complete invoices.
An ERP stager requiring those full DTOs must hold the missing evidence; do not
reapprove G47, recompile a preview or broaden the cohort to fill the gap.

## Delivery and ACK boundary

This reader adds no source delivery queue, worker or ACK mutation. ERP's
existing fresh Draft commit/readback ACK proves Draft persistence only; it
does not prove Submit, SLE/GL or valuation. Native effect confirmation must
follow the approved original destination effect and fresh exact readback.
Unknown outcomes retain the same source/native idempotency key and reconcile
before replay. A prepared Draft or successful source GET is not effect proof.

T remains separately approved. Opening membership and post-T original effect
IDs must be disjoint and explicit; adoption time is not physical issue time.
An unknown original timestamp/cost cannot be replaced by zero or the snapshot
timestamp. Source financial ownership stays with Mezan until the approved
cutover contract changes it. ERP valuation/native stock documents must not
silently create a second AP/PI/GL liability.

## Purpose-specific service read edge — default OFF

The thin POST `/api/internal/erp/inventory-pilot13` invokes
the same helper. Reuse existing
[ERP Source configuration](../../../backend/erp_order_source/config.py),
[request admission](../../../backend/erp_order_source/routes.py) and
[purpose-separated source pattern](../../../backend/erp_order_source/financial_routes.py).
The owner GET is unchanged. No JWT is copied to a worker, no HMAC is replaced
with OAuth, and no key or grant is broadened by implementing this edge.

| Request field | Constraint |
| --- | --- |
| schema / purpose | Fixed inventory-pilot13 request-v1 / inventory-pilot13 |
| request_id / requested_at | Existing64hex nonce identity / aware UTC, existing freshness/skew rules |
| tenant_id/company/mezan_owner_id/salla_store_id | Exact equality to trusted SourceConfig; never owner/query selectors |
| cohort / originals / lineage_version | Fixed pilot13 / true /1 |
| expected_source_git_sha / expected_reader_sha256 | Exact reviewed release and reader pins, no branch/URL/code selector |

Reject unknown fields, query strings, arbitrary products/filters/cursors/date
windows, duplicated authentication headers, Authorization and Cookie. Keep
the existing JSON/8192byte request bounds and signed method/path/purpose
separation; do not reuse an original-order/financial message for this route.
Headers remain X-Mezan-ERP-Key-Id/Timestamp/Nonce/Signature. Atomic existing
nonce/rate metadata is the security admission effect only, with no business
inventory, financial or source mutation.

The request-bound authenticated response carries request/scope/cohort identity,
observed_at, actual payload profile, supported lineage capability and verified
source/reader pins. `original_envelope_raw` and `manifest_raw` are base64 of
the exact original evidence bytes and the once-created manifest bytes, each
with a decoded byte count and SHA256. The helper returns canonical bytes before
JSON decoding; neither transport nor receiver reconstructs those originals.
The manifest binds the raw SHA/length, native payload SHA, release/source/reader
pins, original atClusterTime and creation time. Retain explicit coverage,
unknown/held and no-posting/no-valuation flags.

SourceA, deploymentM and releaseRG are distinct. The current runtime identity
verifies A/RG but does not attest M; when unavailable, deployment_git_sha is null
and deployment_identity_available=false. Do not substitute A, workspace HEAD
or a historic deployment. Root must join the official deployment attestation
to A/RG/reader/payload before approval. The existing ERP manifest M check stays
held, with an explicit external Root sidecar rather than modifying Source bytes.

The complete response including base64/auth overhead stays within4MiB;
snapshot20s/total35s, private no-store and existing401/429 plus409/413/503
failures remain explicit. The inventory wire has its own bounded JSON budget;
native JSON depth48/nodes200000 and protocol depth12/nodes2048. The financial
wire's256KiB/depth12/30000node limits remain unchanged. Each blob has exactly
`encoding`, `data`, `byte_count`, `sha256`, with strict canonical base64.

The pure [wire](../../../backend/erp_order_source/inventory_wire.py) was first
frozen at8af37eb61223af685696e89ca3741574570ca4cf, SHA256
`dbaa7f148e0c482c195e312a6322d3fdb3ced192bc05a14434fc811036a6e043`,
15460bytes. ERP copies it byte-identically with its existing dependency shim.
This source checkpoint is not a live service or grant-activation proof.

`MEZAN_ERP_INVENTORY_SOURCE_ENABLED` defaults OFF and isolates read readiness from
financial approval and intake/write flags. Opening this purpose/cohort on an
existing connection requires review of the exact wire/schema, grant scope,
source/consumer pins and tests on both sides. No production mount, key/scope,
environment flag, financial approval or posting permission is changed here.
