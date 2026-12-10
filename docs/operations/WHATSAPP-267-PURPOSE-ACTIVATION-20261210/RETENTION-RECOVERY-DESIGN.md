# #267 retention failure: reviewed recovery architecture

Status: **WIP design only; no recovery or retention operation implemented or authorized by this document.**

Task: `WHATSAPP-267-PURPOSE-ACTIVATION-20261210`.
Repository: `AMASI-SA/AMASI-SA`.
Operations branch: `codex/whatsapp-267-purpose-activation-20261210`.
Verified source baseline: `41d363a1b4b93f52c979832cc3aedbc92029bb80`.
The operations branch is archival evidence, not an application deployment source.

## Actual owner evidence and its limits

The renewed owner passed cached-release verification, host frontier admission,
and `prepare`. It stopped at `capture-prior-backup`, before task disabling or
activation. The owner's bounded record read returned:

```json
{"stage":"capture-prior-backup","ok":false,"reason_code":"NO_SWITCH_STARTED","failure_reason_code":"BACKUP_RETENTION_CAP_REACHED","safe_to_resume_old_task":true}
```

The earlier printed continuation receipt also returned
`activation_requested:false`, `activation_performed:false`,
`activation_outcome_unknown:false`, `prior_windows_task_resumed:false`, and
`retry_permitted:false`. No actual execution timestamp was supplied.

The exact code path in `activate267_host.py:capture_prior()` first tries a
fresh source/image-matched archive. If that validation fails, it calls
`old.capacity(*old.spool_usage())` before starting the backup service. The
direct `BACKUP_RETENTION_CAP_REACHED` code identifies that capacity check:
failure inside the systemd start operation would instead be wrapped as
`PRIOR_BACKUP_CAPTURE_FAILED`. This invocation therefore did not reach its own
backup-service start command. This does not exclude concurrent timer writes.

No actual host or Windows inventory has been collected by this design audit.
The error alone does not distinguish the count limit from the byte limit,
identify eligible archives, establish off-host copies, or select a repair.

## Non-negotiable constraints

- No deletion of backups, incomplete ciphertext, records, metadata or journals.
- No increase of existing backup count/byte bounds and no monkeypatch of
  guards, constants, predicates, imports or outcomes to evade those bounds.
- No automatic rerun of the original activation or renewed continuation.
- No rewriting or removal of the failed continuation record or original
  activation record, completed purpose attempt, transfer or pairing journal.
- No replacement of the accepted release, source, controller, image or bank.
- No new purpose generation, arbitrary paths or unrelated service changes.
- No fabricated success, updated old proof timestamps, or skipped live pairing.
- Any proposed reversible archival operation is a new, explicit, bounded
  operational contract. It requires actual inventory, review, verification,
  and its own retained evidence before it can be selected. Moving files to make
  a guard stop counting them is not sufficient evidence of safe retention.

## Source contracts

The audited source is retained under this operations directory:

| File | Contract |
|---|---|
| `Continue-AMASI-267.py` and delivered `Continue-AMASI-267-Renewed.py` | Exclusive Windows attempt, immutable original inputs, strict host proof, established activation/export sequence |
| `pair267_live_host.py` | Exact private journal inventory, original attempt/publication binding, six-hour publication/journal age, five live checks, 120-second pair gate |
| `resume267_postpurpose_host.py` | Earlier absent prepared-path admission; it must not be reused for the now-prepared frontier |
| `activate267_host.py` | Pinned original prepare, capture, preflight, activation and finalize controller |
| `host-source/helpers/routine_backup_active.py` | Active host spool and original retention limits |
| `host-source/windows/export_active_backup.py` | Existing off-host copy verification, destination limits and export acknowledgement |

Frozen hashes verified by this audit:

- Renewed owner, 49,809 bytes:
  `2c84600154339fdc60496650b9a8d77be363abfdaef034d0c98107a7e6679d28`.
- Original controller, 82,319 bytes:
  `6d91df2e1490649c5ae6b5d60eba7fa4fbab4b09806cb7ce8325363660b017df`.
- Old host backup helper:
  `3c21be7da64c7182c08a2343a329e5695ef8dc841de28c4fc655bf17bc99f048`.
- Old Windows exporter:
  `1f3526407f31c981702ac06b0a856dfee509804ce384a208d92b362c3358290b`.

### Original prepare is idempotent after successful preparation

`prepare()` validates `old_profile()`. If the inactive profile already exists,
it reads its manifest, calls `verify_prepared(manifest)`, and returns. It does
not rewrite the prepared tree on that branch. `verify_prepared()` recomputes
generated helpers from authenticated original sources and checks their exact
bytes, receipt, worker closure, runtime template and maintenance units.

