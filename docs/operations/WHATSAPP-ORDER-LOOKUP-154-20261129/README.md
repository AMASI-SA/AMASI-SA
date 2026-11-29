# WhatsApp sender readiness

This source follows reviewed Production merge e1dd2ea636df92e8b525662fcf19e4dab50107dd (PR2222). Its five application/document paths and release intent remain intact. The new branch starts directly at that M, imports the retained source-only patch and updates only this task's two documents. Eight executable, workflow and test files have the exact Git blobs and modes from the previously tested source8b5500df9e94bb91f2317da04e85a3ed2395944c. PR2221 and its frozen A/B remain preserved; do not merge that old pair or reuse its intent.

The predecessor owns /app, Secrets, flags and publication until its official verify3 succeeds and its lease closes. This candidate performs source/CI work only during that window. A fresh actual inactive guard remains required before this task's shared changes.

## Customer behavior

Use an order number supplied now by text or photo, otherwise reuse the number or photo already supplied in the same conversation. Automatically compare the verified WhatsApp sender against the order customer. Do not ask for an identity document, OTP or additional routine information. Without a known order number, discover only that sender's recent orders within15days. If no recent match exists, ask for the order number because it may be older; never conclude that the person has no Amasi orders. A phone mismatch never reveals another customer's order and can be handled by customer service.

## Bounded database preflight

The existing /health and /api/health responses retain a fixed, non-sensitive snapshot from the once-per-process diagnostic task. Health makes no database call, schedules no task and preserves the release identity/readiness contract. The actual route factory's mount result is retained separately.

All three order lookup flags must be exactly0 while diagnostics run. AMASI_WHATSAPP_SENDER_INDEX_AUDIT_ENABLED=1 enables bounded metadata inspection. Separate default-OFF AMASI_WHATSAPP_SENDER_DB_PREFLIGHT_ENABLED=1 checks a unique connected integration for the independently observed Amasi merchant1673234356, selecting only user_id/store_id/store_domain/status. The row owner must match both protected owner settings; no token, profile or customer data is read.

Separate default-OFF AMASI_WHATSAPP_SENDER_INDEX_SETUP_ENABLED=1 permits only three already approved missing partial definitions: wa_sender_mobile_recent_v1, wa_sender_salla_mobile_recent_v1 and wa_sender_salla_phone_recent_v1. Fixed keys are owner1/phone1/date-1/order-1 with the fixed Salla-existence partial filter, simple collation and non-unique/non-TTL/non-sparse/non-hidden options. Equivalent aliases are reused. A conflicting approved name blocks the check. No index drop/alter/rename or document write exists. Creation is bounded by15000ms server/18seconds client, followed by fresh metadata; an interrupted build is not success.

Only after tenant and three-index proof does an impossible-phone synthetic queryPlanner run. It must show all three exact indexed paths and no COLLSCAN or blocking SORT before executionStats. Limits are one order-only query, limit4, maxTimeMS1500, three-second client deadlines and35seconds for the complete preflight, without retries or scheduling. Fixed cost ceilings are returned only as four bounded counters. Lookup flags are rechecked before writes/execution. No identifiers, keys, URI, real/plausible phone, document, raw metadata/plan/predicate or exception text reaches health/logs.

The live reader and synthetic probe share a pure filter builder. Identical owner/date/source restrictions sit inside each OR branch so Mongo7 can use SORT_MERGE instead of a blocking SORT. Exact phone variants, source,15-day restriction, projection, sort, limit and timeout are preserved. Real-Mongo regression fixtures compare old/new match, tenant, date, source, duplicate and sort behavior.

## Evidence and release

The retained previous A/B passed20 lifecycle/privacy/tenant/DDL/planner/cost tests,3 actual Mongo7.0.14 cases,63 signed-boundary tests plus66 subtests (run46308830309). Both actual clean-clone Host20.20.2 and24.19.0 adapters passed in run46308830130, and all four protected branch contexts passed. Those results establish the retained implementation; this new source identity still requires fresh exact-head evidence.

Dispatch only the source-A release workflow with candidate_source_base_git_sha equal to M and the WhatsApp boundary workflow before opening the replacement PR. Review the original successful CI artifact against all Git manifests/modes/blob/bytes/hashes and the deterministic runtime identity. Freeze a new direct-child B containing only those exact original intent bytes, then run the complete required/affected PR checks and both actual adapters. Preserve the optional dashboard baseline failure if it persists:38failed/2passed independently reproduced on upstream0259 (run46306680760), with no order changes. Dashboard source/oracle/tests and required checks are not changed or waived.

Use the unchanged protocol-v5 status/rehearsal/prepare/prepublish/newer explicit platform success/official verify3 sequence. Preserve unrelated Emergent files and every previous frozen pair. Final lookup mode is legacy0/attested1/sender1 after actual tenant/index/plan/cost proof with lookup flags OFF. All diagnostics then turn OFF.

Accepted native CSA source4cb406780cdc5b73b30d3f9de38d47550795096e, its original receipt/image/55 bound files, Arabic/English offline OCR and protected credential parity were previously verified. Reversible relocation retained an original transfer archive and13 cached installers on the existing data mount and restored the original updater's read-only disk preflight; no runtime config, container, image or volume changed. A stage-enabled config was parsed in memory only. Fresh accepted-source/receipt/config/disk checks, protected recovery, worker-only activation and runtime credential projection remain required. Never downgrade/reapply an older executable, replay uncertain work or send a tool-generated WhatsApp/model test message. Owner handset UAT is last and needs no OTP or identity question.

Issue#1006 is the continuation ledger; its comment cap requires the existing [owned checkpoint](https://github.com/AMASI-SA/AMASI-SA/pull/2199#issuecomment-7246177725). Evidence branch codex/whatsapp-orders-154-evidence-20261129 must never be deployed. Protected scratch remains outside source; the earlier Windows cleanup review rejection is unresolved and must not be bypassed.
