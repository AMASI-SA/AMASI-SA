# Active commitment audit coverage follow-up

The default integrity reader previously selected recent, nonterminal or pending
intake orders before loading their holds. An older delivered, completed or
cancelled order with an active hold could therefore disappear from the audit.
The separate private owner evidence review found three such candidate identities;
that historical evidence does not establish that their holds are still active.

The follow-up expands selection from owner-scoped product reservations with
`status=active` and component units with `state=reserved`, inside the reader's
existing read-only Mongo snapshot. Issued or released history alone does not
expand this scope. References are deduplicated and must resolve to exactly one
order belonging to that owner. Missing/invalid/orphan references, more than
10,000 combined source rows, or more than 4 MiB of projected reference evidence
return `503 inventory_integrity_active_commitments_incomplete`. The existing
20-second deadline remains. An exact existing-order inspection does not depend
on the global commitment scan.

Pages retain descending date/order-number order. Missing/null dates are included
after string dates and remain reachable through the cursor; empty strings stay
distinct from null. Each page is one consistent snapshot, not a durable shared
snapshot across requests. A fresh audit must be taken before approving a
correction. The response remains projected, bounded read evidence and does not
certify full raw historical movement coverage.

Changed behavior is confined to `backend/inventory_integrity_read.py` and its
unit/real-Mongo regression tests. The fixed13 reader, frozen wire, service
authorization, writers, flags, release guard, shipping and financial ownership
are unchanged.

## Verification checkpoint before hosted acceptance

- Baseline: `8956b04bf00261aaa1ae2ac7eaf05db64a020b9f`; its prior successful CI
  remains evidence for that baseline only.
- Regression-first execution by the implementation agent exposed 12 failing
  new unit cases and one passing owner/inactive exclusion case before the fix.
- Fresh root execution: `python -m pytest --noconftest -q --tb=short
  backend/tests/test_inventory_integrity_read.py`, exit 0: **27 passed**.
- `git diff --check`, exit 0.
- An independent read-only review found no material defect in the three-file
  code/test delta and independently ran the 27 unit cases successfully. Its
  18 real-Mongo cases skipped locally, so those are not acceptance evidence.
  The reviewed reader SHA256 is
  `3d28a0ba8d2cd424a2931b9eb2658c7dc1434b090cfb44a9b4cd843940791cc8`.
- The real-Mongo file collects 18 cases, including 10 new cases, but has not
  run locally because the disposable Mongo service is unavailable. Hosted
  Linux/Python 3.12/Mongo 7.0.16 acceptance is required for the new committed
  head; collection and mocked unit checks do not prove snapshot semantics.

No production query, stock correction, flag change, release preparation,
deployment, provider write or ERP posting is part of this follow-up.

The exact committed source/tree, independent review and hosted checks must be
recorded in the next #2703 checkpoint. Preserve the baseline and all private
evidence; do not infer a new release identity from a source commit.
