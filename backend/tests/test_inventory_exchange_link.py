"""Existing exchange + existing canonical order, real Mongo/HTTP evidence."""
import asyncio
from copy import deepcopy
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient

from inventory_exchange_link import LINKS, PROFILE, ensure_indexes
from inventory_exchange_link_routes import make_inventory_exchange_link_router
from inventory_order_intake import run_once
from inventory_reservation_lifecycle import consume_inventory_reservations
from fulfillment_v2_routes import (
    _consume_order_inventory_reservations, _inventory_identity_snapshot,
    persist_component_source_snapshot,
)
from operational_atomic import operational_owner
from return_decision_routes import make_return_decision_router
from purchase_receiving_service import stable_id
from tests.test_operational_salla_release import consumed_product_fixture

STAMP = "2027-01-02T00:00:00+00:00"
BASE = "/api/inventory-v2/exchanges/exchange"


@unittest.skipUnless(os.environ.get("MZ2_TEST_MONGO_URI"), "requires isolated loopback replica")
class ExchangeLinkMongo(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        uri = os.environ["MZ2_TEST_MONGO_URI"]
        self.assertIn(urlsplit(uri).hostname, {"localhost", "127.0.0.1", "::1"})
        self.mongo = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
        self.db = self.mongo["inventory_exchange_2703_" + uuid4().hex]
        self.assertTrue((await self.db.command("hello")).get("setName"))
        self.flags = patch.dict(os.environ, {"MEZAN_INVENTORY_PENDING_REVIEW_ENABLED": "true",
            "MEZAN_INVENTORY_EXCHANGE_LINK_ENABLED": "true"})
        self.flags.start()
        self.addCleanup(self.flags.stop)
        _, self.owner, self.location, self.rid, _, _ = await consumed_product_fixture(self.db)
        self.user = {"id": self.owner, "role": "owner"}
        await self.db.users.insert_one({**self.user, "is_active": True})
        await self.db.mz2_atomic_owners.insert_one({"_id": self.owner, "revision": 0,
            "writes_paused": True, "physical_inventory_writes_paused": False, "inventory_control_revision": 1})
        await self.db.settings.insert_one({"user_id": self.owner, "g47_inventory": {
            "component_lifecycle_starts_at": "2026-01-01T00:00:00+00:00",
            "pending_review_reservations_starts_at": "2027-01-01T00:00:00+00:00"}})
        await self.db.warehouse_locations_warehouses.update_one({"id": "w"}, {"$set": {"status": "active"}})
        part = {"receipt_id": self.rid, "lot_id": self.rid, "inventory_row_key": "receipt:" + self.rid,
            "location_id": "l", "warehouse_id": "w", "quantity": 2,
            "eligibility_identity": _inventory_identity_snapshot(self.location["occupancy"]["items"][0])}
        await self.db.mezan_inventory_reservations_v2.insert_one({"id": "original-hold", "user_id": self.owner,
            "order_number": "original", "line_key": "salla:original:a", "status": "active", "quantity": 2,
            "product_id": "123", "mezan_product_id": "product", "allocations": [part]})
        await _consume_order_inventory_reservations(self.db, user_id=self.owner, order_numbers=["original"],
            actor_id=self.owner, batch_id="original-shipment")
        await self.db.unified_orders.insert_one({"user_id": self.owner, "order_number": "original",
            "raw_by_source": {"salla_direct": {"id": "original-id", "reference_id": "original",
                "date": "2026-12-01T00:00:00+00:00", "items": [{"id": "a", "product_id": "123", "quantity": 8}]}}})
        self.case = {"id": "exchange", "order_id": "original-id", "order_number": "original",
            "created_at": STAMP, "actor_id": self.owner, "items": [{"id": "a", "product_id": "123", "quantity": 2}],
            "shipping": {"status": "pending"}, "purchases": [], "contributions": [], "future_replacement_order_id": None}
        await self.db.operational_balance_states_v1.insert_one({"_id": self.owner, "owner_id": self.owner,
            "status": "active", "revision": 1, "customer_exchanges": [deepcopy(self.case)]})
        await self.db.return_cases.insert_one({"id": "return", "user_id": self.owner, "order_number": "original",
            "status": "approved", "version": 2, "approval": {"selected_option": "return_replace"},
            "events": [], "execution_gates": {"inventory": "blocked_until_inspection"}, "selected_items": [{
                "order_item_id": "salla:original:a", "quantity_ordered": 8, "quantity_return": 2,
                "product_id": "123", "sku": "fixture-v1"}]})
        await self.source()
        await ensure_indexes(self.db)
        self.app = FastAPI()
        async def current_user():
            return dict(self.user)
        self.app.include_router(make_inventory_exchange_link_router(self.db, current_user), prefix="/api")
        self.app.include_router(make_return_decision_router(self.db, current_user), prefix="/api")
        self.api = AsyncClient(transport=ASGITransport(app=self.app), base_url="http://test")
        self.addAsyncCleanup(self.api.aclose)

    async def asyncTearDown(self):
        self.assertTrue(self.db.name.startswith("inventory_exchange_2703_"))
        await self.mongo.drop_database(self.db.name)
        self.mongo.close()

    async def source(self, number="replacement", *, quantity=2, product="123", variant="v1", created=STAMP):
        raw = {"id": number + "-id", "reference_id": number, "date": created, "updated_at": STAMP,
            "status": {"slug": "under_review", "name": "under_review"}, "payment_method": "cod",
            "items": [{"id": "b", "product_id": product, "variant_id": variant, "sku": "fixture-v1",
                       "name": "Synthetic replacement", "quantity": quantity}]}
        async def persist(scoped):
            await scoped.unified_orders.update_one({"user_id": self.owner, "order_number": number}, {"$set": {
                "user_id": self.owner, "order_number": number, "order_date": created, "order_status_slug": "under_review",
                "raw_by_source.salla_direct": deepcopy(raw)}}, upsert=True)
            return {"created": True}
        await persist_component_source_snapshot(self.db, user_id=self.owner, order_number=number,
            payload=raw, persist=persist, allow_inventory_intake=True, allow_delivery_observation=False)

    async def read(self, replacement="replacement", expected=200):
        response = await self.api.get(BASE + "/context", params={"replacement_order_number": replacement} if replacement else {})
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    async def request(self, **changes):
        view = await self.read()
        return {"request_id": str(uuid4()), "expected_session_scope": view["session_scope"],
            "expected_case_revision": view["case_revision"], "replacement_order_number": "replacement",
            "expected_source_revision": view["candidate"]["source_revision"],
            "lines": [{"original_item_id": "a", "source_line_id": "b", "quantity": 2}],
            "return_case_id": "return", **changes}

    async def bind(self, payload=None, expected=200, path=BASE):
        response = await self.api.post(path + "/replacement-link", json=payload or await self.request())
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    async def stock(self):
        return (await self.db.warehouse_locations.find_one({"id": "l"}))["occupancy"]["total_quantity"]

    async def authorities(self):
        names = ("warehouse_locations", "mezan_inventory_reservations_v2", "mezan_component_consumption_units_v1",
            "mezan_inventory_receipts_v2", "return_cases", "operational_balance_states_v1", "general_ledger",
            "accounting_general_ledger_v2", "unified_orders")
        return {name: await self.db[name].find({}).sort("_id", 1).to_list(1000) for name in names}

    async def test_metadata_link_does_not_change_stock_orders_return_or_financial_state(self):
        before = await self.authorities()
        payload = await self.request()
        result = await self.bind(payload)
        self.assertTrue(result["linked"])
        self.assertEqual(result["link"]["effect"], "metadata_only")
        self.assertEqual(await self.authorities(), before)
        replay = await self.bind(payload)
        self.assertTrue(replay["duplicate"])
        self.assertEqual(replay["link"], result["link"])
        self.assertEqual(await self.db[LINKS].count_documents({}), 1)

    async def test_actual_inspected_return_and_existing_replacement_lifecycle_are_separate(self):
        await self.bind()
        self.assertEqual(await self.stock(), 6)
        result = await run_once(self.db, limit=1)
        self.assertEqual(result["retry"], 0)
        view = await self.read(None)
        self.assertEqual(view["outbound"]["reserved_quantity"], 2)
        self.assertEqual(view["outbound"]["issued_quantity"], 0)
        self.assertEqual(view["inbound"]["state"], "awaiting_inspection")
        inspection = await self.api.post("/api/returns-v2/cases/return/inspect", json={"expected_version": 2,
            "employee_note": "Synthetic receipt inspection", "items": [{"order_item_id": "salla:original:a",
                "received_quantity": 2, "accepted_quantity": 2, "sellable_quantity": 2, "damaged_quantity": 0}]})
        self.assertEqual(inspection.status_code, 200, inspection.text)
        original = await self.db.mezan_inventory_reservations_v2.find_one({"id": "original-hold"})
        restock = {"expected_version": 3, "order_item_id": "salla:original:a",
            "original_issue_id": stable_id("inventory-issue", str(original["_id"]), 0),
            "receipt_id": self.rid, "location_id": "l", "quantity": 2}
        response = await self.api.post("/api/returns-v2/cases/return/restock", json=restock)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(await self.stock(), 8)
        await consume_inventory_reservations(self.db, user_id=self.owner, order_numbers=["replacement"],
            actor_id=self.owner, batch_id="replacement-shipment")
        self.assertEqual(await self.stock(), 6)
        view = await self.read(None)
        self.assertEqual(view["inbound"]["state"], "restocked")
        self.assertEqual(view["inbound"]["restocked_quantity"], 2)
        self.assertEqual(view["outbound"]["issued_quantity"], 2)
        self.assertEqual(view["outbound"]["reserved_quantity"], 0)
        self.assertEqual(await consume_inventory_reservations(self.db, user_id=self.owner,
            order_numbers=["replacement"], actor_id=self.owner, batch_id="replacement-shipment"), 0)
        replay = await self.api.post("/api/returns-v2/cases/return/restock", json=restock)
        self.assertEqual(replay.json(), response.json())
        self.assertEqual(await self.stock(), 6)

    async def test_different_replacement_product_variant_is_declared_not_reconstructed(self):
        await self.source(product="different-product", variant="different-option")
        result = await self.bind()
        line = result["link"]["lines"][0]
        self.assertEqual(line["product_id"], "different-product")
        self.assertEqual(line["variant_id"], "different-option")
        self.assertEqual(await self.stock(), 6)

    async def test_exact_case_source_and_line_quantities_reject_drift_before_insert(self):
        cases = [({"expected_case_revision": "0"*64}, "exchange_case_revision_changed"),
            ({"expected_source_revision": 99}, "exchange_source_revision_changed"),
            ({"lines": [{"original_item_id": "a", "source_line_id": "b", "quantity": 1}]}, "exchange_replacement_quantity_mismatch"),
            ({"lines": [{"original_item_id": "a", "source_line_id": "wrong", "quantity": 2}]}, "exchange_replacement_lines_mismatch")]
        for changes, code in cases:
            response = await self.bind(await self.request(**changes), expected=409)
            self.assertEqual(response["detail"]["code"], code)
            self.assertTrue(response["detail"]["not_applied"])
        self.assertEqual(await self.db[LINKS].count_documents({}), 0)

    async def test_uniqueness_and_request_replay_conflict(self):
        payload = await self.request()
        await self.bind(payload)
        conflict = await self.bind({**payload, "return_case_id": None}, expected=409)
        self.assertEqual(conflict["detail"]["code"], "exchange_request_replay_conflict")
        other = {**deepcopy(self.case), "id": "other-exchange"}
        await self.db.operational_balance_states_v1.update_one({"_id": self.owner}, {"$push": {"customer_exchanges": other}})
        view = (await self.api.get("/api/inventory-v2/exchanges/other-exchange/context",
            params={"replacement_order_number": "replacement"})).json()
        request = {**payload, "request_id": str(uuid4()), "expected_case_revision": view["case_revision"]}
        conflict = await self.bind(request, expected=409, path="/api/inventory-v2/exchanges/other-exchange")
        self.assertEqual(conflict["detail"]["code"], "exchange_replacement_already_linked")

    async def test_actual_source_order_alias_cannot_bind_to_a_second_case(self):
        await self.bind()
        await self.source(number="replacement-alias")
        await self.db.unified_orders.update_one({"user_id": self.owner, "order_number": "replacement-alias"}, {"$set": {
            "raw_by_source.salla_direct.id": "replacement-id"}})
        await self.db.operational_balance_states_v1.update_one({"_id": self.owner}, {"$push": {
            "customer_exchanges": {**deepcopy(self.case), "id": "alias-case"}}})
        base = "/api/inventory-v2/exchanges/alias-case"
        response = await self.api.get(base + "/context", params={"replacement_order_number": "replacement-alias"})
        self.assertEqual(response.status_code, 200)
        view = response.json()
        self.assertFalse(view["capabilities"]["bind"])
        request = {"request_id": str(uuid4()), "expected_session_scope": view["session_scope"],
            "expected_case_revision": view["case_revision"], "replacement_order_number": "replacement-alias",
            "expected_source_revision": view["candidate"]["source_revision"],
            "lines": [{"original_item_id": "a", "source_line_id": "b", "quantity": 2}]}
        result = await self.bind(request, expected=409, path=base)
        self.assertEqual(result["detail"]["code"], "exchange_replacement_already_linked")
        self.assertEqual(await self.db[LINKS].count_documents({}), 1)

    async def test_get_disabled_and_unauthorized_post_never_prepare_indexes(self):
        payload = await self.request()
        await self.db.drop_collection(LINKS)
        self.assertNotIn(LINKS, await self.db.list_collection_names())
        await self.read()
        self.assertNotIn(LINKS, await self.db.list_collection_names())
        with patch.dict(os.environ, {"MEZAN_INVENTORY_EXCHANGE_LINK_ENABLED": "false"}):
            await self.bind(payload, expected=409)
        self.assertNotIn(LINKS, await self.db.list_collection_names())
        await self.db.users.update_one({"id": self.owner}, {"$set": {"role": "employee"}})
        await self.bind(payload, expected=403)
        self.assertNotIn(LINKS, await self.db.list_collection_names())
        await self.db.users.update_one({"id": self.owner}, {"$set": {"role": "owner"}})
        await self.bind(payload)
        indexes = await self.db[LINKS].index_information()
        self.assertTrue(indexes["uq_inventory_exchange_replacement_source_v1"]["unique"])

    async def test_concurrent_identical_request_creates_one_metadata_receipt(self):
        payload = await self.request()
        results = await asyncio.gather(*(self.api.post(BASE + "/replacement-link", json=payload) for _ in range(4)))
        self.assertTrue(all(result.status_code == 200 for result in results), [r.text for r in results])
        self.assertEqual(sum(not result.json()["duplicate"] for result in results), 1)
        self.assertEqual(await self.db[LINKS].count_documents({}), 1)

    async def test_feature_off_is_readable_but_never_binds_or_adopts_history(self):
        payload = await self.request()
        with patch.dict(os.environ, {"MEZAN_INVENTORY_EXCHANGE_LINK_ENABLED": "false"}):
            self.assertFalse((await self.read())["capabilities"]["bind"])
            response = await self.bind(payload, expected=409)
            self.assertEqual(response["detail"]["code"], "exchange_prospective_intake_required")
        await self.source(created="2020-01-01T00:00:00+00:00")
        self.assertFalse((await self.read())["capabilities"]["bind"])
        await self.bind(await self.request(), expected=409)
        self.assertEqual(await self.db[LINKS].count_documents({}), 0)

    async def test_owner_fresh_scope_and_extra_financial_fields_are_rejected(self):
        payload = await self.request()
        response = await self.api.post(BASE + "/replacement-link", json={**payload, "amount": "100.00"})
        self.assertEqual(response.status_code, 422)
        await self.db.users.update_one({"id": self.owner}, {"$set": {"role": "employee"}})
        response = await self.api.post(BASE + "/replacement-link", json=payload)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(await self.db[LINKS].count_documents({}), 0)

    async def test_profile_denies_stock_financial_control_even_if_caught(self):
        await self.bind()
        document = await self.db[LINKS].find_one({})
        await self.db[LINKS].delete_many({})
        before = await self.authorities()
        async def forbidden(scoped, name, operation):
            await scoped[LINKS].insert_one(deepcopy(document))
            try:
                await operation(scoped[name])
            except HTTPException:
                pass
            return {"ignored": True}
        attempts = [("warehouse_locations", lambda collection: collection.update_one({"user_id": self.owner, "id": "l"}, {"$inc": {"occupancy.total_quantity": -1}})),
            ("general_ledger", lambda collection: collection.insert_one({"user_id": self.owner, "amount": 1})),
            ("mz2_atomic_owners", lambda collection: collection.update_one({"_id": self.owner}, {"$set": {"writes_paused": False}}))]
        for name, operation in attempts:
            with self.assertRaises(HTTPException):
                await operational_owner(self.db, self.owner, lambda scoped: forbidden(scoped, name, operation), profile=PROFILE)
            self.assertEqual(await self.db[LINKS].count_documents({}), 0)
        self.assertEqual(await self.authorities(), before)
        self.assertTrue((await self.db.mz2_atomic_owners.find_one({"_id": self.owner}))["writes_paused"])

    async def test_profile_rejects_mutation_or_extra_document_fields(self):
        await self.bind()
        document = await self.db[LINKS].find_one({})
        async def update(scoped):
            await scoped[LINKS].update_one({"user_id": self.owner, "id": document["id"]}, {"$set": {"effect": "changed"}})
        with self.assertRaises(HTTPException):
            await operational_owner(self.db, self.owner, update, profile=PROFILE)
        await self.db[LINKS].delete_many({})
        document["financial_amount"] = 100
        async def insert(scoped):
            await scoped[LINKS].insert_one(document)
        with self.assertRaises(HTTPException):
            await operational_owner(self.db, self.owner, insert, profile=PROFILE)
        self.assertEqual(await self.db[LINKS].count_documents({}), 0)

    async def test_newer_options_revision_cannot_display_old_hold_as_current(self):
        await self.bind()
        await run_once(self.db, limit=1)
        self.assertEqual((await self.read(None))["outbound"]["reserved_quantity"], 2)
        await self.db.unified_orders.update_one({"user_id": self.owner, "order_number": "replacement"}, {"$inc": {
            "g47_salla_snapshot.revision": 1}})
        view = await self.read(None)
        self.assertEqual(view["outbound"]["state"], "awaiting_source_reconciliation")
        self.assertIsNone(view["outbound"]["reserved_quantity"])
        self.assertIsNotNone(view["link"])

    async def test_malformed_case_and_unrelated_return_are_domain_errors(self):
        await self.db.operational_balance_states_v1.update_one({"_id": self.owner}, {"$set": {
            "customer_exchanges.0.items": ["not-an-item"]}})
        response = await self.api.get(BASE + "/context")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["code"], "exchange_case_items_unresolved")
        await self.db.operational_balance_states_v1.update_one({"_id": self.owner}, {"$set": {
            "customer_exchanges.0.items": deepcopy(self.case["items"])}})
        await self.db.return_cases.update_one({"id": "return"}, {"$set": {
            "selected_items.0.order_item_id": "salla:original:unrelated"}})
        result = await self.bind(expected=409)
        self.assertEqual(result["detail"]["code"], "exchange_return_context_unresolved")
        await self.db.return_cases.update_one({"id": "return"}, {"$set": {
            "selected_items.0.order_item_id": "salla:original:a", "selected_items.0.quantity_return": 4}})
        result = await self.bind(expected=409)
        self.assertEqual(result["detail"]["code"], "exchange_return_context_unresolved")

    async def test_existing_save_exchange_producer_uses_raw_source_ids_and_link_accepts_it(self):
        from tests.test_operational_balance_exchanges import seed, create
        from inventory_exchange_link import context, bind_replacement, LinkRequest
        await self.db.users.insert_many([{"id": "owner", "role": "owner", "is_active": True},
            {"id": "staff", "role": "employee", "created_by": "owner", "is_active": True,
             "operational_balance_permissions": ["view", "move"]}])
        await self.db.mz2_financial_accounts.insert_many([
            {"id": "bank", "user_id": "owner", "name": "Synthetic bank", "account_type": "bank", "currency": "SAR", "status": "active"},
            {"id": "cash", "user_id": "owner", "name": "Synthetic cash", "account_type": "cash", "currency": "SAR", "status": "active"}])
        await self.db.mezan_suppliers_v2.insert_one({"id": "supplier", "user_id": "owner", "name": "Synthetic supplier", "status": "active"})
        await seed(self.db)
        actual = await create(self.db)
        self.assertEqual(actual["items"][0]["id"], "a")
        self.assertFalse(actual["items"][0]["id"].startswith("salla:"))
        await self.db.mz2_atomic_owners.update_one({"_id": "owner"}, {"$set": {
            "physical_inventory_writes_paused": False, "inventory_control_revision": 1}}, upsert=True)
        await self.db.settings.insert_one({"user_id": "owner", "g47_inventory": {
            "pending_review_reservations_starts_at": "2027-01-01T00:00:00+00:00"}})
        raw = {"id": "producer-replacement-id", "reference_id": "producer-replacement", "date": STAMP,
            "updated_at": STAMP, "status": {"slug": "under_review"},
            "items": [{"id": "replacement-line", "product_id": "p2", "quantity": 2}]}
        async def persist(scoped):
            await scoped.unified_orders.insert_one({"user_id": "owner", "order_number": "producer-replacement",
                "order_date": STAMP, "raw_by_source": {"salla_direct": raw}})
            return {"created": True}
        await persist_component_source_snapshot(self.db, user_id="owner", order_number="producer-replacement",
            payload=raw, persist=persist, allow_inventory_intake=True, allow_delivery_observation=False)
        user = {"id": "owner", "role": "owner"}
        view = await context(self.db, user, actual["id"], "producer-replacement")
        self.assertTrue(view["capabilities"]["bind"])
        before = await self.db.operational_balance_states_v1.find_one({"_id": "owner"})
        result = await bind_replacement(self.db, user, actual["id"], LinkRequest(
            request_id=str(uuid4()), expected_session_scope=view["session_scope"],
            expected_case_revision=view["case_revision"], replacement_order_number="producer-replacement",
            expected_source_revision=view["candidate"]["source_revision"],
            lines=[{"original_item_id": "a", "source_line_id": "replacement-line", "quantity": 2}]))
        self.assertEqual(result["link"]["lines"][0]["original_item_id"], actual["items"][0]["id"])
        self.assertEqual(await self.db.operational_balance_states_v1.find_one({"_id": "owner"}), before)
