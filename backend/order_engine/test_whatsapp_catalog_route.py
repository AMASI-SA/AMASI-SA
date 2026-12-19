"""No-network Salla public catalog projection and signed route acceptance."""
import copy
import hashlib
import hmac
import json
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.order_engine.whatsapp_catalog_route import (
    public_salla_product, make_whatsapp_catalog_router, InvalidProduct
)
from backend.order_engine.whatsapp_stage_service_auth import CATALOG_PATH
from backend.order_engine.whatsapp_catalog_option_graph import conditional_option_graph

NOW=1800000000
KEY=b"K"*32
NONCE="abcdefgh1234567890abcdefgh"
KID="key1"


def product(**changes):
    row={
        "id":963652299,
        "name":"سوار بالاسم وزهرة لامعة",
        "price":{"amount":99,"currency":"SAR"},
        "pre_tax_price":{"amount":99,"currency":"SAR"},
        "tax":{"amount":7.92,"currency":"SAR"},
        "taxed_price":{"amount":106.92,"currency":"SAR"},
        "status":"sale","quantity":4,"unlimited_quantity":False,
        "urls":{"customer":"https://amasi-sa.com/ar/swar/p963652299"},
        "main_image":"https://cdn.salla.sa/product.png",
        "images":[{"url":"https://cdn.salla.sa/product.png"}],
        "options":[],
        "supplier_cost":45,
        "customer_mobile":"private",
    }
    row.update(changes)
    return row


def signed(body):
    ts=str(NOW)
    msg="\n".join(("POST",CATALOG_PATH,ts,NONCE,KID,
                   hashlib.sha256(body).hexdigest())).encode()
    return {
        "x-amasi-key-id":KID,"x-amasi-nonce":NONCE,
        "x-amasi-timestamp":ts,
        "x-amasi-signature":hmac.new(KEY,msg,hashlib.sha256).hexdigest(),
        "content-type":"application/json"
    }


def graph_selector(oid, name, values, *, parent=None):
    option=dict(id=oid,name=name,type="radio",purpose="form",required=True,
                visibility="always",
                values=[dict(id=vid,name=label,price={"amount":fee,"currency":"SAR"},
                             is_out_of_stock=out)
                        for vid,label,fee,out in values])
    if parent is not None:
        option.update(visibility="on_condition",visibility_condition_option=parent[0],
                      visibility_condition_value=parent[1],visibility_condition_type="=")
    return option


def graph_text(oid, name, *, required=False):
    return dict(id=oid,name=name,type="text",purpose="form",required=required,
                visibility="always",values=[])


def graph_product(count=9):
    """Synthetic nine-field form: parent, text, hidden branches, box and note."""
    options=[
        graph_selector(11,"فئة تجريبية",[(21,"الفئة أ",10,False),(22,"الفئة ب",0,False)]),
        graph_text(12,"اسم تجريبي",required=True),
        graph_text(13,"حرف تجريبي",required=True),
        graph_selector(14,"مقاس الفئة أ",[(31,"L",0,False),(32,"XL",0,False)],parent=(11,21)),
        graph_selector(15,"مقاس الفئة ب",[(41,"مقاس تجريبي",0,False)],parent=(11,22)),
        graph_selector(16,"لون الفئة أ",[(51,"لون أ",0,False),(52,"لون ب",0,False)],parent=(11,21)),
        graph_selector(17,"لون الفئة ب",[(61,"لون تجريبي",0,False)],parent=(11,22)),
        graph_selector(18,"علبة تجريبية",[(71,"إضافة علبة",15,False),(72,"دون علبة",0,False)]),
        graph_text(19,"ملاحظة تجريبية"),
    ]
    while len(options)<count-1:
        options.append(graph_text(1000+len(options),"حقل تجريبي "+str(len(options))))
    if len(options)<count:
        options.append(graph_selector(199,"إضافة أخيرة",
            [(299,"متاح",3,False),(300,"غير متاح",4,True)]))
    return product(id=123,name="منتج تجريبي",skus=[],options=options,
                   url="https://amasi-sa.com/ar/synthetic/p123",
                   urls={"customer":"https://amasi-sa.com/ar/synthetic/p123"},
                   price={"amount":100,"currency":"SAR"},
                   pre_tax_price={"amount":100,"currency":"SAR"},
                   tax={"amount":8,"currency":"SAR"},
                   taxed_price={"amount":108,"currency":"SAR"},
                   quantity=None,unlimited_quantity=True)


