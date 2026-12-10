# Latest: retention cap confirmed by the owner

The owner returned the retained inner code `BACKUP_RETENTION_CAP_REACHED`,
with `NO_SWITCH_STARTED` and `safe_to_resume_old_task:true`. The current
checkpoint has a single read-only host/Windows capacity observer; see
`README-BACKUP-CAPACITY.md` and `RETENTION-OBSERVATION-STATUS.json`.
Actual capacity figures and a retention repair remain pending.

## Historical checkpoint before the inner cause was returned

# #267 continuation: prepare passed; prior capture requires diagnosis

Task: WHATSAPP-267-PURPOSE-ACTIVATION-20261210.

Repository: AMASI-SA/AMASI-SA. Operations branch:
`codex/whatsapp-267-purpose-activation-20261210`.
Resumed and verified remote baseline:
`ad80cdca4858939751e2a7e049334cf31321d68d`.
This archival operations branch is not an application deployment source.

## Owner evidence received on 10 December 2026

The owner ran the renewed delivery. Console markers confirm cached release
verification, host frontier verification, `PREPARE_PASS`, and then
`CAPTURE_PRIOR_BACKUP_RUNNING`. The final receipt is:

```json
{"activation_outcome_unknown":false,"activation_performed":false,"activation_requested":false,"ok":false,"prior_windows_task_resumed":false,"reason_code":"NO_SWITCH_STARTED","retry_permitted":false,"schema":"amasi267_owner_continuation_v1","source_sha":"e478f1454ec6c8b28a5c9eb51e39ac53baf847dc"}
```

This is owner-supplied console evidence; root has not read the retained private
Windows or OVH records. The execution timestamp was not supplied. The previous
expiry failure is historical and has been passed by this attempt.

## Exact source review

- Renewed owner: 49,809 bytes, SHA256
  `2c84600154339fdc60496650b9a8d77be363abfdaef034d0c98107a7e6679d28`.
- Original host controller: 82,319 bytes, SHA256
  `6d91df2e1490649c5ae6b5d60eba7fa4fbab4b09806cb7ce8325363660b017df`.
- `execute_continuation()` stores the stage result under the literal
  `capture-prior-backup` key before raising its top-level reason. The inner
  `failure_reason_code` is the evidence required to select a repair.
- The host controller uses `NO_SWITCH_STARTED` when the old profile/services
  validate and the activation switch journal is absent. This is not the actual
  backup error code. It is distinct from the continuation admission journal.
- Windows backup task disabling comes later, after prior capture/export,
  preflight and live pairing. The returned `prior_windows_task_resumed:false`
  does not mean this path disabled the task.
- Prepare may have installed an inactive successor profile/helpers and the
  accepted image. Prior capture may reuse a fresh encrypted archive or start
  the existing backup service. No claim is made that backup-side files are
  untouched or that a fresh backup was captured successfully.

## Verification and limits

Root read the applicable AGENTS.md, current remote task head/commit and both
coordinator comments. Local STATUS and RENEWAL-STATUS Git blob hashes match the
remote baseline exactly. There is no local Git checkout; no local git-status
result is claimed. Remote checkpoint has no check runs, and no new PR, CI,
merge, application build or publication is part of this evidence-only update.

Two independent read-only source audits agree on the saved field, task sequence
and mutation frontier. No statically proven backup defect or specific failure
cause was identified. Source/activation packages and journals are unchanged by
this checkpoint. The small PowerShell readout is source-reviewed; it has not
been executed on the owner's Windows host. No new test suite is warranted for
this evidence-only step. Previously recorded 116-test verification remains
historical, not a claim that live capture succeeded.

## Next safe action

Run `Read-AMASI-267-Continuation-Failure.ps1` on the same Windows host. It reads
the existing continuation JSON and emits only nine selected scalar fields.
It does not SSH, activate, retry, modify scheduled tasks or remove state. Return
that short JSON. Do not rerun either continuation/activation launcher, remove
the continuation record or host journals, or repeat purpose provisioning.

If the inner code is `PRIOR_BACKUP_CAPTURE_FAILED`, the next evidence is the
backup helper's retained sanitized attempt result, correlated with the attempt
time; the timer may subsequently replace that latest result. Do not request
raw service logs or the complete private record as the first diagnostic.

Root remains the single activation coordinator. The exact new checkpoint SHA
is recorded in the existing CSA265 and Mezan2335 coordinator comments. Issue
1006 previously rejected additions at its 2,500-comment capacity; STATUS plus
these existing comments remain the recorded fallback. Peer acknowledgment is
not claimed.

Production changed by this checkpoint: **no**. The owner receipt reports no
WhatsApp cutover. Prior verified Mezan publication is preserved as history.
Actual signed OVH pairing, activation, loaded real34/Meta/off-host proof and
handset verification remain pending.
