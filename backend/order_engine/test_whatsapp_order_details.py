"""Synthetic customer-order details across the real signed boundary; no network."""
import asyncio
import hashlib
import hmac
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from backend.order_engine.whatsapp_order_details_projection import (
    DetailsUnavailable, order_details_fact,
)
from backend.order_engine.whatsapp_order_details_live import (
    OrderDetailsNotFound, make_live_order_details_reader, _read_source,
)
from backend.order_engine.whatsapp_order_details_route import (
    VERSION, make_whatsapp_order_details_router,
)
from backend.order_engine.whatsapp_stage_service_auth import ORDER_DETAILS_PATH
from backend.order_engine.whatsapp_stage_mount import mount_if_enabled

NOW = 1800000000
ORDER = "731284956"
KEY = b"D" * 32
KID = "synthetic-details"
NONCE = "synthetic-details-request-nonce-001"
ROUTE = "backend.order_engine.whatsapp_order_details_route"
LIVE = "backend.order_engine.whatsapp_order_details_live"
MOUNT = "backend.order_engine.whatsapp_stage_mount"
FIELDS = {"schema", "order_number", "stage", "stage_description_ar",
          "source_checked_at_utc", "items", "items_complete", "shipping_company",
          "tracking_number", "order_changes_allowed"}


def source(**changes):
    row = {"id": 901, "reference_id": int(ORDER),
           "status": {"name": "قيد التنفيذ"},
           "items": [{"name": "شال شتوي بالاسم", "quantity": 1,
                      "options": [{"name": "الاسم", "value": {"name": "اسم تجريبي"}},
                                  {"name": "لون التطريز", "values": [{"value": "ذهبي"}]}]}],
           "shipping": {"company": {"name": "سمسا"}, "tracking_number": "SYNTH-123"},
           "customer": {"name": "PRIVATE_CUSTOMER", "mobile": "PRIVATE_PHONE"},
           "shipping_address": "PRIVATE_ADDRESS", "staff_notes": "PRIVATE_STAFF",
           "payment": {"token": "PRIVATE_PAYMENT"}}
    row.update(changes)
    return row


def provider(row=None, *, status=200):
    return {"success": status == 200, "status": status,
            "data": source() if row is None else row}


def request_data(**changes):
    body = {"schema": VERSION, "order_number": ORDER, "account_id": 1,
            "inbox_id": 2, "conversation_id": 25, "message_id": 70,
            "requested_at": NOW}
    body.update(changes)
    return body


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def signed(raw, *, path=ORDER_DETAILS_PATH, key=KEY, stamp=NOW, nonce=NONCE):
    message = "\n".join(("POST", path, str(stamp), nonce, KID,
                         hashlib.sha256(raw).hexdigest())).encode()
    return {"content-type": "application/json", "x-amasi-timestamp": str(stamp),
            "x-amasi-nonce": nonce, "x-amasi-key-id": KID,
            "x-amasi-signature": hmac.new(key, message, hashlib.sha256).hexdigest()}


