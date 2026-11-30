# Manual Emergent handoff for unified release #2206

Run only in **Emergent → Salla Analytics → terminal**. This helper is bound to source `3e04b1babd496bd50b97b86c0782ad1eb8adedf2`, intent commit `eb7e2012d76efa82ad9c5c74d0fbaaf19e7bc958`, and protected merge `38cab85bfa403a5e96939d0b918f2f53f6d07032`.

The two helper files must remain beside each other. Use their actual absolute directory in the following commands.

## 1. Prepare and prepublish

```bash
bash /tmp/unified-2206-manual-handoff/unified_2206.sh prepare
```

The helper first checks the original guard. It refuses any active or incomplete lease, dirty tracked files, the wrong branch, changed/deleted candidate or protected refs, or a non-fast-forward checkout. It preserves unrelated untracked files; a conflicting ignored file also stops the fast-forward. The official adapter retains its documented cleanup of generated build outputs/dependencies.

It rejects any nonempty GitHub dispatcher marker before running the configured build with the reviewed public backend URL, then the official frontend/package checks. Only after these pass and fresh refs/guard checks succeed does it create its own lease and run official `prepublish`. It prints `ready_to_publish: true` and the private `handoff.json` path. Full command stdout/stderr and proofs remain in the printed private `/tmp/unified-2206-…` directory.

If anything fails, stop and inspect the named logs. The helper does not reset, clean, abort a lease, retry, change credentials, or click Publish. An existing lease—even one created by this helper—causes a new prepare to stop.

## 2. Publish once in Emergent

After `ready_to_publish: true`, use the normal Emergent production Publish/Republish control **once**. Wait for a **new `Deployment Succeeded`** entry. Record that deployment's ID and its success time with timezone. The success must be later than this helper's prepublish.

## 3. Verify that new deployment

Replace the three factual placeholders with the printed handoff path and the new deployment's actual ID/time:

```bash
bash /tmp/unified-2206-manual-handoff/unified_2206.sh verify \
  --handoff /tmp/unified-2206-REPLACE/handoff.json \
  --deployment-id REPLACE_WITH_NEW_DEPLOYMENT_ID \
  --deployment-succeeded-at REPLACE_WITH_ISO_TIME_AND_TIMEZONE
```

Time format example: `2026-11-30T15:00:00Z` (use the actual observed time). This supplies platform evidence, not another authorization request. The helper labels that status as operator-observed; it cannot read Emergent's UI itself.

The helper checks the exact owned actor and full lease fingerprint and pinned local checkout, then runs the original `verify --url https://mezansalla.com` exactly once and `status`. A later remote branch advance does not prevent verifying this already-prepared and published lease. Completion requires **`verified=true`, `checks=3`, and `active=false`**. The original guard closes only its unchanged matching lease. The compact final summary includes source/merge/runtime, the observed deployment ID/time, and private evidence paths.

No database queries or financial writes are performed by this helper. It does not turn the still-incomplete weekly financial reconciliation or the separate live chart/permissions checks into accepted evidence.

## Synthetic verification (developer environment only)

```bash
bash -n unified_2206.sh
python3 -B -m unittest -q test_unified_2206.py
```

These tests replace command execution in memory and use one isolated temporary Git repository. They do not run either action against `/app` or a real remote. The production CLI has no test mode, alternate app path, or bypass flags.
