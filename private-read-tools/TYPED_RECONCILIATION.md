# Private typed weekly comparison

This is generic offline comparison tooling, not a production credential route. It accepts an already captured, independently validated typed snapshot and a coordinator-owned empty private Mongo database through a Unix socket. It never accepts a production URI, starts a daemon, connects to Production, or changes the release source.

The automatic review rejection recorded in READONLY_COMPARISON_CHECKPOINT.json remains in force. Do not collect a Mongo secret through browser sign-in, terminal/environment extraction, or an indirect substitute to bypass it. Actual financial acceptance is still absent.

## Frozen components and verification

Exact file hashes and root's84 passing synthetic tests/59 subtests are in TYPED_WEEK_COMPARISON_CHECKPOINT.json. Both authors and independent reviewers approved the components. These tests do not prove actual Mongo execution or merchant financial results.

## Execution once an authorized complete input exists

```sh
python3 -B reconcile_typed_week.py /private/typed_snapshot.json \
  --checkout /tmp/exact-candidate \
  --expected-source <final-A-sha> \
  --expected-file-sha256 <capture-receipt-sha256> \
  --expected-worker-sha256 7c25fb8d6ea1ab4a4945f8f69457dd915bb989cb55b429f03b0b6eac49f182ec \
  --expected-replay-sha256 ff1381675e0c767b7f1b1931edf4a7c69b0b85725cc7d945ff5e0f81f9a19394 \
  --mongo-socket /private/replay.sock \
  --mongo-database private_replay_<32-lowercase-hex> \
  --expected-mongo-version <actual-version> \
  --output-dir /private/report
```

The coordinator verifies the owned socket/no-TCP instance and manages its lifecycle. Input is an owned0600 file; report directory is owned0700 outside the source checkout. The program writes weekly_reconciliation.json once at0600. Stdout contains only provenance/status/counts/report digest; exact aggregates stay private. Exit0 requires all financial comparisons and runtime gates. Unsupported inputs, incomplete reads, unreviewed query limits, changing cutoff decisions, mismatches or blocked writes produce exit2. Correctly proved business-unknown amounts may match null without inventing zero.

The private report always retains production_equivalence_verified=false. Its bounded acceptance concerns the captured week and does not prove Production storage plans, live UI or post-deployment runtime. This typed entry point cannot relabel manual UI pages atomic. A different complete non-atomic UI export could support a separately reviewed bounded comparison with its true capture interval and dependency-version checks; that route is not implemented by this entry point.

Never commit real snapshots, merchant/customer identifiers, statements, connection values or actual amounts. Never merge or deploy this evidence branch.
