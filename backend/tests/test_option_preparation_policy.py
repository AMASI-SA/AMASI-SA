import unittest
from types import SimpleNamespace
from option_preparation_policy import apply_route, build_policy, resolve
from option_preparation_plan import READY, INTERNAL, SUPPLIER
from product_fulfillment_rules import evaluate_order_fulfillment
from product_inventory_rules import choose_inventory_rows


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.options = [dict(id="1", name="اسم", stock_identity=True), dict(id="2", name="كرت")]
        self.payload = dict(default_route=READY, rules={
            "1": dict(route=SUPPLIER, physical=True), "2": dict(route=INTERNAL, physical=False)})
        self.policy = dict(build_policy(self.options, self.payload), revision=1)
        self.ids = dict(salla_product_id="123", mezan_product_id="m")
        self.row = dict(key="r", partial_product_ids={"m"}, identifiers={"m"},
                        specifications={"اسم": "عبير"}, preparation_state="ready_complete",
                        remaining=1, warehouse_id="w")

    def test_ready(self):
        plan = resolve(self.policy, {"الاسم": "عبير"}, self.ids, 1, [self.row])
        state = {}
        apply_route(state, plan, "o", "i", 1)
        self.assertFalse(state["supplier_export"])
        self.assertEqual(len(state["direct_assembly_piece_ids"]), 1)
        self.assertEqual(state["preparation_route"], READY)

    def test_internal_with_stock(self):
        plan = resolve(self.policy, {"الاسم": "عبير", "كرت": "تهانينا"}, self.ids, 1, [self.row])
        self.assertTrue(plan["covered"])
        self.assertEqual(plan["route"], INTERNAL)
        selection = choose_inventory_rows(rows=[self.row], identifiers={"m"}, quantity=1,
                                          order_specifications=plan["physical"], preparation_required=False)
        self.assertTrue(selection["available"])
        self.assertEqual(self.row["remaining"], 0)
        result = evaluate_order_fulfillment(order=SimpleNamespace(), lines=[dict(
            resolved_type="requires_preparation", supplier_export_eligible=False)])
        self.assertFalse(result["supplier_export_order_required"])

    def test_wrong_name(self):
        plan = resolve(self.policy, {"الاسم": "سارة"}, self.ids, 1, [self.row])
        self.assertEqual(plan["route"], SUPPLIER)
        self.assertFalse(plan["covered"])

    def test_partial_stops_export(self):
        with self.assertRaisesRegex(ValueError, "partial_stock"):
            resolve(self.policy, {"الاسم": "عبير"}, self.ids, 2, [self.row])

    def test_unknown_option(self):
        with self.assertRaises(ValueError):
            resolve(self.policy, {"مقاس": "10"}, self.ids, 1, [self.row])

    def test_no_downgrading_stock_identity(self):
        self.payload["rules"]["1"]["physical"] = False
        with self.assertRaises(ValueError):
            build_policy(self.options, self.payload)

    def test_incomplete_policy(self):
        del self.payload["rules"]["2"]
        with self.assertRaises(ValueError):
            build_policy(self.options, self.payload)
