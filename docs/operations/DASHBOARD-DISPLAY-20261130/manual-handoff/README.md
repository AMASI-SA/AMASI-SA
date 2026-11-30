# Manual Emergent handoff for dashboard PR #2230

Run only in **Emergent → Salla Analytics → terminal**, after the merged release checks and this helper's independent review have passed. This helper does not publish, merge, query a database, or change credentials.

| Identity | Exact reviewed value |
| --- | --- |
| Repository / PR | `AMASI-SA/AMASI-SA` / `2230` |
| Protected branch | `hotfix/prod-snap-meta-final` |
| Candidate branch | `fix/dashboard-refresh-tiktok-partial-20261130` |
| Source A | `0e36a8eb6191471b2cff0f98a53b2e13ac5761c1` |
| Intent B | `2accdbee964063c28edf71462ea1eb347c6426fc` |
| Previous production J | `38cab85bfa403a5e96939d0b918f2f53f6d07032` |
| Protected merge M | `5560fe3706ea78f8ae59b19565587abaf43ebe0c` |
| B / M tree | `f02ecfe2e0d15fbaf8d02d8e3cc2ca528bec9238` |
| Intent Git blob | `1c0cecbee5ce7df249be7df014d916d7e7a9df08` |
| Intent SHA256 | `9b3d23f37f802b9b0ad33abecb24b32df8b40ab8d12bcacb9a63b5c50e8c4da0` |
| Runtime | `rg5-8a226b7baeec44e425eedf72a7cd45ec7a2007fd5d55c5d41d25f3112d38847f` |

The two helper files must stay beside each other. Substitute their actual absolute directory if different from the example below. These files are separate from the completed #2206 handoff; never edit or reuse that old handoff receipt.

## 1. Prepare and prepublish

```bash
bash /tmp/manual-dashboard-2230/dashboard_2230.sh prepare
```

The helper checks the original guard first. It refuses every active or incomplete lease, including its own prior attempt. It also refuses dirty tracked files, the wrong branch, advanced/deleted candidate or protected refs, and a non-fast-forward checkout. The fast-forward preserves unrelated untracked files and stops on ignored-file collisions. The official adapter retains its documented cleanup of generated build outputs and dependencies.

After exact commit, tree, parent, intent-blob and raw-intent verification, it runs the configured official frontend build with `REACT_APP_BACKEND_URL=https://mezansalla.com`, the official frontend verification and package checks. Nonempty GitHub dispatcher markers are refused before the build. No lease is created until this rehearsal and fresh ref/guard checks have passed. It then creates its own lease and runs official `prepublish`.

Success prints `ready_to_publish: true` and a private `handoff.json` path. Full command stdout/stderr and proofs stay in the printed private `/tmp/dashboard-2230-…` directory. Failure stops without reset, cleanup, lease abort, retry or publication. If failure occurs after preparation, the owned lease remains for diagnosis; running prepare again does not take it over.

## 2. Publish once in Emergent

After `ready_to_publish: true`, use the normal Emergent production Publish/Republish control **once**. Wait for a **new `Deployment Succeeded`** entry. Record that new deployment's ID and the time the new success was observed, with timezone. It must be later than this helper's completed prepublish.

The old deployment `e1ca7dd` completed #2206 and cannot verify #2230. The helper explicitly rejects that ID. Platform status/ID/time remain operator-observed evidence; the helper cannot independently read or authenticate Emergent's UI record.

## 3. Verify the new deployment

Replace the factual placeholders with the printed handoff path and the new deployment's actual ID and observed success time:

```bash
bash /tmp/manual-dashboard-2230/dashboard_2230.sh verify \
  --handoff /tmp/dashboard-2230-REPLACE/handoff.json \
  --deployment-id REPLACE_WITH_NEW_DEPLOYMENT_ID \
  --deployment-succeeded-at REPLACE_WITH_ISO_TIME_AND_TIMEZONE
```

Time format example: `2026-11-30T18:00:00+03:00` (use the actual observed time). This records platform evidence; it is not another authorization request.

The helper requires its exact private receipt, actor, entire active-lease fingerprint, local M checkout and intent. It then runs the original `verify --url https://mezansalla.com` exactly once, followed by `status`. A later remote branch advance does not prevent closing this exact already-prepared and published lease. Completion requires **`verified=true`, `checks=3`, `active=false`**. Only the official guard closes its matching lease.

The compact summary includes repository/PR, source/merge/runtime and operator-observed deployment ID/time. It does not claim that the separate live financial reconciliation, employee permission dialog or private live chart acceptance has been completed.

## Synthetic verification — developer environment only

```bash
bash -n dashboard_2230.sh
python3 -B -m unittest -q test_dashboard_2230.py
```

The tests replace command execution in memory and use one isolated temporary Git repository. They never run either action against `/app`, a real remote or production. The production CLI has no test mode, alternate app path or bypass flags.