class DetailsProjectionTest(unittest.TestCase):
    def project(self, row=None):
        return order_details_fact(source() if row is None else row,
                                  order_number=ORDER, source_checked_at=NOW)

    def test_purchased_items_and_nested_customization_without_private_fields(self):
        result = self.project()
        self.assertEqual(set(result), FIELDS)
        self.assertEqual(result["schema"], "amasi_order_details_by_number_v1")
        self.assertEqual(result["order_number"], ORDER)
        self.assertEqual(result["items"], [{"name": "شال شتوي بالاسم", "quantity": 1,
                                          "options": [{"name": "الاسم", "value": "اسم تجريبي"},
                                                      {"name": "لون التطريز", "value": "ذهبي"}]}])
        self.assertTrue(result["items_complete"])
        self.assertEqual(result["stage"], "preparing")
        self.assertEqual(result["stage_description_ar"], "الطلب قيد التجهيز.")
        self.assertEqual(result["source_checked_at_utc"], "2027-01-15T08:00:00Z")
        self.assertEqual(result["shipping_company"], "سمسا")
        self.assertEqual(result["tracking_number"], "SYNTH-123")
        self.assertIs(result["order_changes_allowed"], False)
        self.assertNotIn("PRIVATE_", json.dumps(result))

    def test_unrecognized_status_or_mismatching_reference_is_unavailable(self):
        for changes in ({"reference_id": 731284957}, {"reference_id": None},
                        {"status": {"name": "CUSTOM_UNKNOWN"}}, {"status": None}):
            with self.subTest(changes=changes), self.assertRaises(DetailsUnavailable):
                self.project(source(**changes))

    def test_current_provider_status_is_authoritative(self):
        result = self.project(source(status={"name": "تم الشحن"}))
        self.assertEqual(result["stage"], "shipped")
        self.assertEqual(result["stage_description_ar"], "تم شحن الطلب.")

    def test_missing_items_never_become_a_fabricated_complete_empty_order(self):
        for raw in (None, [], {}, "bad"):
            with self.subTest(raw=raw):
                result = self.project(source(items=raw))
                self.assertEqual(result["items"], [])
                self.assertIs(result["items_complete"], False)

    def test_quantity_is_proven_not_defaulted_or_rounded(self):
        for quantity in (None, 0, True, -1, 1.5, "many", 1000, float("inf")):
            with self.subTest(quantity=quantity):
                result = self.project(source(items=[{"name": "شال", "quantity": quantity}]))
                self.assertEqual(result["items"], [])
                self.assertIs(result["items_complete"], False)
        for quantity in (2, "2", 2.0):
            result = self.project(source(items=[{"name": "شال", "quantity": quantity}]))
            self.assertEqual(result["items"][0]["quantity"], 2)

    def test_contacts_links_and_note_options_are_omitted_with_partial_marker(self):
        for name, value in (("الجوال", "555"), ("العنوان", "شارع تجريبي"),
                            ("ملاحظه", "نص خاص"), ("staff notes", "private"),
                            ("الاسم", "customer@example.invalid"),
                            ("الاسم", "+966 55 000 0000"),
                            ("الاسم", "https://private.invalid/path"),
                            ("الاسم", "www.private.invalid")):
            with self.subTest(name=name, value=value):
                result = self.project(source(items=[{"name": "شال", "quantity": 1,
                                                     "options": [{"name": name, "value": value}]}]))
                self.assertEqual(result["items"][0]["options"], [])
                self.assertIs(result["items_complete"], False)
                self.assertNotIn(value, json.dumps(result, ensure_ascii=False))

    def test_html_and_controls_cannot_become_reply_structure_or_links(self):
        row = source(items=[{"name": "<b>شال</b>\n\u202e شتوي", "quantity": 1,
                             "options": [{"name": "الاسم", "value": "<i>اسم</i>\x00 تجريبي"}]}])
        result = self.project(row)
        self.assertEqual(result["items"][0]["name"], "شال شتوي")
        self.assertEqual(result["items"][0]["options"][0]["value"], "اسم تجريبي")
        self.assertNotIn("<", json.dumps(result, ensure_ascii=False))
        self.assertIs(result["items_complete"], False)

    def test_response_is_bounded_and_truncation_explicit(self):
        rows = [{"name": "س" * 250, "quantity": 2,
                 "options": [{"name": "ل" * 150, "value": "ق" * 200} for _ in range(15)]}
                for _ in range(35)]
        result = self.project(source(items=rows))
        self.assertFalse(result["items_complete"])
        self.assertLessEqual(len(result["items"]), 30)
        self.assertLessEqual(len(encoded(result)), 128 * 1024)
        for item in result["items"]:
            self.assertLessEqual(len(item["name"]), 200)
            self.assertLessEqual(len(item["options"]), 12)
            for option in item["options"]:
                self.assertLessEqual(len(option["name"]), 120)
                self.assertLessEqual(len(option["value"]), 160)

    def test_cancelled_or_return_shipment_never_supplies_tracking(self):
        row = source(shipping={"company": {"name": "سمسا"}},
                     shipments=[{"type": "return", "company": {"name": "سمسا"},
                                 "tracking_number": "PRIVATE_RETURN"},
                                {"status": "cancelled", "company": {"name": "سمسا"},
                                 "tracking_number": "PRIVATE_CANCELLED"}])
        self.assertIsNone(self.project(row)["tracking_number"])

    def test_conflicting_active_shipments_do_not_choose_arbitrary_tracking(self):
        row = source(shipping={"company": {"name": "سمسا"}}, shipments=[
            {"company": {"name": "سمسا"}, "tracking_number": "SYNTH-111"},
            {"company": {"name": "سمسا"}, "tracking_number": "SYNTH-222"}])
        self.assertIsNone(self.project(row)["tracking_number"])
        row["shipments"][1]["tracking_number"] = "SYNTH-111"
        self.assertEqual(self.project(row)["tracking_number"], "SYNTH-111")


