# WhatsApp–Mezan commercial connection: operator handoff

This is a separately reviewed **operations bundle**, not a Mezan application
release. The other conversation owns the unified WhatsApp publication and OVH
acceptance. Run these tools from a private operator checkout outside `/app` and
outside the accepted bot source. Do not deploy this branch, copy it over `/app`,
merge it into a frozen release intent, or reuse historical OVH activation scripts
against a new accepted bot source.

## Baseline and scope

Mezan's published deployment is
`fbfc103ef6a8941af4ef0ffa6b2dad545941a24f` ([release #2334](https://github.com/AMASI-SA/AMASI-SA/pull/2334)).
On 2026-12-08 the existing commercial reader authenticated successfully against
production. Its snapshot was recent but partial because advertising evidence was
incomplete. The economics reader also authenticated, but the deliberately empty
request did not exercise a valid priced estimate. `PRODUCT_COMMERCIAL` settings
were absent at inspection. These are observations at inspection time, not claims
about the configuration after another conversation changes it.

[The sanitized production probe](https://github.com/AMASI-SA/AMASI-SA/blob/ops/whatsapp-mezan-connection-20261208/docs/operations/WHATSAPP-MEZAN-CONNECTION-20261208/production-read-proof.json)
and [connection status](https://github.com/AMASI-SA/AMASI-SA/blob/ops/whatsapp-mezan-connection-20261208/docs/operations/WHATSAPP-MEZAN-CONNECTION-20261208/STATUS.md)
preserve that evidence. Existing working purpose keys should be retained.

The reviewed WhatsApp candidate is
[`#242` at `23f377083f6369b8efebe2a8fe46672bea12c142`](https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/pull/242).
That SHA is a compatibility reference, **not host deployment evidence**. The
deployer must reconcile any newer candidate and actual accepted source before
using this handoff. The previously documented R8 runtime lacks the new
`v2_product_commercial_enabled` setting.

## Contents and prerequisites

| File | Default operation | Explicit additional operation |
| --- | --- | --- |
| `prepare_credentials.py` | Validate existing scoped identities and plan a new product pair; no file/network writes | `--create-private-bundle` creates a new private local bundle, never changes services or replaces a configured pair |
| `connection_check.py` | Validate the effective Mezan settings offline | `--probe` performs one signed product read to the fixed production HTTPS origin, with 1–5 previously observed product IDs |
| `cache_readiness.py` | Bounded read-only inspection of current derived caches and explicitly selected completed report jobs | `--apply` calls the existing publishers for at most one executive and three independent product windows; writes only the two derived caches |

Use Python 3.11 or newer. Only `--env-file` needs `python-dotenv` (the accepted
backend pins 1.2.2); the cache tool needs the existing backend `motor==3.7.1` and
`pymongo==4.18.3`. The other default operations use the standard library. Do not
install dependencies into the live runtime merely to run this bundle.

Tools emit sanitized JSON: no key bytes, signatures, owner IDs, raw product IDs,
customer information, financial amounts, Mongo URLs, raw response bodies, or
exception strings. Keep full environment/credential contents out of logs, chat,
shell arguments and Git. Test fixtures are synthetic and never use production.

## 1. Prepare the new purpose key once

Run in a controlled process with the **effective Mezan configuration** already
inherited. A workspace `.env` alone is not authoritative: process/platform
variables take precedence, matching `load_dotenv(..., override=False)`. The optional
`--env-file` overlays only absent process values and reports conflicts. If
`PYTHON_DOTENV_DISABLED` is truthy, it does not read the file.

```bash
python3 -B /private/operator-kit/prepare_credentials.py
```

A complete configured product pair is preserved, even if its feature is disabled.
A partial pair, mismatched owner or collision with any configured scope is an
error. `OUTCOME` contributes its owner and proof key to the separation checks; it
does not require a nonexistent `OUTCOME_KEY_ID`.

If the product scope is absent, the deployment owner can explicitly prepare it:

```bash
python3 -B /private/operator-kit/prepare_credentials.py \
  --create-private-bundle /private/operator-secrets/new-product-commercial-bundle
```

The parent must already exist, belong to the current effective UID, have no group
or other access, and be outside all Git checkouts. The new directory is `0700`;
its four files are `0600`, created exclusively, with symlink paths rejected.
The tool does not install them or alter actual production configuration.

| Private bundle file | Destination interpretation |
| --- | --- |
| `mezan-product-commercial.json` | Exact literal JSON mapping of the four Mezan settings below; not a shell or dotenv script |
| `mezan.product-commercial.key` | Raw key bytes for the bot's systemd credential; **not hexadecimal text, no appended newline** |
| `mezan.product-commercial.key-id` | ASCII key identifier matching the Mezan value |
| `bundle-manifest.json` | Non-secret encoding and scope description |

The four Mezan settings are `AMASI_WHATSAPP_PRODUCT_COMMERCIAL_ENABLED=1`,
`AMASI_WHATSAPP_PRODUCT_COMMERCIAL_OWNER_ID`,
`AMASI_WHATSAPP_PRODUCT_COMMERCIAL_KEY_ID`, and
`AMASI_WHATSAPP_PRODUCT_COMMERCIAL_KEY_HEX`. The owner must match the existing
scopes; both the key bytes and key ID are independent of their keys.
The JSON file contains secrets: transfer values through the accepted private
secret-management route, never through a GitHub artifact or public log.

Apply the same pair on both sides within the coordinated activation. Mezan reads
the flags at startup; editing an unrelated workspace file does not prove that
production loaded them. Any configuration publication must respect the existing
Release Guard and accepted source identity. This bundle creates no release lease,
performs no restart and invokes no publication action.

## 2. Include the compatible bot configuration in unified acceptance

The deployer owns the runtime profile, service credentials and acceptance hashes.
For the reviewed candidate the relevant setting is
`v2_product_commercial_enabled: true`, alongside the intended existing
`v2_commercial_enabled` and `v2_offer_economics_enabled` settings in the V2 pilot.
The new systemd credential names are exactly the two `.key` / `.key-id` names
above. Source, image, credential loading and runtime configuration must all match
the newly accepted deployment.

The reviewed runtime **rejects** commercial, economics and product readers when
`v2_pilot.evidence_composition` is true. Its finite composition rehearsal is a
separate operating mode; do not combine these settings or bypass that guard.
Use the accepted commercial pilot path with composition false if this is the
chosen activation. Preserve the accepted account/inbox enrollment and budgets.
This handoff does not authorize an improvised runtime JSON change outside the
deployer's acceptance process.

Source: [runtime configuration and reader injection](https://github.com/AMASI-SA/MEZAN-CUSTOMER-SERVICE/blob/23f377083f6369b8efebe2a8fe46672bea12c142/ai/agentbot_runtime.py).

## 3. Inspect and, if needed, prime existing observations

The operator-only `MEZAN_WHATSAPP_CACHE_OWNER_ID` must identify the existing owner
and agree with the relevant enabled application scopes. It is **not** a new
application feature flag. `MONGO_URL` and `DB_NAME` come from the same authorized
process environment; neither is accepted as a command-line value.

```bash
python3 -B /private/operator-kit/cache_readiness.py --source-root /app
```

The tool validates the accepted projection source before importing it, never
imports `server` or the route mount, and never creates indexes. Preview works
before the product flag is enabled and reports the remaining blockers. Exact
completed native job IDs/generations must come from the operator's existing
saved-report record; this tool does not discover jobs, scan raw orders, create
reports or run a financial refresh.

```bash
python3 -B /private/operator-kit/cache_readiness.py --source-root /app \
  --executive-job "$WA_EXECUTIVE_JOB" \
  --product-job "$WA_PRODUCT_7_JOB" \
  --product-job "$WA_PRODUCT_30_JOB" \
  --product-job "$WA_PRODUCT_90_JOB"
```

Each variable represents one exact `64-lowercase-hex-key:32-lowercase-hex-generation`.
Omit missing jobs. The executive report must cover the current Riyadh day.
Product reports cover independent 7/30/90-day closed windows ending yesterday;
these are not a shared revision or proof of paid net sales.

After a successful preview, repeat the same bounded command with `--apply` only
if priming is needed. Apply requires the matching enabled scope and existing
full `expires_at` TTL index with zero expiry on the target cache. The normal route
mount owns index creation. Apply rechecks day, scope, exact job generation and
source content before each write, and preserves the publisher's monotonic update.

The only permitted writes are to `wa_commercial_summary_v1` and
`wa_product_commercial_facts_v1`. At most four jobs are processed within the
20-second overall and 40-read budgets. Apply is not one atomic transaction across
all jobs. A timed-out write may have completed; inspect `writes_attempted`,
`writes_completed`, `write_completion_unknown`, `publish_results`, blockers and
the projected `after` readback before retrying. A publisher's
`published_or_unchanged` status alone is not evidence that useful data is present.

Inventory is inspected separately. This tool does not rebuild or replay an old
inventory snapshot. Stock may remain unknown until the next normal completed
native inventory publication invokes the hook after activation. Its catalog-stock
evidence must be no more than ten minutes old. Stock observation does not verify
saleability or authorize an offer. No new scheduler or background refresh is added.

## 4. Prove endpoint authentication, contract and useful selected data

First validate configuration offline, then probe with 1–5 product IDs already
observed through the accepted catalog path. Placeholders are not test products.

```bash
python3 -B /private/operator-kit/connection_check.py
python3 -B /private/operator-kit/connection_check.py \
  --probe --product-id "$WA_OBSERVED_PRODUCT_ID"
```

This performs one bounded request to
`https://mezansalla.com/api/internal/whatsapp/product-commercial/read`, with normal
TLS validation, no redirects, no ambient proxy, no retries, a ten-second timeout
and a bounded response. Its only server writes are normal nonce/rate accounting.

| Evidence | Meaning |
| --- | --- |
| `config_valid` | The supplied effective configuration is coherent; no proof that either live process loaded it |
| `route_authenticated` + `contract_valid` | A correctly bound response passed the published service contract |
| Covered/useful product counts | Distinguish missing products from rows whose evidence is entirely unknown |
| `data_ready` | All selected IDs have at least one useful advisory observation; it does not mean all windows or stock are known |
| `response_envelope_fresh` | The response's `as_of` is recent request time; it is **not source data freshness** |

Exit codes: `0` for a valid offline configuration or complete useful selected
probe data; `2` for invalid configuration, transport or response contract; `3`
for an authenticated valid response with unavailable, partial or unknown data.
An HTTP 200 or `advisory_only` response alone is insufficient. Production
projection rules govern source coherence and freshness; missing evidence must
remain unknown in the bot's reply.

## Acceptance record for the deployment owner

Record only sanitized facts and exact source/configuration hashes:

1. Accepted Mezan source/runtime identity, compatible accepted WhatsApp source
   and image, actual service health and loaded runtime mode.
2. Matching distinct purpose key/ID present on both sides; effective Mezan flag
   loaded and accepted bot flag true, with composition mode compatible.
3. Cache preview/optional apply result, source generation checks and useful
   product coverage. Record inventory as unknown if its native hook has not fired.
4. Signed read from the actual bot host, followed by a controlled owner rehearsal
   that demonstrates the bot invoked the product reader and used its advisory
   result. Do not infer this from a Mezan-side HTTP probe alone. Any outbound
   WhatsApp test requires the owner's existing authorization for that recipient.
5. No fabricated stock, final profit or discount permission. Economics still
   needs complete approved costs/fees for a useful contribution estimate.

The kit does not wire the employee's final order-approval UI, sales observer,
signed staff attribution to a real final order, retained sale after refunds, or
realized profit. Those remain separate unfinished application work and must not
be described as completed by connection activation.

## Verification and recovery

Run the focused suite from the repository root:

```bash
python3 -B -m unittest discover -s ops/whatsapp_commercial -p 'test_*.py' -v
```

The isolated Mongo CI uses synthetic fixtures, existing publisher functions and
loopback-only Mongo access. No fixture is created in the merchant database.
The source branch is `ops/whatsapp-commercial-readiness-20261208`; see
`STATUS.md` for actual test and review results and `bundle-manifest.json` for
the separately hashed tools. All files must be taken from the same reviewed
commit. No production configuration or bot runtime is changed by preparing or
reviewing this branch.
