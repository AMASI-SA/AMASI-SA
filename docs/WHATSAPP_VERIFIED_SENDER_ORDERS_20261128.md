# Mezan read-only WhatsApp order lookup when customer has no order number

**Draft/source-only. DO NOT enable or publish from this document.**
Paired CSA Draft [PR #155](https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/pull/155);
Mezan Draft [PR #2199](https://github.com/AMASI-SA/AMASI-SA/pull/2199).

## Customer journey

- If customer supplies typed order ID or a screenshot carrying one, CSA uses
  existing purpose-bound signed Mezan exact-order reader and answers when
  automatically authorized, without OTP/card/ID requests.
- If customer sends "وين طلبي؟", "دور طلبي", "معي طلب؟" with NO ID, CSA's
  same-conversation prior customer ID is reused first, including a remembered
  verified photo. A newer typed ID supersedes an older remembered reference.
  Each exact-ID read rechecks the current buyer and has no order-age limit.
  Only when no ID is known does pinned native Chatwoot obtain the current
  verified sender mobile and call the sender-orders endpoint exactly once.
- Mezan queries only that verified phone in fixed-owner canonical unified_orders,
  and independently reloads each order. One match => status and number.
  Several => up to three bounded status entries, asks which order.
  Automatic discovery is limited to the preceding 15 days, independently
  checked against the canonical creation timestamp; future records and an
  order older than 15 days even by one second are excluded. The indexed Mongo
  date range is a coarse candidate filter, not the final age authorization.
  No recent matches => explain the order may be older than 15 days and ask
  for its number. Never claim the customer has no Amasi orders. No OTP or
  identity-document request is introduced by automatic buyer matching.
- Never expose names, delivery addresses, payment/bank data, product engraving,
  other order customers, sender phone, or raw records in the answer.
- This is a one-way **read-only** request, never a write to Mezan, Salla or
  customer contact. No invented status/ETA; unknown and stale data fail closed.

## Transport and privacy

- Same independent 32+ byte Mezan stage HMAC key and fixed HTTPS host
  mezansalla.com. Timestamp <=60 seconds, per-request nonce replay, account=1,
  inbox=2, current Chatwoot bot-assigned message identity, purpose-specific
  signed proof and HMAC'd request body.
- Only the new sender-search route carries the normalized mobile between the
  two merchant-controlled hosts under TLS/HMAC, where Mezan already stores
  order mobile numbers; **never export it to an OpenAI/model/tool or log it**.
  The public specific-order attested-read still carries proof hash only.
- Service and HMAC-pseudonymous sender-level rate limits both apply. No
  user/customer-supplied mobile or identity, owner token, Salla bearer token,
  external URL or lookup string can be inserted by a model.
- Exact Mongo phone candidates only, no name/email/regex broad searches.
  Fixed owner_id, max four candidates, 1.5-second max DB query time. Reload
  canonical DTO and validate exact buyer, operational stage, upstream
  freshness for every displayed order. Never silently scan all customer orders.

## OFF-by-default flags and hard preflight requirements

- AMASI_WHATSAPP_ORDER_STAGE_ATTESTED_ENABLED=0 by default.
- AMASI_WHATSAPP_SENDER_ORDERS_ENABLED=0 by default.
- Sender-orders mode may mount only if attested stage mode is explicitly 1.
- No legacy reverse Chatwoot stage mode mixed with attested mode.
- Require read-only getIndexes()/explain("executionStats") evidence that
  unified_orders owner/customer_mobile and corresponding Salla mobile fields
  are adequately indexed, low CPU/cost and predictable latency before rollout.
  Do not auto-create indexes or run an unbounded scan in production.
- Exact-head Mezan CI + CSA compiled pinned Chatwoot CE image/worker receipt,
  verified HMAC field alignment and signed buyer proof, separate backup and
  rollback readiness, and isolated owner test inbox 1/2 acceptance all gate.
- Do not replay historical unknown native send attempt #87 or old #240.
  Preserve idempotency, other Chatwoot/Mezan services, accounting/ads/shipping.

## Synthetic-only tests

This draft's test_whatsapp_sender_orders_route.py proves signed requests,
verification failures, one/multiple/no order, bounded index candidates,
wrong owner, data field minimization, nonce replay, timestamp, per-sender rate
and separate enable flag. No actual customer data or real API calls are
used in CI. Need live host and Mezan PREVIEW readback before production.

## Paired-source continuation evidence

Fresh local boundary run: 63 tests PASS, including exact 15-day boundary and
future-record rejection. CSA adds `acceptance/mezan_order_contract.py`, run
with `--mezan-source /path/to/reviewed/mezan`: ten synthetic acceptance cases
exercise the real signed CSA clients against these real FastAPI routers and
stage projection, with storage/Chatwoot/decoder fixtures and no network. Typed
and photographed 60-day-old orders remain readable by ID when buyer matches;
prior-ID reuse, recent/old-only/multiple results, wrong buyer, source outage,
nonce replay, no model access and one guarded outbound attempt pass.

The paired test exposed CSA native verified-buyer rejecting image snapshots
after successful OCR; its fix preserves the ordinary native snapshot guards.
This evidence does not establish live Mongo index/CPU readiness, actual host
OCR/key parity, a production deployment or owner-handset acceptance. All
previous default-OFF flags and production release gates remain in force.

The 29 November continuation reconciles the current production branch without enabling any feature. The paired CSA candidate retains current pricing/visual dialogue, includes a receipt-bound optional stage credential projection and passes 290 combined Linux source/runtime/updater/visual tests. The 63 Mezan boundary tests and ten paired cases pass again on the reconciled sources. Actual stage source-file format and synthetic host OCR were inspected without installation, restart, customer read or send. Private Mezan key parity, indexed-query explain, fresh exact-head CI and the shared production release gates still block activation.

## 29 November release-lineage correction

The earlier Mezan source `cbbccaa7173e0ae47af72980e2374851258f145f`
failed release readiness at **Classify reviewed B or source candidate A**.
Its merge history touched the tracked release intent. The unchanged intent
bytes at the final tree cannot satisfy the existing full-history prohibition.
The same failure was reproduced locally with the actual release adapter;
the release guard and CI policy were not changed.

Before rebuilding the unreviewed source lineage, the complete previous head
was pushed to `codex/whatsapp-sender-checkpoint-cbbccaa7-20261129`.
Only this task's six-file patch was reapplied over reviewed Production
`8fc30e226d34078cd8bad2a3cd79f7f6f8770d84`. This preserves that base's
native Emkan statement recognition, financial changes and exact intent.
The five non-document task files retain their previous reviewed blob bytes.
No new intent has been frozen and no production branch or runtime is changed.

Fresh validation after this reconstruction: 63 boundary tests plus 66
subtests PASS; all ten paired real-client/router synthetic cases PASS.
The new source still requires its own full CI and candidate release artifact.
CSA's accepted source remains `8a8155f92c988fd628bf9fce7469f5a7639d7a79`;
its compiled CE workflow was still running at the continuation check.

The supplied Emergent project opens as **Salla-Analytics**, but its linked
VS Code editor displays **The editor failed to load** in the in-app browser,
including after reload. The owner reports that it opens normally in their
browser. This is an access limitation, not database readiness evidence.
Pinned SSH authentication and the active Chatwoot service were reconfirmed.
Private Mezan key parity and bounded Mongo index/explain/CPU checks remain
unverified. Both feature flags remain OFF; no customer query, message, model
call, credential/configuration install, restart or publication was performed.
