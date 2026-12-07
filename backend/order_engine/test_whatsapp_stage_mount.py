"""No-network opt-in Mezan WhatsApp stage mount regression."""
import asyncio
import os
import unittest
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from backend.order_engine.whatsapp_stage_mount import mount_if_enabled, _fresh_salla_source

class MountTest(unittest.TestCase):
    def test_disabled_has_no_side_effects(self):
        with patch.dict(os.environ, {"AMASI_WHATSAPP_ORDER_STAGE_ENABLED":"0"}):
            with patch("backend.order_engine.whatsapp_stage_mount.MongoNonceClaim") as nonce:
                router=APIRouter()
                self.assertFalse(mount_if_enabled(router,object()))
                self.assertEqual(router.routes,[])
                nonce.assert_not_called()

    def test_independent_commercial_routes_only_with_distinct_owner_scoped_credentials(self):
        env = {"MONGO_URL": "mongodb://example.invalid:27017", "DB_NAME": "fixture"}
        for name, key in (("COMMERCIAL", "ab"), ("OFFER_ECONOMICS", "cd")):
            prefix = "AMASI_WHATSAPP_" + name + "_"
            env.update({prefix + "ENABLED": "1", prefix + "OWNER_ID": "fixture-owner",
                        prefix + "KEY_ID": name.lower(), prefix + "KEY_HEX": key * 32})
        with patch.dict(os.environ, env, clear=True), \
             patch("backend.order_engine.whatsapp_stage_mount.MongoNonceClaim") as nonce, \
             patch("backend.order_engine.whatsapp_stage_mount.MongoAssistantRateLimit") as limit, \
             patch("backend.order_engine.whatsapp_stage_mount.MongoClient") as mongo, \
             patch("backend.order_engine.whatsapp_stage_mount.ChatwootVerifiedSenderReader") as sender:
            router = APIRouter(prefix="/api")
            self.assertTrue(mount_if_enabled(router, {"wa_commercial_summary_v1": object()}))
            app = FastAPI()
            app.include_router(router)
            paths = set(app.openapi()["paths"])
            expected = {"/api/internal/whatsapp/commercial-summary/read",
                        "/api/internal/whatsapp/offer-economics/read"}
            self.assertEqual(paths, expected)
            with TestClient(app) as client:
                for path in expected:
                    body = b'{"action":"latest"}' if "summary" in path else b'{}'
                    response = client.post(path, content=body)
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
            nonce.assert_called_once()
            limit.assert_called_once()
            sender.assert_not_called()
            mongo.assert_called_once()

    def test_product_commercial_only_mount_and_ttl(self):
        env = {"MONGO_URL":"mongodb://example.invalid:27017", "DB_NAME":"fixture",
               "AMASI_WHATSAPP_PRODUCT_COMMERCIAL_ENABLED":"1",
               "AMASI_WHATSAPP_PRODUCT_COMMERCIAL_OWNER_ID":"fixture-owner",
               "AMASI_WHATSAPP_PRODUCT_COMMERCIAL_KEY_ID":"product-fixture",
               "AMASI_WHATSAPP_PRODUCT_COMMERCIAL_KEY_HEX":"ef"*32}
        with patch.dict(os.environ,env,clear=True), \
             patch("backend.order_engine.whatsapp_stage_mount.MongoNonceClaim"), \
             patch("backend.order_engine.whatsapp_stage_mount.MongoAssistantRateLimit"), \
             patch("backend.order_engine.whatsapp_stage_mount.MongoClient") as mongo:
            router=APIRouter(prefix="/api")
            self.assertTrue(mount_if_enabled(router,{"wa_product_commercial_facts_v1":object()}))
            app=FastAPI()
            app.include_router(router)
            self.assertEqual(set(app.openapi()["paths"]),{"/api/internal/whatsapp/product-commercial/read"})
            with TestClient(app) as client:
                self.assertEqual(client.post("/api/internal/whatsapp/product-commercial/read",
                                             content=b'{}').status_code,401)
            mongo.assert_called_once()

    def test_optional_sales_key_reuse_and_cross_merchant_configuration_rejected(self):
        common = {"MONGO_URL": "mongodb://example.invalid:27017", "DB_NAME": "fixture",
                  "AMASI_WHATSAPP_COMMERCIAL_ENABLED": "1",
                  "AMASI_WHATSAPP_COMMERCIAL_OWNER_ID": "fixture-owner",
                  "AMASI_WHATSAPP_COMMERCIAL_KEY_ID": "commercial-fixture",
                  "AMASI_WHATSAPP_COMMERCIAL_KEY_HEX": "ab"*32}
        for extra, code in (
            ({"AMASI_WHATSAPP_STAGE_KEY_HEX": "ab"*32}, "distinct_whatsapp_sales_context_keys_required"),
            ({"AMASI_WHATSAPP_STAGE_KEY_ID": "commercial-fixture"}, "distinct_whatsapp_sales_context_keys_required"),
            ({"AMASI_WHATSAPP_STAGE_OWNER_ID": "other-owner"}, "whatsapp_sales_context_owner_mismatch"),
            ({"AMASI_WHATSAPP_OFFER_ECONOMICS_ENABLED": "yes"}, "invalid_whatsapp_sales_context_flag"),
        ):
            with self.subTest(extra=extra), patch.dict(os.environ, {**common, **extra}, clear=True), \
                 patch("backend.order_engine.whatsapp_stage_mount.MongoNonceClaim") as nonce:
                with self.assertRaisesRegex(RuntimeError, code):
                    mount_if_enabled(APIRouter(), object())
                nonce.assert_not_called()

    def test_catalog_only_does_not_require_chatwoot_buyer_credentials(self):
        env={
            "AMASI_WHATSAPP_ORDER_STAGE_ENABLED":"0",
            "AMASI_WHATSAPP_CATALOG_ENABLED":"1",
            "AMASI_WHATSAPP_STAGE_OWNER_ID":"owner_test",
            "AMASI_WHATSAPP_STAGE_KEY_ID":"key1",
            "AMASI_WHATSAPP_STAGE_KEY_HEX":"ab"*32,
            "MONGO_URL":"mongodb://example.invalid:27017",
            "DB_NAME":"test",
        }
        with patch.dict(os.environ,env,clear=True), \
             patch("backend.order_engine.whatsapp_stage_mount.MongoNonceClaim") as nonce, \
             patch("backend.order_engine.whatsapp_stage_mount.MongoAssistantRateLimit") as limit, \
             patch("backend.order_engine.whatsapp_stage_mount.ChatwootVerifiedSenderReader") as sender:
            # Check the resolved HTTP app rather than APIRouter.routes:
            # FastAPI >= 0.137 stores included routers as _IncludedRouter,
            # whose entries intentionally do not expose a .path attribute.
            router=APIRouter(prefix="/api")
            self.assertTrue(mount_if_enabled(router,object()))
            app=FastAPI()
            app.include_router(router)
            paths=set(app.openapi()["paths"])
            self.assertIn("/api/internal/whatsapp/catalog/read",paths)
            self.assertNotIn("/api/internal/whatsapp/order-stage/read",paths)
            self.assertNotIn("/api/internal/whatsapp/order-stage/by-number",paths)
            # Exercise the effective route: unsigned requests must be denied,
            # and buyer-specific stage must remain unmounted (not merely hidden).
            with TestClient(app) as client:
                self.assertEqual(client.post(
                    "/api/internal/whatsapp/catalog/read",
                    json={"action":"search","keyword":"bracelet"},
                ).status_code,401)
                self.assertEqual(client.post(
                    "/api/internal/whatsapp/order-stage/read",json={}
                ).status_code,404)
                self.assertEqual(client.post(
                    "/api/internal/whatsapp/order-stage/by-number",json={}
                ).status_code,404)
            nonce.assert_called_once()
            limit.assert_called_once()
            sender.assert_not_called()

    def test_catalog_only_does_not_mount_without_signed_credentials(self):
        with patch.dict(os.environ,{
            "AMASI_WHATSAPP_ORDER_STAGE_ENABLED":"0",
            "AMASI_WHATSAPP_CATALOG_ENABLED":"1"},clear=True):
            with self.assertRaisesRegex(RuntimeError,"missing_whatsapp_readonly_configuration"):
                mount_if_enabled(APIRouter(),object())

    def test_invalid_catalog_flag_denied(self):
        with patch.dict(os.environ,{
            "AMASI_WHATSAPP_ORDER_STAGE_ENABLED":"0",
            "AMASI_WHATSAPP_CATALOG_ENABLED":"true"},clear=True):
            with self.assertRaisesRegex(RuntimeError,"invalid_whatsapp_readonly_flag"):
                mount_if_enabled(APIRouter(),object())

    def test_legacy_stage_enabled_still_requires_chatwoot_identity_token(self):
        with patch.dict(os.environ,{
            "AMASI_WHATSAPP_ORDER_STAGE_ENABLED":"1",
            "AMASI_WHATSAPP_CATALOG_ENABLED":"0",
            "AMASI_WHATSAPP_STAGE_OWNER_ID":"owner_test",
            "AMASI_WHATSAPP_STAGE_KEY_ID":"key1",
            "AMASI_WHATSAPP_STAGE_KEY_HEX":"ab"*32,
            "MONGO_URL":"mongodb://example.invalid:27017",
            "DB_NAME":"test",
        },clear=True):
            with self.assertRaisesRegex(RuntimeError,"missing_whatsapp_readonly_configuration"):
                mount_if_enabled(APIRouter(),object())

    def test_enabled_fails_on_missing_secrets(self):
        with patch.dict(os.environ, {"AMASI_WHATSAPP_ORDER_STAGE_ENABLED":"1"},
                        clear=True):
            with self.assertRaisesRegex(RuntimeError,"missing_whatsapp_readonly_configuration"):
                mount_if_enabled(APIRouter(),object())


    def test_attested_mode_independent_without_chatwoot_outbound(self):
        env={
            "AMASI_WHATSAPP_ORDER_STAGE_ENABLED":"0",
            "AMASI_WHATSAPP_CATALOG_ENABLED":"0",
            "AMASI_WHATSAPP_ORDER_STAGE_ATTESTED_ENABLED":"1",
            "AMASI_WHATSAPP_STAGE_OWNER_ID":"owner_test",
            "AMASI_WHATSAPP_STAGE_KEY_ID":"key1",
            "AMASI_WHATSAPP_STAGE_KEY_HEX":"ab"*32,
            "MONGO_URL":"mongodb://example.invalid:27017",
            "DB_NAME":"test",
        }
        with patch.dict(os.environ,env,clear=True), \
             patch("backend.order_engine.whatsapp_stage_mount.MongoNonceClaim"), \
             patch("backend.order_engine.whatsapp_stage_mount.MongoAssistantRateLimit"), \
             patch("backend.order_engine.whatsapp_stage_mount.ChatwootVerifiedSenderReader") as reader, \
             patch("backend.order_engine.whatsapp_stage_mount.MongoOrderRepository"):
            router=APIRouter(prefix="/api")
            self.assertTrue(mount_if_enabled(router,object()))
            app=FastAPI()
            app.include_router(router)
            paths=set(app.openapi()["paths"])
            self.assertIn("/api/internal/whatsapp/order-stage/attested-read",paths)
            self.assertIn("/api/internal/whatsapp/order-stage/by-number",paths)
            self.assertNotIn("/api/internal/whatsapp/order-stage/read",paths)
            self.assertNotIn("/api/internal/whatsapp/catalog/read",paths)
            with TestClient(app) as client:
                self.assertEqual(client.post(
                    "/api/internal/whatsapp/order-stage/attested-read",
                    json={},
                ).status_code,401)
                self.assertEqual(client.post(
                    "/api/internal/whatsapp/order-stage/by-number",
                    json={},
                ).status_code,401)
            reader.assert_not_called()

    def test_legacy_only_mode_does_not_expose_by_number_policy(self):
        env={
            "AMASI_WHATSAPP_ORDER_STAGE_ENABLED":"1",
            "AMASI_WHATSAPP_CATALOG_ENABLED":"0",
            "AMASI_WHATSAPP_ORDER_STAGE_ATTESTED_ENABLED":"0",
            "AMASI_WHATSAPP_STAGE_OWNER_ID":"owner_test",
            "AMASI_WHATSAPP_STAGE_KEY_ID":"key1",
            "AMASI_WHATSAPP_STAGE_KEY_HEX":"ab"*32,
            "AMASI_CHATWOOT_HOST":"synthetic.invalid",
            "AMASI_CHATWOOT_BOT_TOKEN":"synthetic-token",
            "MONGO_URL":"mongodb://example.invalid:27017",
            "DB_NAME":"test",
        }
        with patch.dict(os.environ,env,clear=True), \
             patch("backend.order_engine.whatsapp_stage_mount.MongoNonceClaim"), \
             patch("backend.order_engine.whatsapp_stage_mount.MongoAssistantRateLimit"), \
             patch("backend.order_engine.whatsapp_stage_mount.ChatwootVerifiedSenderReader"), \
             patch("backend.order_engine.whatsapp_stage_mount.MongoOrderRepository"):
            router=APIRouter(prefix="/api")
            self.assertTrue(mount_if_enabled(router,object()))
            app=FastAPI()
            app.include_router(router)
            paths=set(app.openapi()["paths"])
            self.assertIn("/api/internal/whatsapp/order-stage/read",paths)
            self.assertNotIn("/api/internal/whatsapp/order-stage/by-number",paths)
            with TestClient(app) as client:
                self.assertEqual(client.post(
                    "/api/internal/whatsapp/order-stage/by-number",json={}
                ).status_code,404)

    def test_attested_and_reverse_modes_are_mutually_exclusive(self):
        with patch.dict(os.environ,{
            "AMASI_WHATSAPP_ORDER_STAGE_ENABLED":"1",
            "AMASI_WHATSAPP_CATALOG_ENABLED":"0",
            "AMASI_WHATSAPP_ORDER_STAGE_ATTESTED_ENABLED":"1",
        },clear=True):
            with self.assertRaisesRegex(RuntimeError,"conflicting_whatsapp_stage_modes"):
                mount_if_enabled(APIRouter(),object())

    def test_attested_flag_invalid_is_fail_closed(self):
        with patch.dict(os.environ,{
            "AMASI_WHATSAPP_ORDER_STAGE_ENABLED":"0",
            "AMASI_WHATSAPP_CATALOG_ENABLED":"0",
            "AMASI_WHATSAPP_ORDER_STAGE_ATTESTED_ENABLED":"yes",
        },clear=True):
            with self.assertRaisesRegex(RuntimeError,"invalid_whatsapp_readonly_flag"):
                mount_if_enabled(APIRouter(),object())

    def test_source_freshness_is_independent_of_local_engine_updated_at(self):
        now=datetime.now(timezone.utc)
        source=lambda ts:SimpleNamespace(source=SimpleNamespace(fetched_at=ts))
        self.assertTrue(asyncio.run(_fresh_salla_source(source(now-timedelta(minutes=2)))))
        self.assertFalse(asyncio.run(_fresh_salla_source(source(now-timedelta(days=3)))))
        self.assertFalse(asyncio.run(_fresh_salla_source(source(None))))

if __name__=="__main__":
    unittest.main()
