# R3-CLOCK-01 — WIP review

Source `fe107a42da8c8c47d2048800253d9ed822ef5a9b` / tree `f933a6fc53550ef53705d09dc478045b8d90aa92`; parent RED `ea2a4255ac1fae0b9fea0bf0e726ccbc77fc7eee`, base `8b5569ae2e08ea9294215f5b9b6843aee44ed5a8`.

The production hook froze its entry-time clock into the inner final fence. Live `now=None` now stays live, with existing validators reapplied after Mongo waits/retries/account lookup and after a successful CAS. An explicitly supplied test time remains fixed.

Only two source paths differ: authority product25+/8-, existing authority tests118+. All other product AST is unchanged. **activate and reserve_native_action are not changed by this final-dispatch repair. R3 activation, the evidence producer bridge and a physical hard spending cap remain incomplete.**

Real disposable local Mongo RED:20F+4P/0E/0SKIP, all20 failures DID NOT RAISE through the production hook. Identical tests GREEN:24P. Related run:66P+2 explicit TikTok-fixture skips, then only those same two cases2P after supplying the owned test URI.68 unique related cases passed across those captures; this is not relabeled as one68P run. No source/test byte changes between GREEN captures.

Late successful CAS tradeoff: if the clock boundary is discovered after CAS, dispatch is refused and dispatch_claimed plus its reservation remain. No refund/cancellation is introduced. Current not_dispatched reconciliation cancels only reserved claims; this conservative late-claimed case may therefore need a separately designed native/owner recovery path.

All tests used owned loopback Mongo27631 and UUID databases, no production .env or provider connections. Local Windows/Python3.13/Mongo8.0.12 evidence is separate from Linux CI. Original setup errors and the two skips are preserved, classified, and not counted as product RED or silently removed.

A3/B3, cap, permissions, provider logic, activation endpoints and refund logic remain unchanged. No PR, merge, publication, lease or Code/Emergent operation. Full commands/bytes/JUnit/audits are retained in the evidence packet.
