# B4 Security and Readiness — frozen read-only evidence

Both assigned new workflow runs completed **SUCCESS** on B4 `6c6613330906ceeaf68631d02439695115f66d60`: **8 jobs succeeded, 1 original conditional job skipped, 0 failures or cancellations**. Actual checkout in all eight executed job logs is B4, not a synthetic PR merge. Both Host20.20.2 and Host24.19.0 clean-clone adapter rehearsals executed every step successfully.

## Immutable identity

- B4 tree: `9bd517afbe85e42d360f3e9ed4b661376db754f9`; direct parent/source A4: `9feab1e9f053b0c03422b56beba5b3fede7adcf1`.
- Original base J: `14ff3e48641983090b51736b68c5cfc74ced8454`. A4→B4 changes only `release/release-intent-v5.json`.
- Reviewed intent bytes SHA256: `28a9ad2b48e05c99f752ffe94b140eabc2b1f63972594055c3f99312ca1b0682`.
- Runtime target: `rg5-dbcc5c2a3a34966c9eb5f33c4b2836e5b688acb6cf89d746b8b6a1497957f332`.
- Frontend tree: `3eabc930df784ec8efba00c6ea698e9f13792a27415242c8b007e894736a2909`.
- Readiness: https://github.com/AMASI-SA/AMASI-SA/actions/runs/52008841270
- Security: https://github.com/AMASI-SA/AMASI-SA/actions/runs/52008841284

## New-run checks and counts

Readiness completed six successful jobs: frontend build, backend preflight (157 tests), Host20/24 engine and dispatcher contracts (10 tests each), and both actual clean-clone adapter jobs. Governed frontend contracts passed 57 tests. The frontend was built twice with 7,886 modules per pass and its retained artifact/reproducibility proof was verified against the reviewed intent.

Backend Security: strict audit of 136 packages and `pip check` passed. The original native Pillow verifier proves ImageMath `8280c6db8c5847168630f2f1ca0ed1745ba9cbda3d110502d6b4918651e84942` and resolves GHSA-rr9w-vmjp-9cg9 by the verified backport; no audit ignore/exception was added. Image/PDF compatibility: 88 passed and the one original workflow-selected test deselected (`test_success_cache_survives_fresh_database_client`). Other original groups: 26 bootstrap tests, 83 security tests, 216 inherited boundary tests plus 29 subtests, and 57 logging tests. The Security workflow is byte-identical to base14ff.

Frontend Security: 210 patched-runtime contracts, 764 original released-braces checks, and **515 suites / 6,001 tests** passed. Production audit covered 406 dependencies with **zero vulnerabilities at every severity and `Audit exceptions: NONE`**. Frozen-lock installation and the production build/security-manifest step succeeded.

## Actual Host20/24 package rehearsal

Both new B4 jobs created clean source clones, proved generated inputs absent, ran the outer frozen install, removed Git metadata at the package adapter boundary, and invoked the original adapter. Native Linux assertions verified reviewed B classification, original bootstrap identity, backend/runtime/control manifests and critical hashes, two-build reproducibility, a clean tracked worktree, isolated backend health without sibling frontend, and isolated frontend runtime assets. Both actual host versions used Yarn1.22.22; governed builds used Node22.23.2 / Yarn1.22.22 / Vite8.2.6.

Original runtime probes checked exact `/build-meta.json` JSON, the query/Accept and production/preview Host cases, immutable asset caching, and deep-route SPA handling. The package proofs and four selected generated metadata files are byte-identical across hosts. TAR archive hashes differ and are retained independently; they are not claimed identical. Both runtime identities and build/proof native summaries match intent28a9, A4/base14ff, the target RG5 and frontend tree above.

## Skips and artifacts

The single job skip is **Emergent manual redeploy required** (job160808783595): original `if: github.event_name == 'push'`, while this event is `pull_request`. Two frontend *steps* also skip by original reviewed-B condition: freeze and upload a new candidate intent. Neither clean-clone job nor any of its steps was skipped. No new candidate B was created.

All four archives below are from **new Readiness run52008841270**, not earlier A/B runs. Every archive SHA equals its GitHub API digest and byte size. `B4-artifact-verification.json` retains internal TAR SHA256, metadata hashes, source/target assertions and package proofs.

| Artifact ID | Artifact name | ZIP SHA256 = API digest |
| --- | --- | --- |
| 17935377822 | release-v5-clean-clone-evidence-host-20.20.2 | `4595070f7018ad2f0f1691177a38919b86723bcede74fd974adc7289bff57377` |
| 17935253204 | release-v5-generated-outputs-host-24.19.0 | `8bb79c8e8ab8ea70eab66a4e70b6092459dbe20233962d1175653749bf3c5b83` |
| 17935198323 | release-v5-clean-clone-evidence-host-24.19.0 | `be43108a678f8c0695cd7619849dfd68335da892b2fb932ed5f50c4107522c15` |
| 17934694610 | release-v5-generated-outputs-host-20.20.2 | `92c6a8a8eee4875375fb5c359e6ec30c318c3a2bc465e34720e8bf5252d32ec2` |

Neither assigned workflow publishes test XML (Security artifacts=0, Readiness artifacts=4 above). Original logs and exact API job/step metadata are retained; no XML or additional test execution was fabricated.

## Boundary

Evidence resides outside all 422 registered worktrees and `git rev-parse --show-toplevel` there correctly fails as not a repository. `SUMMARY.json` has full job IDs, timings, counts, hashes and artifact proofs; `SHA256.json` covers the evidence files. This review covers these two CI runs only. It does not establish production deployment or live financial acceptance. No source/Git/workflow mutation, rerun, cancellation, app/lease/publication action or live finance/provider action occurred.
