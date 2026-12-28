"""Synthetic HTTP regressions for the observed review failure shapes.

Real loopback Mongo transactions; never load production orders or credentials.
"""
import unittest
from unittest.mock import patch

import test_review_local_completion as local


class ObservedReviewTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = local.LocalCompletionTests.asyncSetUp
    asyncTearDown = local.LocalCompletionTests.asyncTearDown
    source_payload = local.LocalCompletionTests.source_payload
    webhook = local.LocalCompletionTests.webhook

    async def service_card_order(self, *, physical=False, classify_after_display=False):
        from order_review_export_controls import ASSIGNMENT_DEFAULTS
        from stock_component_consumption_service import PRODUCT_BINDINGS
        from fulfillment_v2_routes import PRODUCTS
        from salla_stock_opening import physical_key

        await self.db[PRODUCT_BINDINGS].delete_many({"user_id": "owner"})
        product = {"id": "card", "salla_product_id": "card", "mezan_product_id": "mp-card",
                   "user_id": "owner", "name": "Synthetic service card", "sku": "SYN-CARD",
                   "details_loaded": True, "product_type": "service", "type": "service",
                   "unlimited_quantity": True, "raw_salla": {"type": "service", "unlimited_quantity": True}}
        await self.db[PRODUCTS].insert_one(product)
        if physical:
            await self.db.mezan_salla_opening_reviews_v1.insert_one({
                "_id": physical_key("owner", product), "user_id": "owner", "product": "mp-card",
                "provider_id": "card", "physical": True, "revision": 1,
            })
        await self.db[ASSIGNMENT_DEFAULTS].insert_one({
            "user_id": "owner", "product_key": "product:card", "preparation_route": "direct_assembly",
        })
        payload = self.source_payload(number="service-card-order")
        payload["items"].append({"id": "card-line", "product_id": "card", "sku": "SYN-CARD",
                                 "name": "Synthetic service card", "quantity": 1,
                                 "options": [{"name": "Card text", "value": "SYNTHETIC"}]})
        self.assertTrue((await self.webhook(payload, "order.updated"))["synced"])
        detail = await self.client.get("/order-reviews-v1/service-card-order?local_only=true")
        self.assertEqual(detail.status_code, 200, detail.text)
        if classify_after_display:
            await self.db.mezan_salla_opening_reviews_v1.insert_one({
                "_id": physical_key("owner", product), "user_id": "owner", "product": "mp-card",
                "provider_id": "card", "physical": True, "revision": 1,
            })
        with patch.dict("os.environ", {"MEZAN_STOCK_ORDER_FILES_V1": "1"}):
            result = await self.client.post("/order-reviews-v1/service-card-order/complete", json={
                "expected_revision": detail.json()["revision"], "approval_token": detail.json()["approval_token"],
            })
        return result

    async def test_untracked_service_card_direct_assembly_does_not_invent_stock_requirement(self):
        result = await self.service_card_order()
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["state"], "completed")
        workflow = await self.db.order_review_workflows.find_one({"order_number": "service-card-order"})
        card = next(row for row in workflow["items"] if row.get("sku") == "SYN-CARD")
        self.assertEqual(card["preparation_route"], "direct_assembly")
        decision = next(row for row in workflow["fulfillment_decision"]["lines"] if row.get("sku") == "SYN-CARD")
        self.assertFalse(decision["requires_branch_inventory"])
        self.assertEqual(await self.db.mezan_inventory_reservations_v2.count_documents({"order_number": "service-card-order"}), 0)
        self.assertNotIn("stock_route", workflow)
        self.external.assert_not_awaited()

    async def test_service_classified_as_physical_still_requires_real_stock_reservation(self):
        result = await self.service_card_order(physical=True)
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(result.json()["detail"]["code"], "stock_reservation_missing")
        self.assertEqual(await self.db.order_review_workflows.count_documents({"stage": "reviewed"}), 0)
        self.external.assert_not_awaited()

    async def test_physical_classification_changed_after_display_requires_new_approval(self):
        result = await self.service_card_order(classify_after_display=True)
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(result.json()["detail"]["code"], "component_source_event_stale")
        self.assertEqual(await self.db.order_review_workflows.count_documents({"stage": "reviewed"}), 0)
        self.external.assert_not_awaited()

    async def test_ordinary_personalized_order_with_auto_operational_cards(self):
        from order_review_product_defaults import DEFAULTS
        from stock_component_consumption_service import PRODUCT_BINDINGS

        await self.db[PRODUCT_BINDINGS].delete_many({"user_id": "owner"})
        payload = self.source_payload(number="observed-order")
        payload["items"][0]["options"] = [
            {"name": "الاسم", "value": "SYNTHETIC"},
            {"name": "هل تريد تغليف في بوكس", "value": "نعم"},
            {"name": "لون القطعة", "value": "أبيض"},
        ]
        self.assertTrue((await self.webhook(payload, "order.updated"))["synced"])
        await self.db[DEFAULTS].insert_one({
            "user_id": "owner", "product_key": "product:p", "revision": 1,
            "operational_templates": {"wrapping": {
                "id": "wrapping", "name": "تغليف", "image_url": None,
                "linked_spec_keys": ["هل تريد تغليف في بوكس"],
                "conditions": {"هل تريد تغليف في بوكس": "نعم"},
            }},
        })
        detail = await self.client.get("/order-reviews-v1/observed-order?local_only=true")
        self.assertEqual(detail.status_code, 200, detail.text)
        shown = detail.json()
        self.assertEqual(len(shown["operational_items"]), 1)
        self.assertEqual(shown["revision"], 1)
        with patch.dict("os.environ", {"MEZAN_STOCK_ORDER_FILES_V1": "1"}):
            result = await self.client.post("/order-reviews-v1/observed-order/complete", json={
                "expected_revision": shown["revision"], "approval_token": shown["approval_token"],
            })
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["state"], "completed")
        self.assertEqual(result.json()["salla_status_sync"], "not_requested")
        self.external.assert_not_awaited()


class NonstockAssemblyFactsTests(unittest.TestCase):
    def test_missing_conflicting_or_physical_facts_never_exempt_warehouse_stock(self):
        from copy import deepcopy
        from product_fulfillment_rules import nonstock_service_assembly

        product = {"salla_product_id": "card", "mezan_product_id": "mp-card", "product_type": "service",
                   "unlimited_quantity": True, "raw_salla": {"type": "service", "unlimited_quantity": True}}
        self.assertTrue(nonstock_service_assembly(product))
        for change in ({"product_type": "digital"}, {"raw_salla": {"type": "bundle"}},
                       {"mezan_product_id": None}, {"unlimited_quantity": False},
                       {"unlimited_quantity": "true"}, {"is_infinite": False}, {"status": "deleted"}):
            with self.subTest(change=change):
                self.assertFalse(nonstock_service_assembly({**deepcopy(product), **change}))
        self.assertFalse(nonstock_service_assembly(product, {"inventory_policy": "branch_stock_required"}))
        review = {"product": "mp-card", "provider_id": "card", "physical": False, "revision": 2}
        self.assertTrue(nonstock_service_assembly(product, physical_review=review))
        for change in ({"physical": True}, {"physical": None}, {"physical": 0}, {"revision": True},
                       {"revision": 0}, {"product": "other"}, {"provider_id": "other"}):
            with self.subTest(review=change):
                self.assertFalse(nonstock_service_assembly(product, physical_review={**review, **change}))
