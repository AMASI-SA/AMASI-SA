# Scoped environment-shape observation for stopped #267

The owner executed the reviewed preflight observer and returned 38 successful
checks followed by `rails_environment` failing with
`HostRejected: environment_duplicate_or_invalid`. Authenticated frames are
`meta267_host.py:environment_map:49` and `meta267_host.py:need:38`.

The exact original parser rejects either a key outside the ASCII identifier
grammar or an already-seen key. Identical and conflicting duplicate values use
the same error. The observed code does not distinguish these cases or establish
that later entries or the Sidekiq environment passed. The original stack's
env-file guard passed; its environment-list profile comparison retains repeated
values, while the new Meta parser rejects any repeat. No specific live cause
beyond this first rejecting boundary is claimed yet.

## Next bounded observation

A small companion owner file will authenticate the already downloaded
`Diagnose-AMASI-267-Preflight.py` (145724 bytes; SHA256
`a010bb9657f1e2c230214d303f4291d147f0f53cc32e0bfc9e38d187415151c8`).
It reuses its immutable-record admission and bounded stdin SSH transport, never
its `main`, `collect`, or original preflight. A new host function reuses the
pinned read-only command guard and authenticates the original program, prepared
profile and unchanged recovery frontier.

Under existing shared locks, inspect both old app containers, both pinned image
environment arrays and the pinned active env-file parser. Return only bounded
counts, fixed rejection categories, fixed public labels if needed and private
comparison booleans. Never emit environment values, value hashes, arbitrary
names, raw inspect output, private file contents or exception messages. Recheck
container identities/full profiles and the frontier after observation. A valid
report means collection succeeded, not that the environment is accepted or the
release may activate.

## Preserved boundaries

- Do not remove the parser guard, collapse duplicates with last-wins semantics,
  edit active environment files, recreate containers or run Rails/Redis.
- Keep original ZIP, controller/module pins, stopped recovery and continuation
  records, completed retention/archive and prior backup/export unchanged.
- A later correction must be separately reviewed and pinned. It must preserve
  full-profile comparison, including repeated-entry multiplicity where relevant,
  and uniquely defined managed Meta settings.
- The newer Mezan backend attestation gate remains separate. Successor #274 has
  now been reported merged/accepted in the peer handoff; it is not substituted
  into #267's existing profile or receipts by this diagnostic work.

The companion is now implemented, reviewed and deterministically built. The
new 27 focused tests pass. See `ENVIRONMENT-DIAGNOSTIC-TESTS.json` and the final
status/build manifest for exact pins. Its actual Windows/OVH execution remains
pending; no correction or activation has been performed by this work.
