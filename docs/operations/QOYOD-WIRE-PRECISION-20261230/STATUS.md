# Qoyod wire-precision rounding repair — local verification complete, CI pending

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

## Verification checkpoint

Baseline reproduced on unchanged runtime source at J84ca1dd. Command from
backend using the task venv: python -B -m pytest
tests/test_qoyod_lrm_wire_precision.py -q. Exit1, exactly1 failed, at the original
outgoing preflight with qoyod_preflight_total_mismatch. The builder's theoretical
6.92 is not sendable after normalization. This is an intentionally RED source
WIP, not an environment failure.

The correction ranks each existing candidate first by the absolute gross-cent
drift after the existing outgoing two-decimal normalization. When that gross
survives unchanged, the legacy mill-cost ordering is retained. Mill fallback is
preserved when no stable candidate exists. The original document preflight
still independently calculates and enforces the inclusive0.01 tolerance.

Fresh local focused and neighboring run:29 passed, exit0. The suites are the new
wire-precision regression, item-mill fallback, final outgoing payload/mocked
sender, existing LRM, document rounding alignment and COD preflight. The new11
checks cover positive/negative residuals, independent Decimal document arithmetic
on JSON, source immutability, unchanged gift/shipping lines and the final0.01
boundary. No provider requests or live writes occur in these tests. A narrow
Python3.11 CI workflow runs the same suites with a disposable process-only key
and an invalid provider URL. The first run on b45a5939f2a68af43a92b564d9f6ba2dd877b924
reported28 passed/1 failed because its newly added literal test key had the
wrong decoded length, before the mocked sender ran (job163398382506). Replaced
that fixture setup with the same Fernet.generate_key used by the passing local
run; runtime and tests remain unchanged. Exact new-head CI remains pending.

Independent read-only diff review found no blocker. It confirmed that per-line
wire ranking is a heuristic, while the original document preflight remains the
final authority. Its separate240 synthetic document differential found no new
failure in that limited sample; it is not an exhaustive proof or extra live sends.

Private offline numeric replay of all five currently held amount-error shapes
also passes the original outgoing preflight:2 exact and3 at-0.01 within the
existing contract. These are recorded-source diagnostic shapes, not proof of
live provider state or permission to replay held jobs. No customer/order details
or monetary records from that replay are committed to GitHub.

Two extra historical order-fixture assertions were already failing on unchanged
runtime source: they assume obsolete intermediate distribution totals. They are
not edited or counted as green. One initial sender check also required the
normal isolated test key/API-base setup; it passes after that setup. An initial
collection command lacked backend/tests on the import path; the documented
focused rerun includes that path. Preserve these distinctions rather than
claiming the entire historical test directory passes.

The new regression uses the real builder and preflight, then independent
Decimal document arithmetic on emitted JSON. Run it on unchanged runtime source
to prove the intended failure, make the smallest coherent correction, and run
the focused and neighboring suites. Source/tests only: no provider or production
writes. Next: independent diff review, remotely preserve this checkpoint, open a
Draft PR and inspect the exact-head CI. Do not merge or prepare a lease here.

The already-approved #2667 release and original verify3 are complete. That
separate operation produced9 confirmed new manual invoice/payment pairs with
matching succeeded locks. One later normal Salla retry stopped at refresh and
is held without replay. There are no active financial jobs from this task.
Private financial/customer identifiers remain outside GitHub in the task ledger.

No intent freeze, native rehearsal, new lease, merge or publish has occurred for
this repair. Before any future /app operation, obtain original guard status
inactive and honor the current publisher's window. A new exact candidate needs
its own separately authorized publication and original three-probe verification.
