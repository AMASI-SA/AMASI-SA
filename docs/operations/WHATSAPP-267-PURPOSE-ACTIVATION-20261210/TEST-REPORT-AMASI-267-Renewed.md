# Renewed #267 continuation verification

The owner reported `REVIEWED_PUBLICATION_EXPIRED_OR_FUTURE` before the continuation attempt was created. The original proof expired at 2026-12-10 07:16:34.961114 UTC. The renewed protocol retains that proof unchanged and separately records a fresh read-only verification.

## Root verification

Executed from `ops267`:

```text
python -B -m unittest -v test_continue_amasi267_owner test_pair267_live_host test_build_continuation267_package test_revalidate267_mezan_readonly test_resume267_postpurpose_host
```

Result: **116 tests passed, exit 0**, in 10.100 seconds. The complete output is retained in `TEST-LOG-AMASI-267-Renewed.txt`.

| Suite | Tests | Purpose |
|---|---:|---|
| Windows owner | 35 | Reject expired, future or malformed evidence before an attempt/task/SSH; retain original controller sequence and records |
| OVH pairing | 28 | Bind original and fresh evidence, retain exact signed-pair gate and mounted credential readback |
| Deterministic builder | 17 | Require v2, authenticate sources, generate only four changed constants and exact seven-member ZIP |
| Read-only revalidator | 19 | Authenticate original evidence, use existing mutex, reject leases/source drift and incomplete verification |
| Unchanged post-purpose admission | 17 | Preserve completed provisioning and original failure boundary while validating the current host inputs |

## Independent review

A separate reviewer reran the 99 tests in the four changed suites and reported no blockers. The reviewer independently verified both frozen guard dependencies against immutable Mezan deployment M. AST comparison confirms the owner and pairing v2 validators are identical; existing activation, journaling, backup/task, retry, and signed-pair sequencing remain unchanged.

The six-hour publication-evidence limit and 120-second signed-pair proof limit remain unchanged. The renewed owner uses unique download filenames while retaining the exact original exclusive continuation record and host journal names.

## Boundaries

These are offline synthetic tests. They do not establish live Mezan revalidation, actual signed OVH pairing, activation, loaded34, Meta operation, exported backups or WhatsApp handset behavior. Actual read-only revalidation and its subsequent owner-capability observation are recorded separately; generated delivery must be built only after that evidence succeeds.

The original historical proof remains `ops267/mezan-publication-proof.json` with canonical SHA256 `974e16352ee2d81fb95625889e6303a35a9c00e45dd40384d5497e6094944a65`. New tests require this public fixture in the review archive. The actual v2 envelope uses a separate source file.

## Actual read-only observation and delivery build

The separately reviewed helper ran once in the unchanged Mezan workspace from `2026-12-10T13:29:14.635431+00:00` to `2026-12-10T13:43:54.693996+00:00`. All three rounds passed, each containing 772 exact frontend requests. The existing guard was inactive before and after; no configuration, publication or OVH activation was performed. The actual canonical 1114-byte result was read back through the operator terminal and matched SHA256 `4ec4e7459a3c583140a5ed27816794ec3fb03c77346677513d23a9ad12b9a71e` byte-for-byte after local reconstruction. The stderr log was empty; no OS exit-code observation is claimed.

After completion, the authenticated owner route was reloaded and showed exactly `{"sales_handoff_enabled":true}`. Observation time: `2026-12-10T13:45:01+00:00`; response headers were not observed. The current boot observations were `2026-12-10T09:24:25.073339+00:00` and `2026-12-10T09:26:19.294381+00:00`, both within the original guard's boot-time constraints. Source A3, deployment M and the complete governed frontend artifact tree matched.

The actual v2 envelope is 2215 bytes, canonical SHA256 `6677af5091d663ea10f3d32e5b3c9cc5ce89ce5e75c1e235fbe9124ad3e003f1`. The pinned deterministic builder ran successfully, exit 0. It verified all seven package members and the four-constant-only owner transformation, including a generated-owner `load_package()` round trip. Generated owner: 49809 bytes, SHA256 `2c84600154339fdc60496650b9a8d77be363abfdaef034d0c98107a7e6679d28`. Package: 140099 bytes, SHA256 `3b0e0eeacad6973b24b7d83567ec3117df6a835e0ad7cc35087760985c93aee4`.

Activation freshness ends at `2026-12-10T19:43:54.693996+00:00` (22:43:54 Asia/Riyadh). Actual OVH signed pairing, activation, loaded34/Meta/off-host proof and handset verification remain pending owner execution.
