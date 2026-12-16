# Signed Salla discount arrays

The financial-order source currently treats `amounts.discounts` as one money
envelope. A verified original read instead returned an explicit empty array;
the source now responds with a signed `financial_fields_missing` conflict after
the separately reviewed canonical-index correction removed HTTP503.

[Salla Order Details](https://docs.salla.dev/5394147e0) documents `discounts` as
an array whose entries contain `discount` and `currency`. The regression uses
synthetic fixtures only. It must accept a disclosed empty array as zero and
sum disclosed discount amounts exactly, without adding `discounted_shipping`
again, altering the official order total, or promoting missing/malformed money
to zero. Missing optional discount evidence must remain null. Existing scalar
money forms, currency checks, wire, scope and native VAT policy are preserved.

The initial focused regression had five expected failures and seven passes.
The correction uses exact Decimal addition for disclosed array entries. The
legacy normalizer's separate display aggregate may include line discounts when
the header is zero: its existing cent-rounding behavior is still verified,
while the signed original header and individual line amounts remain unchanged.
The quantity-two example retains one line discount of10, original header0 and
official total218.50. Altering the normalized aggregate to0 or11 is rejected.

Local affected contracts pass153 cases, including41 projection and9 complete
signed loopback-source cases. The latter fetch all original items, reconcile
before/after, verify signatures and exclude private promotion metadata. Initial
line-discount controls produced three expected failures/two passes before the
DTO-boundary correction. Wire Git bytes, canonical total, VAT policy, grants
and native mapping are unchanged. Exact-head real Mongo/CI and a fresh governed
A/B release remain required; the live reader has not yet accepted a complete
financial order. No index, credential, source grant or business data is changed
by this task.

Focused command (with the repository Backend/test paths and an available IANA
timezone database in the environment):

```bash
python -B -m pytest -q backend/tests/test_erp_financial_order_projection.py -k salla_discount_array
```
