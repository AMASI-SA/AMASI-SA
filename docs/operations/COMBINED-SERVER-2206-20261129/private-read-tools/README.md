# Evidence-only private reconciliation tools

This branch is a transfer and continuity checkpoint for generic reviewed tools.
It must never be merged into the release candidate or deployed. It contains no
production connection string, credential, merchant owner identifier, actual
order/statement record or monetary result. These tools stay outside deployable
source; private exports always stay outside every Git checkout.

The candidate is being rebuilt above Production e144d6d7276bb90c57024a0b6d12b6b92e1f8f6f.
Only the final exact clean source may be used for financial acceptance. Extract
tools by immutable Git object into a separate /tmp directory through the actual
Emergent terminal; never check out this branch as the release source.

The capture helper passed 18 independently rerun synthetic tests. It requires a
non-echoing TTY prompt, denies environment/server bootstrap and database writes,
and uses an owner-scoped serialized snapshot session. Financial rows stay in a
private0700 directory and0600 file. Failed/pending reads remain distinct from
successful empty reads. Provider metadata is restricted to a fixed safe enum.
No live Mongo query or financial result has yet been accepted by this task.

The independent arithmetic helper passed 57 independently rerun synthetic tests.
It rejects failed/pending/count-only/partial/capped evidence as proof of absence,
avoids provider-selection false zeroes, validates saved Google FX/SAR evidence,
and requires native fully-paid wallet proof. Its scope document explicitly lists
unsupported financial authorities. Full net-profit verification is unsupported:
this diagnostic checkpoint cannot approve B or publication.

File SHA256 values:
- run_readonly.py: 1c94bb0c67a0489f8f9f2a8eaf7fd27ad89c7bc40f6d133cd32ebb0130e071f6
- test_run_readonly.py: f9442952c8cdd68f3bcee4459e27da6ecb3d98d2337f2c415247be77192f1b5c
- independent_week_oracle.py: 8700e1c31f011026e26dff36d445b933bdd29653e3848166727faad5cfa68ebd
- test_independent_week_oracle.py: 1bbe1db16ca8b1250fa689254f168ae373c7d546868a7c150b56e58bf6a3f7d5
- INDEPENDENT_ORACLE_SCOPE.md: a1ac5af50767bdd5bfe7920105ab039b5d54367e72f7c8d410773c03727f8994

Actual data, runtime arguments and exports remain outside GitHub. Final source
and Production base, other operator lease, complete private weekly match,
matching V5 artifact, intent-only B and protected normal merge must be checked
before this task's single authorized publish and official verify3/inactive.
