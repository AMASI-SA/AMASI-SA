# Qoyod wire-precision rounding repair — source WIP

## Change contract

Repository AMASI-SA/AMASI-SA; branch codex/qoyod-wire-precision-20261230.
Base J is origin Production84ca1ddebde82cb04aa2b4f11d9303d18f052953 (#2668).
This source is not assumed to be deployed. Do not change /app or use another
actor's lease. This WIP has no publication authorization or release intent.

Goal: prefer a rounding representation that survives the existing two-decimal
outgoing monetary format when one is available inside the current search.
Preserve the0.01 gate, fixed15% policy, quantities, original source amounts,
product-line count and gift/shipping/COD lines. Add no synthetic charge/product.

The gap is independently reproduced with synthetic values: quantity5/unit1,
source gross5.77 plus quantity1/unit1/source gross1.15 gives total6.92.
LRM selects unit1.003/discount0 and claims6.92; the original outgoing preflight
normalizes to1.00 and correctly refuses6.90/difference-0.02. An existing-search
alternative unit1.01/discount0.03 is representable and gives6.92.

Scope: rounding_lrm_exact.py and focused synthetic builder/preflight/JSON
regressions, plus this operational record. No release guard, tolerance,
credential, accounting-source policy, stock/shipping code or live data edits.
Salla full-resync failures are a separate read-only investigation, not part of
this monetary patch. Their cause must not be guessed or their fences bypassed.

## Evidence and next step

Baseline reproduced on unchanged runtime source at J84ca1dd. Command from
backend using the task venv: python -B -m pytest
tests/test_qoyod_lrm_wire_precision.py -q. Exit1, exactly1 failed, at the original
outgoing preflight with qoyod_preflight_total_mismatch. The builder's theoretical
6.92 is not sendable after normalization. This is an intentionally RED source
WIP, not an environment failure and not ready to merge or publish.

The new regression uses the real builder and preflight, then independent
Decimal document arithmetic on emitted JSON. Run it on unchanged runtime source
to prove the intended failure, make the smallest coherent correction, and run
the focused and neighboring suites. Source/tests only: no provider or production
writes. Keep WIP remotely recoverable; create a Draft PR after reviewable work.

The already-approved #2667 release and original verify3 are complete. That
separate operation produced9 confirmed new manual invoice/payment pairs with
matching succeeded locks. One later normal Salla retry stopped at refresh and
is held without replay. There are no active financial jobs from this task.
Private financial/customer identifiers remain outside GitHub in the task ledger.

No intent freeze, native rehearsal, new lease, merge or publish has occurred for
this repair. Before any future /app operation, obtain original guard status
inactive and honor the current publisher's window. A new exact candidate needs
its own separately authorized publication and original three-probe verification.
