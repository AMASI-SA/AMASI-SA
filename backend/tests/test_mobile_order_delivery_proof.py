"""Saved delivery-photo reads through the actual tracking HTTP permission seam."""
from copy import deepcopy
import hashlib
import os
import unittest
from urllib.parse import urlparse
from uuid import uuid4

from fastapi import FastAPI, Request
import httpx
from motor.motor_asyncio import AsyncIOMotorClient

from mobile_app_permissions import MOBILE_APP_ACCESS, MOBILE_APP_ACCESS_OWNER_FIELD
from mobile_app_request_context import mobile_app_request_user
from mobile_order_tracking import make_mobile_order_tracking_router, TRACKING_PERMISSION


class DeliveryProofTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        uri = os.environ.get("MZ2_TEST_MONGO_URI", "")
        parsed = urlparse(uri)
        self.assertIn(parsed.hostname, {"127.0.0.1", "localhost"})
        self.assertTrue(parsed.port)
        self.assertFalse(parsed.username or parsed.password)
        self.mongo = AsyncIOMotorClient(uri, tz_aware=True, serverSelectionTimeoutMS=5000)
        self.addCleanup(self.mongo.close)
        self.db = self.mongo["mobile_delivery_proof_test_" + uuid4().hex]
        await self.db.command("ping")

        async def cleanup():
            self.assertTrue(self.db.name.startswith("mobile_delivery_proof_test_"))
            await self.mongo.drop_database(self.db.name)
        self.addAsyncCleanup(cleanup)
        self.owner = {"id": "owner-a", "role": "owner"}
        self.employee = {"id": "employee-a", "role": "viewer", "created_by": "owner-a"}
        await self.db.users.insert_many([deepcopy(self.owner), deepcopy(self.employee)])
        self.user = {**self.employee, "_session_client": "amasi_mobile"}
        await self.db[MOBILE_APP_ACCESS].insert_one({MOBILE_APP_ACCESS_OWNER_FIELD: "owner-a",
            "user_id": "employee-a", "permissions": [TRACKING_PERMISSION], "enabled": True})

        async def current_user(request: Request):
            return await mobile_app_request_user(self.db, deepcopy(self.user),
                path=request.url.path, method=request.method)
        app = FastAPI()
        app.include_router(make_mobile_order_tracking_router(self.db, current_user), prefix="/api")
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)
        await self.db.unified_orders.insert_one({"user_id": "owner-a", "order_number": "10001",
            "order_id": "source-10001", "order_status": "delivered", "shipping_company": "Current carrier",
            "raw_by_source": {"salla_direct": {"id": "source-10001", "reference_id": "10001",
                "status": {"slug": "delivered"}, "items": []}}})
        self.assignment = {"user_id": "owner-a", "id": "assignment-original", "driver_id": "driver-original",
            "driver_name_snapshot": "الموصل الذي سلّم", "order_id": "source-10001", "order_number": "10001",
            "assigned_at": "2026-11-30T23:00:00Z", "delivered_at": "2026-12-01T06:00:00Z",
            "status": "delivered", "active": False, "delivery_proof_reference": "proof-original"}
        await self.db.store_delivery_assignments.insert_many([deepcopy(self.assignment),
            {**self.assignment, "id": "assignment-current", "driver_id": "driver-current",
             "driver_name_snapshot": "الموصل الحالي", "delivered_at": None,
             "status": "assigned", "active": True, "delivery_proof_reference": "wrong-proof"}])
        # Byte fixtures are only test evidence, never customer data or a seeded photo.
        self.content = b"\x89PNG\r\n\x1a\nsynthetic-proof-bytes"
        self.proof = {"user_id": "owner-a", "token": "proof-original", "driver_id": "driver-original",
            "assignment_id": "assignment-original", "bound_assignment_id": "assignment-original",
            "status": "bound", "bound_at": self.assignment["delivered_at"], "evidence_kind": "delivery_proof",
            "content_type": "image/png", "content": self.content, "size": len(self.content),
            "sha256": hashlib.sha256(self.content).hexdigest()}
        await self.db.store_delivery_delivery_proofs.insert_one(deepcopy(self.proof))

    @property
    def path(self):
        return "/api/mobile/order-tracking/10001/delivery-proof/assignment-original"

    async def tracking(self):
        response = await self.client.get("/api/mobile/order-tracking/10001")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def completed(self, body):
        return next(row for row in body["order_route_steps"]
                    if row["label"] == "تم توصيل الشحنة" and row["actor_name"] == "الموصل الذي سلّم")

    async def test_original_delivery_actor_and_protected_actual_bytes_are_read_only(self):
        before = {name: await self.db[name].find({}).to_list(None)
                  for name in await self.db.list_collection_names()}
        body = await self.tracking()
        row = self.completed(body)
        self.assertEqual(row["kind"], "store_delivery_delivered")
        self.assertEqual(row["delivery_proof"], {"state": "available", "assignment_id": "assignment-original",
            "path": "/mobile/order-tracking/10001/delivery-proof/assignment-original"})
        self.assertNotIn("proof-original", str(body))
        self.assertNotIn("synthetic-proof-bytes", str(body))
        response = await self.client.get(self.path)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.content, self.content)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        after = {name: await self.db[name].find({}).to_list(None)
                 for name in await self.db.list_collection_names()}
        self.assertEqual(before, after)

    async def test_successful_absence_is_distinct_from_broken_reference(self):
        await self.db.store_delivery_assignments.update_one({"id": "assignment-original"},
            {"$set": {"delivery_proof_reference": None}})
        self.assertEqual(self.completed(await self.tracking())["delivery_proof"]["state"], "absent")
        response = await self.client.get(self.path)
        self.assertEqual(response.status_code, 404)
        await self.db.store_delivery_assignments.update_one({"id": "assignment-original"},
            {"$set": {"delivery_proof_reference": "missing"}})
        self.assertEqual(self.completed(await self.tracking())["delivery_proof"]["state"], "unavailable")
        self.assertEqual((await self.client.get(self.path)).status_code, 409)

    async def test_tracking_grant_required_for_metadata_and_photo(self):
        await self.db[MOBILE_APP_ACCESS].update_one({"user_id": "employee-a"},
            {"$set": {"permissions": ["app.page.couriers"]}})
        self.assertEqual((await self.client.get(self.path)).status_code, 403)
        self.assertEqual((await self.client.get("/api/mobile/order-tracking/10001")).status_code, 403)

    async def test_owner_and_order_and_driver_binding_are_rechecked(self):
        for fields in ({"user_id": "owner-b"}, {"driver_id": "driver-other"},
                       {"assignment_id": "assignment-current"}, {"bound_assignment_id": "assignment-current"},
                       {"status": "uploaded"}, {"evidence_kind": "receipt"}):
            with self.subTest(fields=fields):
                await self.db.store_delivery_delivery_proofs.delete_many({})
                await self.db.store_delivery_delivery_proofs.insert_one({**self.proof, **fields})
                self.assertEqual(self.completed(await self.tracking())["delivery_proof"]["state"], "unavailable")
                self.assertEqual((await self.client.get(self.path)).status_code, 409)
        await self.db.store_delivery_delivery_proofs.delete_many({})
        await self.db.store_delivery_delivery_proofs.insert_one(deepcopy(self.proof))
        self.assertEqual((await self.client.get(self.path.replace("10001", "10002"))).status_code, 404)
        self.assertEqual((await self.client.get(self.path.replace("assignment-original", "assignment-current"))).status_code, 404)

    async def test_corrupt_hash_mime_and_oversize_never_return_a_photo(self):
        for fields in ({"content": b"<html>not an image</html>"}, {"sha256": "0" * 64},
                       {"content_type": "text/html"}, {"size": 8 * 1024 * 1024 + 1}):
            with self.subTest(fields=list(fields)):
                await self.db.store_delivery_delivery_proofs.delete_many({})
                await self.db.store_delivery_delivery_proofs.insert_one({**self.proof, **fields})
                response = await self.client.get(self.path)
                self.assertEqual(response.status_code, 409, response.text)
                self.assertTrue(response.headers["content-type"].startswith("application/json"))

    async def test_payment_receipt_and_unbound_upload_are_not_delivery_photos(self):
        await self.db.store_delivery_delivery_proofs.delete_many({})
        await self.db.store_delivery_receipts.insert_one(deepcopy(self.proof))
        self.assertEqual(self.completed(await self.tracking())["delivery_proof"]["state"], "unavailable")
        self.assertEqual((await self.client.get(self.path)).status_code, 409)

    async def test_duplicate_artifact_and_database_failure_are_not_reported_as_absent(self):
        await self.db.store_delivery_delivery_proofs.insert_one(deepcopy(self.proof))
        self.assertEqual(self.completed(await self.tracking())["delivery_proof"]["state"], "unavailable")
        self.assertEqual((await self.client.get(self.path)).status_code, 409)
        from motor.motor_asyncio import AsyncIOMotorCollection
        from pymongo.errors import PyMongoError
        from unittest.mock import patch
        original = AsyncIOMotorCollection.find

        def failing(collection, *args, **kwargs):
            if collection.name == "store_delivery_delivery_proofs":
                raise PyMongoError("synthetic read unavailable")
            return original(collection, *args, **kwargs)
        with patch.object(AsyncIOMotorCollection, "find", failing):
            self.assertEqual(self.completed(await self.tracking())["delivery_proof"]["state"], "unavailable")
            self.assertEqual((await self.client.get(self.path)).status_code, 409)

    async def test_approved_sealed_late_attachment_is_read_without_pinning_or_financial_effect(self):
        from accounting_shipping_native_contract import digest
        from store_delivery_late_evidence import SCHEMA, seal
        await self.db.store_delivery_assignments.update_one({"id": "assignment-original"},
            {"$set": {"delivery_proof_reference": None}})
        identity = {"order_id": "source-10001", "order_number": "10001", "assignment_id": "assignment-original",
                    "driver_id": "driver-original", "collection_id": "collection-original"}
        at = "2026-12-02T06:00:00Z"
        anchor = {**identity, "delivered_at": self.assignment["delivered_at"], "original_proof_present": False,
            "original_proof_reference": None, "driver_account_user_id": "historic-driver-login",
            "delivery_actor_source": {"actor_id": "historic-driver-login", "delivered_at": self.assignment["delivered_at"]}}
        request_id = "synthetic-late-request"
        key = digest(["owner-a", "late-attachment", request_id])
        attachment = seal({"_id": key, "id": key, "user_id": "owner-a", "schema": SCHEMA,
            "kind": "attachment", "financial_effect": "none", "request_id": request_id,
            **identity, "source": anchor, "source_hash": digest(anchor), "proof_reference": "late-proof",
            "proof_sha256": self.proof["sha256"], "uploader_id": "historic-driver-login",
            "uploaded_at": at, "attached_at": at})
        await self.db.store_delivery_late_evidence_events_v1.insert_one(deepcopy(attachment))
        late_proof = {**self.proof, "token": "late-proof", "status": "uploaded", "origin": "late_attachment",
            "created_at": at, "created_by_account_user_id": "historic-driver-login"}
        await self.db.store_delivery_delivery_proofs.insert_one(late_proof)
        self.assertEqual(self.completed(await self.tracking())["delivery_proof"]["state"], "unavailable")
        review_id = digest(["owner-a", "late-review", key])
        decision = seal({"_id": review_id, "id": review_id, "user_id": "owner-a", "schema": SCHEMA,
            "kind": "review", "decision": "approved", "financial_effect": "none",
            "attachment_id": key, "attachment_seal": attachment["seal"], **identity,
            **{k: attachment[k] for k in ("proof_reference", "proof_sha256", "source_hash", "uploader_id", "uploaded_at", "attached_at")}})
        await self.db.store_delivery_late_evidence_events_v1.insert_one(decision)
        before = {name: await self.db[name].find({}).to_list(None) for name in await self.db.list_collection_names()}
        self.assertEqual(self.completed(await self.tracking())["delivery_proof"]["state"], "available")
        self.assertEqual((await self.client.get(self.path)).content, self.content)
        after = {name: await self.db[name].find({}).to_list(None) for name in await self.db.list_collection_names()}
        self.assertEqual(before, after)
        await self.db.store_delivery_late_evidence_events_v1.update_one({"id": review_id}, {"$set": {"note": "unsealed alteration"}})
        self.assertEqual(self.completed(await self.tracking())["delivery_proof"]["state"], "unavailable")
        self.assertEqual((await self.client.get(self.path)).status_code, 409)

