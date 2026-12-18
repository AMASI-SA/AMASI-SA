# WIP — current-binding Salla order transaction reads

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
transport. No financial writer, commission/principal policy, date fallback,
capture selection, financial retry, OAuth scope or deployment guard is changed.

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
Do not merge this source while the diagnostic deployment lease is active.
