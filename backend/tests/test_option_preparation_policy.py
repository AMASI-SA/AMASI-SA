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


class DeclinedGiftPreparationTests(unittest.TestCase):
    def setUp(self):
        # Catalogue and owner routes from the failed AMS11889 review: the
        # customer requests a gold, supplier-personalized name and declines a card.
        options = [
            dict(id="color", name="الون", stock_count_variant=True,
                 values=[dict(id="gold", name="ذهبي"), dict(id="silver", name="فضي")]),
            dict(id="name", name="الاسم", stock_identity=True),
            dict(id="gift", name="هل تريد اضافه كرت اهداء",
                 values=[dict(id="yes", name="نعم"), dict(id="no", name="لا")]),
            dict(id="message", name="الكتابه على الكرت"),
            dict(id="notes", name="ملاحظات"),
        ]
        rules = {"name": dict(route=SUPPLIER, physical=True),
                 **{key: dict(route=INTERNAL, physical=False)
                    for key in ("gift", "message", "notes")}}
        self.policy = dict(build_policy(options, dict(default_route=READY, rules=rules)), revision=1)
        self.ids = dict(salla_product_id="product", mezan_product_id="native_product")
        self.specs = {"الاسم": "امال", "الون": "ذهبي", "هل تريد اضافه كرت اهداء": "لا"}
        self.stock = dict(key="gold_name", partial_product_ids={"native_product"},
                          specifications={"الاسم": "امال", "الون": "ذهبي"},
                          preparation_state="ready_complete", remaining=1, warehouse_id="warehouse")

    def test_declined_gift_does_not_block_supplier_personalization(self):
        plan = resolve(self.policy, self.specs, self.ids, 1, [])
        self.assertEqual(plan["route"], SUPPLIER)
        self.assertFalse(plan["covered"])
        self.assertEqual(self.specs["هل تريد اضافه كرت اهداء"], "لا")

    def test_declined_gift_keeps_exact_ready_stock_ready(self):
        plan = resolve(self.policy, self.specs, self.ids, 1, [self.stock])
        self.assertEqual(plan["route"], READY)
        self.assertEqual(plan["stock_quantity"], 1)
        self.assertEqual(self.stock["remaining"], 1)

    def test_declined_gift_preserves_partial_stock_supplier_suffix(self):
        plan = resolve(self.policy, self.specs, self.ids, 3, [dict(self.stock, remaining=2)])
        self.assertEqual(plan["route"], SUPPLIER)
        self.assertEqual(plan["direct_prefix"], 2)
        self.assertEqual(plan["stock_quantity"], 2)

    def test_requested_gift_still_requires_internal_work(self):
        specs = {**self.specs, "هل تريد اضافه كرت اهداء": "نعم"}
        plan = resolve(self.policy, specs, self.ids, 1, [self.stock])
        self.assertEqual(plan["route"], INTERNAL)
        with self.assertRaisesRegex(ValueError, "mixed_work"):
            resolve(self.policy, specs, self.ids, 1, [])

    def test_physical_negative_choice_still_requires_its_configured_work(self):
        policy = dict(build_policy([
            dict(id="physical", name="نقش", values=[dict(id="yes", name="نعم"), dict(id="no", name="لا")])
        ], dict(default_route=READY, rules={"physical": dict(route=SUPPLIER, physical=True)})), revision=1)
        plan = resolve(policy, {"نقش": "لا"}, self.ids, 1, [])
        self.assertEqual(plan["route"], SUPPLIER)
        self.assertEqual(plan["physical"], {"نقش": "لا"})

    def test_declined_gift_does_not_hide_stock_valuation_hold(self):
        held = dict(self.stock, on_hand=1,
                    eligibility_reason="inventory_valuation_reconciliation_required")
        with self.assertRaisesRegex(ValueError, "inventory_valuation_reconciliation_required"):
            resolve(self.policy, self.specs, self.ids, 1, [held])

    def test_declined_gift_does_not_allow_wrong_physical_stock(self):
        wrong = dict(self.stock, specifications={"الاسم": "اسم آخر", "الون": "ذهبي"})
        plan = resolve(self.policy, self.specs, self.ids, 1, [wrong])
        self.assertEqual(plan["route"], SUPPLIER)
        self.assertFalse(plan["covered"])

    def test_unknown_negative_option_still_blocks(self):
        with self.assertRaisesRegex(ValueError, "unknown_option"):
            resolve(self.policy, {**self.specs, "خيار غير معروف": "لا"}, self.ids, 1, [])

    def _review(self, specs, tasks, state, stock=(), quantity=1):
        from option_preparation_policy import resolve_review
        item = SimpleNamespace(order_item_id="line", options_normalized=specs, name="sample")
        return resolve_review(self.policy, specs, self.ids, quantity, stock, variant_id=None,
                              order_number="test", item=item, state=state, tasks=tasks)

    def test_review_keeps_linked_card_and_separates_pending_notes(self):
        gift, message = "هل تريد اضافه كرت اهداء", "الكتابه على الكرت"
        specs = {**self.specs, gift: "نعم", message: "Card", "ملاحظات": "Keep Case"}
        tasks = [dict(item_type="internal_operational", source_order_item_id="line",
                      operational_item_id="card", supplier_export=False, blocks_order_completion=True,
                      linked_specs=[dict(name=k, value=specs[k]) for k in (gift, message)])]
        state = {}
        plan = self._review(specs, tasks, state)
        self.assertEqual(plan["route"], SUPPLIER)
        self.assertEqual(plan["physical"], {"الاسم": "امال", "الون": "ذهبي"})
        self.assertEqual(set(state["supplier_export_excluded_spec_keys"]), {gift, message, "ملاحظات"})
        self.assertEqual(len(tasks), 2)
        self.assertEqual(tasks[1]["linked_specs"][0]["value"], "Keep Case")
        self.assertTrue(tasks[1]["blocks_order_completion"])
        self.assertFalse(tasks[1]["supplier_export"])
        self._review(specs, tasks, state)
        self.assertEqual(len(tasks), 2)

    def test_review_notes_are_not_declined_gift_or_stock_identity(self):
        tasks = []
        specs = {**self.specs, "ملاحظات": "لا"}
        plan = self._review(specs, tasks, {})
        self.assertEqual(plan["route"], SUPPLIER)
        self.assertEqual([s["name"] for s in tasks[0]["linked_specs"]], ["ملاحظات"])
        self.assertEqual(self._review(specs, [], {}, [self.stock])["route"], INTERNAL)

    def test_review_preserves_mixed_work_guard_without_task_evidence(self):
        specs = {**self.specs, "ملاحظات": "sample"}
        for tasks, quantity in [(None, 1), ([], 2), ([dict(source_order_item_id="line",
                linked_specs=[dict(name="ملاحظات", value="stale")])], 1)]:
            with self.assertRaisesRegex(ValueError, "mixed_work"):
                self._review(specs, tasks, {}, quantity=quantity)

    def test_split_keeps_raw_service_and_exact_color(self):
        from unittest.mock import patch
        self.policy["_deferred_supplier_ids"] = ["name"]
        raw = dict(self.stock, supplier_service_ids=["name"], specifications={"الون": "ذهبي"})
        specs = {**self.specs, "هل تريد اضافه كرت اهداء": "نعم", "الكتابه على الكرت": "Card"}
        with patch("stock_order_files.enabled", return_value=True):
            plan = self._review(specs, [], {}, [raw])
            self.assertEqual(plan["stock_quantity"], 1)
            self.assertEqual(plan["supplier_service_ids"], ["name"])
            self.assertEqual(plan["route"], SUPPLIER)
            with self.assertRaisesRegex(ValueError, "review_stock"):
                self._review(dict(specs, الون="فضي"), [], {}, [raw])
