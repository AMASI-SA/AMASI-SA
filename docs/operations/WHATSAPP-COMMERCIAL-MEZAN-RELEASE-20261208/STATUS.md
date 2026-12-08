# Mezan WhatsApp commercial release — 2026-12-08

Task: WHATSAPP-COMMERCIAL-MEZAN-RELEASE-20261208.
User authorization: continue, merge, and publish Mezan. Root owns serial integration and publication.

## Exact source and scope
- Repository: AMASI-SA/AMASI-SA.
- Production-target PR: #2334.
- Release branch: release/whatsapp-commercial-mezan-20261208.
- Final source A: 5c967cdda826c4a95d7f25d86a99d2a8b847e230.
- Source tree: 9306a5ee679a2e4b7bde4aa6ce860bb6472644af.
- Reviewed production base J: c6df3f9955e47d5800801062ed4ae320f1ffb713.
- Includes #2331 commercial/native coupon changes with audited dependency correction and #2333 manual staff linkage helper.
- Existing feature configuration remains in force. Manual staff helper adds no runtime route, launcher, automatic index installation, or activation.
- Separate CSA architecture work and production provider/accounting data remain outside this release.

## Verified checkpoint
- Clean local checkout at exact A; production J is an ancestor; J..A history has no intent-file change.
- Combined diff: 61 files, 4401 additions, 110 deletions.
- Prior #2331: 23 successful workflows. Frontend security run 48064529034/job147470949230 reported 500 suites, 5792 tests, zero production-dependency vulnerabilities.
- Prior #2333: three successful focused workflows; these do not replace the complete gates now running on #2334.
- 2026-12-08 fresh shared /app command: python scripts/production_release_guard.py status, result active:false.
- Historical #2328 pending-publication record does not establish current live identity; fresh health identity check remains due.
- No new lease, merge, or publication through this task. Production changed: no.

## Current stage and next safe action
PR #2334 is ready for review and runs the full production-target CI on A. Obtain its successful release-v5-reviewed-intent-candidate artifact, verify exact A/J/manifests, and commit only release/release-intent-v5.json as B. No source change after B. Require complete exact-B gates and both host Node20/24 adapter rehearsals. Then normal merge preserving A/B and tree equivalence, fresh /app guard/status, preserve unrelated files, actual configured adapter, owned prepare/prepublish, one publication, newer Deployment Succeeded, official three-probe verification and inactive lease.

This evidence branch is documentation only and is not a deployment candidate. Later release evidence must stay off the frozen deployable branch.
