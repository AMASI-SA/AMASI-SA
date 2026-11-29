from copy import deepcopy
from decimal import Decimal
import unittest

from independent_manual_cohort import CohortGap, compute_cohort

OWNER = "synthetic-owner"


def order(number="1", **changes):
    value = {"user_id": OWNER, "order_number": number, "order_date": "2026-11-24",
             "order_status": "completed", "payment_method": "mada", "shipping_company": "carrier",
             "currency": "SAR", "total_amount": "100.00"}
    value.update(changes)
    return value


def compute(orders, settings=None, filters=None):
    return compute_cohort(OWNER, "2026-11-23", "2026-11-29", settings or {"user_id": OWNER}, orders, filters=filters)


class CohortTests(unittest.TestCase):
    def test_riyadh_week_scope_and_gross_sales_do_not_subtract_refunds_twice(self):
        value = compute([order("a", order_date="2026-11-23", actual_refund_amount=50),
                         order("b", order_date="2026-11-29", order_status="cancelled"),
                         order("c", order_date="2026-11-30")])
        self.assertEqual(value["sales"], Decimal("200.00"))
        self.assertEqual(value["selected_order_count"], 2)
        self.assertEqual(value["utc_start"], "2026-11-22T21:00:00+00:00")
        self.assertEqual(value["utc_end_exclusive"], "2026-11-29T21:00:00+00:00")

    def test_saved_and_explicit_filters_remain_distinct(self):
        rows = [order("a", order_status="بِإنتظار المُراجعة"), order("b"),
                order("c", order_status="cancelled", order_status_slug="in_progress")]
        saved = {"user_id": OWNER, "report_included_statuses": ["بانتظار المراجعة"]}
        self.assertEqual(compute(rows, saved)["selected_order_count"], 1)
        self.assertEqual(compute(rows, filters={"report_statuses": "default"})["selected_order_count"], 3)
        self.assertEqual(compute(rows, filters={"report_statuses": "in_progress"})["selected_order_count"], 1)
        with self.assertRaises(CohortGap): compute(rows, filters={"report_statuses": ""})
        with self.assertRaises(CohortGap): compute(rows, filters={"report_statuses": "default,reviewed"})

    def test_inferred_dates_and_explicit_payment_shipping_filters(self):
        rows = [order("a"), order("b", order_date_inferred=True), order("c", payment_method="visa")]
        self.assertEqual(compute(rows, {"user_id": OWNER, "hide_inferred_date_orders": True},
                                 {"payment_methods": "mada", "shipping_companies": "carrier"})["selected_order_count"], 1)

    def test_waiting_orders_stay_in_gross_cohort_and_require_review(self):
        row = order(payment_method="waiting", paid_amount=0, remaining_amount=100,
                    awaiting_payment_eligibility={"eligible": False, "history_checked": True})
        value = compute([row])
        self.assertEqual(value["financial_eligible_orders"], 1)
        self.assertEqual(value["excluded_unpaid_orders"], 0)
        self.assertEqual(value["review_orders"], 1)
        self.assertFalse(value["cohort_complete"])
        self.assertTrue(value["evidence_complete"])
        self.assertEqual(value["sales"], Decimal("100.00"))
        row["payment_method"] = "mada"
        row["raw_by_source"] = {"salla_direct": {"payment": {"method": "wating"}, "currency": "SAR", "total": 100}}
        self.assertEqual(compute([row])["review_orders"], 1)

    def test_currency_must_be_explicit_and_fx_corroborated(self):
        missing = order(); del missing["currency"]
        self.assertFalse(compute([missing])["evidence_complete"])
        foreign = order(currency="AED", raw_by_source={"salla_direct": {"currency": "AED",
            "amounts": {"total": {"amount": "100", "currency": "AED"}},
            "exchange_rate": {"rate": "1.02", "base_currency": "SAR", "exchange_currency": "AED"}}})
        self.assertEqual(compute([foreign])["sales"], Decimal("102.00"))
        foreign.update(total_amount_sar=999, currency_conversion_status="verified", accounting_currency="SAR")
        self.assertEqual(compute([foreign])["reason_counts"], {"sales_promoted_native_fx_conflict": 1})

    def test_native_sar_total_hydration_has_authority_and_input_is_immutable(self):
        row = order(original_total_amount="100", raw_by_source={"salla_direct": {
            "currency": "SAR", "amounts": {"total": {"amount": "95.555", "currency": "SAR"}}}})
        before = deepcopy(row)
        self.assertEqual(compute([row])["sales"], Decimal("95.56"))
        self.assertEqual(row, before)

    def test_no_native_original_total_alone_does_not_complete_sales(self):
        for total in (None, "invalid"):
            with self.subTest(total=total):
                row = order(original_total_amount="100", total_amount=total)
                self.assertIsNone(compute([row])["sales"])
                row["raw_by_source"] = {"salla_direct": {"currency": "SAR"}}
                self.assertEqual(compute([row])["sales"], Decimal("100.00"))

    def test_wrong_owner_duplicate_identity_and_invalid_date_never_certify_subset(self):
        for row in (order(user_id="foreign"), order(order_date="2026-11-24T00:00:00Z"), order(order_number=True),
                    order(order_number=0), order(order_number=" 1 ")):
            self.assertFalse(compute([row])["evidence_complete"])
        value = compute([order(), order()])
        self.assertFalse(value["evidence_complete"])
        self.assertIsNone(value["sales"])
        self.assertEqual(value["known_sales"], Decimal("100.00"))

    def test_empty_source_filter_quirk_is_recorded_without_silent_exclusion(self):
        value = compute([order(payment_method="")], filters={"payment_methods": "mada"})
        self.assertEqual(value["selected_order_count"], 1)
        self.assertEqual(value["warning_counts"], {"empty_field_preserved_by_source_substring_filter": 1})


if __name__ == "__main__":
    unittest.main()
