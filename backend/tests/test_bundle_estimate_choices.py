"""Catalog-only estimates. Fixtures use no customer data or persistent storage."""
import unittest
from current_bundle_reporting_estimate import _build_line_cost, _Unresolved


class SaleChoice(unittest.TestCase):
    def setUp(self):
        self.catalog = dict(offer=dict(name="offer", cost_price=10, options=[
            dict(id="choice", name="selection", type="radio", required=True,
                 values=[dict(id="a", name="single"), dict(id="b", name="full")])]),
            chain=dict(name="chain"), bracelet=dict(name="bracelet"))
        self.profiles = dict(chain=dict(base_cost=5), bracelet=dict(base_cost=10))
        self.recipe = dict(schema_version=2, items=[
            dict(kind="product", product_id="chain", quantity=1),
            dict(kind="product", product_id="bracelet", quantity=1,
                 condition=dict(option_id="choice", value_id="b"))])
        self.bindings = dict(chain=[dict(id=k, resource_id=k) for k in ("box","bag")])
        self.options = {}
        self.resources = {k:dict(unit_cost=v, name=k) for k,v in
                          dict(box=1.76, bag=1.32, clothes=5.5, embroidery=8).items()}

    def cost(self, choice="a", qty=1, **kw):
        item = dict(quantity=qty, options_raw=[dict(id=777, product_option_id="choice",
            value=dict(id=choice, name="single" if choice=="a" else "full"))], **kw)
        return _build_line_cost(item, "offer", {"offer": self.recipe}, self.catalog,
                                self.profiles, self.options, self.bindings, self.resources)

    def test_sale_shell_not_a_piece(self):
        self.assertEqual(self.cost()["line_total"], 8.08)
        self.assertEqual(self.cost("b", 4)["line_total"], 72.32)
        self.assertEqual(self.cost("a", 3)["line_total"], 24.24)
        self.assertFalse(self.cost()["historical_cost_verified"])
        self.assertFalse(self.cost()["uses_salla_fallback"])

    def test_documented_base_once(self):
        self.profiles["offer"] = dict(bundle_reporting_cost_policy=dict(
            include_parent_base=True, revision=1, evidence_ref="fixture"))
        self.assertEqual(self.cost()["line_total"], 18.08)

    def shawl(self):
        self.catalog["offer"]["variants"] = [dict(id="light"), dict(id="dark")]
        self.profiles["offer"] = dict(base_cost=18,variant_costs=dict(light=18,dark=20))
        self.recipe["items"][1] = dict(kind="current_product", quantity=1, sourcing_mode="auto",
            slots=[dict(slot_id="1", variant_id=None, variant_rules=[
                dict(variant_id=v, conditions=[dict(option_id="choice", value_id=c)])
                for c,v in (("a","light"), ("b","dark"))])])
        self.bindings["offer"] = [dict(id="clothes",resource_id="clothes")]
        self.options["offer"] = [dict(id="work",option_id="choice",value_id="a",resource_id="embroidery")]

    def test_selected_variant_price_and_service(self):
        self.shawl()
        self.assertEqual(self.cost()["line_total"],39.58)
        self.assertEqual(self.cost("b",variant_id="dark")["line_total"],33.58)
        with self.assertRaises(_Unresolved):
            self.cost(variant_id="dark")

    def test_no_guess_on_missing_or_conflicting_variant(self):
        self.shawl()
        rules = self.recipe["items"][1]["slots"][0]["variant_rules"]
        rules[1]["conditions"] = rules[0]["conditions"]
        for choice in ("a","b"):
            with self.assertRaises(_Unresolved):
                self.cost(choice)

    def test_one_box_no_jewelry_bag_in_shawl(self):
        self.profiles["bracelet"]["base_cost"] = 5
        self.assertEqual(self.cost("b",4)["line_total"] + self.cost("a",3)["line_total"],76.56)
        self.shawl()
        omit = dict(binding_kind="product_resource", binding_id="bag", use=False)
        self.recipe["items"][0]["component_overrides"] = [omit]
        with self.assertRaises(_Unresolved):
            self.cost()
        self.profiles["chain"]["composition_components"] = {
            "product_resource:bag":dict(assembly_origin="inhouse",cost_treatment="independent",evidence_ref="fixture")}
        self.assertEqual(self.cost()["line_total"],38.26)
        self.assertEqual(self.cost(qty=6)["line_total"],229.56)
        omit["binding_id"]="unknown"
        with self.assertRaises(_Unresolved):
            self.cost()

    def test_slot_and_embroidery_are_independent_from_gift(self):
        self.shawl()
        product = self.catalog["offer"]
        for oid in ("name","gift"):
            product["options"].extend([
                dict(id=oid,type="radio",name=oid,required=True,
                     values=[dict(id=oid+"Y",name="yes"),dict(id=oid+"N",name="no")]),
                dict(id=oid+"Text",type="text",name=oid+"Text",required=False,values=[])])
        self.options["offer"][0].update(option_id="name",value_id="nameY")
        for code, price in (("a",18),("b",20)):
            for name in (False,True):
                for gift in (False,True):
                    rows = [dict(product_option_id="choice",id=800,value=dict(id=code))]
                    for oid,yes in (("name",name),("gift",gift)):
                        rows.append(dict(product_option_id=oid,id=len(rows),value=dict(id=oid+("Y" if yes else "N"))))
                        if yes:
                            rows.append(dict(product_option_id=oid+"Text",id=len(rows),value="test"))
                    result = _build_line_cost(dict(quantity=1,options_raw=rows),"offer",{"offer":self.recipe},
                        self.catalog,self.profiles,self.options,self.bindings,self.resources)
                    self.assertTrue(result["calculation_cost_available"],result["missing_cost_reasons"])
                    self.assertAlmostEqual(result["line_total"],price+5+1.76+1.32+5.5+8*name)