class DetailsLiveTest(unittest.IsolatedAsyncioTestCase):
    def reader(self, source_read, clock=lambda: NOW):
        return make_live_order_details_reader(object(), "fixed-owner", read_source=source_read,
                                              now_fn=clock)

    async def test_exact_cached_id_is_locator_only_and_response_is_fresh(self):
        read_source = AsyncMock(return_value=provider(source(status={"name": "تم الشحن"})))
        dto = SimpleNamespace(order_number=ORDER, order_id="901", status_native="قيد التنفيذ")
        result = await self.reader(read_source)(dto, order_number=ORDER)
        self.assertEqual(result["stage"], "shipped")
        self.assertEqual(read_source.await_args.args[1:], ("fixed-owner", "GET", "/orders/901"))
        self.assertEqual(read_source.await_count, 1)
        self.assertNotIn("light", str(read_source.await_args))

    async def test_missing_cache_uses_unique_exact_reference_then_full_get(self):
        search = {"success": True, "status": 200, "data": [{"id": 901, "reference_id": int(ORDER)}],
                  "pagination": {"total": 1}}
        read_source = AsyncMock(side_effect=[search, provider()])
        result = await self.reader(read_source)(None, order_number=ORDER)
        self.assertEqual(result["items"][0]["name"], "شال شتوي بالاسم")
        self.assertEqual(read_source.await_count, 2)
        self.assertEqual(read_source.await_args_list[0].args[3], "/orders")
        self.assertEqual(read_source.await_args_list[0].kwargs["params"]["reference_id"], ORDER)
        self.assertEqual(read_source.await_args_list[1].args[3], "/orders/901")

    async def test_only_proven_empty_reference_query_means_not_found(self):
        read_source = AsyncMock(return_value={"success": True, "status": 200, "data": [],
                                             "pagination": {"total": 0}})
        with self.assertRaises(OrderDetailsNotFound):
            await self.reader(read_source)(None, order_number=ORDER)

    async def test_ambiguous_or_mismatched_source_fails_without_detail_fetch(self):
        for data, pagination in (([], {}), ([{"id": 901, "reference_id": 731284957}], {"total": 1}),
                                 ([{"id": 901, "reference_id": int(ORDER)}], {"total": 2}),
                                 ([{"id": 901, "reference_id": int(ORDER)}], {"total": True})):
            with self.subTest(data=data, pagination=pagination):
                read_source = AsyncMock(return_value={"success": True, "status": 200,
                                                     "data": data, "pagination": pagination})
                with self.assertRaises(DetailsUnavailable):
                    await self.reader(read_source)(None, order_number=ORDER)
                self.assertEqual(read_source.await_count, 1)

    async def test_provider_failure_and_wrong_id_do_not_claim_missing(self):
        dto = SimpleNamespace(order_number=ORDER, order_id="901")
        for response in (provider(status=401), provider(status=500), provider(source(id=902)),
                         provider(source(reference_id=731284957)), {"success": True, "status": True}):
            with self.subTest(response=response):
                read_source = AsyncMock(return_value=response)
                with self.assertRaises(DetailsUnavailable):
                    await self.reader(read_source)(dto, order_number=ORDER)

    async def test_unavailable_source_or_bad_clock_never_serves_cache(self):
        dto = SimpleNamespace(order_number=ORDER, order_id="901", items=["PRIVATE_CACHE"])
        read_source = AsyncMock(side_effect=RuntimeError("PRIVATE_PROVIDER"))
        with self.assertRaisesRegex(DetailsUnavailable, "^details_unavailable$"):
            await self.reader(read_source)(dto, order_number=ORDER)
        values = iter([NOW, NOW - 1])
        with self.assertRaises(DetailsUnavailable):
            await self.reader(AsyncMock(return_value=provider()), lambda: next(values))(dto, order_number=ORDER)

    async def test_stale_cached_id_404_resolves_reference_without_false_not_found(self):
        dto = SimpleNamespace(order_number=ORDER, order_id="900")
        search = {"success": True, "status": 200, "data": [{"id": 901, "reference_id": int(ORDER)}],
                  "pagination": {"total": 1}}
        read_source = AsyncMock(side_effect=[provider(status=404), search, provider()])
        result = await self.reader(read_source)(dto, order_number=ORDER)
        self.assertEqual(result["order_number"], ORDER)
        self.assertEqual([c.args[3] for c in read_source.await_args_list], ["/orders/900", "/orders", "/orders/901"])

    async def test_whole_provider_sequence_has_one_deadline(self):
        calls = []
        async def slow(*args, **kwargs):
            calls.append(args[3])
            await asyncio.sleep(0.03)
            return {"success": True, "status": 200,
                    "data": [{"id": 901, "reference_id": int(ORDER)}], "pagination": {"total": 1}}
        with patch(LIVE + ".MAX_PROVIDER_SECONDS", 0.01):
            with self.assertRaises(DetailsUnavailable):
                await self.reader(slow)(None, order_number=ORDER)
        self.assertEqual(calls, ["/orders"])


