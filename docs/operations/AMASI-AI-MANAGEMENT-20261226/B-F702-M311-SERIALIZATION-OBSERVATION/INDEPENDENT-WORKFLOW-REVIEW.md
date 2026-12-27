# Independent static review: M311 serialization workflow

Verdict: **PASS_STATIC_WORKFLOW_ONLY**. No material finding in the reviewed
workflow or its isolated own-fixture invocation. This is not an execution result,
a validator repair review, a hypothesis acceptance, or publication acceptance.

## Target and independence

Reviewed `release_checks/PROPOSED-WORKFLOW.yml`, 8409 bytes, SHA256
`9f3dfac7e7143b7e3074311d5ef069fc95a0599982abeb5c18eacc365489f41a`.
I authored the diagnostic probe; release_checks authored this workflow. This
review concerns orchestration, bindings, boundaries, and failure preservation.
Probe acceptance remains the separate shared_memory static review, report
`d152b62f888d1c69e5206045aa5ca5ddbdeaa34b34a557c48f038f81741a05df`.

Frozen author package authenticated independently: all 20 manifest members and
96853 bytes match their hashes. Author REPORT SHA256:
`6d9a32d7ef55cf0fbf84ed18dd51c1217abf5bca57059749c5eacc7d13b56a27`.
Author MANIFEST SHA256:
`5ca1b24117495509c4681ff8ba312fd95251cb2cab8def871a3071acac5de674`.
This includes STATIC-VERIFICATION, FROZEN-PAYLOAD, and the frozen fresh-ref/hook
receipt; no author conclusion was substituted for the checks below.

## Specification checks

- Exact repository, push event, and branch literal gate; contents:read only.
  No workflow_dispatch, secret references, production mutation, or additional
  workflow calls are introduced. Checkout is immutable M with depth1 and no
  persisted credentials.
- Subject HEAD `2364c6186b9d7c78938e2db895b367c15964e496` and tree
  `645a3fb1ba3eecf6e001738466a93023f0b87b7d` are asserted before invocation.
  Every orchestration Git read uses --no-optional-locks and clean tracked state
  is checked again afterward.
- Exact CPython3.11.18/ARM64 setup plus runtime CPython/version/Linux/aarch64
  assertions; this is GitHub-hosted standard ARM, not Emergent-native evidence.
- Probe fetched from immutable coordination commit
  `7f31fb7964dd07346c5a05de356792c4977d5b37`; its 9801-byte read limit and exact
  SHA256 `5e1c5f01a56b0c2aac1b1ca153e2457b3fe31ae627c0798a9945ae787f6e7fce`
  are checked before writing/execution. I independently read the same Git blob
  and confirmed its exact bytes/hash. No old175511/pure12/prefix experiment is
  included.
- One subprocess.run invocation, using -I -S -B and a new unused prefix, private
  canonical UUID evidence root, and a new probe-results child outside subject.
  The separately reviewed probe enforces canonical output parent/root before
  fixture writes. Standard runner paths and cooperating private UUID writers
  are the intended isolation model; this is not an adversarial-race proof.
- No guard, original validator, app-cache import, service, lease, build,
  deployment, provider, or financial operation is invoked. The only marshal
  decode belongs to the separately reviewed literal own-fixture experiment.
- No assert requires the filename-reference hypothesis to be true. Return0
  means observation completed, even if the hypothesis is false; it cannot mean
  a validator fix passed.

## Failure and raw-evidence handling

Initial empty stdout/stderr and NOT_STARTED status exist before checkout/setup.
The probe runs once with raw binary stdout/stderr files and STARTED status.
On return, status records the actual code and elapsed time, including exit2.
Postchecks preserve content/state failures with a separate traceback and rethrow.
The workflow exits with the probe's nonzero code; it has no continue-on-error or
retry. Upload-artifact uses always(), includes hidden files, and archives the
entire private root: frozen source/acquisition, environment, stdout/stderr/status,
generated actual/expected .pyc/.bin packets, raw diff JSON, and file inventory.

The 10-minute workflow cap is finite and unchanged by this review. As usual,
platform termination or failure before evidence initialization cannot be claimed
to guarantee artifact retention. Normal probe exit2 and postcheck exceptions
are covered statically; actual upload/CRC/digest remains for the original run.

## Independent hook and static checks

Read immutable Git YAML as data with PyYAML6.0.5, BaseLoader: M193 workflows and
main14 workflows. Rehashed all M42/main2 push-hook sources against frozen hook
receipts; the new branch matches none under conservative glob matching. No
workflow_run/check_run/check_suite/status/create chain exists in either source
inventory. This corroborates the author receipt at its recorded ref snapshot;
it is not a later remote-ref or executed-trigger observation.

Both embedded Python blocks parse under AST feature_version3.11. There is one
probe subprocess call and no old experiment, workflow_dispatch, or error waiver.
These local read-only parsers ran under Windows CPython3.13.15, not native3.11.
No workflow/bash step, downloaded probe, validator, test suite, or CI was executed.
No source, index, ref, workflow, permissions, app, or production state was changed.

## Remaining decision

Root may use this static review for its separate decision about committing and
running this exact isolated workflow. Native results, original raw artifacts,
and the causal serialization question remain unverified until that run. The
original failed M311 run and successful original CI157 counterevidence remain
unchanged; neither is a substitute for this new observation.
