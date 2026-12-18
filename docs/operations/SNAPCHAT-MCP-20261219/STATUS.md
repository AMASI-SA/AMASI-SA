# Snapchat MCP management — 2026-12-19

Task branch: `codex/snapchat-mcp-complete-20261219`, repository AMASI-SA/AMASI-SA.
Reviewed production starting point: `4773a2172` (PR #2517).
Production changed by this task: **no**. No advertising or financial writes.

Implemented: native MCP tools and file transfer; exact product search; Public
Profile diagnostics/reauthorization; lifetime/daily budget and native campaign
cap; account schedule/timezone; targeting/placement/bid controls; saved draft;
readback/reconciliation. See `docs/integrations/mezan-mcp-snapchat.md`.

Fresh verification completed before the first checkpoint:

- MCP authorization/file-native lifecycle: 14 passed, exit 0. Covers missing
  scopes/binding, disabled owner, signed-URL secrecy, unknown-write recovery,
  no duplicate upload, processing readiness, native write gates, country-option
  parser and interrupted-publication continuation.
- Frontend combined affected seven suites: 133 passed, exit 0. Windows runner
  used existing dependency installation through a local ignored junction and
  explicit Jest testMatch; this is not a governed release build.
- Profile/search/native media/connection suite: 115 passed, exit 0.
- Publication and management/settings suites: 204 passed, exit 0.
- `git diff --check`: exit 0.

Unresolved at this checkpoint: final integrated backend environment/bootstrap,
native custom-placement correction and current inventory proof regression,
fresh exact-commit CI, frozen v5 A/B release intent, remote production lease,
deployment and three-probe verification. No success is claimed for these.

Live read-only evidence: Mezan/Salla returned product 1632717766, SKU100,
service, active/sale, unlimited_quantity=true, quantity=null, price82.41SAR,
current image and customer URL. Both USD America/Los_Angeles and SAR
Asia/Riyadh ad accounts are visible. The actual profile403 cause still needs
provider/permission evidence; scope addition alone is not called a repair.

Next safe action: finish focused regressions, run combined suites and PR CI,
then follow the current repository v5 protocol and the user's mandatory
prepare/prepublish/verify gates. Never clear another owner's lease, reuse the
old intent, reset the shared workspace or run a paid acceptance ad.

## Integrated checkpoint

Draft PR: https://github.com/AMASI-SA/AMASI-SA/pull/2521.
First remote checkpoint: `87383ccbcba1ef3004c72731d35b1ac5c8cb8bc9`.

Fresh combined Snapchat backend: **406 passed**, exit0, 40.06s. A separate
existing MCP/Google/product boundary run: **148 passed,29 skipped**, exit0,
15.65s; skipped cases require their optional external-test setup. Fresh affected
frontend: **137 passed in7 suites**, exit0,15.287s. Custom placement uses explicit
CHAT_FEED+USER/CONTENT bundles for Saudi purchase optimization; no silent
placement changes. Current unlimited parent inventory no longer depends on stale
variant-details freshness when no variant is selected; tracked/variant guards
remain strict. Numeric Salla IDs remain owner-scoped.

The exact SKU100, service/unlimited, maleSaudi, total50-native-currency MCP
scenario passes through the real native draft/preview/approval/executor/readback
with a synthetic Snapchat HTTP transport for USD and SAR. Dedicated real-Mongo
variants are added to publication CI; they are not live ad acceptance.

Initial PR release readiness failed because production advanced to `a1946d3ae`
after the starting point; integrate the current production head before freezing
any intent. Initial settings-scope guard rejected the new MCP/search files;
the exact task paths are added to its allowlist, retaining its rejection logic.

Emergent project UI opened and exposes the existing Code view. Its VSCode
browser endpoint currently remains blank/unreachable. No remote guard command,
lease, workspace update, publish, permission change or paid ad was performed.