class OptionGraphRecordLimitTest(unittest.TestCase):
    def project(self, row):
        return public_salla_product(row,fetched_at=NOW,detailed=True)

    def test_nine_records_preserve_conditions_fees_stock_and_v1_wire(self):
        row=graph_product()
        v1=self.project(row)
        before=copy.deepcopy(v1)
        result=conditional_option_graph(row,v1)
        self.assertEqual(v1,before)
        self.assertEqual(len(result["options"]),9)
        self.assertEqual([o["id"] for o in result["options"]],[str(o["id"]) for o in row["options"]])
        self.assertEqual(result["source"],"verified_salla_mezan_option_graph_v2")
        for index,value in ((3,"21"),(4,"22"),(5,"21"),(6,"22")):
            self.assertEqual(v1["options"][index]["condition"],{"option_id":"11","value_id":value})
            self.assertEqual(result["options"][index]["condition"],
                             {"option_id":"11","value_id":value,"operator":"=="})
        self.assertEqual(result["options"][0]["values"][0]["price_delta_sar"],"10.00")
        self.assertEqual([v["price_delta_sar"] for v in result["options"][7]["values"]],["15.00","0.00"])
        self.assertTrue(all(v["out_of_stock"] is False for o in result["options"] for v in o["values"]))
        self.assertTrue(result["final_quote_required"])

    def test_thirty_two_records_retain_last_fee_and_stock_markers(self):
        row=graph_product(32)
        result=conditional_option_graph(row,self.project(row))
        self.assertEqual(len(result["options"]),32)
        self.assertEqual(result["options"][-1]["id"],"199")
        self.assertEqual([(v["id"],v["price_delta_sar"],v["out_of_stock"])
                         for v in result["options"][-1]["values"]],
                         [("299","3.00",False),("300","4.00",True)])

    def test_thirty_three_records_reject_even_with_matching_projection(self):
        row=graph_product(32)
        projected=self.project(row)
        row["options"].append(graph_text(9001,"حقل زائد"))
        projected["options"].append(dict(id="9001",name="حقل زائد",type="text",
            purpose="form",required=False,visibility="always",condition=None,values=[]))
        self.assertEqual(len(row["options"]),len(projected["options"]))
        with self.assertRaisesRegex(InvalidProduct,"unsupported_option_graph"):
            conditional_option_graph(row,projected)

    def test_thirty_two_parent_chain_accepts_but_cycle_is_rejected(self):
        row=graph_product(32)
        row["options"]=[graph_selector(1000+i,"اختيار تجريبي "+str(i),
            [(2000+i,"قيمة تجريبية",0,False)],
            parent=(999+i,1999+i) if i else None) for i in range(32)]
        projected=self.project(row)
        result=conditional_option_graph(row,projected)
        self.assertEqual(len(result["options"]),32)
        self.assertEqual(result["options"][-1]["condition"],
                         {"option_id":"1030","value_id":"2030","operator":"=="})
        row["options"][0].update(visibility="on_condition",
            visibility_condition_option=1031,visibility_condition_value=2031,
            visibility_condition_type="==")
        projected["options"][0].update(visibility="on_condition",
            condition={"option_id":"1031","value_id":"2031"})
        with self.assertRaises(InvalidProduct):
            conditional_option_graph(row,projected)

    def test_identity_fee_stock_and_shape_guards_hold_above_eight(self):
        def duplicate_option(r,p):
            r["options"][-1]["id"]=11
            p["options"][-1]["id"]="11"
        def choice_collision(r,p):
            r["options"][0]["values"][0]["id"]=11
            p["options"][0]["values"][0]["id"]="11"
        cases=(
            ("raw_identity",lambda r,p:r.update(id=124)),
            ("projected_identity",lambda r,p:p.update(product_id="124")),
            ("unverified",lambda r,p:p.update(options_verified=False)),
            ("missing_fee",lambda r,p:r["options"][0]["values"][0].pop("price")),
            ("unknown_fee",lambda r,p:r["options"][0]["values"][0].update(price=None)),
            ("different_fee",lambda r,p:r["options"][0]["values"][0]["price"].update(amount=11)),
            ("negative_fee",lambda r,p:r["options"][0]["values"][0]["price"].update(amount=-1)),
            ("foreign_currency",lambda r,p:r["options"][0]["values"][0]["price"].update(currency="USD")),
            ("missing_stock",lambda r,p:r["options"][0]["values"][0].pop("is_out_of_stock")),
            ("unknown_stock",lambda r,p:r["options"][0]["values"][0].update(is_out_of_stock=None)),
            ("stock_disagreement",lambda r,p:p["options"][0]["values"][0].update(out_of_stock=True)),
            ("product_advanced",lambda r,p:r.update(active_advance=True)),
            ("restricted",lambda r,p:r.update(has_restriction=True)),
            ("option_advanced",lambda r,p:r["options"][3].update(advance=True)),
            ("value_advanced",lambda r,p:r["options"][0]["values"][0].update(advance=True)),
            ("time_dependent",lambda r,p:r["options"][3].update(availability_duration=1)),
            ("paid_text",lambda r,p:r["options"][1].update(additional_price=1)),
            ("unsupported_kind",lambda r,p:p["options"][0].update(type="checkbox")),
            ("variant_purpose",lambda r,p:p["options"][0].update(purpose="variants")),
            ("duplicate_option",duplicate_option),
            ("choice_option_collision",choice_collision),
        )
        for count in (9,32):
            for name,change in cases:
                row=graph_product(count);projected=self.project(row);change(row,projected)
                with self.subTest(records=count,guard=name),self.assertRaises(InvalidProduct):
                    conditional_option_graph(row,projected)

    def test_conditions_parents_cycles_and_skus_remain_fail_closed(self):
        def missing_parent(r,p):
            r["options"][3]["visibility_condition_option"]=9999
            p["options"][3]["condition"]["option_id"]="9999"
        def missing_value(r,p):
            r["options"][3]["visibility_condition_value"]=9999
            p["options"][3]["condition"]["value_id"]="9999"
        def self_parent(r,p):
            r["options"][3].update(visibility_condition_option=14,visibility_condition_value=31)
            p["options"][3]["condition"].update(option_id="14",value_id="31")
        def cycle(r,p):
            r["options"][0].update(visibility="on_condition",visibility_condition_type="=",
                                   visibility_condition_option=14,visibility_condition_value=31)
            p["options"][0].update(visibility="on_condition",
                                   condition={"option_id":"14","value_id":"31"})
        cases=(
            ("missing_operator",lambda r,p:r["options"][3].pop("visibility_condition_type")),
            ("unknown_operator",lambda r,p:r["options"][3].update(visibility_condition_type="contains")),
            ("stray_condition",lambda r,p:r["options"][0].update(visibility_condition_type="=")),
            ("missing_parent",missing_parent),("missing_value",missing_value),
            ("self_parent",self_parent),("cycle",cycle),
            ("sku_source",lambda r,p:r.update(skus=[{"id":701}])),
            ("sku_projection",lambda r,p:p.update(variants=[{"id":"701"}])),
        )
        for count in (9,32):
            for name,change in cases:
                row=graph_product(count);projected=self.project(row);change(row,projected)
                with self.subTest(records=count,guard=name),self.assertRaises(InvalidProduct):
                    conditional_option_graph(row,projected)

    def test_per_option_twelve_choice_bound_remains(self):
        for count in (9,32):
            row=graph_product(count)
            row["options"][0]["values"].extend([
                dict(id=200+i,name="قيمة "+str(i),price={"amount":0,"currency":"SAR"},
                     is_out_of_stock=False) for i in range(11)])
            projected=self.project(row)
            with self.subTest(records=count),self.assertRaises(InvalidProduct):
                conditional_option_graph(row,projected)