This does not make the renewed owner rerunnable: both its `load_inputs()` and
`execute_continuation()` require the continuation attempt path absent. The
old post-purpose `absent_frontier()` also deliberately rejects existing
prepared profile/helpers/Meta paths. Those admission rules describe an earlier
frontier and must remain intact.

### The two journals serve different purposes

The expected pairing/continuation journal is:

```text
/root/amasi-ovh-setup/continuation-267-e478f145-v1
```

Before pairing, its exact members are:

```text
lock
begin.json
begin-complete.json
```

The separate activation switch journal must still be absent:

```text
/srv/amasi/chatwoot/unified-267-activation-e478f1454ec6c8b28a5c9eb51e39ac53baf847dc
```

The presence of the first does not contradict `NO_SWITCH_STARTED`.

## Required read-only inventory before choosing a retention operation

### Host

Authenticate the expected machine and pinned active backup helper before
reading `/var/lib/amasi-chatwoot-active-backup`. Read aggregate metadata with
bounded output; do not print complete private backup records, internal table
counts, inventories, credential contents or raw service logs.

Establish:

1. Exact total and separate complete/partial ciphertext counts and byte totals.
   The old helper counts names ending `.tar.age` or `.tar.age.partial` and
   requires count **less than 20** and counted bytes plus requested extra
   **at most 3 GiB**. Every spool entry must be a regular, root-owned,
   single-link file and not a symlink.
2. Whether count, bytes or both currently violate the original gate; also disk
   free space and space required for a new capture, off-host export and any
   proposed preserved archive copy.
3. Which ciphertext files have valid sidecars, matching sizes and digests, and
   accepted source/image/scope. Historic profiles must be distinguished from
   the current profile without treating them as invalid or disposable.
4. Current `metadata.latest.json` and `export.latest.json` bindings and freshness,
   reduced to safe status/age/count information. Keep exact private identifiers
   and hashes locally if needed for a later concrete plan.
5. Existing complete/partial/orphan relationships and any protected recovery
   anchors. Do not infer that an incomplete file is safely removable.
6. Backup timer/service state and capture lock availability. A fresh inventory
   must detect concurrent changes before any later mutation.
7. Exact prepared profile and pairing journal frontier, as described below.

### Windows

The original export destination is:

```text
C:\Users\amasi\AMASI-OVH-Recovery\chatwoot-active
```

The existing exporter counts `.tar.age` files and names containing `.partial-`.
It sums **all** destination file bytes, requires count **less than 20**, and
checks total plus incoming ciphertext plus **128 KiB** metadata reserve against
**3 GiB**. Therefore host capacity relief alone may leave the next off-host
export blocked.

Privately establish:

1. Owner-private ACL/path regularity for the destination and relevant files.
2. Complete/partial counts, all-file byte total, free disk space and projected
   capacity for the prior and successor exports.
3. Which exact host archives have existing local ciphertext and sidecar copies,
   with full byte-size and SHA256 verification. An export receipt alone is not
   evidence that the local ciphertext still exists and matches.
4. Existing local partial exports or orphan sidecars; preserve them pending
   explicit review.
5. Current `AMASI-OVH-Chatwoot-Active-Backup` task exactly matches the original
   saved definition, is enabled and `Ready`, and uses the old pinned exporter.
6. Original parent/old Windows helper hashes and absence of successor helper
   directory `chatwoot-v2-267-e478f145`.
7. Full failed continuation record read and validation locally without uploading
   its full contents. Return only sanitized structural/binding status.

The actual diagnostic output must decide the next operation. This design does
not select archives, an archive count, a destination, a retention horizon or
any policy extension.

## Strict admission for a new recovery owner

A new, separate one-time recovery owner must privately validate the failed
record at:

```text
%LOCALAPPDATA%\AMASI\OVH-Setup\chatwoot-migration\activation-267-e478f145-continuation-v1.json
```

The expected top-level field set has 19 members:

```text
schema, source_sha, supplement_package_sha256, publication_sha256,
original_record_sha256, purpose_attempt_sha256, transfer_sha256,
attempt_id, started_at_unix, phase, activation_requested,
activation_performed, retry_permitted, host_begin, prepare,
capture-prior-backup, reason_code, prior_windows_task_resumed,
activation_outcome_unknown
```

There is no top-level `ok` in the saved record; it belongs to the printed
receipt and nested results. Require strict scalar types, exact field sets and:

- All original source/package/publication/transfer/record bindings match.
- `phase == "capture-prior-backup_requested"`.
- Top-level `reason_code == "NO_SWITCH_STARTED"`.
- Activation requested/performed/unknown, prior task resumed and retry permitted
  are all exactly false.