class DetailsProviderTransportTest(unittest.IsolatedAsyncioTestCase):
    async def call(self, handler, *, path="/orders/901", params=None):
        collection = SimpleNamespace(find_one=AsyncMock(return_value={
            "status": "connected", "access_token_encrypted": b"synthetic-ciphertext"}))
        db = SimpleNamespace(salla_integrations=collection)
        real_client = httpx.AsyncClient
        options = []
        def client(**kwargs):
            options.append(kwargs)
            return real_client(transport=httpx.MockTransport(handler), **kwargs)
        with patch(LIVE + ".httpx.AsyncClient", side_effect=client), \
             patch(LIVE + ".decrypt_token", return_value="synthetic-access") as decrypt:
            result = await _read_source(db, "fixed-owner", "GET", path, params=params)
        self.assertEqual(collection.find_one.await_args.args[0], {"user_id": "fixed-owner"})
        self.assertNotIn("refresh", str(collection.find_one.await_args))
        decrypt.assert_called_once()
        self.assertFalse(options[0]["follow_redirects"])
        return result

    async def test_real_http_adapter_only_gets_fixed_host_with_existing_token(self):
        calls = []
        def handler(request):
            calls.append(request)
            self.assertEqual(request.method, "GET")
            self.assertEqual(str(request.url), "https://api.salla.dev/admin/v2/orders/901")
            self.assertEqual(request.headers["authorization"], "Bearer synthetic-access")
            return httpx.Response(200, json=provider())
        result = await self.call(handler)
        self.assertEqual(result["data"]["reference_id"], int(ORDER))
        self.assertEqual(len(calls), 1)

    async def test_auth_failure_and_redirect_never_refresh_or_retry(self):
        for status in (401, 403, 302, 429, 503):
            calls = []
            def handler(request):
                calls.append(request)
                return httpx.Response(status, headers={"location": "https://private.invalid"})
            with self.subTest(status=status), self.assertRaises(DetailsUnavailable):
                await self.call(handler)
            self.assertEqual(len(calls), 1)

    async def test_duplicate_invalid_or_oversized_provider_json_is_unavailable(self):
        for body in (b'{"success":true,"success":false}', b'{"data":NaN}', b'X' * (1024 * 1024 + 1)):
            with self.subTest(size=len(body)), self.assertRaises(DetailsUnavailable):
                await self.call(lambda request: httpx.Response(200, content=body))

    async def test_invalid_paths_or_params_are_denied_before_credentials(self):
        db = SimpleNamespace(salla_integrations=SimpleNamespace(find_one=AsyncMock()))
        for method, path, params in (("POST", "/orders/901", None), ("GET", "//evil.invalid", None),
                                     ("GET", "/orders/901?x=1", None), ("GET", "/orders/901", {"x": 1}),
                                     ("GET", "/orders", {"reference_id": ORDER, "per_page": 100})):
            with self.subTest(path=path), self.assertRaises(DetailsUnavailable):
                await _read_source(db, "fixed-owner", method, path, params=params)
        db.salla_integrations.find_one.assert_not_awaited()


