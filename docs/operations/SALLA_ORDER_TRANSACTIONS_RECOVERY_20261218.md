# WIP — source reads and principal independent of commission

Fresh owner-authorized native reads verified the current store and one exact
order/reference. `/store/info`, `/orders/{id}` and `/transactions?order_id={id}`
each returned 200; both returned transaction rows identified that same order.
General transaction-list probes timed out and are not permission evidence.
The default global pause therefore blocks an existing, proven per-order read.
Two rows do not establish capture eligibility or two missing financial entries.

The proposed transport change remains disabled without the backend-only
`MEZAN_SALLA_ORDER_TRANSACTIONS_READ_GRANT` setting. An operator sets its
`v1:<binding-fingerprint>:<new-proof-epoch>` value only after a real successful
current-binding order read. The fingerprint binds the active owner, exact
merchant binding and complete declared scope set; the epoch is a non-secret
configuration version, not an OAuth credential. Never put a real value, owner,
merchant, token or source record in GitHub.

The policy allows only canonical `/transactions` GETs with one positive native
order ID and bounded page/per-page parameters. The owner must remain active,
the integration unique and connected, the merchant key exact and
`transactions.read` declared. Configuration, owner and binding are rechecked
after OAuth and after HTTP; revoked reads discard their results.

A real permission denial closes that exact epoch in the existing integration
document. The metadata update uses an exact binding/credential/previous-marker
comparison, never upserts, and never touches a financial or receipt collection.
Later replicas stop before OAuth/HTTP. Token rotation alone does not clear a
persisted denial; a newly verified operator epoch is required.

Unconfigured reads, general lists and all shipment collection reads retain the
original pause. Other endpoint and refresh behavior stays in the original
transport. The further principal/commission repair below changes the existing
canonical first-capture route only. Existing date fallback, capture selection,
OAuth scopes and deployment guards remain unchanged. No Live financial replay
or write has been performed.

Initial policy-only tests: 20 passed. Policy, actual mocked-HTTP transport,
revocation/epoch checks and the unchanged default-pause suite: 39 passed with
the repository-pinned respx dependency installed in a private test directory.
The local disposable Mongo replica-set run, policy/transport/default-pause,
token strategy/resilience and unchanged prospective-capture source/plan tests
passed: 70 tests and 32 subtests. The three real-Mongo tests cover durable
denial/CAS/replica behavior and preservation of financial source collections.
The disposable loopback server was shut down after the run, retaining its logs.
The first CI run passed 620 tests and 53 subtests but three new Mongo fixtures
failed setup because their database names exceeded MongoDB's 63-byte limit.
The fixture now uses a shorter unique name and always cleans up after setup;
the complete local run above includes that correction. Fresh exact-head CI
is required before review/merge; the old CI failure is not counted as a pass.
No Live grant setting, financial posting or activation has been performed.
The separate diagnostic release completed its visible green deployment and
official three-round verification; its owned lease is closed. A fresh guard
status remains required before any next shared workspace change or rehearsal.

## Demonstrated advertising reader incompatibility

The actual new owner-bound worker cycle recorded read_source/access_rejected
through the native integration snapshot into the restricted collection adapter.
An installed Snapchat selection snapshot called count_documents, which the
monitor correctly refuses. The regression reproduced that PermissionError.
The reader now uses the adapter's existing pure match/count aggregation with
the identical owner/provider/connected/selected predicate and a read deadline.
The monitor adapter and every financial/write boundary remain unchanged.

Three in-memory Mongo collaboration cases now pass for zero, two and 55 selected
accounts, including the complete saved Ads Manager comparison, foreign-owner
exclusion, protected source-byte preservation and revoked-owner rejection.
The count remains exact beyond the public snapshot's 50-account page. The same
three cases also passed against the explicitly named disposable real replica
set, including protected source BSON-byte preservation. The combined local
run passed 100 tests and 32 subtests, with six actual real-Mongo cases across
Salla and the installed Snapchat/Ads Manager reader. Fresh exact-head CI is
still required. No provider HTTP,
advertising mutation or automatic accounting repair is introduced.

## Principal is independent of commission

The existing direct first-capture reducer and prospective planner still held
an independently proved capture when commission configuration was absent or
changed. A regression reproduced provider_fee_policy_missing; the planner's
missing/empty/changed/duplicate/malformed/cached-missing cases also failed.
The writer is enabled in Live, but an owner-filtered native inbox search found
no current prospective hold containing fee; this is a demonstrated software
contract defect, not a claim that current held orders are all fee-only.

The existing reducer now uses the same proved-gross representation as full
reconciliation when a fee estimate is unavailable: the native capture fact,
confirmed provider claim, fee_estimate_complete=false and a separate existing
provider_fee_estimate_unavailable review. It does not create a net forecast,
zero commission, bank movement or GL entry. Current exact fee authority still
permits the unchanged known-fee forecast; stale or ambiguous authority defers
that forecast while principal remains eligible. An exact fee document is fenced
only when its forecast is actually used. Owner/source/claim/native-history,
atomic owner CAS, duplicate-reference, opening/payout and refund gates remain.

The pure regression now posts missing-fee principal once. Actual full canonical
reconciliation agrees for Salla, Tamara and Tabby with absent/ambiguous policies
(six synthetic domain cases; this is not Live UAT). Broader unit and real-Mongo
atomic commit/rollback verification of this further increment is still pending.
The earlier 100+90 test and original-data acceptance receipts apply to the
unchanged reader source5c4, not this later financial increment. The final source
must complete fresh verification before review, merge, candidate or publishing.