- `host_begin` is a complete valid successful original admission/begin receipt.
- `prepare` is exact-source/image `PREPARE_PASS`, non-activating, safe prior,
  and contains its saved inactive-profile SHA256.
- Capture is exact-source/image, failed with `BACKUP_RETENTION_CAP_REACHED`,
  `NO_SWITCH_STARTED`, non-activating, safe prior, and partial-state-retained
  false.
- No later-operation fields, pairing result or activation result exist.

Use a new exclusive recovery record path. Bind the complete old failure bytes
by SHA256, keep them immutable through all later operations, and preserve all
existing original immutable inputs. Do not update the old failure record into
a resumed/successful record.

## Host admission and exclusive recovery claim

A new reviewed prepared-frontier admission must authenticate the original
20-file program and frozen source dependencies, then verify:

1. Pinned host identity, old runtime/profile and active service expectations.
2. Absence of the original activation switch journal.
3. `verify_prepared()` success and inactive-manifest hash equal to the successful
   saved prepare receipt; all generated helpers/units remain exact.
4. The existing pairing journal through unmodified `pair.Journal(...)` using
   the same original attempt ID, original activation-record hash, publication
   bytes/digest and `pair.BASE_FILES`.
5. Rebinding and unchanged verification of the original private credential
   snapshot through `pair.rebound(...)`.
6. A new separate recovery journal absent before an exclusive claim, with the
   exact failed-record digest and journal bindings retained.

Do not add recovery files to the existing pair journal: its original exact
inventory must remain valid. Do not call `pair.begin()` again and do not call
the old absent-frontier admission. A successful initial admission does not
replace fresh checks at each later operation.

If comparing the owner-returned begin receipt with the journal's saved
`begin-complete.json`, do not assume byte equality of final completion time:
the frozen `begin()` function writes its receipt, then updates its returned
completion timestamp during finalization. Use the original receipt validation,
exact stable bindings and legitimate timestamp ordering.

## Continuation after separately verified retention relief

The new recovery program must retain exclusive attempt semantics and use the
existing downstream operations in their original order:

1. Original `capture-prior-backup` and verified result.
2. Original prior off-host export and actual local ciphertext verification.
3. Original `windows-bundle` and `preflight`.
4. Original five-check live pairing.
5. Disable the unchanged original Windows task.
6. Original activation inside the unchanged pairing activation gate.
7. Mounted purpose/runtime proof.
8. Install successor Windows helpers and switch task while disabled.
9. New off-host export.
10. Original finalization, including loaded real34/Meta/backup proof.
11. Enable the successor Windows task.

Reuse the **same original continuation attempt ID**, publication and original
activation-record hash for the unmodified pair/activate/mounted host controls.
The existing journal is then advanced by its own reviewed operations, not
recreated. Keep the original 120-second pair-to-activation gate unchanged.

Do not monkeypatch `ATTEMPT_NAME` or call the old `execute_continuation()` with
fabricated begin/prepare responses. Implement an explicit recovery state
machine with its own record and strict admission, reusing authenticated pure
validators and unchanged original operational helpers as appropriate.

The recovery admission lock must not be held across a separate invocation
that needs the same original controller/backup lock. Established operation
locks and exclusive persistent intent records must remain effective; an
unknown transport outcome always requires review, not an automatic retry.

## Freshness and expiry

`pair.Journal` enforces both publication freshness and a maximum six-hour age
for the retained begin journal. The current renewed proof's observed deadline
is **2026-12-10 19:43:54 UTC / 22:43:54 Asia/Riyadh**. The exact current time
must be checked again before execution and at the existing gates.

If either freshness bound expires, this same-binding design stops. Do not
edit begin metadata or old proof timestamps, substitute a new proof into the
old journal, or weaken its maximum age. A later renewal would require its own
reviewed binding transition preserving the old evidence.

## Verification required before any runnable recovery delivery

Focused tests must demonstrate rejection of a later phase, changed/extra
record fields, unknown outcome, altered prepared profile, extra journal files,
credential snapshot drift, expired proof/journal, duplicate recovery claim and
changed task. They must verify old records remain byte-identical, the unmodified
pair gate is called, no disable precedes capture/export/preflight/pair success,
and task enable follows the original complete final proof. Retention operations
need separate meaningful failure/recovery tests after the actual plan exists.

This document is a read-only source audit and architecture. No production,
Windows, SSH, backup, activation, retention or configuration action was
performed by its author. No tests of a new recovery implementation are claimed.
Root is the sole external writer and activation coordinator; it must preserve
this design in the task branch and record the exact remote checkpoint.
