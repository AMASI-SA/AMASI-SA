# Evidence-only private reconciliation tools

This branch is a transfer and continuity checkpoint for generic reviewed tools.
It must never be merged into the release candidate or deployed. It contains no
production connection string, credential, merchant owner identifier, actual
order/statement record or monetary result.

The release candidate remains source 93aeb3787464c580bc62b33616cb13bb99e7430d.
The tools are extracted by immutable Git object into a separate /tmp directory
through the actual Emergent terminal; the candidate checkout remains clean.

The capture helper was independently reviewed and passed 15 synthetic tests.
It verifies an exact clean source, accepts the URI only through a non-echoing
TTY prompt, blocks environment/server bootstrap and all database writes, and
uses an owner-scoped serialized snapshot read session. Financial source rows
are kept only in a private0700 directory and0600 file outside any Git checkout;
terminal output is aggregate-only. No live database result has been accepted.

The bounded independent arithmetic helper passed33 synthetic tests. Its scope
document explicitly records unsupported evidence and incomplete full-profit
verification. It is diagnostic and cannot grant release approval by itself.

File SHA256 values:
- run_readonly.py: 736fa199b1972f8a0b63368e17dc4789a308a1c52a9477fcafa493242b919786
- test_run_readonly.py: 59f286b41529f39b6ac7f7b57815ed03e0b95b78538c6a4e58682a8ef16b7a90
- independent_week_oracle.py: 1e0b08062b253fc37b6fdcc8edf5a6abedd87adccd35c333c457856a343f59bc
- test_independent_week_oracle.py: cf8f23ace90f551155ec7256ddcfc265f694023b50407db10b9013c4517b5fef
- INDEPENDENT_ORACLE_SCOPE.md: c166e0eb26e1bf4f489e5815127c4dc2a7ab6091d405408ae83d99a3b6e32fb9

All actual data, runtime arguments and exports remain outside GitHub. The
latest source, Production base, other operator lease, complete private weekly
match, matching final V5 artifact and protected normal merge must still be
checked before this task's single authorized publish and official verification.
