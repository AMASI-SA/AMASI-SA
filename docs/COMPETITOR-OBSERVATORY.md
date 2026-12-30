# Competitor observatory — phases 1 and 2

Tracking: #2673. Development branch: `codex/competitor-observatory-2673`.
Base: `84ca1ddebde82cb04aa2b4f11d9303d18f052953`.

## Change contract

An Arabic, responsive workspace provides source previews, source management,
public catalogue observation, image cards, list-specific rank comparisons,
history, internal alerts, favorites, candidates, and Arabic report exports.
Only complete, verified observations may be comparison baselines. First
observation means a baseline, rank movement is not sales volume, and absence
from a list does not establish stock availability or market launch date.

All data belongs to `competitor_observatory_*` collections, scoped by the
authenticated account. No operational, accounting, inventory, order,
advertising, messaging, or existing monitor writers are called. Collection runs
in a separate, explicitly configured worker; importing web routes cannot start
browser automation or schedules.

Real store identities, URLs, selectors, schedules, downloaded observations,
screenshots, and private acceptance evidence belong in an external configuration
directory. Public fixtures and CI use synthetic catalogues only. Configuration
is selected with `COMPETITOR_OBSERVATORY_CONFIG`; no real sources ship in code.

## Delivery sequence

1. Establish the independent branch and draft review surface.
2. Implement bounded collectors and safe destination validation with synthetic
   tests, and validate real source behavior privately.
3. Implement isolated persistence, durable round claims, complete-snapshot
   qualification, list-specific comparisons, history, and archive compatibility.
4. Connect authenticated routes, exports, the separate worker and responsive UI.
5. Run integrated permission, isolation, collector, comparison, scheduling,
   export, and frontend checks; record fresh evidence in the issue and draft PR.

## Acceptance evidence

The test matrix includes slow loading of more than 450 cards, failed batches,
duplicates, incorrect sorting, a product appearing in two lists, URL changes,
rank 863 to 64 producing +799, interrupted/repeated rounds, cross-account
denial, first-baseline behavior, missing observations, and mobile use.
Comparisons select a complete previous snapshot of the same list and sort,
with explicit yesterday-slot and selected-time alternatives and visible gaps.

Deployment and merge require the supervising review and coordination requested
by the owner. This change does not alter production or the existing monitor.

## Runtime and review notes

Implementation and verification instructions are added here as the integrated
interfaces settle. The draft PR remains the review checkpoint for both phases.
