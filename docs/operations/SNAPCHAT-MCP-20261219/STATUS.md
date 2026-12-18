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
