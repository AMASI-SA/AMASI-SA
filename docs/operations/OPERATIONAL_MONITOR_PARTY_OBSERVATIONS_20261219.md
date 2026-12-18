# Monitoring observations by party and distinct document

Raw source-incident rows could appear as a count of pending orders, although
they did not establish that an identified order was unrecorded. One invoice
could also contribute several component findings. The owner requested the
same verification and party breakdown used by the native resource review.

## Result

- Orders, payment providers, couriers, drivers and bank-order reviews call the
  unchanged `operational_workspace_order_issues.review_groups` on the saved
  financial snapshot with the same authorized resource directory. Each order
  contributes once per party. Unknown references have their own count. Opening
  a party uses the existing resource-scoped order review and its original
  evidence/reasons; principal and commission behavior is unchanged.
- The remaining monitoring sections group the existing saved findings by
  their native document and party identities. Invoice components share one
  invoice key; receipt, salary, payment, statement and stock records retain
  their actual document types. Opaque owner-scoped keys are sealed with the
  saved row content. Names come from the corresponding owner directory,
  including the distinct Employee OS salary and workspace-user namespaces.
- Every grouped cache read verifies the entire current immutable generation
  in indexed bounded batches, including segmented manifests. The header is
  rechecked before returning counts. A truncated/changed/invalid generation
  is unknown, and pagination pins its generation. Legacy or unlinked notes
  remain a separate unattributed bucket rather than being guessed as orders
  or assigned to a payment provider from an original payment method.
- Source incidents and the original Salla gap and receipt-preview panels
  remain separate explicit tabs. Opening a grouped section does not inspect
  original receipt vouchers or start a financial refresh/repair.

## Boundaries

The existing financial writers, workspace/order-review modules, finance shell,
opening/date rules and release/writer guards are unchanged. Only monitor cache
metadata may be published by the already authorized worker. Adding document
identity is not a new eligibility rule or an accounting-completeness proof.
Existing partial coverage and unknown amounts/dates remain explicit.

Native summaries are owner-only, reauthorize the current actor and policy
before and after the read, and use a bounded 45-second summary cache keyed by
actor, policy, snapshot revision and directory. Browser reads and results are
actor/query scoped, abort on navigation, and use the existing authenticated
actor without another finance bootstrap. The standing worker schedule and
production configuration are unchanged.

## Verification

Local focused evidence before source review: 48 React tests, 17 real ASGI/native
review tests, and 17 dependency-free grouping/identity tests passed. The native
fixture proves Salla 78 / PayPal 1 against the unchanged resource drill-down,
including multiple reasons, independent unknown references, owner revocation
and unchanged financial state. These counts are synthetic acceptance examples.
The saved-reader tests include 4,507 documents across segments, late-row/party
tampering, generation changes, tenant isolation and duplicate invoice reasons.

The real monitoring component compiles in the isolated Vite staging harness.
Its Chromium fixture exercises one statement with two grouped reasons while
retaining the existing receipt-preview security scenarios. Local dependencies
are reused for functionality checks; exact frozen-lockfile CI and normal source
review, original-data acceptance and the official release gates remain required.

Deployment completion requires a fresh release intent for the actual Production
source merge, successful required checks and clean-clone rehearsals, preservation
of shared Emergent files, fresh prepare/immediate prepublish, a newer visibly
successful deployment, official three-round verification and a closed lease.
