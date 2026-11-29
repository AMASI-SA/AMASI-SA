# WhatsApp sender readiness follow-up

The combined PR2216 release includes the earlier metadata audit. The newer platform success was observed at19:34UTC. Its release owner subsequently reported official verify exit0, three consecutive rounds and an inactive lease at20:02:07UTC. Do not repeat that publication or verifier. The exact deployment/source/runtime identities are in STATUS.json and the owned paired checkpoint.

## Observable gap

Production View Logs exposes its latest100 records and the startup audit result was outside that observed window. No index readiness or absence is inferred from an unavailable log. This follow-up retains a fixed, non-sensitive readiness projection under the existing /health and /api/health responses. Health does not query the DB, schedule a task, alter readiness, or replace release identity. The actual route factory return is retained separately to prove a later controlled activation.

## Explicit, finite preflight

AMASI_WHATSAPP_SENDER_INDEX_AUDIT_ENABLED=1 preserves the original bounded metadata audit. All three order lookup modes must remain exactly0. The audit is once per process and diagnostic only. Default OFF and metadata-only behavior remain available.

AMASI_WHATSAPP_SENDER_DB_PREFLIGHT_ENABLED=1 additionally checks a unique connected salla_integrations metadata record for the independently observed Amasi merchant1673234356. It selects only user_id/store_id/store_domain/status and requires the configured stage owner to match both that record and the configured browser owner. No token, user profile, customer or order document is returned.

AMASI_WHATSAPP_SENDER_INDEX_SETUP_ENABLED=1 separately permits only the three already approved missing definitions: wa_sender_mobile_recent_v1, wa_sender_salla_mobile_recent_v1 and wa_sender_salla_phone_recent_v1. Their exact user/phone/date/order keys, Salla partial filter, non-unique/non-TTL/non-sparse/non-hidden options and simple collation remain fixed. An equivalent existing definition is reused. A conflicting approved name blocks the check. No drop, alteration, rename, arbitrary index definition or document write is supported. Creation has a15000ms server limit and an18-second client deadline, followed by a fresh metadata read. An interrupted build is not success; inspect metadata before deciding the next operation.

Only after tenant/index proof, a synthetic eight-value, three-path15-day queryPlanner must show all three approved index key patterns without COLLSCAN or blocking SORT. Its values are impossible phone strings and negative integers, never real or plausible mobiles. Only a passing plan allows executionStats with maxTimeMS1500, limit4 and a3-second client deadline. Fixed cost ceilings reject excessive work. The entire optional preflight is bounded by35seconds, with no retry/scheduler. Lookup modes are rechecked before writes and execution. No probe result document, raw plan, predicate, customer value, connection string or exception text is logged or returned.

The public snapshot uses a fixed vocabulary, small bounded counts and the four bounded execution cost counters only. The three lookup modes and actual mounted-route boolean allow activation proof without exposing protected configuration. All diagnostics remain OFF by default and never activate a feature.

## Verification and release boundary

Twenty focused local lifecycle, privacy, tenant, write-boundary, planner/cost, concurrent flag and actual health-handler cases pass. The initial new test failed because the optional preflight result was absent, demonstrating the gap. Isolated real MongoDB7.0.14 CI is mandatory for actual createIndexes/explain options and query-plan behavior; it has not yet run at this checkpoint. Its fixture accepts only a credential-free loopback URI and creates/removes its own random synthetic database. The existing signed-order boundary suite remains required.

This is a WIP source checkpoint above e144d6d7276bb90c57024a0b6d12b6b92e1f8f6f, not a deployment or a reviewed A/B pair. After exact-head CI, freeze a fresh protocol-v5 source A / intent-only B, inspect complete evidence, rehearse the actual adapter, and use status/prepare/prepublish/newer platform success/verify3. Preserve all previous frozen pairs and unrelated Emergent files.

Final activation is Mezan legacy OFF, attested ON, sender ON. Accepted CSA source remains4cb406780cdc5b73b30d3f9de38d47550795096e: all55 receipt-bound worker/template files, original updater/archive and offline Arabic/English OCR were verified. Stored HMAC parity is matching; enabled-runtime credential projection remains pending. Never reapply an older executable, replay an uncertain job or send a synthetic customer message. Owner handset UAT is last and requires no OTP, identity document or extra routine customer question.

Issue #1006 is the continuation ledger. Its comment cap requires the existing [owned paired checkpoint](https://github.com/AMASI-SA/AMASI-SA/pull/2199#issuecomment-7246177725) fallback. Protected scratch remains outside source; a previous Windows cleanup automatic-review rejection is unresolved and must not be bypassed.


## Indexed-query regression diagnosis

Linux real Mongo7.0.14 rejected the original factored AND/OR filter with a blocking SORT over OR/three IXSCAN branches. A controlled local Mongo reproduction demonstrated the cause: placing the identical tenant/date/source restrictions inside every OR branch allows SUBPLAN/SORT_MERGE over24 bounded index intervals. The live reader and synthetic preflight now share a small pure builder, with the same exact values,15-day bounds, source requirement, order-only projection, one query, sorting, limit4 and1500ms cap. No field, scope or customer policy is broadened. The new real-Mongo regression compares old/new results against explicit tenant/date/source/duplicate/sort fixtures. Local Windows Mongo command metadata needed a replacement codec for diagnosis only; no production codec was changed and exact-driver Linux acceptance is still mandatory. Twenty stdlib cases pass; the local actual-route suite could not collect because pydantic is unavailable.

The dashboard frozen-reference gate independently fails38cases/2passed on upstream production source0259a8174632e807fa41e4b7f576669f29629790 without this task's changes (run46306680760/job141483522945), matching the extra settings/operational-balance reads observed in the Draft. This is an existing baseline discrepancy, not a successful gate or a waiver. Dashboard code, oracle and tests remain untouched. Production branch advanced through merged PR2218 while this Draft was being diagnosed; integrate that source before freezing any new release.


## Clean source lineage after upstream publication advance

The original ordinary merge of upstream0259 into the task branch made that merge visible in the protocol's full-history intent paths. Candidate classification correctly rejected it. No guard was changed and no intent was frozen for that source. The replacement task branch codex/whatsapp-db-preflight-0259-20261129 starts directly at reviewed J0259a8174632e807fa41e4b7f576669f29629790 and carries only the three unfrozen task source commits. Before this documentary update its full source tree exactly equaled the previous integrated source. The full-history intent path list is empty and J's intent bytes are unchanged. Previous branches, PR2219 and all reviewed A/B pairs are preserved; there was no force push, reset, rebase or amend.

The prior integrated source's exact Linux WhatsApp run46307451744/job141485947165 passed20 unit cases,3 actual Mongo7.0.14 cases,63 signed-boundary tests and66 subtests, with no failure or skip. New source-identity CI is still required. The independently reproduced dashboard baseline failure is not among the repository's four required branch contexts; no required check or test is waived. Its source/oracle/tests stay untouched and its failed result must remain disclosed.
