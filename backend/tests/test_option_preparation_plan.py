import unittest
from option_preparation_plan import READY, INTERNAL, SUPPLIER, plan_options


class OptionPlanTest(unittest.TestCase):
    def setUp(self):
        self.line = dict(physical_specifications={"الاسم":"عبير"}, quantity=3, salla_product_id="123", default_route=READY,
                         rules={"1": dict(route=SUPPLIER, physical=True)},
                         selected_options=[dict(id="1", name="الاسم", value="عبير")])
        self.row = dict(key="lot", warehouse_id="w", partial_product_ids={"123"},
                        preparation_state="ready_complete", remaining=2,
                        specifications={"الاسم": "عبير"})

    def test_split_without_double_counting(self):
        a, b = plan_options([self.line, self.line], [self.row])
        self.assertEqual([(p["route"], p["quantity"]) for p in a["parts"]],
                         [(READY, 2), (SUPPLIER, 1)])
        self.assertEqual(b["parts"], [dict(route=SUPPLIER, quantity=3)])
        self.assertEqual(self.row["remaining"], 2)

    def test_gift(self):
        self.line["rules"]["2"] = dict(route=INTERNAL, physical=False)
        self.line["selected_options"].append(dict(id="2", name="كرت إهداء", value="مبروك"))
        self.line["quantity"] = 1
        self.assertEqual(plan_options([self.line], [self.row])[0]["parts"][0]["route"], INTERNAL)

    def test_no_false_matches(self):
        for delta in [dict(remaining=0), dict(eligibility_reason="blocked"),
                      dict(specifications={"الاسم": "عبير", "المقاس": "3"}),
                      dict(partial_product_ids={"456"}), dict(preparation_state="requires_preparation")]:
            self.assertEqual(plan_options([self.line], [{**self.row, **delta}])[0]["parts"],
                             [dict(route=SUPPLIER, quantity=3)])

    def test_unknown_or_bundle(self):
        for delta in [dict(rules={}), dict(bundle=True), dict(quantity=-1)]:
            self.assertTrue(plan_options([{**self.line, **delta}], [self.row])[0]["review_required"])

    def test_no_options(self):
        self.line["selected_options"] = []
        self.line["physical_specifications"] = {}
        self.row["specifications"] = {}
        result = plan_options([self.line], [self.row])[0]
        self.assertTrue(result["review_required"])
        self.assertEqual(result["parts"][0]["route"], READY)

    def test_only_proven_declined_order_choices_skip_work(self):
        self.line["quantity"] = 1
        for choices, value, expected in [
            (["نعم", "لا"], "لا", READY),
            (["Yes", "No"], " NO ", READY),
            (["نعم", "لا"], "نعم", INTERNAL),
            (["لا", "لاحقًا"], "لا", INTERNAL),
            ([], "لا", INTERNAL),
            (["لا", "لا"], "لا", INTERNAL),
        ]:
            with self.subTest(choices=choices, value=value):
                line = {**self.line,
                        "rules": {**self.line["rules"], "gift": dict(
                            route=INTERNAL, physical=False,
                            values=[dict(id=str(i), text=text) for i, text in enumerate(choices)])},
                        "selected_options": [*self.line["selected_options"],
                                             dict(id="gift", name="كرت إهداء", value=value)]}
                result = plan_options([line], [self.row])[0]
                self.assertFalse(result["review_required"])
                self.assertEqual(result["parts"][0]["route"], expected)

    def test_declined_unknown_choice_cannot_bypass_missing_rule(self):
        self.line["selected_options"].append(dict(id="unknown", name="كرت", value="لا"))
        self.assertTrue(plan_options([self.line], [self.row])[0]["review_required"])

    def test_incomplete_choice_identity_does_not_skip_work(self):
        self.line["quantity"] = 1
        for values in ([dict(text="نعم"), dict(text="لا")],
                       [dict(id="same", text="نعم"), dict(id="same", text="لا")]):
            with self.subTest(values=values):
                line = {**self.line,
                        "rules": {**self.line["rules"], "gift": dict(
                            route=INTERNAL, physical=False, values=values)},
                        "selected_options": [*self.line["selected_options"],
                                             dict(id="gift", name="كرت", value="لا")]}
                self.assertEqual(plan_options([line], [self.row])[0]["parts"][0]["route"], INTERNAL)