class OptionGraphSignedRouteRecordLimitTest(unittest.TestCase):
    def response(self,row,action,*,requested_id="123",bad_auth=None):
        provider=AsyncMock(return_value={"success":True,"data":row})
        app=FastAPI()
        app.include_router(make_whatsapp_catalog_router(
            db=object(),fixed_owner_id="test_tenant",active_keys={KID:KEY},
            claim_nonce=lambda *_:bad_auth!="nonce",now_fn=lambda:NOW),prefix="/api")
        body=json.dumps({"action":action,"product_id":requested_id}).encode()
        headers=signed(body)
        if bad_auth=="signature":
            headers["x-amasi-signature"]="0"*64
        with patch("backend.order_engine.whatsapp_catalog_route.call_salla",provider):
            response=TestClient(app).post(CATALOG_PATH,content=body,headers=headers)
        return response,provider

    def test_signed_v1_and_v2_keep_nine_and_thirty_two_records(self):
        for count in (9,32):
            with self.subTest(records=count):
                row=graph_product(count)
                before=copy.deepcopy(row)
                v1,p1=self.response(row,"product")
                v2,p2=self.response(row,"product_pricing_v2")
                self.assertEqual(v1.status_code,200,v1.text)
                self.assertEqual(v2.status_code,200,v2.text)
                one,two=v1.json(),v2.json()
                self.assertEqual(one["schema"],"amasi_verified_salla_catalog_v1")
                self.assertEqual(two["schema"],"amasi_verified_salla_option_graph_v2")
                self.assertEqual(len(one["products"]),1)
                self.assertEqual(len(two["products"]),1)
                a,b=one["products"][0],two["products"][0]
                self.assertEqual(len(a["options"]),count)
                self.assertEqual(len(b["options"]),count)
                self.assertTrue(a["options_verified"])
                self.assertTrue(b["final_quote_required"])
                self.assertEqual(b["display_price_sar"],"108.00")
                self.assertIs(b["price_includes_tax"],True)
                for option in a["options"]:
                    if option["condition"] is not None:
                        self.assertEqual(set(option["condition"]),{"option_id","value_id"})
                normalized=copy.deepcopy(b)
                normalized["source"]="verified_salla_mezan_read_v1"
                for option in normalized["options"]:
                    if option["condition"] is not None:
                        self.assertEqual(option["condition"].pop("operator"),"==")
                self.assertEqual(normalized,a)
                self.assertEqual(row,before)
                for provider in (p1,p2):
                    provider.assert_awaited_once()
                    self.assertEqual(provider.await_args.args[1:],("test_tenant","GET","/products/123"))
                self.assertNotIn("supplier_cost",v2.text)
                self.assertNotIn("customer_mobile",v2.text)

    def test_thirty_three_rejects_v2_without_changing_v1_fallback(self):
        row=graph_product(33)
        v1,_=self.response(row,"product")
        v2,_=self.response(row,"product_pricing_v2")
        self.assertEqual(v1.status_code,200,v1.text)
        self.assertEqual(v2.status_code,200,v2.text)
        self.assertEqual(len(v1.json()["products"]),1)
        self.assertFalse(v1.json()["products"][0]["options_verified"])
        self.assertEqual(v1.json()["products"][0]["options"],[])
        self.assertEqual(v2.json()["schema"],"amasi_verified_salla_option_graph_v2")
        self.assertEqual(v2.json()["products"],[])

    def test_bad_v2_auth_still_prevents_provider_reads(self):
        for count in (9,32):
            for auth in ("signature","nonce"):
                with self.subTest(records=count,auth=auth):
                    response,provider=self.response(graph_product(count),"product_pricing_v2",bad_auth=auth)
                    self.assertEqual(response.status_code,401)
                    self.assertEqual(response.json(),{"detail":"service_unauthorized"})
                    provider.assert_not_awaited()

    def test_invalid_expanded_graphs_are_filtered_without_writes(self):
        for count in (9,32):
            for guard in ("fee","stock","condition","sku","identity"):
                row=graph_product(count)
                if guard=="fee":row["options"][0]["values"][0].pop("price")
                elif guard=="stock":row["options"][0]["values"][0].pop("is_out_of_stock")
                elif guard=="condition":row["options"][3]["visibility_condition_type"]="contains"
                elif guard=="sku":row["skus"]=[{"id":701}]
                else:row["id"]=124
                with self.subTest(records=count,guard=guard):
                    response,provider=self.response(row,"product_pricing_v2")
                    self.assertEqual(response.status_code,200,response.text)
                    self.assertEqual(response.json()["products"],[])
                    provider.assert_awaited_once()
                    self.assertEqual(provider.await_args.args[1:],("test_tenant","GET","/products/123"))


