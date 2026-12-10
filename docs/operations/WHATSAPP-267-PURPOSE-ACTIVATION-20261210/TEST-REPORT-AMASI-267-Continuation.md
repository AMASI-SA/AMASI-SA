# #267 continuation verification report

This report distinguishes tested continuation behavior from actual production observations. The final owner distribution is bound to the actual publication proof included with the delivery. OVH activation requires the owner's reviewed Windows execution and is not established by this report alone.

## Accepted sources

- Bot source: `e478f1454ec6c8b28a5c9eb51e39ac53baf847dc`.
- Bot image: `sha256:d727602b773a1e8836adbf749e71ea3bbc78e8a821de2f5c99749a9dd0b71d96`.
- Original activation package: `f43430f8b96fe8c333dae7fc43d480715b0ce3d10e35bdf6feba44c2d20947bb`.
- Mezan source A3: `63fc1ab62ca7dbb553ef0c822673f09e178fcfb1`.
- Mezan deployment M: `3de3df2dc2f4f524bcde1ec43cf44c2e3e712e10`.

The original owner/controller files and 20-member source package remain unchanged. The generated continuation differs from its reviewed template only in four package/publication constants; the builder checks both exact text and Python AST equivalence.

## Focused tests

| Suite | Passing tests | Evidence |
|---|---:|---|
| Continuation owner and Windows orchestration | 30 | Root rerun; independent API integration review |
| Live pairing and mounted credential continuity | 24 | Root rerun; independent review and regression reproduction |
| Post-purpose host admission | 17 | Root rerun; independent isolated closure run |
| Deterministic delivery builder | 16 | Root rerun; independent full rerun |
| **New continuation suites** | **87** | All passed |
| Unchanged original owner | 16 | Independent isolated closure run |

The independent closure audit copied 35 explicitly listed files into a new temporary directory, removed inherited `PYTHONPATH`, and ran isolated Python. Owner30 + pairing24 + admission17 + original-owner16 passed together, totaling87. This is the same selected test coverage above, not an additional set of unique tests. The builder adds16 unique tests, giving103 across the five suites.

These are synthetic host and Windows tests. They do not prove actual SSH reachability, live signed pairing, customer messaging, or production activation.

## Boundaries established by tests and review

- Exact original failed record, complete purpose attempt, retained encrypted transfer digest, accepted release cache and original Windows task must match before a new exclusive continuation attempt is recorded.
- Read-only host admission binds the original20 files, accepted101 worker files, predecessor90 files, the exact6-entry stage and completed4-file purpose journal. All ten protected credential files enter a private continuity snapshot.
- Live pairing is bounded to one health GET and four exact empty-object POSTs. Normal TLS verification is required; redirects, ambient proxies and retries are absent. Positive authentication can write nonce/rate bookkeeping, but fixed invalid/empty business requests create no handoff, order or financial record.
- Journal phase schemas, types, counts and chronological bindings reject incomplete or contradictory receipts. Source file identities and content are rechecked across SSH stages.
- The 120-second pairing freshness requirement is checked again after local rebinding and after the durable activation intent, immediately before the unchanged original controller is invoked.
- The existing root-owned setup parent follows the original no-group/other-write invariant, including a safe0755 parent. The new continuation journal remains0700 and every journal file0600. Writable and symlink parents are rejected.
- The actual original controller's mounted-runtime comparison is exercised with synthetic adapters for all ten credential values. Mounted proof precedes Windows helper/task switching.
- Unknown SSH results retain the attempt and prevent retries. Actual original controller output is preserved even if the surrounding post-gate fails.
- The original final proof remains mandatory: real34 bank, exact runtime identity, Meta/ingress readiness, encrypted off-host backup, then successor Windows task enable. Handset verification remains false.

## Reproduce the selected suites

Extract the review archive and run these commands from its root with Python3.12 on Linux:

```bash
python -I -B -m unittest discover -s ops267 -p test_continue_amasi267_owner.py
python -I -B -m unittest discover -s ops267 -p test_pair267_live_host.py
python -I -B -m unittest discover -s ops267 -p test_resume267_postpurpose_host.py
python -I -B -m unittest discover -s ops267 -p test_build_continuation267_package.py
python -I -B -m unittest discover -s ops267 -p test_activate_amasi_267_owner.py
```

The archive preserves the fixture directory relationships, including the two public release JSON files one level above `ops267/`. It excludes real encrypted transfer data, credentials, private journals and the760MB release bundle. Do not execute activation/provisioning programs from the review archive.

## Coordination

The durable task branch is `codex/whatsapp-267-purpose-activation-20261210` in `AMASI-SA/AMASI-SA`. It records operations evidence and is not a production deployment source. Canonical handoff is the existing CSA issue265 comment7566277595 and Mezan PR2335 comment7569891483. Mezan ledger issue1006 rejected new comments because it exceeded GitHub's2500-comment limit; no successful ledger write is claimed.

## Actual publication and distribution

The owner-started Mezan deployment `89ccc0e2-fe3c-5319-b6f3-63daa2354e25` finished on10December2026 at04:01 Asia/Riyadh with new platform version `4de8ad0`. Root observed the official verifier complete successfully at `2026-12-10T01:16:34.961114+00:00`: exit0, three rounds,772 frontend requests per round, exact A3/M/runtime identity, and inactive ReleaseGuard afterward. The observed backend boot was `2026-12-10T01:01:18.644243+00:00`. The official stdout SHA-256 was `95d48d3e55a7406281e39c6df6de2278a5508791bc5f118f7359430ca59af484`.

Root then reloaded the authenticated owner capability route and observed exactly `{"sales_handoff_enabled":true}`. The observation was recorded at `2026-12-10T01:18:19+00:00`. Browser response headers were not inspected, and no such claim is made. The signed OVH probes will verify their own response contracts during continuation.

The actual canonical publication receipt SHA-256 is `974e16352ee2d81fb95625889e6303a35a9c00e45dd40384d5497e6094944a65`. The accepted builder ran successfully against that receipt, without network or activation, and produced:

| Artifact | Bytes | SHA-256 |
|---|---:|---|
| Continue-AMASI-267.py | 44,165 | `809dd89dc942742d7fa52d4c02501e7c45555bc9651badcfd4a68a5c85d23e48` |
| AMASI-267-Continuation-Package.zip | 134,090 | `0d0a8faaa7d7fd91e59547b23d3767483d856c6471f199d39082a3f71a1705fb` |
| AMASI-267-Continuation-Build.json | 2,118 | `07688e11aafe95d58534e02c4200f1d61e34f72d04e2c9a2dd8fcc76e756b8d4` |

The publication proof expires six hours after the official verification, at10:16:34 Asia/Riyadh on10December2026. The wrapper rejects an expired proof before recording a new continuation attempt.

At distribution time, actual OVH signed pairing, activation, live34/Meta/backup proof and the handset check remain pending owner execution. Source tests, published Mezan capability and a generated package do not establish those host outcomes.