class DetailsRouteTest(unittest.TestCase):
    def client(self, *, reader=None, rate=True, nonce_error=False):
        seen = set()
        def claim(digest, ttl):
            if nonce_error:
                raise RuntimeError("PRIVATE_STORAGE_ERROR")
            self.assertEqual(ttl, 601)
            if digest in seen:
                return False
            seen.add(digest)
            return True
        self.reader = reader or AsyncMock(return_value=order_details_fact(
            source(), order_number=ORDER, source_checked_at=NOW))
        app = FastAPI()
        app.include_router(make_whatsapp_order_details_router(
            repository=object(), fixed_owner_id="fixed-owner", active_keys={KID: KEY},
            claim_nonce=claim, rate_limit=lambda _: rate, now_fn=lambda: NOW,
            live_details_reader=self.reader), prefix="/api")
        client = TestClient(app)
        self.addCleanup(client.close)
        return client

    def post(self, client, value=None, **auth):
        raw = encoded(request_data() if value is None else value)
        return client.post(ORDER_DETAILS_PATH, content=raw, headers=signed(raw, **auth))

    def test_signed_route_reads_fixed_owner_and_preserves_minimized_response(self):
        dto = SimpleNamespace(order_number=ORDER, order_id="901")
        with patch(ROUTE + ".get_order", return_value=dto) as cached:
            result = self.post(self.client())
        self.assertEqual(result.status_code, 200)
        self.assertEqual(set(result.json()), FIELDS)
        self.assertEqual(result.headers["cache-control"], "no-store")
        cached.assert_awaited_once_with(unittest.mock.ANY, user_id="fixed-owner", order_number=ORDER)
        self.reader.assert_awaited_once_with(dto, order_number=ORDER)

    def test_bad_auth_and_replay_never_touch_orders(self):
        with patch(ROUTE + ".get_order", return_value=None) as cached:
            client = self.client()
            self.assertEqual(self.post(client, key=b"X" * 32).status_code, 401)
            self.assertEqual(self.post(client, path="/api/internal/whatsapp/order-stage/by-number").status_code, 401)
            cached.assert_not_called()
            self.reader.assert_not_awaited()
            self.assertEqual(self.post(client).status_code, 200)
            self.assertEqual(self.post(client).status_code, 401)
            self.assertEqual(cached.await_count, 1)
            self.assertEqual(self.reader.await_count, 1)

    def test_invalid_context_or_merchant_selection_never_reads(self):
        for changes in ({"order_number": True}, {"order_number": "bad"}, {"account_id": True},
                        {"conversation_id": 0}, {"message_id": True}, {"inbox_id": 3},
                        {"user_id": "attacker"}, {"buyer_mobile": "PRIVATE"},
                        {"schema": "amasi_order_stage_by_number_request_v1"}):
            with self.subTest(changes=changes), patch(ROUTE + ".get_order") as cached:
                result = self.post(self.client(), request_data(**changes))
                self.assertEqual(result.status_code, 422)
                cached.assert_not_called()

    def test_rate_limit_precedes_repository_and_source(self):
        with patch(ROUTE + ".get_order") as cached:
            result = self.post(self.client(rate=False))
        self.assertEqual(result.status_code, 429)
        cached.assert_not_called()
        self.reader.assert_not_awaited()

    def test_cache_absence_still_calls_live_exact_reference_reader(self):
        from backend.order_engine.service import OrderNotFoundError
        with patch(ROUTE + ".get_order", side_effect=OrderNotFoundError("synthetic")):
            result = self.post(self.client())
        self.assertEqual(result.status_code, 200)
        self.reader.assert_awaited_once_with(None, order_number=ORDER)

    def test_not_found_differs_from_provider_outage_and_secrets_stay_private(self):
        for error, code, detail in ((OrderDetailsNotFound(), 404, "order_not_found"),
                                     (DetailsUnavailable("details_unavailable"), 503, "details_unavailable"),
                                     (RuntimeError("PRIVATE_PROVIDER"), 503, "details_unavailable")):
            with self.subTest(code=code), patch(ROUTE + ".get_order", return_value=None):
                result = self.post(self.client(reader=AsyncMock(side_effect=error)))
                self.assertEqual(result.status_code, code)
                self.assertEqual(result.json(), {"detail": detail})
                self.assertEqual(result.headers["cache-control"], "no-store")
                self.assertNotIn("PRIVATE", result.text)


