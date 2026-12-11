# Evidence-only bytecode recovery handoff

This helper is outside the frozen A/B release and must not be deployed. The
release owner has not run it on the actual `/app`. It addresses only the two
untracked generated files previously observed inside
`/app/backend/__pycache__`. Their names and hashes have not yet been observed.

## Authoritative host checkpoint

- `/app` was fast-forwarded to `d0ba4565b3e2244de9d92ccf15bcfb77f3c00eaf`,
  with tree `763e8735285d572f0480c724824914e6e6cd6a56`, tracked files clean and
  unrelated untracked files preserved.
- The first actual-host adapter invocation exited 1 before the frontend build:
  the release manifest rejected the generated `__pycache__` directory.
- The attempted rename into `/tmp` failed with cross-device error `Errno 18`.
  **No files moved, and no second build ran.** VSCode then lost its connection.
- No release lease, publication, source flags, private grant or financial
  write occurred. Production branch merge is complete; website deployment is
  not complete.

## Run only after the actual Emergent session is restored

Copy the exact reviewed `copy_generated_bytecode.py` from this evidence
checkpoint to `/tmp/mezan-source-bytecode-recovery-2344.py` on that host. Keep
it outside `/app` and verify its file SHA256 against the handoff. Do not check
out this evidence branch in `/app`.

First run the read-only inventory and inspect its two filenames, metadata,
SHA256 values, exact HEAD/tree and `inventory_sha256`:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B /tmp/mezan-source-bytecode-recovery-2344.py inventory
```

This step creates no backup or lease, and removes nothing. It requires the
existing official guard operation-lock file, calls official `status` with
bytecode disabled, then holds that same operation lock while checking that
the lease directory remains absent. The helper refuses another HEAD, tree,
branch, tracked edit, tracked cache file, symlink, subdirectory, hard link,
non-bytecode name, unexpected member count, or extended metadata it cannot
preserve.

Only after the release owner has reviewed that fresh inventory, run the
separate bounded recovery with the exact returned digest:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B /tmp/mezan-source-bytecode-recovery-2344.py quarantine --expected-inventory-sha256 '<inventory_sha256-from-the-reviewed-first-command>'
```

The placeholder fails closed until replaced. Recovery takes a fresh in-memory
stat/hash snapshot and requires the exact inventory digest. Both bytecode
files are copied into a new private directory under `/tmp`, retaining relative
paths, contents, mode, UID/GID and access/modification times. The private
manifest also records original device/inode/ctime metadata. It verifies both
copies and the manifest, fsyncs files and directories, then rechecks the
source before removing only the two named original files. It uses no rename
across filesystems and no recursive deletion. The empty cache directory is
removed with `rmdir`; unrelated files and backend `.env` are never targets.

An interrupted or refused operation can leave a private backup and, if drift
occurred after the first unlink, one removed source file. The result reports
the backup path, verification state and exact removed paths. Preserve that
backup; inspect the result rather than rerunning automatically. Unknown/new
members are never deleted.

Run while no other build or helper is touching the backend cache. The shared
operation lock serializes official release lifecycle operations; it does not
freeze an arbitrary writer that ignores that lock. Repeated stat/hash checks
detect observed drift but are not a filesystem transaction with such a writer.

The helper does not build or change flags. After a successful recovery,
recheck the official inactive guard, exact checkout and unrelated files, then
resume the unchanged configured adapter (`frontend/yarn build`) with
`PYTHONDONTWRITEBYTECODE=1`, the reviewed public origin and the documented
GitHub dispatch markers absent. The frozen release identity and artifact must
still match before any later prepare/prepublish/publish.

## Focused local validation

```bash
python3 -B docs/operations/ERP-SOURCE-HOOK-2344/test_copy_generated_bytecode.py
```

Twelve synthetic filesystem tests passed, including real cross-filesystem
copy between two distinct devices, stable read-only inventory, exact digest,
preserved contents/metadata, failed second copy, source drift before deletion,
drift after the first unlink, extra members, links/subdirectories/non-bytecode,
active lease, tracked drift, and wrong HEAD. Tests preserve synthetic unrelated
files and environment sidecars. They do not inspect or mutate the real `/app`.

An independent read-only review checked the copy-before-delete order, partial
removal handling and exact operation-lock/lease paths against the merged
official guard. It found no blocking issue; the concurrency limitation above
remains explicit.

The new Actions budget annotation reports that a job was not started. No new
CI verification is claimed for this evidence-only helper. Existing reviewed
source A/B and their already completed checks remain frozen and unchanged.
