import unittest
from datetime import datetime, timedelta, timezone

if __package__:
    from .whatsapp_product_commercial_facts import build_product_facts
else:
    from whatsapp_product_commercial_facts import build_product_facts

NOW = datetime(2026, 12, 7, 19, tzinfo=timezone.utc)
IDS = {"123": "m1", "456": "m2"}


def report(days, units=3, **row_changes):
    end = NOW.date() - timedelta(days=1)
    row = {"product_id": "123", "mezan_product_id": "m1", "report_key": "product:123",
           "catalog_product_found": True, "units_sold": units, "total_cost": "50.00",
           "cost_status": "complete", "uses_salla_fallback": False}
    row.update(row_changes)
    return {"coverage_verified": True, "basis": "native_selected_status_sold_products",
            "range": {"from_date": (end-timedelta(days=days-1)).isoformat(),
                      "to_date": end.isoformat()}, "items": [row]}


def inventory(**row_changes):
    row = {"id": "lot1", "kind": "product", "product_id": "m1", "unit": "piece",
           "physical": 10, "reserved": 2, "held": 0, "available": 8, "availability_issues": []}
    row.update(row_changes)
    return {"schema_version": 1, "source": "warehouse_locations", "read_only": True,
            "observed_at": NOW.isoformat(), "items": [row], "warnings": []}


def build(reports=None, stock=None, identities=IDS):
    return build_product_facts(identities=identities,
                               reports={7: report(7), 30: report(30, 12), 90: report(90, 40)} if reports is None else reports,
                               inventory=inventory() if stock is None else stock, now=NOW)


class ProductFactsTests(unittest.TestCase):
    def test_native_fields_and_unknown_missing_product(self):
        data = build()
        self.assertEqual(data["123"]["sales_windows"]["30"]["reported_units"], "12")
        self.assertEqual(data["123"]["inventory"]["available_pieces_observed"], "8")
        self.assertIsNone(data["456"]["inventory"])
        self.assertTrue(all(x is None for x in data["456"]["sales_windows"].values()))
        self.assertIsNone(data["123"]["net_profit_sar"])
        self.assertFalse(data["123"]["can_commit_offer"])

    def test_incomplete_cost_does_not_erase_units_or_impute_zero(self):
        value = build({7: report(7, cost_status="incomplete", total_cost=0)})["123"]["sales_windows"]["7"]
        self.assertEqual(value["reported_units"], "3")
        self.assertIsNone(value["reported_cost_sar"])

    def test_fallback_cost_is_labeled(self):
        value = build({7: report(7, uses_salla_fallback=True)})["123"]["sales_windows"]["7"]
        self.assertEqual(value["cost_quality"], "reported_with_fallback")

    def test_inconsistent_windows_rejected(self):
        value = build({7: report(7, 9), 30: report(30, 4)})["123"]
        self.assertTrue(all(x is None for x in value["sales_windows"].values()))

    def test_unverified_coverage_and_wrong_date(self):
        source = report(7)
        source["coverage_verified"] = False
        value = build({7: source, 30: report(7)})["123"]
        self.assertTrue(all(x is None for x in value["sales_windows"].values()))

    def test_duplicate_or_mismatched_identity(self):
        source = report(7)
        source["items"].append(dict(source["items"][0]))
        value = build({7: source, 30: report(30, mezan_product_id="wrong")})["123"]
        self.assertTrue(all(x is None for x in value["sales_windows"].values()))
        with self.assertRaises(ValueError):
            build(identities={"123": "m1", "456": "m1"})

    def test_stale_or_ambiguous_inventory_unknown(self):
        for stock in (inventory(available=None), inventory(availability_issues=["ambiguous"]),
                      dict(inventory(), observed_at=(NOW-timedelta(minutes=16)).isoformat()),
                      dict(inventory(), warnings=["incomplete"]),
                      inventory(available=11), inventory(reserved=None)):
            with self.subTest(stock=stock):
                self.assertIsNone(build(stock=stock)["123"]["inventory"])

    def test_duplicate_stock_and_known_zero(self):
        stock = inventory()
        stock["items"].append(dict(stock["items"][0]))
        self.assertIsNone(build(stock=stock)["123"]["inventory"])
        self.assertEqual(build(stock=inventory(available=0, reserved=10))["123"]["inventory"]["available_pieces_observed"], "0")

    def test_malformed_and_pathological_numeric_inputs(self):
        for value in (True, "NaN", "-1", "1e-100000000", "Infinity"):
            with self.subTest(value=value):
                self.assertIsNone(build({7: report(7, value)})["123"]["sales_windows"]["7"])

    def test_private_source_fields_not_projected(self):
        source = report(7, customer_name="fixture", order_number="fixture")
        stock = inventory(location_id="fixture", name="fixture")
        data = str(build({7: source}, stock))
        self.assertNotIn("fixture", data)
        self.assertNotIn("location_id", data)


if __name__ == "__main__":
    unittest.main()
