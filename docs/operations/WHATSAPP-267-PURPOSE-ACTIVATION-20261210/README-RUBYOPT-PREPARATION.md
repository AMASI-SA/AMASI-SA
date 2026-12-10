# CSA267 RUBYOPT preparation revision

This is a separate **operations revision**, `rubyopt-v1`, for the existing
accepted CSA267 release. It is not a new worker release or an activation receipt.
The reviewed Windows entry point prepares the new operational profile and runs
the complete existing preflight. It exposes no activation, finalization,
pairing, backup capture/export, archive replay or automatic retry operation.

## Actual cause

The owner's authenticated read-only environment observation passed all 24
stages. Both running app containers have 54 entries and 53 distinct keys.
The sole duplicate is exactly two equal occurrences of the reviewed literal
`RUBYOPT=-r/amasi-infra/ruby_proxy_route.rb`, explained by the reviewed env-file
and explicit creation override. There are no malformed keys, conflicting
duplicates or other duplicate groups. The canonical sanitized evidence is
`ACTUAL-ENVIRONMENT-267-RUBYOPT-IDENTICAL.json`.

The correction permits precisely that second occurrence. It retains occurrence
counts for every environment key in normalized profiles, so adding or losing a
duplicate remains a profile change. Other duplicates and a third RUBYOPT remain
rejected.

## Immutable release and parent

| Identity | Value |
| --- | --- |
| CSA source | `e478f1454ec6c8b28a5c9eb51e39ac53baf847dc` |
| Accepted image | `sha256:d727602b773a1e8836adbf749e71ea3bbc78e8a821de2f5c99749a9dd0b71d96` |
| Accepted receipt | `3da2dfdf1783db89791f5e74aa4051dba77ee2c9480831eb68a6fe6353ac5bf4` |
| Parent prepared profile | `213a619d65029366f2bb051f248241d457dcd5c720727bffcec0c8756a67d7fd` |
| Stopped Windows recovery record | `2d68ff3e0de90aab089743acac0388e6ee151d1ab1e4467ea859efc106e29ac3` |
| Original operations ZIP | `f43430f8b96fe8c333dae7fc43d480715b0ce3d10e35bdf6feba44c2d20947bb` |

The 101-file worker, real approved34 bank binding, normalized runtime template,
old program/profile/helpers, shared locks and original switch journal are
preserved. The accepted large release archive is reused from its original
verified cache. The new controller authenticates and verifies the exact parent
profile before generating or accepting the versioned profile.

The new 20-member package changes only `activate267_host.py`,
`helper267_build.py`, `meta267_host.py` and `catalog_refresh267.py`. It recomputes
all seven host helpers, three Windows helpers, three maintenance files and two
maintenance units from authenticated source. Maintenance-manifest hashes alone
cannot authorize different file contents.

## Owner delivery

The final files and their exact hashes are listed in
`delivery-rubyopt/AMASI-267-Rubyopt-Preparation-Build.json`.

Place these two files in the existing Windows Downloads directory:

- `Prepare-AMASI-267-Rubyopt-Revision.py`
- `AMASI-267-Rubyopt-Revision.zip`

The existing reviewed `Inspect-AMASI-267-Environment.py`, its preflight
diagnostic dependency, original activation owner/package and stopped private
records must remain in their existing locations. Their exact bytes are checked
before dispatch. The new owner uses only their read-only admission interfaces.

After verifying both new download hashes against the build receipt, run:

```powershell
python -X utf8 -B "$env:USERPROFILE\Downloads\Prepare-AMASI-267-Rubyopt-Revision.py" --prepare-reviewed-rubyopt-revision
```

The owner creates a distinct exclusive local attempt directory
`rubyopt-267-e478f145-prepare-v1` under its existing LOCALAPPDATA migration
directory. It sends authenticated source on SSH stdin, prints a local elapsed
waiting marker every 30 seconds and saves a bounded final receipt. A transport
failure reports an unknown preparation outcome and blocks replay. It never
resets an old record or reuses the stopped launcher's attempt.

The host authenticates the original 20-member program, existing locks, parent
profile, current identical-RUBYOPT provenance and fresh acknowledged prior
backup and the unchanged prospective retention-capacity gate before claiming
a new namespace. The backup must still satisfy the
original 7,200-second limit. Expiry is a stop before host namespace creation;
this operation does not silently capture/export another backup.

Success means `prepare_passed=true`, `preflight_passed=true`, old-record
readback verified, and the new profile hash recorded. It does **not** mean that
WhatsApp has switched. Return the final owner JSON before any later command.
On interruption or rejection, retain both the local and host attempt records.

## Reproduction and verification

All reproduction inputs are retained on the dedicated operations task branch,
including the pinned original operations ZIP. From this document's directory:

```bash
python -B -m unittest discover -s . -p 'test_*rubyopt*.py' -v
python -B build_prepare267_rubyopt_owner.py --output delivery-rubyopt
```

The generator authenticates its source inputs, binds one literal revision
contract into the receiver and only the documented constants into the Windows
template. The generated code reverses byte-for-byte to those templates after
the bindings are removed. Exact test counts and independent-review state are
recorded in `RUBYOPT-REPAIR-STATUS.json` and the final test receipt.

## Next activation gate

The original signed-pairing module pins the earlier Mezan deployment. The
reported #2340 deployment has a different source and runtime identity. Its
actual official verifier output/hash, publication identity and fresh
product-commercial/sales-handoff capability evidence must be reconciled in a
separately reviewed pairing continuation. A timestamp-only renewal of the old
proof is not valid. The request is recorded in the root-owned CSA271 comment
7592222506; no second Mezan publication is requested.

CSA274 and the newer rich-catalog work remain separate accepted/draft successor
paths. Their source or receipt is not substituted into this immutable CSA267
profile.

Root remains the sole external operational writer. This task has not changed
Production, created a Release Guard lease or performed an OVH activation. The
exact recoverable branch head is recorded in the owned coordination comments;
the task status intentionally does not embed its own resulting commit SHA.
