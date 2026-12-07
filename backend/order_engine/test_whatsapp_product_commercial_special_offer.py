import unittest
from datetime import datetime,timezone
from unittest.mock import AsyncMock
from salla_order_creation.special_offer_read import read_reviewed_gift_offer, project_reviewed_gift
from salla_order_creation.capabilities import assisted_salla_scope_report

NOW=datetime(2026,12,8,1,tzinfo=timezone.utc)
def row(**changes):
    return dict({"id":123,"status":"active","offer_type":"buy_x_get_y","applied_to":"product",
        "start_date":"2026-12-01 00:00:00","expiry_date":"2026-12-31 23:59:59",
        "buy":{"type":"product","quantity":2,"products":[{"id":10,"cost_price":99}]},
        "get":{"type":"product","discount_type":"free-product","quantity":"1","products":[{"id":20,"cost_price":88}]},
        "customer_groups":[9],"scopes":[7],"applied_with_coupon":False},**changes)

class SpecialOfferReadTests(unittest.IsolatedAsyncioTestCase):
    def test_scope_is_optional_and_not_live_authority(self):
        base=assisted_salla_scope_report({"status":"connected","scope":"orders.read_write"})
        self.assertFalse(base["special_offers_read_scope"])
        self.assertNotIn("special_offers_read_scope",base["missing_required_scope_groups"])
        for scope in ("specialoffers.read","specialoffers.read_write"):
            result=assisted_salla_scope_report({"status":"connected","scope":scope})
            self.assertTrue(result["special_offers_read_scope"])
            self.assertFalse(result["special_offers_live_permission_verified"])
            self.assertFalse(result["gift_execution_verified"])

    def test_provider_fact_projection_never_certifies_gift(self):
        result=project_reviewed_gift(row(),offer_id=123,now=NOW)
        self.assertEqual(result["buy_product_ids"],[10])
        self.assertEqual(result["gift_product_ids"],[20])
        self.assertEqual(result["buy_quantity"],2)
        self.assertFalse(result["can_commit_offer"])
        self.assertFalse(result["customer_cart_eligibility_verified"])
        self.assertFalse(result["gift_cost_verified"])
        self.assertTrue(result["priority_and_stacking_unverified"])
        self.assertNotIn("cost_price",str(result))
        self.assertNotIn("customer_groups",result)

    def test_expired_mismatched_or_ambiguous_offer_rejected(self):
        for value in (row(status="inactive"),row(id=124),row(expiry_date="2026-12-07"),
                      row(get={"type":"product","discount_type":"percentage","discount_amount":5,"quantity":1,"products":[{"id":20}]}),
                      row(buy={"type":"product","quantity":1,"products":[{"id":10},{"id":10}]})):
            self.assertIsNone(project_reviewed_gift(value,offer_id=123,now=NOW))

    async def test_only_approved_exact_read_and_no_write(self):
        request=AsyncMock(return_value={"success":True,"data":row()})
        integration=AsyncMock(return_value={"status":"connected","scope":"specialoffers.read"})
        kwargs=dict(approved_offer_ids=(123,),now=NOW,request=request,integration_reader=integration)
        self.assertIsNone(await read_reviewed_gift_offer("db","owner",124,**kwargs))
        request.assert_not_awaited()
        integration.assert_not_awaited()
        result=await read_reviewed_gift_offer("db","owner",123,**kwargs)
        self.assertEqual(result["status"],"owner_review_candidate_only")
        request.assert_awaited_once_with("db","owner","GET","/specialoffers/123")

    async def test_missing_permission_no_provider_request(self):
        request=AsyncMock()
        integration=AsyncMock(return_value={"status":"connected","scope":"products.read"})
        result=await read_reviewed_gift_offer("db","owner",123,approved_offer_ids=(123,),
            now=NOW,request=request,integration_reader=integration)
        self.assertIsNone(result)
        request.assert_not_awaited()
