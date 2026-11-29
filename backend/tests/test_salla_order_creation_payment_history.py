"""Owned historical method discovery, explicit approval and creation provenance."""
import copy
import json
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

from mongomock_motor import AsyncMongoMockClient

from salla_order_creation.payment_history import (
    PaymentHistoryDenied, approve_payment_history, payment_history_preview,
    read_approved_payment_history, require_current_history_approval, revoke_payment_history,
)
from salla_order_creation.readers import read_checkout_payment_methods, SourceUnavailable

PRIVATE = "synthetic-customer-and-old-checkout-never-export"


class PaymentHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = AsyncMongoMockClient().history
        self.integration = {"user_id": "owner", "store_id": 81, "status": "connected",
                            "scope": "orders.read_write products.read_write"}
        await self.db.salla_integrations.insert_one(copy.deepcopy(self.integration))
        await self.db.salla_integrations.insert_one({**self.integration, "user_id": "other", "store_id": 91})
        await self.add_order("owner", "mada", 1)
        await self.add_order("owner", {"code": "credit_card", "name": PRIVATE}, 2)
        await self.add_order("owner", "mada", 3)
        await self.add_order("other", "bank", 4)

    async def add_order(self, owner, method, number):
        await self.db.unified_orders.insert_one({"user_id": owner, "order_date": f"2026-11-{number:02}",
            "payment_method": "cod", "raw_by_source": {"salla_direct": {"id": number,
                "payment_method": method, "payment_status": "paid", "customer": {"name": PRIVATE},
                "payment_actions": {"remaining_action": {"checkout_url": PRIVATE}}}}})

    async def approve(self, methods=None):
        preview = await payment_history_preview(self.db, "owner")
        return await approve_payment_history(self.db, "owner", methods=methods or ["mada"],
                                             history_digest=preview["history_digest"], confirm_active=True)

    async def integration_reader(self, db, owner):
        return await db.salla_integrations.find_one({"user_id": owner}, {"_id": 0})

    async def test_discovery_uses_only_native_owned_method_codes(self):
        before = await self.db.unified_orders.find({}).to_list(None)
        preview = await payment_history_preview(self.db, "owner")
        self.assertEqual(preview["method_candidates"], [
            {"method": "credit_card", "orders_seen": 1}, {"method": "mada", "orders_seen": 2}])
        self.assertFalse(preview["currently_active_verified_by_salla"])
        self.assertTrue(preview["read_only"])
        self.assertFalse(preview["complete_catalog"])
        self.assertEqual(preview["approved_methods"], [])
        self.assertNotIn(PRIVATE, json.dumps(preview))
        self.assertEqual(await self.db.unified_orders.find({}).to_list(None), before)

    async def test_unknown_names_and_root_edits_are_not_guessed(self):
        await self.add_order("owner", "تمارا", 5)
        await self.add_order("owner", {"name": "mada"}, 6)
        await self.add_order("owner", {"code": {"slug": "bank"}}, 9)
        await self.db.unified_orders.insert_one({"user_id": "owner", "payment_method": "bank"})
        preview = await payment_history_preview(self.db, "owner")
        self.assertEqual([row["method"] for row in preview["method_candidates"]], ["credit_card", "mada"])

    async def test_paid_old_order_supplies_a_method_only(self):
        await self.approve()
        before = await self.db.unified_orders.find({}).to_list(None)
        facts = await read_checkout_payment_methods(self.db, "owner", request=self.no_provider,
                                                     integration_reader=self.integration_reader)
        self.assertEqual(facts["source"], "owner_confirmed_salla_order_history")
        self.assertEqual(facts["eligible_create_order_method_candidates"], ["mada"])
        self.assertTrue(facts["owner_confirmed_active"])
        self.assertFalse(facts["currently_active_verified_by_salla"])
        self.assertFalse(facts["can_create_order"])
        for forbidden in ("paid", "payment_status", "checkout_url", "bank_id", PRIVATE):
            self.assertNotIn(forbidden, json.dumps(facts))
        self.assertEqual(await self.db.unified_orders.find({}).to_list(None), before)

    async def no_provider(self, *args, **kwargs):
        self.fail("Owner-approved history must not require the payment list endpoint")

    async def test_confirmation_is_required_and_never_implicit(self):
        preview = await payment_history_preview(self.db, "owner")
        for confirmation in (False, None, 1, "true"):
            with self.subTest(confirmation=confirmation), self.assertRaises(PaymentHistoryDenied):
                await approve_payment_history(self.db, "owner", methods=["mada"],
                    history_digest=preview["history_digest"], confirm_active=confirmation)
        with self.assertRaises(SourceUnavailable):
            await read_checkout_payment_methods(self.db, "owner", request=self.no_provider,
                                                  integration_reader=self.integration_reader)

    async def test_approval_freezes_a_subset_and_never_expands_from_new_orders(self):
        await self.approve()
        await self.add_order("owner", "bank", 7)
        current = await self.integration_reader(self.db, "owner")
        self.assertEqual(read_approved_payment_history(current, "owner")["eligible_create_order_method_candidates"], ["mada"])
        self.assertIsNone(read_approved_payment_history(current, "other"))

    async def test_unseen_duplicate_unknown_or_empty_methods_cannot_be_approved(self):
        preview = await payment_history_preview(self.db, "owner")
        for methods in (["bank"], ["mada", "mada"], ["unknown"], []):
            with self.subTest(methods=methods), self.assertRaises(PaymentHistoryDenied):
                await approve_payment_history(self.db, "owner", methods=methods,
                    history_digest=preview["history_digest"], confirm_active=True)

    async def test_stale_or_foreign_preview_cannot_be_approved(self):
        preview = await payment_history_preview(self.db, "other")
        with self.assertRaises(PaymentHistoryDenied):
            await approve_payment_history(self.db, "owner", methods=["mada"],
                history_digest=preview["history_digest"], confirm_active=True)
        preview = await payment_history_preview(self.db, "owner")
        await self.add_order("owner", "bank", 8)
        with self.assertRaises(PaymentHistoryDenied):
            await approve_payment_history(self.db, "owner", methods=["mada"],
                history_digest=preview["history_digest"], confirm_active=True)

    async def test_store_switch_disconnect_and_revoke_invalidate_approval(self):
        await self.approve()
        current = await self.integration_reader(self.db, "owner")
        facts = read_approved_payment_history(current, "owner")
        await require_current_history_approval(self.db, "owner", facts)
        for change in ({"store_id": 91}, {"status": "disconnected"}):
            with self.subTest(change=change):
                modified = {**current, **change}
                self.assertIsNone(read_approved_payment_history(modified, "owner"))
        await revoke_payment_history(self.db, "owner")
        with self.assertRaises(PaymentHistoryDenied):
            await require_current_history_approval(self.db, "owner", facts)
        other = await self.integration_reader(self.db, "other")
        self.assertNotIn("assisted_payment_history_approval", other)

    async def test_fabricated_or_superseded_evidence_is_rejected(self):
        await self.approve()
        current = await self.integration_reader(self.db, "owner")
        facts = read_approved_payment_history(current, "owner")
        for change in ({"owner_confirmed_active": False}, {"owner_approval_id": "fabricated"},
                       {"eligible_create_order_method_candidates": ["bank"]}, {"can_create_order": True},
                       {"owner_confirmed_active": 1}, {"can_create_order": 0}):
            with self.subTest(change=change), self.assertRaises(PaymentHistoryDenied):
                await require_current_history_approval(self.db, "owner", {**facts, **change})
        await self.approve(["credit_card"])
        with self.assertRaises(PaymentHistoryDenied):
            await require_current_history_approval(self.db, "owner", facts)

    async def test_configuration_storage_failure_returns_only_a_safe_code(self):
        with patch.object(type(self.db.salla_integrations), "update_one", side_effect=RuntimeError(PRIVATE)):
            with self.assertRaisesRegex(PaymentHistoryDenied, "payment_history_approval_unavailable"):
                await self.approve()
            with self.assertRaisesRegex(PaymentHistoryDenied, "payment_history_approval_unavailable"):
                await revoke_payment_history(self.db, "owner")

    async def test_current_provider_catalog_takes_precedence_when_scope_exists(self):
        await self.approve()
        await self.db.salla_integrations.update_one({"user_id": "owner"},
            {"$set": {"scope": "orders.read_write payments.read"}})
        async def provider(db, owner, method, path):
            self.assertEqual((owner, method, path), ("owner", "GET", "/payment/methods"))
            return {"success": True, "data": [{"slug": "credit_card"}]}
        facts = await read_checkout_payment_methods(self.db, "owner", request=provider,
                                                     integration_reader=self.integration_reader)
        self.assertEqual(facts["source"], "salla_payment_methods")
        self.assertEqual(facts["eligible_create_order_method_candidates"], ["credit_card"])

    async def test_real_quote_writer_accepts_current_owner_approval_without_payment_scope(self):
        from salla_order_creation.intent_writer import prepare_salla_unpaid_order_intent
        from salla_order_creation.quote_cipher import decrypt_order_payload
        from .test_salla_order_creation_intent_writer import order, read_product, read_rates
        await self.approve()
        with patch.dict("os.environ", {"MEZAN_ASSISTED_SALLA_PRIVATE_FIELDS_KEY": Fernet.generate_key().decode()}):
            prepared = await prepare_salla_unpaid_order_intent(self.db, user_id="owner",
                intent_id="history-intent", inbox_id="2", conversation_id="3", order=order(),
                selected_rate_id=800, product_reader=read_product, rate_reader=read_rates, enabled=True)
            quote = await self.db.salla_ai_order_quotes.find_one({"user_id": "owner", "intent_id": "history-intent"})
            self.assertEqual(prepared["state"], "ready_for_customer_confirmation")
            self.assertEqual(quote["payment_method_evidence"]["source"], "owner_confirmed_salla_order_history")
            self.assertIsNone(quote["total_sar"])
            self.assertFalse(quote["pricing_verified"])
            self.assertFalse(quote["shipping_price_verified"])
            self.assertNotIn(PRIVATE, str(quote))
            restored = decrypt_order_payload(quote["encrypted_order_payload"], owner_id="owner", intent_id="history-intent")
            self.assertEqual(restored.accepted_methods, ["mada"])
            self.assertEqual(await self.db.salla_ai_order_intents.count_documents({}), 0)

    async def test_revoked_history_cannot_post_or_reserve_a_confirmed_order(self):
        from salla_order_creation.service import CreationDenied
        from .test_salla_order_creation_intent_writer import order
        from .test_salla_order_creation_service import fixture_db, call_create, POST_CREATE_QUOTE
        await self.approve()
        facts = read_approved_payment_history(await self.integration_reader(self.db, "owner"), "owner")
        fixture = fixture_db(order(), quote={**POST_CREATE_QUOTE, "payment_method_evidence": facts})
        await self.db.salla_ai_order_quotes.insert_many(fixture.salla_ai_order_quotes.rows)
        await self.db.salla_ai_order_confirmations.insert_many(fixture.salla_ai_order_confirmations.rows)
        await revoke_payment_history(self.db, "owner")
        with self.assertRaisesRegex(CreationDenied, "current_owner_payment_approval_required"):
            await call_create(self.db, order(), self.no_provider)
        self.assertEqual(await self.db.salla_ai_order_intents.count_documents({}), 0)


class PaymentHistoryHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from fastapi import FastAPI, HTTPException
        from httpx import ASGITransport, AsyncClient
        from salla_integration.payment_history_routes import make_payment_history_router
        self.db = AsyncMongoMockClient().http_history
        self.actor = {"id": "owner", "role": "owner"}
        await self.db.salla_integrations.insert_one({"user_id": "owner", "store_id": 81,
            "status": "connected", "scope": "orders.read_write"})
        await self.db.unified_orders.insert_one({"user_id": "owner", "raw_by_source": {
            "salla_direct": {"id": 1, "payment_method": "mada", "customer": {"name": PRIVATE}}}})
        async def current_user():
            if self.actor is None:
                raise HTTPException(401, "unauthenticated")
            return self.actor
        app = FastAPI()
        app.include_router(make_payment_history_router(self.db, current_user), prefix="/salla")
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def proposal(self):
        preview = (await self.client.get("/salla/payment-history")).json()
        return {"methods": ["mada"], "history_digest": preview["history_digest"], "confirm_active": True}

    async def test_owner_can_approve_known_codes_without_read_scope_or_financial_write(self):
        proposal = await self.proposal()
        before = await self.db.unified_orders.find({}).to_list(None)
        response = await self.client.post("/salla/payment-history/approve", json=proposal)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["approved_methods"], ["mada"])
        self.assertTrue(response.json()["configuration_only"])
        self.assertFalse(response.json()["can_create_order"])
        self.assertNotIn(PRIVATE, response.text)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(await self.db.unified_orders.find({}).to_list(None), before)
        self.assertEqual(set(await self.db.list_collection_names()), {"salla_integrations", "unified_orders"})
        self.assertEqual((await self.client.get("/salla/payment-history")).json()["approved_methods"], ["mada"])

    async def test_nonowner_disabled_and_unauthenticated_cannot_read_or_approve(self):
        proposal = await self.proposal()
        for actor, status in (({"id": "owner", "role": "admin"}, 403),
                              ({"id": "staff", "role": "employee", "created_by": "owner"}, 403),
                              ({"id": "owner", "role": "owner", "disabled": True}, 403),
                              (None, 401)):
            self.actor = actor
            with self.subTest(actor=actor):
                self.assertEqual((await self.client.get("/salla/payment-history")).status_code, status)
                self.assertEqual((await self.client.post("/salla/payment-history/approve", json=proposal)).status_code, status)
                self.assertEqual((await self.client.post("/salla/payment-history/revoke")).status_code, status)
        integration = await self.db.salla_integrations.find_one({"user_id": "owner"})
        self.assertNotIn("assisted_payment_history_approval", integration)

    async def test_client_cannot_select_an_owner_or_claim_confirmation_implicitly(self):
        proposal = await self.proposal()
        for body, status in (({**proposal, "owner_id": "other"}, 422),
                             ({**proposal, "confirm_active": 1}, 422),
                             ({**proposal, "confirm_active": False}, 409)):
            with self.subTest(body=body):
                self.assertEqual((await self.client.post("/salla/payment-history/approve", json=body)).status_code, status)
        integration = await self.db.salla_integrations.find_one({"user_id": "owner"})
        self.assertNotIn("assisted_payment_history_approval", integration)
