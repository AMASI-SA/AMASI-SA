# Mezan receipt preview: isolated Chromium acceptance

This test uses the **actual** ApprovedMonitoringCenter and SettlementReceiptPreview
React components and their axios API client, bundled directly with pinned Vite.
The loopback HTTP server returns deterministic synthetic data only. It never
contacts a live Mezan account, Salla, bank, a production database or cloud
deployment endpoint. All outbound browser requests are blocked.

The browser checks: (1) no receipt request on page load or section selection,
(2) exact explicit owner click, (3) disabled-by-default status, (4) manual
two-page manifest continuation and partial-coverage display, (5) invalidated
manifest, (6) 403 denial, (7) saved alert preservation, (8) desktop/mobile
rendering, and (9) absence of mutating API calls or change to synthetic
financial/monitor records. Any unknown request is rejected rather than
silently served.

In the GitHub Actions staging workflow, `MONITOR_RECEIPT_STAGE_OUTPUT` must
be an absolute path under the ephemeral runner temp directory. Use Node
22.23.2/Yarn 1.22.22, Playwright 1.58.2 and isolated Chromium. Evidence is
sanitized JSON and synthetic screenshots, with source SHA fingerprints.

This **does not prove a real owner's staging credentials, live database
read-only acceptance or completeness of actual merchant receipts**. A
separately approved staging environment with a signed-in owner and unchanged
financial before/after fingerprints remains necessary before enabling
production. Never use this fixture as authority to merge/release.
