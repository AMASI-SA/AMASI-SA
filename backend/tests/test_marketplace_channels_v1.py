"""Contract tests for the local Saudi marketplace preparation slice."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest

from integrations.marketplaces.core import (
    AccountScope, BindingIndex, ConnectionReadiness, HandoverMode, Provider,
    SkuBinding, preview_inventory, preview_order_line,
)
from integrations.marketplaces.noon_statements import preview_statement_csv


NOW = datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc)


def scope(provider=Provider.NOON, **changes):
    values = dict(tenant_id="tenant-a", store_id="store-a", provider=provider,
                  external_account_id="account-a", currency="SAR")
    values.update(changes)
    return AccountScope(**values)


def bindings(account=None):
    account = account or scope()
    return BindingIndex(account, [SkuBinding(account, "AM-01", "product-01")])


def statement(rows, headers=None):
    headers = headers or "id_partner,statement_nr,currency_code,total_payment,partner_sku,order_nr,item_nr,awb_nr,fee_name,referral_fee"
    return (headers + "\n" + "\n".join(rows) + "\n").encode("utf-8")


class ReadinessTests(unittest.TestCase):
    def test_dropoff_and_unavailable_pickup_do_not_block_data_preparation(self):
        ready = ConnectionReadiness(scope(), merchant_approved=True,
            credentials_configured=True, read_access_verified=True,
            handover_mode=HandoverMode.DROP_OFF, pickup_coverage_confirmed=False)
        report = ready.report()
        self.assertTrue(report["local_preview_ready"])
        self.assertTrue(report["account_prerequisites_met"])
        self.assertEqual(report["account_blockers"], [])
        self.assertFalse(report["live_writes_implemented"])

    def test_pending_merchant_or_credentials_are_reported_for_each_provider(self):
        for provider in Provider:
            with self.subTest(provider=provider):
                report = ConnectionReadiness(scope(provider)).report()
                self.assertTrue(report["local_preview_ready"])
                self.assertFalse(report["account_prerequisites_met"])
                self.assertEqual(set(report["account_blockers"]),
                    {"merchant_approval", "credentials", "verified_read_access"})

    def test_unknown_provider_and_blank_identifiers_are_rejected(self):
        for changes in ({"tenant_id": ""}, {"store_id": " "},
                        {"external_account_id": ""}, {"provider": "other"},
                        {"currency": "USD"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                scope(**changes)


class ProductPreviewTests(unittest.TestCase):
    def test_binding_cannot_cross_tenant_store_provider_or_external_account(self):
        for changes in ({"tenant_id": "other"}, {"store_id": "other"},
                        {"provider": Provider.AMAZON},
                        {"external_account_id": "other"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                BindingIndex(scope(), [SkuBinding(scope(**changes), "AM-01", "p")])

    def test_conflicting_sku_is_rejected_without_replacing_existing_binding(self):
        index = bindings()
        with self.assertRaises(ValueError):
            index.add(SkuBinding(scope(), "AM-01", "different-product"))
        self.assertEqual(index.resolve("AM-01").product_id, "product-01")

    def test_sku_matching_preserves_case_and_does_not_guess(self):
        self.assertIsNone(bindings().resolve("am-01"))

    def test_inventory_preview_uses_available_quantity_and_preserves_zero(self):
        binding = bindings().resolve("AM-01")
        preview = preview_inventory(scope(), binding, available_to_sell=3,
            safety_buffer=5, observed_at=NOW, now=NOW, verified=True)
        self.assertEqual(preview.quantity, 0)
        self.assertFalse(preview.executable)

    def test_inventory_rejects_unknown_stale_future_unverified_or_foreign_inputs(self):
        valid = dict(account=scope(), binding=bindings().resolve("AM-01"),
            available_to_sell=4, observed_at=NOW, now=NOW, verified=True)
        cases = (
            {"available_to_sell": None}, {"available_to_sell": -1},
            {"available_to_sell": True}, {"available_to_sell": 1.5},
            {"safety_buffer": -1}, {"verified": False},
            {"observed_at": NOW - timedelta(minutes=6)},
            {"observed_at": NOW + timedelta(minutes=1)},
            {"observed_at": NOW.replace(tzinfo=None)},
            {"account": scope(tenant_id="other")},
        )
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                preview_inventory(**(valid | changes))

    def test_order_line_preserves_money_and_scoped_identity(self):
        args = dict(external_order_id="o1", external_line_id="line1",
            external_sku="AM-01", quantity=2, gross_amount="100.05",
            currency="SAR", status="delivered", occurred_at=NOW)
        first = preview_order_line(scope(), bindings(), **args)
        second = preview_order_line(scope(), bindings(), **args)
        foreign = scope(tenant_id="other")
        other = preview_order_line(foreign, bindings(foreign), **args)
        self.assertEqual(first.gross_amount, Decimal("100.05"))
        self.assertEqual(first.source_key, second.source_key)
        self.assertNotEqual(first.source_key, other.source_key)
        self.assertFalse(first.executable)

    def test_order_requires_binding_matching_currency_and_valid_money(self):
        valid = dict(external_order_id="o1", external_line_id="l1",
            external_sku="AM-01", quantity=1, gross_amount="12.5",
            currency="SAR", status="new", occurred_at=NOW)
        for changes in ({"external_sku": "unknown"}, {"currency": "USD"},
                        {"gross_amount": "NaN"}, {"gross_amount": 12.5},
                        {"gross_amount": "-1"}, {"quantity": True}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                preview_order_line(scope(), bindings(), **(valid | changes))


class NoonStatementTests(unittest.TestCase):
    def parse(self, content, **changes):
        args = dict(account=scope(), sku_bindings=bindings(),
                    expected_partner_id="987", max_rows=10000)
        return preview_statement_csv(content, **(args | changes))

    def test_signed_components_and_decimal_totals_are_preserved_without_guessing_vat(self):
        report = self.parse(statement([
            "987,s1,SAR,17.50,AM-01,o1,i1,a1,sale,-2.50",
            "987,s1,SAR,-1.15,,o1,,a1,VAT Payable,",
        ]))
        self.assertEqual(report.total_payment_sum, Decimal("16.35"))
        self.assertEqual(report.rows[0].amounts["referral_fee"], Decimal("-2.50"))
        self.assertIsNone(report.rows[1].amounts["referral_fee"])
        self.assertEqual(report.rows[0].product_id, "product-01")
        self.assertFalse(report.can_post)

    def test_missing_total_is_unknown_instead_of_zero(self):
        report = self.parse(statement(["987,s1,SAR,,AM-01,o1,i1,a1,sale,"]))
        self.assertIsNone(report.total_payment_sum)
        self.assertIsNone(report.rows[0].amounts["total_payment"])
        self.assertIn("missing_total_payment", report.rows[0].review_flags)

    def test_exact_repeated_rows_are_retained_and_flagged_with_distinct_source_keys(self):
        row = "987,s1,SAR,-17,AM-01,o1,i1,a1,Directship outbound fee,"
        content = statement([row, row])
        report = self.parse(content)
        self.assertEqual(len(report.rows), 2)
        self.assertEqual(report.total_payment_sum, Decimal("-34"))
        self.assertNotEqual(report.rows[0].source_key, report.rows[1].source_key)
        self.assertIn("repeated_business_row", report.rows[1].review_flags)
        self.assertEqual(report.rows[0].source_key, self.parse(content).rows[0].source_key)

    def test_unknown_partner_sku_is_visible_and_never_silently_bound(self):
        report = self.parse(statement(["987,s1,SAR,10,unmapped,o1,i1,a1,sale,"]))
        self.assertIsNone(report.rows[0].product_id)
        self.assertIn("unbound_sku", report.rows[0].review_flags)

    def test_bom_and_quoted_commas_are_supported(self):
        report = self.parse(b"\xef\xbb\xbf" + statement([
            '987,s1,SAR,10,AM-01,o1,i1,a1,"fee, adjustment",-1'
        ]))
        self.assertEqual(report.rows[0].fee_name, "fee, adjustment")

    def test_duplicate_headers_missing_schema_and_bad_row_width_are_rejected(self):
        for content in (
            statement(["987,s1,SAR,1,2"], "id_partner,statement_nr,currency_code,total_payment,total_payment"),
            statement(["987,s1,SAR"], "id_partner,statement_nr,currency_code"),
            statement(["987,s1,SAR,1"], "id_partner,statement_nr,currency_code,total_payment,extra"),
            statement(["987,s1,SAR,1,extra"], "id_partner,statement_nr,currency_code,total_payment"),
            b"id_partner,statement_nr,currency_code,total_payment\n",
        ):
            with self.subTest(content=content), self.assertRaises(ValueError):
                self.parse(content)

    def test_foreign_partner_currency_scope_and_unknown_identity_are_rejected(self):
        good = statement(["987,s1,SAR,10,AM-01,o1,i1,a1,sale,"])
        cases = (
            (statement(["999,s1,SAR,10,AM-01,o1,i1,a1,sale,"]), {}),
            (statement(["987,s1,USD,10,AM-01,o1,i1,a1,sale,"]), {}),
            (good, {"account": scope(Provider.AMAZON)}),
            (good, {"sku_bindings": bindings(scope(tenant_id="other"))}),
            (good, {"expected_partner_id": ""}),
        )
        for content, changes in cases:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.parse(content, **changes)

    def test_nonfinite_ambiguous_and_excessive_precision_money_is_rejected(self):
        for value in ("NaN", "Infinity", "1e3", '"1,000.00"', "1.1234567",
                      "123456789012345678901.00"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.parse(statement([f"987,s1,SAR,{value},AM-01,o1,i1,a1,sale,"]))

    def test_input_size_and_row_limits_are_bounded(self):
        with self.assertRaises(ValueError):
            self.parse(b"x" * (5 * 1024 * 1024 + 1))
        with self.assertRaises(ValueError):
            self.parse(statement(["987,s1,SAR,1,AM-01,o1,i1,a1,sale,"] * 2), max_rows=1)

    def test_financial_preview_does_not_mix_accounts_in_source_identity(self):
        content = statement(["987,s1,SAR,10,AM-01,o1,i1,a1,sale,"])
        first = self.parse(content)
        other = scope(store_id="store-b")
        second = self.parse(content, account=other, sku_bindings=bindings(other))
        self.assertNotEqual(first.rows[0].source_key, second.rows[0].source_key)


if __name__ == "__main__":
    unittest.main()
