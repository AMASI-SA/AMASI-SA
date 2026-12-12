# ERP original-order 503 — safe diagnostic design (not deployed)

## Live evidence (2026-12-12)
- The owner-side read-only probe returned 99 orders across four complete, verified inventory pages.
- A single signed `/api/internal/erp/original-order` request returned HTTP 503.
- The monitor activation failed closed; original monitor DB was preserved and financial posting stayed disabled.
- This proves **a detail-stage failure**, not whether Salla denied a call, a strict projection failed, binding drifted, or an upstream timeout occurred.

## Guardrail discovered by exact-head CI
The original-order service, route and inherited synthetic tests are covered by the frozen-provenance manifest `docs/operations/ERP-SOURCE-HOOK-2344/PROVENANCE.json`. The existing acceptance test requires the 20 transplanted file blobs to match the frozen upstream exactly. A first draft that changed those files caused **three provenance subtest failures** in run `49003465093`. It must not be merged or deployed. All three affected source/test files were restored byte-for-byte from Production SHA `5edb965ef21d2d92d6146d8b25d717d9dc079625`.

## Required permanent repair path
1. Produce a separately reviewed new upstream source contract (not an untracked local patch) that explicitly permits a **fixed, allowlisted diagnostic category** after HMAC-authenticated requests only. Keep public 503 JSON unchanged, emit no private exception, body, token, order id or buyer value, and emit nothing on unauthenticated requests.
2. Verify with synthetic and actual-Mongo source/mount acceptance, security and code-analysis CI, preserving all unrelated production code.
3. Freeze a *new* reviewed Release Guard v5 source A / intent-only B pair and obtain official deployment verification (do not deploy this documentation branch).
4. Then make **one bounded signed read** of the same sample order through the owner-side grant; classify its failure into: source-binding, decryption/provider access, provider status/network/timeout, store/order identity, pagination/items completeness, or changed observation. The public HTTP 503 alone cannot distinguish them.
5. If the response is successful, proceed to the separate native ERP snapshot and then the reader activation. No automatic retries, financial posting or historical reconciliation before explicit proof.

## Security
- Do not export or print the merchant credential, the protected HMAC grant, original-order payloads, buyer PII, or logs containing them.
- Do not broaden OAuth scopes, bypass TLS, increase rate budgets, or relax completeness rules as a workaround.
- The existing `18081` and `18083` Windows auto-access service is independently working and must not be changed.

## Current scope
This document is an evidence-only continuation, not a released source patch. Pull request #2352 stays Draft. No runtime work on OVH, Mezan production, source DB, or financial posting is claimed.