class SallaCatalogTest(unittest.TestCase):
    def test_public_product_excludes_internal_fields(self):
        info=public_salla_product(product(),fetched_at=NOW,detailed=True)
        self.assertEqual(info["base_price_sar"],"99.00")
        self.assertEqual(info["image_urls"],["https://cdn.salla.sa/product.png"])
        self.assertEqual(info["display_price_sar"],"106.92")
        self.assertTrue(info["price_includes_tax"])
        self.assertTrue(info["options_verified"])
        self.assertNotIn("supplier_cost",str(info))
        self.assertNotIn("customer_mobile",str(info))

    def test_editor_bom_is_removed_only_from_public_description(self):
        plain="<p>ساعة أنيقة</p><p>مناسبة للإهداء</p>"
        edited="<p>ساعة أنيقة\ufeff</p><p>مناسبة للإهداء&#65279;</p>"
        for detailed in (False, True):
            expected=public_salla_product(product(description=plain),
                                          fetched_at=NOW,detailed=detailed)
            actual=public_salla_product(product(description=edited),
                                        fetched_at=NOW,detailed=detailed)
            self.assertEqual(actual,expected)
            self.assertEqual(actual["description_public"],"ساعة أنيقة مناسبة للإهداء")
            self.assertEqual(actual["display_price_sar"],"106.92")
            self.assertNotIn("\ufeff",actual["description_public"])

    def test_salla_discount_price_not_free_zero(self):
        sale=public_salla_product(
            product(sale_price={"amount":80,"currency":"SAR"},
                    pre_tax_price={"amount":80,"currency":"SAR"},
                    tax={"amount":6.40,"currency":"SAR"},
                    taxed_price={"amount":86.40,"currency":"SAR"}),
            fetched_at=NOW,detailed=True
        )
        self.assertEqual(sale["base_price_sar"],"99.00")
        self.assertEqual(sale["display_price_sar"],"86.40")
        zero=public_salla_product(
            product(sale_price={"amount":0,"currency":"SAR"}),
            fetched_at=NOW,detailed=True
        )
        self.assertEqual(zero["display_price_sar"],"106.92")

    def test_real_salla_detail_field_shapes_with_options(self):
        # Same public field structure verified against Amasi Salla read API.
        row=product(
            quantity=None, unlimited_quantity=True,
            url="https://amasi-sa.com/ar/AMS11847-سوار-بالاسم-وزهرة-لامعة-مخصص",
            urls={"customer":"https://amasi-sa.com/ar/AMS11847-سوار-بالاسم-وزهرة-لامعة-مخصص"},
            sale_price={"amount":99,"currency":"SAR"},
            options=[
                {"id":858952591,"name":"الاسم","type":"text",
                 "purpose":"form","required":False,"visibility":"always","values":[]},
                {"id":220181128,"name":"اللون","type":"radio",
                 "purpose":"form","required":True,"visibility":"always",
                 "values":[
                     {"id":245832621,"name":"ذهبي",
                      "price":{"amount":0,"currency":"SAR"},"is_out_of_stock":False},
                     {"id":1485585070,"name":"فضي",
                      "price":{"amount":0,"currency":"SAR"},"is_out_of_stock":False}
                 ]}
            ]
        )
        result=public_salla_product(row,fetched_at=NOW,detailed=True)
        self.assertTrue(result["options_verified"])
        self.assertEqual(result["display_price_sar"],"106.92")
        self.assertEqual(result["inventory_hint"],"unlimited")
        self.assertEqual(len(result["options"]),2)
        self.assertFalse(result["options"][0]["required"])
        self.assertTrue(result["options"][1]["required"])
        self.assertEqual(len(result["options"][1]["values"]),2)
        self.assertEqual(result["options"][1]["values"][0]["name"],"ذهبي")
        self.assertNotIn("supplier_cost",str(result))

    def test_official_salla_image_field_without_main_image(self):
        info=public_salla_product(
            product(main_image=None,images=[{
                "image":"https://cdn.salla.sa/salla-gallery.jpg",
                "thumbnail":"https://cdn.salla.sa/salla-thumbnail.jpg"
            }]),fetched_at=NOW,detailed=True
        )
        self.assertEqual(info["image_urls"],[
            "https://cdn.salla.sa/salla-gallery.jpg"
        ])

    def test_untrusted_gallery_image_remains_blocked(self):
        with self.assertRaises(Exception):
            public_salla_product(
                product(main_image=None,images=[{
                    "image":"https://other.invalid/gallery.jpg"
                }]),fetched_at=NOW,detailed=True
            )

    def test_real_salla_100_pre_tax_108_storefront(self):
        result=public_salla_product(product(
            price={"amount":100,"currency":"SAR"},
            pre_tax_price={"amount":100,"currency":"SAR"},
            tax={"amount":8,"currency":"SAR"},
            taxed_price={"amount":108,"currency":"SAR"},
            sale_price={"amount":0,"currency":"SAR"},
        ),fetched_at=NOW,detailed=True)
        self.assertEqual(result["base_price_sar"],"100.00")
        self.assertEqual(result["display_price_sar"],"108.00")
        self.assertIs(result["price_includes_tax"],True)
        self.assertNotIn("supplier_cost",str(result))

    def test_unverified_or_inconsistent_storefront_tax_denied(self):
        for change in (
            {"taxed_price":None},
            {"taxed_price":{"amount":99,"currency":"USD"}},
            {"taxed_price":{"amount":100,"currency":"SAR"}},
            {"tax":{"amount":-1,"currency":"SAR"}},
            {"taxed_price":{"amount":"NaN","currency":"SAR"}},
        ):
            with self.subTest(change=change),self.assertRaises(InvalidProduct):
                public_salla_product(product(**change),fetched_at=NOW,detailed=True)

    def test_unrecognized_options_not_claimed(self):
        row=product(options=[{"unknown_option":"unverified"}])
        result=public_salla_product(row,fetched_at=NOW,detailed=True)
        self.assertFalse(result["options_verified"])
        self.assertEqual(result["options"],[])

    def test_hidden_foreign_image_or_currency_rejected(self):
        for change in ({"status":"hidden"},
                       {"main_image":"http://127.0.0.1/private"},
                       {"price":{"amount":99,"currency":"USD"}}):
            with self.subTest(change=change),self.assertRaises(Exception):
                public_salla_product(product(**change),fetched_at=NOW,detailed=True)

    def test_signed_catalog_search_no_order_or_pii(self):
        fake=AsyncMock(return_value={
            "success":True,"data":[product()]})
        app=FastAPI()
        app.include_router(make_whatsapp_catalog_router(
            db=object(),fixed_owner_id="test_tenant",active_keys={KID:KEY},
            claim_nonce=lambda *_:True,now_fn=lambda:NOW),prefix="/api")
        data=json.dumps({"action":"search","keyword":"سوار"},
                         separators=(",",":")).encode()
        with patch("backend.order_engine.whatsapp_catalog_route.call_salla",fake):
            response=TestClient(app).post(CATALOG_PATH,content=data,headers=signed(data))
        self.assertEqual(response.status_code,200,response.text)
        result=response.json()
        self.assertEqual(len(result["products"]),1)
        self.assertNotIn("customer_mobile",str(result))
        self.assertNotIn("supplier_cost",str(result))
        self.assertEqual(fake.await_args.args[1],"test_tenant")
        self.assertEqual(fake.await_args.args[2],"GET")
        self.assertIn("keyword=",fake.await_args.args[3])

    def test_versioned_option_graph_preserves_inequality_and_v1_shape(self):
        first=dict(id=11,name="اختر الطقم",type="radio",purpose="form",required=True,
                   visibility="always",values=[dict(id=21,name="الأم",price={"amount":229,"currency":"SAR"},is_out_of_stock=False),
                   dict(id=22,name="الأم والبنت",price={"amount":299,"currency":"SAR"},is_out_of_stock=False)])
        second=dict(id=12,name="مقاس البنت",type="radio",purpose="form",required=True,
                    visibility="on_condition",visibility_condition_option=11,visibility_condition_value=21,
                    visibility_condition_type="!=",values=[dict(id=23,name="صغير",price={"amount":0,"currency":"SAR"},is_out_of_stock=False)])
        row=product(skus=[],options=[first,second])
        fake=AsyncMock(return_value={"success":True,"data":row})
        app=FastAPI()
        app.include_router(make_whatsapp_catalog_router(db=object(),fixed_owner_id="test_tenant",
            active_keys={KID:KEY},claim_nonce=lambda *_:True,now_fn=lambda:NOW),prefix="/api")
        client=TestClient(app)
        with patch("backend.order_engine.whatsapp_catalog_route.call_salla",fake):
            for action in ("product","product_pricing_v2"):
                body=json.dumps({"action":action,"product_id":str(row["id"])}).encode()
                response=client.post(CATALOG_PATH,content=body,headers=signed(body))
                self.assertEqual(response.status_code,200,response.text)
                result=response.json()
                self.assertEqual(len(result["products"]),1)
                item=result["products"][0]
                expected={"option_id":"11","value_id":"21"}
                if action=="product_pricing_v2":
                    expected["operator"]="!="
                    self.assertEqual(result["schema"],"amasi_verified_salla_option_graph_v2")
                    self.assertEqual(item["source"],"verified_salla_mezan_option_graph_v2")
                else:
                    self.assertEqual(result["schema"],"amasi_verified_salla_catalog_v1")
                self.assertEqual(item["options"][1]["condition"],expected)
                self.assertEqual(item["options"][0]["values"][1]["price_delta_sar"],"299.00")
                self.assertTrue(item["final_quote_required"])
                self.assertNotIn("supplier_cost",str(item))
        self.assertEqual(fake.await_count,2)
        self.assertTrue(all(c.args[2]=="GET" and c.args[3]=="/products/"+str(row["id"])
                            for c in fake.await_args_list))

    def test_versioned_graph_rejects_missing_operator_cycles_and_advanced_prices(self):
        from backend.order_engine.whatsapp_catalog_option_graph import conditional_option_graph
        import copy
        first=dict(id=11,name="اختر الطقم",type="radio",purpose="form",required=True,
                   visibility="always",values=[dict(id=21,name="الأم",price={"amount":229,"currency":"SAR"},is_out_of_stock=False)])
        second=dict(id=12,name="مقاس البنت",type="radio",purpose="form",required=True,
                    visibility="on_condition",visibility_condition_option=11,visibility_condition_value=21,
                    visibility_condition_type="!=",values=[dict(id=22,name="صغير",price={"amount":0,"currency":"SAR"},is_out_of_stock=False)])
        valid=product(skus=[],options=[first,second])
        cases=[]
        for op in (None,"contains",">"):
            bad=copy.deepcopy(valid)
            bad["options"][1]["visibility_condition_type"]=op
            cases.append(bad)
        cyclic=copy.deepcopy(valid)
        cyclic["options"][0].update(visibility="on_condition",visibility_condition_option=12,
                                    visibility_condition_value=22,visibility_condition_type="==")
        cases.append(cyclic)
        advanced=copy.deepcopy(valid);advanced["options"][1]["advance"]=True;cases.append(advanced)
        missing=copy.deepcopy(valid);del missing["options"][0]["values"][0]["price"];cases.append(missing)
        unknown_stock=copy.deepcopy(valid);del unknown_stock["options"][0]["values"][0]["is_out_of_stock"];cases.append(unknown_stock)
        wrong=copy.deepcopy(valid);wrong["options"][1]["visibility_condition_value"]=99;cases.append(wrong)
        variant=copy.deepcopy(valid);variant["skus"]=[{"id":31}];cases.append(variant)
        for bad in cases:
            with self.subTest(bad=bad),self.assertRaises(InvalidProduct):
                conditional_option_graph(bad,public_salla_product(bad,fetched_at=NOW,detailed=True))

    def test_signature_blocks_provider_lookup(self):
        fake=AsyncMock()
        app=FastAPI()
        app.include_router(make_whatsapp_catalog_router(
            db=object(),fixed_owner_id="test_tenant",active_keys={KID:KEY},
            claim_nonce=lambda *_:True,now_fn=lambda:NOW),prefix="/api")
        data='{"action":"search","keyword":"سوار"}'.encode("utf-8")
        bad=signed(data)
        bad["x-amasi-signature"]="0"*64
        with patch("backend.order_engine.whatsapp_catalog_route.call_salla",fake):
            resp=TestClient(app).post(CATALOG_PATH,content=data,headers=bad)
        self.assertEqual(resp.status_code,401)
        fake.assert_not_awaited()

if __name__=="__main__":
    unittest.main()
