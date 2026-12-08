import unittest
if __package__:
    from .whatsapp_sales_outcomes import summarize_outcomes
else:
    from whatsapp_sales_outcomes import summarize_outcomes


def row(n=1, **changes):
    data = dict(opportunity_ref=f"{n:064x}", strategy="regular_price", outcome="paid_retained",
                order_ref=f"{n+100:064x}", order_match_verified=True, net_revenue_sar="100.00",
                contribution_sar="30.00", contribution_complete=True, add_on_verified=False,
                concession_applied_verified=False)
    data.update(changes)
    return data


def summary(rows, **changes):
    return summarize_outcomes(rows, **dict({"coverage_verified": True, "cohort_matured": True}, **changes))


class OutcomeTests(unittest.TestCase):
    def test_denominator_includes_lost_opportunities(self):
        lost = row(2, outcome="not_purchased", order_ref=None, order_match_verified=False,
                   net_revenue_sar=None, contribution_sar="-2.00", add_on_verified=None,
                   concession_applied_verified=None)
        result = summary([row(), lost])
        self.assertEqual(result["total"]["conversion_percent"], "50.00")
        self.assertEqual(result["total"]["average_order_value_sar"], "100.00")
        self.assertEqual(result["total"]["contribution_per_opportunity_sar"], "14.00")
        self.assertFalse(result["causal_effect_verified"])
        self.assertNotIn("opportunity_ref", str(result))

    def test_unknown_cost_not_zero(self):
        result = summary([row(contribution_sar=None, contribution_complete=False)])
        self.assertIsNone(result["total"]["contribution_per_opportunity_sar"])
        self.assertEqual(result["total"]["contribution_coverage_count"], 0)

    def test_pending_suppresses_conversion(self):
        pending = row(2, outcome="pending", order_ref=None, order_match_verified=False,
                      net_revenue_sar=None, contribution_sar=None, contribution_complete=False,
                      add_on_verified=None, concession_applied_verified=None)
        self.assertIsNone(summary([row(), pending])["total"]["conversion_percent"])

    def test_duplicate_opportunity_or_order_rejected(self):
        for rows in ([row(), row()], [row(), row(2, order_ref=row()["order_ref"])]):
            with self.assertRaises(ValueError):
                summary(rows)

    def test_no_unverified_order_or_private_fields(self):
        for value in (row(order_match_verified=False), row(customer_name="synthetic"),
                      row(contribution_complete=False)):
            with self.assertRaises(ValueError):
                summary([value])

    def test_mature_coverage_required(self):
        self.assertEqual(summary([row()], coverage_verified=False)["status"], "unavailable")
        self.assertEqual(summary([row()], cohort_matured=False)["status"], "unavailable")

    def test_strategy_groups_are_descriptive_not_causal(self):
        result = summary([row(), row(2, strategy="coupon", net_revenue_sar="150",
                              concession_applied_verified=True, add_on_verified=True)])
        self.assertEqual(result["strategies"]["coupon"]["add_on_rate_percent"], "100.00")
        self.assertEqual(result["strategies"]["coupon"]["concession_applied_paid_count"], 1)
        self.assertFalse(result["causal_effect_verified"])
