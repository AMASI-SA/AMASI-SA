# Corrective canonical-index candidate — issue2457

This isolated candidate starts at Production commit
`1ff413c923ee3da5b5cd6b17b26c75531787f839`. The coordinator observed rapid
financial-order 503 responses for both a trusted matching order pair and an
explicitly missing pair, while the same existing grant completed signed
financial-binding/event/_id_ and original-order reads. The actual Production
index catalog has **not** been read. Index ambiguity remains a hypothesis for
that live failure, not an established Production diagnosis.

The repository has two existing index definitions for the same owner/order
keys: the default-named unique index in `server._global_startup`, and BNPL's
nonunique `uo_num`. A key-pattern hint cannot distinguish coexisting indexes.
The synthetic Mongo regression deliberately creates both definitions and
requires the original ambiguous hint to fail with code 27 for matching and
missing orders before testing this reader's correction.

The reader lists existing index metadata under a deadline of 1.5 seconds and
rejects a catalog exceeding Mongo's limit of 64 indexes. It accepts only exact
`user_id:1,order_number:1` keys, nonhidden/nonsparse/nonpartial/non-TTL indexes
with absent or simple collation. It prefers an already unique index, then
selects a stable lexical name. It repeats validation before every canonical
read; it does not cache a privilege or use an unhinted fallback.

The aggregate pipeline, scope, `limit=2`, `maxTimeMS=1500`, `allowDiskUse=False`,
64 KiB financial projection and duplicate-source refusal are unchanged. No
index is created, dropped or modified by runtime code. Financial matching,
signature, provenance, before/after revision, nonce/rate and existing original
source rules are unchanged. Both wire modules and their response schemas are
unchanged.

Failure logs expose only three fixed stages (`canonical_index_metadata`,
`canonical_index_selection`, `canonical_aggregate`), a closed exception-class
allowlist and a bounded numeric Mongo code. They never contain exception
messages/details, queries, index names, source rows, request data or secrets.
The API continues returning its existing generic 503 body on unavailability.

The first portable regression failed with `existing_index_name_required`
before the implementation. Independently, the coordinator ran the published
reader at exact HEAD `1ff413c923ee3da5b5cd6b17b26c75531787f839` against Mongo
7.0.48 on an existing isolated acceptance loopback service. In a new random
synthetic database, the two documented indexes reproduced immediate
`OperationFailure`, code27/IndexNotFound, for the key-pattern hint; the same
pipeline returned one row with each explicit named hint. The coordinator
verified removal of that synthetic database. These facts are embedded in
STATUS; the actual Production index catalog was not observed, and this
reproduction did not execute the corrective reader.

The 22 index contracts and 133 affected financial
contracts then passed locally. These are portable checks, **not actual Mongo
proof**. The normal financial-source workflow must run all five Mongo cases
with no skips; no live fix or source acceptance is claimed before that result.

For an independently provisioned **disposable** loopback Mongo 7 instance only,
use the existing isolated source-test venv with the workflow's pinned Motor,
PyMongo and pytest versions:

```bash
PYTHONDONTWRITEBYTECODE=1 \
PYTHONPATH=.:backend:backend/tests \
MEZAN_ERP_FINANCIAL_TEST_MONGO_URI=mongodb://127.0.0.1:27017 \
/path/to/isolated-venv/bin/python -B -m pytest -q \
  backend/tests/test_erp_financial_mongo.py
```

The fixture requires an unauthenticated loopback URI, creates a randomly named
`test_erp_financial_2457_*` database and drops only that database afterwards.
Never point it at a Production service or a tunnel to one. A loopback address
alone does not establish server isolation. To run only the new reproduction,
append
`::test_real_mongo_duplicate_key_pattern_requires_existing_named_index_without_scope_or_query_plan_regression`
to the test filename. No GitHub-hosted marker or ERP authority bypass is needed.

Frozen PR2459 A/B, its task status, shared `/app`, releases, leases, live grants,
Production databases/indexes, ERP pilot and owner checkpoints are outside this
candidate. Root owns independent review, a fresh reviewed source/intent pair
and any separately authorized publication.
