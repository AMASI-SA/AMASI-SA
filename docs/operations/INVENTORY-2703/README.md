# Inventory integrity — issue 2703

Owner-authorized development and test work only. Production balances, provider
quantities, financial postings, merge and deployment are outside this change's
authorization. See [issue 2703](https://github.com/AMASI-SA/AMASI-SA/issues/2703).

The isolated branch starts at production source
`0e42e04bd2` (`hotfix/prod-snap-meta-final`). Existing local Qoyod work is
preserved in the original checkout. The release protocol is not being run.

## Contract and ownership

- Mezan's existing owner-serialized Mongo transaction remains the operational
  inventory authority. Reuse warehouse locations, direct reservations,
  component plans/units and warehouse movement events. No new balance ledger.
- Source receipt and reservation intent must commit together. Version-fenced
  jobs process only explicitly opted-in current orders; source-only historical
  sync does not adopt the backlog. Pending review is the intake trigger,
  independent of COD, payment, address, notes and supplier shipping readiness.
  Unpaid/abandoned orders outside pending review are not newly reserved.
- Resolve each line independently by authoritative product/variant/options
  identity. Shared physical stock is depleted in one planning pool; valid
  partial allocations stay held and their shortage remains explicit. Frozen
  kit leaves use existing component units; the offer is not another hold.
- Physical on-hand is unchanged by reserve/release. Existing handoff owns
  product issue; existing custody/process event owns component consumption.
  Immutable issue origin remains available to the existing inspected-return
  writer. Cancellation never restores unreceived stock.
- Shipping, review and financial gates remain separate and unchanged. New
  intake defaults OFF (`MEZAN_INVENTORY_PENDING_REVIEW_ENABLED`) and requires
  the approved physical writer control and a dedicated approved
  `g47_inventory.pending_review_reservations_starts_at` activation cutoff.
  The existing component lifecycle cutoff also remains authoritative for
  component plans. An older component cutoff cannot adopt historical orders.
- ERPNext owns its approved native FIFO/accounting destination; reservation
  and release are source events, not ERP stock documents. No second physical
  decrement, GL/SLE writer, opening replay or integration callback is added.
  Coordination: [ERP462](https://github.com/AMASI-SA/mezan-erp-core/issues/462#issuecomment-8281541059).

## Implementation sequence

1. Reproduce policy and identity gaps, settle existing authority boundaries.
2. Add version-fenced direct lifecycle, durable intake metadata/worker and
   inventory-only component reservation, preserving existing execution gates.
3. Integrate canonical receipt, fulfillment adapters and worker composition.
4. Add GET-only coverage/errors/history and historical correction previews.
5. Run integrated real replica-set tests, affected regressions and UI checks;
   review the combined state independently and open an independent Draft PR.
6. Produce a per-order historical audit and a separately approved activation,
   correction and release plan. No automatic production correction.

## Acceptance evidence

Initial focused planner check: 9 cases passed on a local Python environment;
it covers COD/address-independent intake, outside-review unpaid exclusion,
exact variant, partial stock, shared-pool depletion, issued-unit replay,
SKU-only rejection, customization and cancellation. The first execution
failed because the new module did not exist; implementation then passed.
This is not integrated lifecycle or production acceptance.

A disposable MongoDB replica set is available on loopback port 27273, set
`rsInventory2703`. All integration fixtures must choose unique database names
and remove only their own test database. No live URL/database is used. A
first compatibility test venv uses FastAPI 0.140.0, Motor 3.3.1,
PyMongo 4.6.3 and Pydantic 2.13.4. Those Mongo driver versions came from the
older original checkout and **are not the current production pins**. Initial
"exact pin" labels were incorrect and are superseded by this correction.
The separate production-driver profile now uses the reviewed branch's Motor
3.7.1, PyMongo 4.18.3, AnyIO 4.14.2, FastAPI 0.140.0 and Pydantic 2.13.4.
Windows uses upstream Pillow 13.0.0; the Linux-only 13.0.0+mezan.1 extension
cannot be claimed as locally verified. The dedicated Linux CI workflow installs
the production-constrained test manifest, including that vendored Pillow.

Historical Salla cache is not same-interval provider evidence. Live order
coverage, incident-specific cause and the 10-second/5-minute production SLO
remain unverified until separately measured. Do not claim that local tests
prove the current production balances or all marketplace checkouts.

The first integrated regression checkpoint passed 150 cases and 8 subtests
using the dedicated environment and real loopback Mongo. It includes canonical
intake, fulfillment/lifecycle contracts, webhook inbox, source refresh and
product inventory rules. New service and UI suites are still undergoing final
combined verification; do not add overlapping suite counts.

The broader compatibility-profile run then passed **505 cases and 15
subtests**, zero skips/failures/errors, on a real replica set plus a separate
standalone. Targeted current production-driver runs passed 33 planner/pipeline
cases and 69 intake/component/ingress cases (overlap is not added to the broad
count). The final broad current-driver run is in progress. Vite compilation and
33 monitoring UI cases initially passed, then the combined monitoring/exchange
UI passed 63 cases and a fresh Vite build. The coordinator's latest exchange,
pipeline and strict-source run passed 48 cases. Final broad acceptance is still
blocked by the nonmaterial-snapshot assertion described in the matrix; targeted
and class reruns have not reproduced its initial failure.

A bounded read-only live observation confirmed running source
`2e81f3886a3b8907dd44027e60a3c2599ad4a24d` and saved inventory generation
`9e37ce53807a4cf78b4c36cc13f695ed` observed
`2027-01-01T13:14:41.617913Z`: 24 rows, 1426 physical, 71 reserved, 42 held,
1313 available. Those are observation-time aggregates, not a correction or
cutover identity. No order-level proof was available for the fully reserved
47-unit row, and its validity is therefore unknown. The recent failure sample
had no order identifiers/timestamps usable for causal attribution. Private
connector evidence is outside Git; no customer evidence is published.

The connected read tools do not enumerate the last 48 hours/open orders or
expose their complete reservation/movement identities. Consequently the full
historical per-order audit remains blocked on an authorized bounded export or
reader; no live remediation is approved or attempted. The existing product
connector can refresh credentials, so it was not used to claim a pure GET-only
same-interval provider comparison. The new default-off observer uses a fixed
GET-only, no-refresh boundary instead, with existing credentials and branch
mappings. Its bounded five-minute observations are not executable sync plans.
Stock/mapping/credential drift, unlimited quantities, source warnings and
unproven component/kit-parent mappings remain explicitly unverified/partial.
No live observer or setting was activated.

Native last-unit tests prove atomic allocation in Mezan. A read-only observer
does not enforce Salla checkout across independent offers sharing components.
Do not claim that activation alone prevents every upstream oversale. Complete
component/offer mappings and the approved upstream stock/checkout ownership
contract remain rollout acceptance requirements; no blind quantity PUT is a
substitute for them.

Exchange review identified a pre-existing gap: the financial exchange register
does not link/create a canonical replacement order, and a financial shipping
status is not physical issue proof. The bounded additive link now binds an
**existing** replacement order. It reuses that order's reservation and handoff
identity rather than create an order, hold, issue or posting again. Immutable
metadata has unique owner/case/order/source/request identities and an
insert-only operational capability; actual existing `save_exchange` output and
inspected-return/issue/replay were tested. Different SKU/variant is supported;
many-to-many or different-unit-count conversions remain explicit review cases,
not automatically approved inventory math.

The mandatory #1006 checkpoint comment was attempted and GitHub refused it
with HTTP 403 because that shared issue already exceeds 2500 comments. Its
existing body/history is preserved. Task-specific remote checkpoint records
are maintained here and in #2703; this limitation is not a deployment gate
waiver or permission to overwrite another conversation's ledger.

## Release and correction review

Keep the new policy OFF until a reviewed source/cutover plan identifies:
current writer and ERP boundary, exact creation cutoff, pre-existing direct
and component holds, original issue/return lineage, shortage resolution,
provider identity mappings and same-interval comparison, activation monitoring
and rollback conditions. Historical corrections must be previewed by order,
line, component and location, with the actual movement audit and one approved
writer. Never overwrite physical inventory from Salla quantities.

Rollback starts by pausing new intake, draining/fencing claims and inspecting
existing holds/issued origins. Disabling the policy is not permission to
release commitments or return to a writer that ignores partial-issued rows.
Do not remove additive lineage fields or switch consumption paths while new
reservations remain. A compatible forward repair may be necessary. Any later
deployment follows the applicable original Release Guard and owner approval.
