# WhatsApp cart/review outreach — #2537

Owner direction, 20 December 2026: activate the existing Mezan bot's abandoned
cart and delivered-order review templates with an aggregate **10 SAR/day**
allowance, editable in Mezan. This is separate from Salla Engage and the AI
worker's USD budget. Target sender ends 4780. No historical sending approved.

## Integration boundary

PR2539 contains the default-off outreach feature, settings and worker module.
It deliberately does not change the shared worker startup or the financial
monitor's frozen legacy-job test. A separate, narrowly reviewed startup
integration must add only the explicit outreach hook and its exact-shape
compatibility assertion, retaining the original legacy-job digest and the
financial writer boundary. Do not deploy/activate PR2539 alone. The final v5
source/intent must include both accepted changes; no live activation is claimed.
Focused CI checks outreach and legacy-worker contracts on the reviewed PR
head. Frontend CI requires the test-merge frontend tree to match that head,
preserving the build dispatcher's authentic GitHub SHA/checkout agreement.

## Implementation and scope

Owner page: **Settings → WhatsApp — automatic messages**,
`/settings/whatsapp`. The cap and sending switch are saved independently.
Riyadh calendar days, integer halalas and a persisted version prevent stale
edits. Reservations consult the current cap in the same atomic Mongo update;
lowering a cap preserves prior reservations. A unique durable admission claim
precedes the increment. Unknown database/provider outcomes are never retried
as a fresh send, including after restart or a new day. Pausing/re-enabling uses
a fresh activation ID and drops jobs from the preceding activation.

Only prospective, authenticated Salla events enter the isolated outbox after
the established canonical ingestion. No order, payment, refund, advertising
or model operation is performed. Cart delay: 120 minutes; delivery review:
2880 minutes. These are initial operational defaults; no backlog import.
Current recipient, eligibility and per-customer URL come from a fresh Salla
GET. Purchase/cancellation/return, an unapproved or edited template, missing
consent, wrong origin/recipient or missing private review URL prevent sending.
A generic `/cart` or `/account/rating` is never substituted for a private URL.

The sender uses the existing selected Meta Cloud API phone directly with
exactly one POST. It does not move the phone or replace the existing callback.
It requires an already verified Mezan receive binding for the same owner,
merchant and phone, and a new authenticated inbound observation after the
connection check. The existing Meta receiver records opt-outs and delivery
proof. Customer/staff directions are distinguished. Signed opaque callbacks
can resolve an uncertain ACK without another POST. Existing general channel
send/AI permissions stay disabled; only this explicit owner-controlled,
consent-gated template sender is added.

## Pricing boundary

The 0.25 SAR reservation is a conservative message allowance, **not a Meta
invoice**. It applies only to these automated templates and Saudi recipients;
manual messages, other integrations, AI usage and bank fees are outside it.
Both approved categories reserve the marketing upper amount; no refund of a
reservation is guessed after a failed/unknown delivery. SAR/USD WABA billing
is verified; other currencies fail closed. Sending pauses before 31 December
2026 UTC until the reviewed rate policy is refreshed. No future price is
inferred, and no Meta-account-wide spending cap is claimed.

Reviewed December sources:

- [Meta pricing and quarterly update calendar](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing).
- [Meta WABA currency field](https://developers.facebook.com/docs/graph-api/reference/whats-app-business-account/).
- [Current SAR/USD Saudi rates, checked October 2026](https://usewhapi.com/whatsapp-api-pricing/gcc/): SAR0.2159 / USD0.0576 marketing before tax.
- [Saudi Central Bank exchange rate](https://sama.gov.sa/en-US/Currency/FinExc/pages/currency.aspx): SAR3.75/USD on19December2026.

The USD marketing conversion with15% VAT is SAR0.2484; rounding up to whole
halalas reserves SAR0.25. Currency, target market, category and policy expiry
are checked before dispatch. The UI labels reserved allowance and preserves
the distinction from invoiced delivered-message charges.

## Activation gates — not a deployment claim

Default is **off**. Credentials are entered only into the owner's connection
form, encrypted at rest, never returned/logged, and require explicit sending
authorization. No secret or real customer fixture belongs in GitHub or chat.
The global Meta receiver must be configured and verified for the existing
phone. Do not enable AI/privacy scopes or replace the native bot callback to
satisfy this requirement. A missing receive binding/callback is a blocker.
Capture failures preserve the existing webhook processing result and are
logged by exception class only.

At the last actual Meta UI check, `amasi_abandoned_cart_ar` was approved;
`amasi_delivered_order_review_ar` was pending. Every dispatch freshly reads
approval, category, exact body and button URL/opt-out shape. The review link
producer must supply an official order-specific URL; its absence holds that
job. No successful real review URL or customer send is claimed.

Release through the repository's current production guard, source identity,
visible newer deployment success and official post-deploy verification.
Before a subsequent production deployment, pause outreach and read back
`enabled=false` and `in_flight_count=0`; an already admitted request may finish.
Never replay an uncertain job or change the CSA owner's release lease.
Activation is bound to the validated production source SHA. A different or
unverified application release cannot continue sending under an old activation;
the owner can activate the new release only after the official release proof.
Never merge a local JSON approval record into a live-activation claim. This
work does not change the CSA source/controller/lease for release386.

## Verification

Tests use synthetic names/numbers/URLs and replace only external HTTP edges.
Budget tests cover parallel admission, duplicates, tenant separation, midnight,
stale edits and lowering a used allowance. Workflow tests cover opt-in,
purchase/cancellation, recipient/link changes, pending approval, missing
review link, pause/resume and durable unknown ACKs. Owner HTTP/CSRF and signed
opt-out/status-consumer checks accompany actual HTTP-client one-attempt tests.
Frontend tests edit/save/read back the cap, block unverified activation and
pause sending. Real local-only Mongo tests have no production fallback and
are required in the focused CI service job.

Local execution results and any remaining release blockers are recorded in
the draft PR; passing a Mongo double is not real Mongo/runtime proof. No paid
customer message, token transfer, production deployment or active setting has
been performed merely by creating this source change.
