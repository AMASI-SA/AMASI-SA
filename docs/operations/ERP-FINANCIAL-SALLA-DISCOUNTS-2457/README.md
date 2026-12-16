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

The initial focused regression has five expected failures and seven passes;
the live reader has not yet accepted a complete financial order. No index,
credential, source grant or business data is changed by this task. Any source
correction requires a fresh governed A/B release and live signed read proof.

Focused command (with the repository Backend/test paths and an available IANA
timezone database in the environment):

```bash
python -B -m pytest -q backend/tests/test_erp_financial_order_projection.py -k salla_discount_array
```
