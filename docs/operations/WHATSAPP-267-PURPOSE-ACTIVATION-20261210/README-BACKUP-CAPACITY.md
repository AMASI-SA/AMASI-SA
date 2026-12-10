# #267 backup capacity observation

The owner returned the stopped stage's exact error:
`BACKUP_RETENTION_CAP_REACHED`, with `NO_SWITCH_STARTED` and
`safe_to_resume_old_task:true`. No activation is reported.

The frozen old helper requires fewer than 20 ciphertext/partial files and a
counted size at most 3 GiB. The controller encountered this gate before its
own backup-service start. The latest retained backup also failed reuse, but
that preceding reason is masked by the capacity error. Physical disk fullness
and the specific count-versus-byte condition are not yet observed.

## Owner delivery

Download `delivery-retention/Inspect-AMASI-267-Backup-Capacity.py` to the same
Windows Downloads directory. This single file embeds the reviewed read-only
host observer and uses the existing strict-known-host SSH alias `amasi-ovh`.

- Bytes: 34,539.
- SHA256: `4c2419a28c4bf925f98dea6454b9c0568c490157078b0c50e6b767e2488a2836`.
- Run: `python -X utf8 -B Inspect-AMASI-267-Backup-Capacity.py --observe-only`.

The report includes the stopped continuation fingerprint, Windows counts and
all-file bytes, verification of the latest saved local ciphertext when present,
host counts/bytes/free space, latest reuse reason and prepared-journal shape.
No full private records, table counts, snapshot names or credentials are printed.
Progress markers distinguish local and host reads. `ok:true` means observation
completed; it is not an activation or recovery-readiness receipt. Windows ACLs,
full historical journal binding, all old off-host copies, and restore semantics
remain outside this diagnostic and are explicitly not attested.

No capture, export, retry, retention change, archive move/deletion, scheduled
task change, configuration change or publication operation is included.
Original helpers, limits, attempts, journals and accepted source remain intact.
Return the short JSON to select the concrete next repair. Do not rerun the
activation/continuation launcher or remove its stopped attempt.

## Verification

Root reran 14 focused host-observer tests with exit 0; the test output is retained
in `RETENTION-OBSERVATION-TESTS.txt`. Tests use synthetic root/environment while
checking real file metadata, hashing, changes, locks and privacy canaries.
An independent owner review and five narrow synthetic checks found no blocking
issue after the stopped-record output label was corrected. Actual Windows/OVH
execution is pending. The generated delivery differs from its reviewed owner
template only in two source-binding constants; AST comparison and embedded-byte
roundtrip passed. The build manifest retains exact template, host and delivery
hashes. No broad application test run or application code change was needed.

`RETENTION-RECOVERY-DESIGN.md` preserves the later recovery architecture as
WIP only. No archive selection, storage-policy extension or runnable recovery
has been chosen before the actual inventory. Root remains the sole external
writer and activation coordinator. Production changed by this checkpoint: no.
