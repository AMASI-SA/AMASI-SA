# Proposed activation and historical correction plan

This is a reviewable proposal, not authorization to deploy, enable a flag,
change quantities, publish Salla stock, backfill or post to ERPNext. Keep all
new switches OFF until the owner approves the exact candidate and this plan.

## Candidate acceptance before deployment approval

1. Record the final source commit/tree, isolated PR and independent review.
   Require real replica-set lifecycle/queue/component/return/exchange and
   shipping regressions, zero skipped acceptance, UI tests and compilation.
   Linux CI must verify the actual production dependency constraints, including
   the vendored Pillow build. Local upstream Pillow is a disclosed exception.
2. Confirm current production source, deployed identity, financial and physical
   control revisions, G47 component cutoff, ERP writer/cutover state and active
   release train. No assumed deployed SHA from a branch or publish number.
3. Complete owner/store/warehouse/product/variant/option/component mappings.
   Every unavailable identity remains an exception, never a zero-stock write.
   Test the actual upstream stock/checkout contract for shared kit/standalone
   offers. Native allocation tests alone do not establish this external claim.
4. Prepare a bounded, private, same-window source audit: last 48 hours plus
   still-open older orders, canonical source versions, chosen lines/variants,
   quantities, frozen kit units/leaves, locations, original receipts, holds,
   issues, cancellations and inspected returns. The currently available
   connector does not expose that complete export; this is an open prerequisite
   to historical correction, not evidence already collected.
5. Coordinate the exact contract with ERP462. Mezan remains the operational
   source, existing source movement IDs remain unchanged, and the ERP native
   destination must not create a second hold, physical decrement, opening
   replay or financial posting. ERP cutover T must be explicitly approved.
   Review [the source contract](ERP-SOURCE-CONTRACT.md): ERP must explicitly
   validate private-v3/22pins and original issue crosswalks before lifecycle
   evidence is accepted. Draft persistence ACK is not a Native stock effect.
   The default-OFF purpose-specific service read edge does not activate an
   existing grant or permit copying owner JWT credentials to a worker. SourceA
   and deploymentM remain separate; unknown M needs the official Root sidecar.

## Deployment, still inactive

After the owner approves deployment, follow the applicable original AGENTS and
Release Guard protocol, exclusive lease, fresh source/prepublish gates and
package/deployed identity proofs. No release rehearsal, lease or publication
has been performed in this task. Completion requires newer visible Deployment
Succeeded and all official deployed probes; starting a deployment is not proof.

Deploy the reviewed source with all new flags OFF:

- `MEZAN_INVENTORY_PENDING_REVIEW_ENABLED`
- `MEZAN_INVENTORY_SALLA_OBSERVATION_ENABLED`
- `MEZAN_INVENTORY_EXCHANGE_LINK_ENABLED`
- `MEZAN_ERP_INVENTORY_SOURCE_ENABLED`

Validate owner-only private GET views, unchanged employee/preparation/shipping
paths, disabled write capabilities and current release identity. The source
changes do not approve any financial writer or change existing pause controls.

## Prospective intake activation

Use a separately approved UTC boundary in
`settings.g47_inventory.pending_review_reservations_starts_at`. Do not reuse an
old recipe cutoff to adopt historical orders. Keep the original component
cutoff and all its frozen definition/financial/recipe checks intact. Confirm
the explicit physical control revision permits the existing operational writer.

Enable the intake flag for the reviewed owner/cohort. Verify the actual first
pending-review COD/incomplete-address, mixed, variant and kit orders privately.
Check physical unchanged, exact independent held quantities, explicit shortages
and unchanged shipping gates. Verify repeated events, order edit/cancel and
handoff exactly once using original movement identities. Untouched legacy
shipments retain their original writer, including a mixed legacy/new batch.
Include pending-review to processing before worker execution, matching late
pending-review events against a newer canonical source and supported raw
status shapes. A known cart/payment/progress parent cannot gain a first entry
from a stale display label. After a verified review entry, commitment persists
until explicit cancellation/refund or approved release; later payment/address
changes do not silently free it. Quantities always come from current source.

Monitor receipt-basis-aware latency, due-job age/queue depth, retry/errors,
source mismatches and physical/reservation consistency. Accept the healthy
receipt-to-reserve target only from webhook-ingress measurements, not a later
canonical commit timestamp. Measure peak traffic and replica restart/failure
recovery. The five-minute setting is an attempt cadence; backlog coverage and
actual provider freshness must be measured before claiming the SLO.

For Salla observations, require existing owner-approved branch mappings and
`settings.g47_inventory.inventory_reconciliation_enabled=true`, then separately
enable the observation flag. GET-only observations do not refresh credentials
or change provider quantities. Partial kit/component mappings, unlimited
policies and source drift must remain visible; a partial report is not a match.
Any later upstream quantity publication needs its own approved writer, safe
ordering/idempotency, current-source fence and verified readback. It must not
overwrite Salla orders that arrived during publication or double count a shared
component. This task does not authorize that live publication.

Enable exchange linkage only after verifying real existing replacement orders
and case identities. A link adds metadata; incoming inspected-return stock and
outgoing replacement reservation/issue remain independent original movements.
A financial shipping/purchase/contribution status never proves either effect.

## Historical correction review and execution

Export each proposed case with original order/line/component/variant/location,
current source revision and digest, receipt and movement IDs, existing active
holds/issued quantities/received returns, proposed delta and explicit reason.
Review missing mapping, stale source, already issued stock and unmatched
custody separately. Missing holds alone are insufficient to approve a delta.

Preserve every valid reservation. Do not adjust physical on-hand to match
Salla, reconstruct missing receipts/costs, reserve an offer plus its leaves, or
restock an unreceived return. Preview caps/incomplete history block approval.
The GET-only preview has no apply endpoint. Obtain a separate owner approval
for an exact correction batch and original movement evidence before designing
or executing its bounded, transaction-fenced, idempotent application. Recheck
every approved source digest immediately before execution and retain the
outcome/replay proof. No historical batch is approved or executed here.

## Pause and recovery

On overlapping holds, negative/invented quantity, stale-source issue, duplicate
movement, unexplained upstream divergence or an unbounded queue delay: stop new
intake through its flag, preserve holds and movement history, and inspect the
current source and physical control state. Never clear another release lease.

Existing opted-in jobs keep their writer identity while disabled. Canonical
updates maintain their metadata intent; legacy missed revisions catch up only
their exact token/version-fenced job on resume, never a historical scan. New
partial-issued rows cannot fall through to the legacy all-or-nothing writer.
Drain/reconcile current jobs and inspect original issue lineage before any
rollback. Do not erase additive fields or blindly release commitments. Use a
compatible forward repair where the previous code cannot read those rows.

Record the approved source/flags/cutoffs/control revisions, observations,
movement proofs, exceptions, reviewer and exact next step in the task status,
#2703 and canonical continuation record where GitHub permits it.
