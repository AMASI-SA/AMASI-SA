"""Owner HTTP proof for the bounded Salla list-read diagnostic.

Only the external provider boundary is substituted. The tenant lookup,
authorization, HTTP response and database read are exercised together.
"""
import asyncio
import copy
import json
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from mongomock_motor import AsyncMongoMockClient

from salla_integration import service
from salla_integration.readiness import make_salla_option_readiness_router


PATHS = ("/payment/methods", "/shipping/companies/", "/countries")
PRIVATE = "synthetic-private-value-never-returned"


class SallaOptionReadinessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = AsyncMongoMockClient().readiness
        self.actor = {"id": "owner-a", "role": "owner", "is_active": True}
        self.integration = {
            "user_id": "owner-a", "status": "connected",
            "scope": "orders.read_write products.read_write",
            "access_token": PRIVATE, "refresh_token": PRIVATE,
        }
        await self.db.salla_integrations.insert_one(copy.deepcopy(self.integration))
        await self.db.salla_integrations.insert_one({
            "user_id": "owner-b", "status": "connected", "scope": "payments.read",
        })
        self.before = await self.db.salla_integrations.find({}).to_list(None)
        self.calls = []
        self.responses = {path: {"success": True, "data": [{"id": 1, "name": PRIVATE}]}
                          for path in PATHS}

        async def current_user():
            if self.actor is None:
                raise HTTPException(status_code=401, detail="unauthenticated")
            return self.actor

        async def provider(db, owner_id, method, path, **kwargs):
            self.calls.append((owner_id, method, path, kwargs))
            self.assertIs(db, self.db)
            response = self.responses[path]
            if isinstance(response, Exception):
                raise response
            return response

        self.provider_patch = patch.object(service, "call_salla", provider)
        self.provider_patch.start()
        self.addCleanup(self.provider_patch.stop)
        app = FastAPI()
        app.include_router(make_salla_option_readiness_router(self.db, current_user),
                           prefix="/salla")
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def read(self, query=""):
        return await self.client.get("/salla/options-readiness" + query)

    async def test_provider_reads_even_when_stored_list_claims_are_missing(self):
        response = await self.read()
        self.assertEqual(response.status_code, 200)
        value = response.json()
        self.assertTrue(value["read_only"])
        self.assertFalse(value["order_creation_authorized"])
        self.assertTrue(value["orders_create_scope_claimed"])
        self.assertEqual([c[2] for c in self.calls], list(PATHS))
        self.assertTrue(all(c[0] == "owner-a" and c[1] == "GET" for c in self.calls))
        self.assertTrue(all(c["state"] == "available" for c in value["checks"]))
        self.assertTrue(all(c["scope_claimed"] is False for c in value["checks"]))
        self.assertTrue(all(c["item_count"] == 1 for c in value["checks"]))
        self.assertTrue(all(c["complete_catalog"] is False for c in value["checks"]))
        self.assertNotIn(PRIVATE, response.text)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertIn("Authorization", response.headers["vary"])
        self.assertEqual(await self.db.salla_integrations.find({}).to_list(None), self.before)
        self.assertEqual(await self.db.list_collection_names(), ["salla_integrations"])

    async def test_requested_owner_cannot_override_authenticated_owner(self):
        await self.read("?owner_id=owner-b&user_id=owner-b")
        self.assertTrue(all(call[0] == "owner-a" for call in self.calls))

    async def test_non_owners_and_disabled_owners_cannot_probe(self):
        for actor in (
            {"id": "owner-a", "role": "admin"},
            {"id": "staff", "role": "employee", "created_by": "owner-a"},
            {"id": "owner-a", "role": "owner", "disabled": True},
            {"id": "owner-a", "role": "owner", "is_active": False},
            {"id": "owner-a", "role": "owner", "deleted_at": "synthetic"},
            {"id": "", "role": "owner"},
        ):
            with self.subTest(actor=actor):
                self.actor = actor
                self.assertEqual((await self.read()).status_code, 403)
        self.assertEqual(self.calls, [])

    async def test_unauthenticated_request_cannot_probe(self):
        self.actor = None
        self.assertEqual((await self.read()).status_code, 401)
        self.assertEqual(self.calls, [])

    async def test_scope_rejection_is_distinct_and_does_not_hide_other_reads(self):
        self.responses[PATHS[0]] = service.SallaError(PRIVATE, status_code=403)
        response = await self.read()
        checks = response.json()["checks"]
        self.assertEqual(checks[0]["state"], "permission_denied")
        self.assertEqual(checks[0]["http_status"], 403)
        self.assertEqual([c["state"] for c in checks[1:]], ["available", "available"])
        self.assertNotIn(PRIVATE, response.text)

    async def test_invalid_token_stops_remaining_probes(self):
        self.responses[PATHS[0]] = service.SallaError(
            PRIVATE, status_code=401, needs_reauth=True,
        )
        checks = (await self.read()).json()["checks"]
        self.assertEqual([c["state"] for c in checks],
                         ["reauthorization_required", "not_checked", "not_checked"])
        self.assertEqual(len(self.calls), 1)

    async def test_disconnected_integration_performs_no_provider_read(self):
        await self.db.salla_integrations.update_one(
            {"user_id": "owner-a"}, {"$set": {"status": "disconnected"}},
        )
        value = (await self.read()).json()
        self.assertFalse(value["connected"])
        self.assertTrue(all(c["state"] == "not_connected" for c in value["checks"]))
        self.assertEqual(self.calls, [])

    async def test_missing_integration_does_not_use_another_owners_connection(self):
        await self.db.salla_integrations.delete_one({"user_id": "owner-a"})
        self.assertFalse((await self.read()).json()["connected"])
        self.assertEqual(self.calls, [])

    async def test_known_claims_are_not_mistaken_for_provider_authorization(self):
        await self.db.salla_integrations.update_one(
            {"user_id": "owner-a"},
            {"$set": {"scope": "payments.read shipping.read metadata.read"}},
        )
        self.responses[PATHS[1]] = service.SallaError(PRIVATE, status_code=403)
        value = (await self.read()).json()
        self.assertFalse(value["orders_create_scope_claimed"])
        self.assertTrue(all(c["scope_claimed"] for c in value["checks"]))
        self.assertEqual(value["checks"][1]["state"], "permission_denied")
        self.assertFalse(value["order_creation_authorized"])

    async def test_only_a_valid_bounded_list_is_a_successful_read(self):
        for data in (None, {"data": []}, {"success": False, "data": []},
                     {"success": True, "data": {}},
                     {"success": True, "data": [PRIVATE]},
                     {"success": True, "data": [{}] * 101}):
            with self.subTest(data=data):
                self.responses[PATHS[0]] = data
                response = await self.read()
                self.assertEqual(response.json()["checks"][0]["state"], "invalid_response")
                self.assertNotIn(PRIVATE, response.text)

    async def test_empty_read_does_not_claim_an_enabled_payment_or_final_catalog(self):
        self.responses[PATHS[0]] = {"success": True, "data": []}
        check = (await self.read()).json()["checks"][0]
        self.assertEqual(check["state"], "available")
        self.assertEqual(check["item_count"], 0)
        self.assertFalse(check["complete_catalog"])

    async def test_provider_failure_is_sanitized(self):
        for error in (service.SallaError(PRIVATE, status_code=429),
                      service.SallaError(PRIVATE, status_code=503),
                      RuntimeError(PRIVATE)):
            with self.subTest(error=error):
                self.responses[PATHS[0]] = error
                response = await self.read()
                self.assertEqual(response.json()["checks"][0]["state"], "unavailable")
                self.assertNotIn(PRIVATE, response.text)

    async def test_each_provider_read_has_a_deadline(self):
        async def slow(*args, **kwargs):
            await asyncio.sleep(1)
        with patch.object(service, "call_salla", slow), patch(
            "salla_integration.readiness.READ_TIMEOUT_SECONDS", 0.01,
        ):
            response = await asyncio.wait_for(self.read(), 0.5)
        self.assertTrue(all(c["state"] == "timeout" for c in response.json()["checks"]))

    async def test_unknown_connection_is_not_reported_as_disconnected(self):
        async def failed_lookup(*args, **kwargs):
            raise RuntimeError(PRIVATE)
        with patch.object(service, "get_integration", failed_lookup):
            response = await self.read()
        value = response.json()
        self.assertIsNone(value["connected"])
        self.assertIsNone(value["orders_create_scope_claimed"])
        self.assertTrue(all(c["state"] == "unavailable" and c["scope_claimed"] is None
                            for c in value["checks"]))
        self.assertEqual(self.calls, [])
        self.assertNotIn(PRIVATE, response.text)

    async def test_integration_lookup_also_has_a_deadline(self):
        async def slow_lookup(*args, **kwargs):
            await asyncio.sleep(1)
        with patch.object(service, "get_integration", slow_lookup), patch(
            "salla_integration.readiness.READ_TIMEOUT_SECONDS", 0.01,
        ):
            response = await asyncio.wait_for(self.read(), 0.5)
        self.assertIsNone(response.json()["connected"])
        self.assertTrue(all(c["state"] == "timeout" for c in response.json()["checks"]))
        self.assertEqual(self.calls, [])

