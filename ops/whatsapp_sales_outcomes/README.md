# Sales handoff and financial outcome activation package

This package supports Mezan PR **#2336** and private WhatsApp PR **#245**.
The owner assigned unified publication to another conversation. Preparing this
package does not grant a second deployer or change a running service.

## Preparation

Use the exact reviewed Mezan source and its existing backend dependencies.
Commands below run inside an operator process with the effective Mezan
configuration. An optional trusted dotenv file uses process-value precedence;
conflicting values fail closed. Output contains only status codes, flags and
counts, never credentials, customer data, owner identifiers, or Mongo URLs.

```bash
python ops/whatsapp_sales_outcomes/prepare_credentials.py --env-file /secure/mezan.env
python ops/whatsapp_sales_outcomes/readiness.py --env-file /secure/mezan.env
```

Both commands are offline by default. If the plan identifies missing purpose
keys, create a new directory beneath an existing private operator-owned parent
outside every Git checkout:

```bash
python ops/whatsapp_sales_outcomes/prepare_credentials.py --env-file /secure/mezan.env --create-private-bundle /secure/whatsapp-sales-handoff
```

The new directory is `0700`; files are `0600`, created exclusively and without
following symlinks. Existing keys are never rotated, exported, or overwritten.
The JSON settings file is data, not a shell script. Keep it and the raw key
files outside source control, diagnostics and chat. Creation leaves the new
handoff flag and existing payment-observation flag **off**.

## Purpose and prerequisites

| Side | Setting or file | Meaning |
|---|---|---|
| Mezan | `AMASI_WHATSAPP_SALES_HANDOFF_ENABLED` | Default `0`; mounts signed ingest when explicitly `1` |
| Mezan | `AMASI_WHATSAPP_SALES_HANDOFF_OWNER_ID` | Must equal the existing `MEZAN_ASSISTED_SALLA_OWNER_ID` |
| Mezan | `AMASI_WHATSAPP_SALES_HANDOFF_KEY_ID` / `KEY_HEX` | Dedicated handoff identity and hex-encoded key |
| Mezan | `AMASI_WHATSAPP_OUTCOME_OWNER_ID` / `KEY_HEX` | Separate secret for financial review pseudonyms; no new amount-writing authority |
| Mezan | `AMASI_WHATSAPP_OUTCOME_OBSERVATION_ENABLED` | Existing payment observer, independent from this owner review path |
| WhatsApp | `v2_sales_handoffs_enabled` | Default `false`; only enables acknowledged handoff export |
| WhatsApp | `mezan.sales-handoff.key` | Exact raw bytes corresponding to Mezan's `KEY_HEX` |
| WhatsApp | `mezan.sales-handoff.key-id` | Exact ASCII key ID, without a trailing newline |

All purpose keys and IDs must be distinct, including configured disabled
scopes. The owner manual-order pilot, private-fields encryption key, Salla
OAuth scopes, checkout host restrictions, and verified catalog configuration
remain their existing prerequisites. The accepted updater validates the
complete WhatsApp runtime configuration. This feature requires the existing
V2 pilot/owner guard and rejects `evidence_composition=true`; do not change a
different architecture merely to satisfy this flag.

On the WhatsApp host, the accepted updater loads the two private files from
`/srv/mezan-data/agentbot-private/` using the reviewed optional systemd template
`mezan-csa-agentbot-sales-handoff-credentials.conf`, installed as
`27-sales-handoff-credentials.conf`. Use the existing accepted publication and
credential-installation path; this preparation tool installs neither secrets
nor systemd files.

## Database readiness

After securely installing the prepared settings while the feature remains off:

```bash
python ops/whatsapp_sales_outcomes/readiness.py --env-file /secure/mezan.env --check-db
```

This verifies the active configured owner and the handoff, review, financial
source and bounded-cost indexes without creating them. The reviewed index
definitions are in `manual_handoff.INDEXES`,
`whatsapp_financial_outcome_sources.SOURCE_INDEXES`,
`order_cost_bounded_reads.INDEXES`, and the review module. Existing compatible
native indexes are reused. New source indexes are non-unique; TTL applies only
to new handoff/selection/link/review collections.

Explicit installation, if needed, is part of the coordinated activation:

```bash
python ops/whatsapp_sales_outcomes/readiness.py --env-file /secure/mezan.env --install-indexes
python ops/whatsapp_sales_outcomes/readiness.py --env-file /secure/mezan.env --check-db
```

The installer is idempotent. A timeout reports that index changes may have
started; inspect/retry the same reviewed installation instead of assuming
rollback. It never creates a handoff, customer order, accounting journal or
financial review. Application GET routes do not migrate indexes. Explicit
handoff startup opt-in also ensures the three new handoff collection indexes;
financial source indexes always require the operator installation.

## Publication and acceptance sequence

1. The publication owner incorporates the reviewed Mezan and WhatsApp commits,
   regenerates any required exact-source release identity/accepted bundle, and
   completes the existing publication gates. This source branch's old tracked
   Mezan release intent is not a valid identity for the new application bytes.
2. Install purpose settings and indexes, keep the existing integration settings
   and commercial caches intact, then verify readonly readiness. The separate
   commercial-readiness package in #2335 remains applicable to those caches.
3. Publish and verify Mezan's exact new source before enabling export. Use the
   approved WhatsApp updater with this source and its generated acceptance
   receipt, then explicitly enable the two handoff flags under the publisher's
   existing authority.
4. Use an authorized owner test conversation for native acknowledgement and
   verify the same 12-character reference in the private staff note and Mezan's
   manual-order selector. Select the full reference through the UI; a display
   prefix collision cannot authorize selection. Normal manual creation still
   needs the owner's explicit native confirmation.
5. Verify linkage after native order sync and read the financial panel. Payment
   or order creation alone is not a retained sale or realized contribution.

These are activation/publication steps for the publication owner. They were
not executed while preparing this source. No automated test sends real messages
or creates real orders.

## Financial interpretation and failure behavior

The panel computes **direct order contribution before advertising and shared
operating expenses**, not company net profit. Net revenue/refunds, actual
product costs, courier costs and payment fees need their own posted/sealed
native evidence. Payment fees must match the immutable original statement and
its posted totals. Manual review accepts an evidence digest and two explicit
attestations, never an entered profit number.

Emkan statement rows use a provider payment UUID. The verifier links that UUID
to the merchant order only through the already verified, sealed native sale
recognition journal. Current importer mappings and mutable payment rows cannot
authorize this link. Missing or conflicting identities keep the fee unverified;
the original statement rows and posted totals must still match exactly.

Every read rebuilds the evidence. Changed cart, changed fees, reversed journals,
expired linkage, revoked owner access, unposted costs, oversized evidence or a
different digest prevent an old review from producing a verified result.
Financial queries are bounded to one linked order with server timeouts, explicit
indexes and overflow detection. XLSX proof is limited to 512 KiB compressed,
2 MiB uncompressed, 64 archive members, 2,048 rows and 48 columns.

The present native system does not provide verified per-order inventory-value
recovery after a refund. Refunded revenue and executed refunds remain visible,
but contribution remains unknown with `refund_inventory_recovery_unverified`;
the review cannot turn that missing asset evidence into zero. Larger statements
and incomplete historical costs likewise remain unverified. No automatic
strategy learning or cohort conversion rate is enabled by this feature.