class DetailsMountTest(unittest.TestCase):
    def test_disabled_is_noop_and_invalid_flag_rejected(self):
        for flag in ("0", "true"):
            with patch.dict(os.environ, {"AMASI_WHATSAPP_ORDER_DETAILS_ENABLED": flag}, clear=True), \
                 patch(MOUNT + ".MongoNonceClaim") as nonce:
                if flag == "0":
                    self.assertFalse(mount_if_enabled(APIRouter(), object()))
                else:
                    with self.assertRaisesRegex(RuntimeError, "invalid_whatsapp_readonly_flag"):
                        mount_if_enabled(APIRouter(), object())
                nonce.assert_not_called()

    def test_details_can_mount_without_sender_discovery_or_catalog(self):
        env = {"AMASI_WHATSAPP_ORDER_DETAILS_ENABLED": "1",
               "AMASI_WHATSAPP_STAGE_OWNER_ID": "fixed-owner",
               "AMASI_WHATSAPP_STAGE_KEY_ID": KID, "AMASI_WHATSAPP_STAGE_KEY_HEX": KEY.hex(),
               "MONGO_URL": "mongodb://example.invalid:27017", "DB_NAME": "synthetic"}
        with patch.dict(os.environ, env, clear=True), patch(MOUNT + ".MongoNonceClaim"), \
             patch(MOUNT + ".MongoAssistantRateLimit"), patch(MOUNT + ".MongoOrderRepository"), \
             patch(MOUNT + ".ChatwootVerifiedSenderReader") as sender:
            api = APIRouter(prefix="/api")
            self.assertTrue(mount_if_enabled(api, object()))
            app = FastAPI()
            app.include_router(api)
            self.assertEqual(set(app.openapi()["paths"]), {ORDER_DETAILS_PATH})
            with TestClient(app) as client:
                self.assertEqual(client.post(ORDER_DETAILS_PATH, json={}).status_code, 401)
            sender.assert_not_called()


if __name__ == "__main__":
    unittest.main()
