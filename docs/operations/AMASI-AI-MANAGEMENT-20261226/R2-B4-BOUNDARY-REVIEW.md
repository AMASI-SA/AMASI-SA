# R2 source/inheritance boundary review

**PASS within the read-only source/inheritance scope.** Fresh GitHub ref metadata resolves R2 to `4ac6a873ccb9e6be6fbc0bc4db839cf716c120f6` (tree `a5cd30da73624038e17b64d6569fe63dc009fe1e`), and its worktree is clean. No source-boundary defect was found. This remains WIP and is not a release candidate.

## Immutable lineage and source boundary

The tested merge `c232ad9541017c77d39de5808678971488445f28` (tree `df68e92431900dc9848753ac448b0c68819d4ee9`) has exactly two parents: original R2 `54765fe5631dd41146583aa19e267e84eb55ebd1` and reviewed R1 B4 `6c6613330906ceeaf68631d02439695115f66d60`. The current commit's only parent is the tested merge. Both original R2 and B4 remain ancestors.

Diff against B4 is exactly **10 paths: seven code/test/CI paths below and three documentation paths** (README, STATUS, R2-B4-INTEGRATION-RESULT). All seven have identical mode, Git blob, byte count and SHA256 at original54765, testedc232 and current4ac. All other 7661 tracked paths are mode/blob-equal to B4, including all Frontend source, financial reducers/exports, security, authority/collector and release-control files. `SOURCE-MATRIX.json` retains every comparison and the protected exact path list.

| Exact R2 path | Common Git blob | Bytes | Common Git bytes SHA256 |
| --- | --- | --- | --- |
| .github/workflows/amasi-ai-management.yml | `5de3a5631b457370a161677f8853c4d27482d421` | 7086 | `0bb5a09918154cb56d89afdf00e73006448af2b5660bd98b7e38af406ff4ee71` |
| backend/mezan_ai_ads_exposure_evidence.py | `c057f570031b4085b85a283ef134cb79b17b3050` | 11803 | `df2eb8ac9a7ff70066abeea1e1878dd39e51cc4cd1157a23daba448937cc5520` |
| backend/mezan_ai_team_runtime.py | `4477e29ac47b87b18cdb41deb84f93fc4e2fc649` | 29811 | `523be1f065830b0d47b5aa37e71949a60c8778572afe17ac25053ad58add4ab7` |
| backend/tests/test_amasi_ai_scope_profile.py | `1db28358520923d31b2923064a95ab45e1ac09b2` | 12811 | `9ac5711f2b2d0e1485f02d980caa93ded304e36643d728028d749ba51661a245` |
| backend/tests/test_mezan_ai_ads_exposure_evidence.py | `ce18fbb68b419a83b79a8527f3c0ae1de7d8c9f4` | 14238 | `1ba06955283bbbaeffd24ad392e99b30454e395a8122172598df0b58f6e82898` |
| backend/tests/test_mezan_ai_team_runtime.py | `ae5cceeedb6ae5b8592fb8e17cdf5104e879cf5f` | 44643 | `349822174dddf541870158c46a8c575b1a4e0f1291883f984b280d27000adbb3` |
| scripts/amasi_ai_scope_profile.py | `dec60492b9b7bcf32959d88396be92f91a160eba` | 9990 | `e322a81a0ae984fb6ddb2b9c1b03fa66de6e7ab65332e923daaf33f837145da4` |

Only STATUS and the new integration-result document changed after the tested merge; no code or tests changed after the 200-case execution. The workflow delta adds only the diagnostic source trigger and the new focused test to the original native test command. The scope profile uses the exact R2 branch literal and adds the exact two diagnostic paths; inherited native financial/security/source scopes remain unchanged.

## Existing evidence, independently read rather than rerun

Parsed the original lead-produced XML: **200 testcases, 0 failure/error/skip**, and original log **200 passed, 3 warnings in56.35s**. External result SHA256 `f032e1a406cbcdea63796fed9a7911fbe60b5c5a498f8b664581dd6deec3cc86`; XML SHA256 `7f8e721f3dc2a8901c0fa1fa610614db545c34a5a7a440825e00339e63c43fa9`. The external result has940bytes/25CRLF; its tracked Git form has915bytes/LF and SHA256 `2385eab1c09d58bc70fda53490aa1322d2fcfa5871bf8a879c3cc3810dbc2d05`. Only CRLF→LF differs: parsed JSON and normalized bytes are identical, binding the same testedc232/head/XML/log. Both hashes are retained explicitly. All six referenced test files and every code path are unchanged in current4ac. No tests were run during this review.

## Authority and release boundaries

The Google exposure diagnostic is referenced only by its test and exact CI/scope inventory; it is not imported into the collector or gateway. Positive output explicitly retains `non_atomic=True`, `externally_mutable=True`, `all_account_completeness_proven=False`, `authority_eligible=False` and `global_budget_evidence_complete=False`. The original collector, authority overlay, MCP gateway/security and native financial/export contracts are identical to B4. No worker, ads authority, paid service, activation or financial writer was added by this reconciliation.

The inherited `release/release-intent-v5.json` is mode/blob/bytes-equal to B4 and has SHA256 `28a9ad2b48e05c99f752ffe94b140eabc2b1f63972594055c3f99312ca1b0682`. It still identifies A4/9feab1 and RG5-dbcc, **not these R2 changes**. That inheritance is correct for an explicitly marked WIP; it does not qualify R2 for deployment. Acceptance requires reconciling the actual final R1 production merge M before a new R2 freeze/source/intent/build/CI contract.

## Evidence preservation

All 7 original files directly under the R2 evidence directory are unchanged, and all 73 entries in the frozen B4 evidence manifest still match. This independent review writes only this `r2-boundary-review` subdirectory. No Git/source/test/CI mutation, rerun, app, lease, publication, paid or live provider/financial action occurred.
