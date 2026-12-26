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

    def test_partial_stock_first(self):
        plan = resolve(self.policy, {"الاسم": "عبير"}, self.ids, 3, [dict(self.row, remaining=2)])
        state = {}
        apply_route(state, plan, "o", "i", 3)
        self.assertEqual(plan["stock_quantity"], 2)
        self.assertEqual(plan["direct_prefix"], 2)
        self.assertEqual(len(state["direct_assembly_piece_ids"]), 2)
        self.assertEqual(state["preparation_route"], SUPPLIER)
        self.assertTrue(state["supplier_export"])

    def test_unknown_option(self):
        with self.assertRaises(ValueError):
            resolve(self.policy, {"مقاس": "10"}, self.ids, 1, [self.row])

    def test_no_downgrading_stock_identity(self):
        self.payload["rules"]["1"]["physical"] = False
        with self.assertRaises(ValueError):
            build_policy(self.options, self.payload)

    def test_counted_variant_is_ready_automatically_gift_remains_independent(self):
        options = [dict(id="1", name="لون", stock_identity=True, stock_count_variant=True),
                   dict(id="2", name="كرت")]
        payload = dict(default_route=READY, rules={"2": dict(route=INTERNAL, physical=False)})
        rules = build_policy(options, payload)["options"]
        self.assertEqual((rules[0]["route"], rules[0]["physical"]), (READY, True))
        self.assertEqual((rules[1]["route"], rules[1]["physical"]), (INTERNAL, False))

    def test_unchanged_ready_stock_policy_survives_new_ui_flag(self):
        from option_preparation_policy import _matching_policy
        options = [dict(id="1", stock_count_variant=True), dict(id="2")]
        saved = {"token": "old", "options": [{"id": "1", "route": READY, "physical": True},
                                               {"id": "2", "route": INTERNAL, "physical": False}]}
        self.assertTrue(_matching_policy(saved, "new", "old", options))
        saved["options"][0]["route"] = SUPPLIER
        self.assertFalse(_matching_policy(saved, "new", "old", options))
        saved["options"][0]["route"] = READY
        self.assertFalse(_matching_policy(saved, "new", "different-old", options))

    def test_incomplete_policy(self):
        del self.payload["rules"]["2"]
        with self.assertRaises(ValueError):
            build_policy(self.options, self.payload)

    def test_hidden_bag_with_deferred_card_and_stable_color(self):
        from option_preparation_policy import allocation_rows
        from inventory_option_configuration import configuration_specifications
        options = [dict(id="1", name="اللون", stock_identity=True,
                        values=[dict(id="33", name="أبيض"), dict(id="44", name="وردي")]),
                   dict(id="2", name="كرت")]
        rules = dict(build_policy(options, self.payload), revision=2)
        config = dict(state="raw", selections=[dict(option_id="1", value_id="33")],
                      inputs=[], deferred_option_ids=["2"])
        row = dict(self.row, purchase_configuration=config, preparation_state="requires_preparation",
                   specifications=configuration_specifications(config))
        for specs, route in [({"اللون":"أبيض"}, READY), ({"اللون":"أبيض", "كرت":"تهانينا"}, INTERNAL)]:
            plan = resolve(rules, specs, self.ids, 1, [row])
            self.assertEqual(plan["route"], route)
            self.assertEqual(len(allocation_rows(plan, [row], {"m"})), 1)
        self.assertEqual(resolve(rules, {"اللون":"وردي"}, self.ids, 1, [row])["route"], SUPPLIER)
        self.assertEqual(row["preparation_state"], "requires_preparation")
        self.assertEqual(row["remaining"], 1)

    def test_card_does_not_hide_shortage(self):
        with self.assertRaisesRegex(ValueError, "review_stock"):
            resolve(self.policy, {"كرت":"تهانينا"}, self.ids, 1, [])
