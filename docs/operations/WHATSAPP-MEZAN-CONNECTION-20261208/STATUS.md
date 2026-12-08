# WhatsApp–Mezan connection activation — current checkpoint

Date: 2026-12-08. Status: PARTIAL — Mezan production reads verified; current OVH runtime access pending.
User instruction: activate the Mezan connection for the WhatsApp bot.
Task branch: `ops/whatsapp-mezan-connection-20261208`.
This branch contains operational evidence only. Do not deploy it or merge it into the frozen release.

## Completed directly

- Read the production deployment configuration and the matching clean /app workspace at `fbfc103ef6a8941af4ef0ffa6b2dad545941a24f`; official release guard reported inactive.
- Existing COMMERCIAL and OFFER_ECONOMICS settings and purpose-bound credentials were already configured. No credential was generated, replaced, exported or changed by this task.
- A fresh signed request to Mezan production returned HTTP 200 and the commercial snapshot schema.
- At 2026-12-08T17:43:57Z the returned snapshot was for 2026-12-08, 552 seconds old, freshness recent. The measured request took 0.474 seconds from the Emergent workspace.
- Snapshot status partial reflects incomplete/unknown advertising evidence. It does not represent a broken authenticated connection or a verified final profit.
- An invalid-signature control returned HTTP 401.
- The economics endpoint accepted an authenticated deliberately incomplete body and returned HTTP 200/unavailable. This proves authentication reachability only; no valid priced estimate was requested.
- PRODUCT_COMMERCIAL settings were absent at inspection.

See [production-read-proof.json](production-read-proof.json). No monetary amounts, owner identifiers, keys, signatures, customer data or private environment values are stored in this checkpoint.

## OVH boundary

Historical accepted OVH configuration explicitly enabled `mezan_catalog_enabled`, `v2_commercial_enabled` and `v2_offer_economics_enabled`. Historical R8 acceptance preserved that configuration. This is not fresh proof of today's loaded process.

The last documented R8 source `1d35fbfada134aad5536b3caad4cce9b7807cd64` lacks `v2_product_commercial_enabled`. Unified PR #242 source `23f377083f6369b8efebe2a8fe46672bea12c142` contains it, but was still unmerged at this checkpoint. Its finite composition rehearsal rejects commercial/economics/product-commercial readers when evidence_composition is enabled. Respect the current OVH operational acceptance; do not run historical R7/R8 activation scripts against a different source.

This session has no configured SSH identity, Tailscale access or OVH connector. The approved SSH route exists on the owner's Windows computer. A bounded read-only PowerShell/SSH preflight was requested asynchronously. It reports service state, accepted working directory, whitelisted runtime flags and credential-file presence; it prints no secrets and changes no service.

A full [read-only preflight script](ovh_readonly_preflight.py) is preserved here. Syntax was checked with Python ast.parse (exit 0). It has not executed on OVH and must not be labelled a host verification.

## Next exact action

1. Obtain the current OVH preflight output over the existing `ssh -o BatchMode=yes amasi-ovh` route.
2. Reconcile the current accepted source, loaded runtime configuration and operational ownership before any config mutation. If existing commercial/economics flags are already true, verify their signed reads from the actual host; do not rotate working keys.
3. Enable new product-commercial scope only against a compatible accepted bot source, a distinct matching purpose-bound credential on both sides, and actual current product/inventory cache evidence. If the deployed bot is still R8, carry this activation into the coordinated unified release.
4. Any necessary Mezan configuration-only publication must use the existing production guard and preserve the accepted source; no publication is needed for the already-working scopes verified here.
5. Confirm real bot usage separately. No live customer message, model call, order, payment or accounting mutation was performed.

## Durable references

- Mezan production release: https://github.com/AMASI-SA/AMASI-SA/pull/2334
- Production probe checkpoint commit: `bfb6bce7f202c4fb2db895992ced1bc59cd3ba91`.
- Preflight script checkpoint commit: `839d5cbdd1267b3a596fbe261dda70db9dfa735f`.
- Historical OVH activation contract: https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/blob/f00c31b0022b2dc62b71b8b9f21e6d36c382ec81/infra/ovh/chatwoot-v2-open/activate_open_test_target.py
- Historical signed reads: https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/blob/f00c31b0022b2dc62b71b8b9f21e6d36c382ec81/infra/ovh/chatwoot-v2/MEZAN_READ_EVIDENCE.md
- Current integration candidate: https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/pull/242

Production configuration changed by this task: **no**.
Authenticated read probes reserved normal security nonces/rate counters only.
User authorization remains valid; the blocker is current host access/state, not another approval.
