# Observatory HTTPS worker operation

Tracking: #2673 / draft #2694. This integration retains the application's
managed storage and puts browser execution in independently supervised worker
processes. It changes no operational collection, existing monitor, deployment
guard, application credential or hosting resource configuration.

## Native owner pairing

The interface is closed until a native owner explicitly approves a policy and
enrolls a worker. Ordinary page-write grants do not confer enrollment authority.
Mobile, delegated, service and advertising-review identities cannot administer
this binding. Native session validation and browser CSRF checks remain active.

1. Keep the full execution configuration outside every checkout. On the worker
   host, `worker configure` exports only a minimal policy descriptor to a private
   file. It performs no network/database access or credential issuance.
2. In the observatory's worker-link panel, the native owner selects that file
   and explicitly approves the expected revision. Selectors, interpreter paths,
   credentials and full execution configurations are rejected by the panel and
   server. The private projection retains destination policy and schedule only.
3. Download the approval descriptor to private operator storage. It binds the
   canonical HTTPS origin, owner-bound policy reference, monotonic epoch and
   combined configuration digest. Copy it through the approved private channel
   to the worker host; it is never committed or attached to a public issue.
4. On that host, use the source's `WorkerCredential.generate()` once. Persist
   `private_record()` directly to an owner-only regular file; do not print it.
   Export only `descriptor(policy_ref)` to a separate private pairing file.
   That descriptor contains a verifier, never the raw credential. Upload it in
   the native owner panel and confirm enrollment. A worker cannot enroll itself.
5. Supply the external worker with `COMPETITOR_OBSERVATORY_API_ORIGIN`,
   `COMPETITOR_OBSERVATORY_APPROVAL_FILE` and
   `COMPETITOR_OBSERVATORY_TOKEN_FILE`. The origin must match the downloaded
   approval. The two files must be small, regular, non-symlink files outside
   the checkout; POSIX ownership/permission checks reject shared access. Keep
   `COMPETITOR_OBSERVATORY_CONFIG` outside the checkout as well.
6. After the release and binding gates pass, start separate `preview-serve` and
   `serve` roles under the approved supervisor. Use `once` for a single manual
   verification round. The native owner adds sources through preview/create or
   batch selection. `seed`, owner-selection and schedule-override flags fail
   closed. No external Mongo connection or application JWT is accepted.

The worker authenticates only with its dedicated bearer over verified HTTPS;
redirects, cookies and environment proxy inheritance are disabled. Its browser
child receives the selected profile and bounded task, not the credential or
application/database environment. Enrollment stores only the verifier in four
fixed owner slots. Identities expire after 90 days and may be revoked from the
owner panel. Metadata describes authorization, not a live connection.

Changing an approved policy creates a new owner-bound epoch/reference, even
when its digest returns to an older value. Download a new approval and use a
fresh credential/pairing file. The old credential has no current-policy
authority. Approval rejects while an exact live task/mutation is held; an
interrupted pending update resumes only the same update, never a timeout-based
automatic activation. Revocation and inspection remain available when policy
loading is unavailable.

## Task and publication authority

The authenticated worker has only probe, preview and collection capabilities.
`/api/competitor-observatory/worker` accepts bounded claim, heartbeat and result
operations. It has no owner selector, arbitrary URL fetch, database query,
collection name or executable payload. The server selects the authenticated
owner's durable jobs and the server's approved schedule. Repeated claim keys
recover the same task without extending its original deadline.

One owner-control document has six fixed authority slots (two each for preview,
collection and short native source mutations) and sixteen fixed retry records.
Remote round identities include the policy epoch, so A/B/A cannot strand a
current scheduled slot behind an old superseded run. Authority expires against Mongo server time and uses a generation, exact task,
attempt, token, policy epoch and digest. Native mutations release their retry
record immediately. Collection retains its original 1200-second intention
deadline; preview retains its original 210-second request deadline. Heartbeats
cannot shorten or revive an execution lease.

Preview additionally uses the existing two owner mailboxes and two global
execution permits. The 20-second permit lease is capped by owner authority and
the request deadline. Completed remote permits/receipts stay reserved for the
existing 60-second retention, including after an HTTP consumer disconnects or
copies the result. This deliberately produces bounded backpressure. The claim
path does not consume more authority records while those permits are full.
The keyed replay cache includes the monotonic epoch, preventing A/B/A reuse.

The server derives destination/scope/sort/completion from bounded observation
facts rather than accepting worker flags. Known page/cursor chains, captured
DOM identities/order, retirement ledgers, terminal observations and product
validation must agree. Missing or conflicting evidence is rejected/quarantined;
it cannot replace an accepted snapshot or produce movement alerts. These are
checks on observations from the trusted worker, not third-party attestation.
Observed component scope values are pinned in the source's definition.

Final publication requires an actual Mongo replica-set transaction. The same
transaction writes the exact active identity and owner-control fences, then
the accepted source pointer and durable receipt. This makes concurrent revoke
or policy changes contend on the same authority documents rather than relying
on an earlier authentication read. A source revision/pause, replacement
attempt, expired lease or different epoch also fences acceptance. No mock,
local-clock or direct-collector fallback is available for controlled owners.

An identical finished submission returns the committed receipt after ACK loss,
including through another app replica and after lease expiry while retained.
A different payload for that attempt is a conflict. Snapshot/content pointers
and alert identifiers are idempotent. Pending alert generation is durable and
retried without another browser execution. The first accepted snapshot remains
a baseline; historical snapshots are not fabricated. Superseded and incomplete
runs leave the last accepted comparison baseline intact.

## Verification and release

Synthetic verification covers the actual native JWT/session parser, page
permissions and CSRF middleware, local CA-verified HTTPS, two independent app
instances, isolated real Mongo, restart, lease takeover, owner/policy/revocation
fences, incomplete/replayed results and a TCP disconnect after commit before
the ACK. The test Mongo URI is explicit and loopback-only; tests use unique
databases with cleanup and no production fallback.

Source CI and the final candidate artifact must be freshly qualified after
integration. The 49-path comparison and older artifacts are historical
evidence. Follow the repository's current production release protocol and
coordinated window; this document does not authorize merge, publication,
production settings changes or activation. Live completion still requires
the exact release identity/critical hashes, first actual accepted observations
and reports, verified images/ranks/history, and preservation of current monitors.
