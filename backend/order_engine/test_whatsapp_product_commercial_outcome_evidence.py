import unittest
if __package__:
    from .whatsapp_sales_outcome_evidence import build_outcome_record
else:
    from whatsapp_sales_outcome_evidence import build_outcome_record


def evidence(**changes):
    row = {"state":"paid_retained","order_id":"fixture-order","state_verified":True,
           "net_revenue_sar":"100.00","revenue_verified":True,
           "actual_contribution_sar":None,"actual_costs_verified":False,
           "add_on_verified":None,"concession_applied_verified":None}
    return dict(row, **changes)


def build(settlement=None, **changes):
    data = dict(secret=b"x"*32,owner="fixture-owner",opportunity_id="fixture-opportunity",
                strategy="coupon",settlement=evidence() if settlement is None else settlement,
                match_verified=True)
    return build_outcome_record(**dict(data, **changes))


class EvidenceTests(unittest.TestCase):
    def test_estimate_never_realized_profit(self):
        record = build(native_profitability={"complete":True,"profit_sar":50})
        self.assertIsNone(record["contribution_sar"])
        self.assertFalse(record["contribution_complete"])
        self.assertEqual(record["net_revenue_sar"],"100.00")
        self.assertNotIn("fixture",str(record))

    def test_verified_realized_contribution(self):
        record = build(evidence(actual_costs_verified=True,actual_contribution_sar="-5.00"))
        self.assertEqual(record["contribution_sar"],"-5.00")
        self.assertTrue(record["contribution_complete"])

    def test_owner_and_namespace_isolation(self):
        first, other = build(), build(owner="another-owner")
        self.assertNotEqual(first["order_ref"], other["order_ref"])
        self.assertNotEqual(first["opportunity_ref"], other["opportunity_ref"])
        self.assertEqual(first,build())
        same = build(evidence(order_id="fixture-opportunity"))
        self.assertNotEqual(same["order_ref"],same["opportunity_ref"])

    def test_no_unverified_link_or_status(self):
        with self.assertRaises(ValueError):
            build(match_verified=False)
        with self.assertRaises(ValueError):
            build(evidence(state_verified=False))

    def test_unknown_revenue_and_cost_not_zero(self):
        record = build(evidence(revenue_verified=False,net_revenue_sar="100.00",
                                actual_contribution_sar="20.00"))
        self.assertIsNone(record["net_revenue_sar"])
        self.assertIsNone(record["contribution_sar"])
        with self.assertRaises(ValueError):
            build(evidence(revenue_verified=False,actual_costs_verified=True,
                           actual_contribution_sar="20.00"))

    def test_nonpurchase_needs_explicit_evidence(self):
        record = build(evidence(state="not_purchased", order_id=None,
                         revenue_verified=False, net_revenue_sar=None),match_verified=False)
        self.assertEqual(record["outcome"],"not_purchased")
        self.assertIsNone(record["order_ref"])
        with self.assertRaises(ValueError):
            build(evidence(state="not_purchased", order_id=None,state_verified=False,
                           revenue_verified=False,net_revenue_sar=None),match_verified=False)
