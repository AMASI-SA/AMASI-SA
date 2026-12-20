# Isolated worker compatibility — WhatsApp outreach #2537

This integration follows the default-off feature in PR2539. It must not be
merged before that feature; it is not an independent deployment or activation.
The final governed v5 source and reviewed intent must contain both changes.

The shared worker startup adds exactly one import and one named asyncio task
for `whatsapp_outreach.worker.run`. The task performs no sends unless its
persisted owner setting, consent, callback, release identity and budget gates
pass. Financial posting, monitoring, advertising and other legacy jobs retain
their exact prior AST. The existing monitoring hook is still checked exactly.

The compatibility assertion verifies the outreach statements before removing
them from the AST comparison. The original legacy-job digest remains
`7d2c11c400f03868da608ec638e1fe0a9c3b3004a026cbb580449f4ca0781db5`.
The writer-boundary workflow still rejects every path outside its existing
monitor-only rules. Only its exact shared-startup blob pin is advanced to
`b8e730ab3cf860f9fd09e7dc0545861f2ea463a7`; no path allowlist is broadened.

The reviewed core source A1 is d1c612ea0ab722f77815c23e6c155945a777a052;
its intent-only child B1 is 5805274e074e1bbac5b7155ff30107a119e7c576.
PR2539 was normally merged as 39286d4666648cb554407687f72a7296c3098b04,
with a tree identical to B1. Both required and full Linux clean-clone v5
rehearsals passed for B1 (run50655553961). The frozen pair is unchanged.
Only this previously unfrozen integration was rebased onto that actual merge.
Its backend/frontend bytes match the earlier 90-test local acceptance;
current-head narrow boundary,148 backend tests with real Mongo,3 UI tests,
Linux build and governed source candidate remain mandatory separate gates.

The last read-only cloud /app guard status reported active=false at
2026-12-20T17:00:39.433851Z. No /app source update, lease, publication,
token transfer, live setting or customer send occurred. The Production Git
branch now contains the reviewed default-off core; deployed Production is
unchanged by this task. Next: accept and normally merge this integration,
freeze its exact reviewed candidate as a separate intent-only PR, then perform
the complete authorized v5 rehearsal/publication/proof before live changes.
Secure matching native-phone connection and fresh receive proof are still
required. Full feature gates/limits: WHATSAPP-OUTREACH-2537.md.
