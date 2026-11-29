# Final bounded diagnostic correction for Production e144

Generic evidence-only code; never merge or deploy this branch. No private
production input, URI, owner identifier, financial result or actual record is
included. Capture stays at reviewed SHA256
1c94bb0c67a0489f8f9f2a8eaf7fd27ad89c7bc40f6d133cd32ebb0130e071f6.

The e144 Production source adds statement_payment_events to the frozen
provider-fee inputs. The diagnostic reader now detects this authority before
any legacy tariff estimate and reports unsupported independent coverage.
Missing independent support cannot make the newer proof disappear.

58 synthetic tests passed, independently rerun; no acceptance of actual data.
Full net-profit and accepted-statement validation remain pending. The older
8700 oracle mentioned in README is superseded by this checkpoint.
Current source candidate is 787781b8f43df38ff2c9c2e70c59273cd87061d9,
whose fresh CI and private read-only reconciliation are still required.

independent_week_oracle.py: b1889131358a85cca7ed160cd35c05d9bd81f6a032be21d6d9255dfffea0cd14
test_independent_week_oracle.py: 8eb48b825152dca98a7b05c4f05a1bff38e7ed1270f625b26b8db16b9121adf0
