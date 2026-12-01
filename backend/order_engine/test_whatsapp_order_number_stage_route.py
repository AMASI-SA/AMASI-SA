"""Synthetic by-number status contract; no network or customer records."""
import hashlib
import hmac
import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.order_engine.service import OrderNotFoundError
from backend.order_engine.whatsapp_order_number_stage_projection import (
    SCHEMA, number_stage_fact,
)
from backend.order_engine.whatsapp_order_number_stage_route import (
    VERSION, make_whatsapp_order_number_stage_router,
)
from backend.order_engine.whatsapp_stage_projection import StageNotVerified
from backend.order_engine.whatsapp_stage_service_auth import NUMBER_STAGE_PATH

NOW = 1800000000
ORDER = "731284956"
KEY = b"K" * 32
KID = "synthetic-number-status"
NONCE = "synthetic-order-number-nonce-001"
MODULE = "backend.order_engine.whatsapp_order_number_stage_route"
FIELDS = {"schema", "stage", "stage_description_ar", "last_mezan_update_utc",
          "has_verified_tracking", "eta_verified", "order_changes_allowed"}


def payload(**changes):
    value = {"schema": VERSION, "order_number": ORDER, "account_id": 1,
             "inbox_id": 2, "conversation_id": 10, "message_id": 20,
             "requested_at": NOW}
    value.update(changes)
    return value


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def headers(raw, *, stamp=NOW, nonce=NONCE, path=NUMBER_STAGE_PATH, key=KEY):
    material = "\n".join(("POST", path, str(stamp), nonce, KID,
                           hashlib.sha256(raw).hexdigest())).encode()
    return {"content-type": "application/json", "x-amasi-timestamp": str(stamp),
            "x-amasi-nonce": nonce, "x-amasi-key-id": KID,
            "x-amasi-signature": hmac.new(key, material, hashlib.sha256).hexdigest()}


def record(**changes):
    value = dict(order_number=ORDER, status_native="قيد التنفيذ",
                 engine_updated_at=datetime.fromtimestamp(NOW - 100, timezone.utc))
    value.update(changes)
    return SimpleNamespace(**value)


class NumberStageRouteTest(unittest.TestCase):
    def client(self, *, fresh=True, rate=True, nonce_error=False, live_reader=None):
        seen = set()

        def claim(digest, ttl):
            if nonce_error:
                raise RuntimeError("PRIVATE_FAKE_STORAGE_ERROR")
            self.assertEqual(ttl, 601)
            if digest in seen:
                return False
            seen.add(digest)
            return True

        async def freshness(_):
            if isinstance(fresh, Exception):
                raise fresh
            return fresh

        def limit(_):
            if isinstance(rate, Exception):
                raise rate
            return rate

        app = FastAPI()
        app.include_router(make_whatsapp_order_number_stage_router(
            repository=object(), fixed_owner_id="fixed-synthetic-merchant",
            active_keys={KID: KEY}, claim_nonce=claim, rate_limit=limit,
            source_freshness=freshness, now_fn=lambda: NOW, live_stage_reader=live_reader,
        ), prefix="/api")
        client = TestClient(app)
        self.addCleanup(client.close)
        return client

    def post(self, web, value=None, **options):
        raw = encode(payload() if value is None else value)
        return web.post(NUMBER_STAGE_PATH, content=raw, headers=headers(raw, **options))

    def test_stale_source_uses_exact_live_reader_only_after_signed_request(self):
        old = record(engine_updated_at=datetime.fromtimestamp(NOW - 90000, timezone.utc))
        expected = number_stage_fact(record(), order_number=ORDER, source_checked_at=NOW, now=NOW)
        live = AsyncMock(return_value=expected)
        with patch(MODULE + ".get_order", return_value=old):
            client = self.client(fresh=False, live_reader=live)
            self.assertEqual(self.post(client, key=b"X" * 32).status_code, 401)
            live.assert_not_awaited()
            result = self.post(client)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), expected)
        live.assert_awaited_once_with(old, order_number=ORDER)

    def test_live_source_failure_is_still_unavailable(self):
        live = AsyncMock(side_effect=StageNotVerified("status_unavailable"))
        with patch(MODULE + ".get_order", return_value=record()):
            result = self.post(self.client(fresh=False, live_reader=live))
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json(), {"detail": "status_unavailable"})

    def test_exact_order_status_does_not_access_any_customer_property(self):
        class StatusOnly:
            order_number = ORDER
            status_native = "قيد التنفيذ"
            engine_updated_at = datetime.fromtimestamp(NOW - 100, timezone.utc)

            @property
            def customer(self):
                raise AssertionError("Customer data must not be accessed")

        with patch(MODULE + ".get_order", return_value=StatusOnly()) as reader:
            result = self.post(self.client())
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(set(result.json()), FIELDS)
        self.assertEqual(result.json()["schema"], SCHEMA)
        self.assertEqual(result.json()["stage_description_ar"], "الطلب قيد التجهيز.")
        self.assertEqual(reader.await_args.kwargs,
                         {"user_id": "fixed-synthetic-merchant", "order_number": ORDER})
        for field in ("has_verified_tracking", "eta_verified", "order_changes_allowed"):
            self.assertIs(result.json()[field], False)

    def test_different_missing_and_non_saudi_buyers_do_not_restrict_status(self):
        for buyer in (None, "", "0550000002", "971500000001"):
            with self.subTest(buyer=buyer), patch(MODULE + ".get_order", return_value=record(
                customer=SimpleNamespace(mobile=buyer, name="PRIVATE_FAKE_NAME"),
                address="PRIVATE_FAKE_ADDRESS", total=12345,
                tracking_url="https://private.invalid/track",
            )):
                result = self.post(self.client())
                self.assertEqual(result.status_code, 200)
                self.assertEqual(set(result.json()), FIELDS)
                self.assertNotIn("PRIVATE_FAKE", result.text)
                self.assertNotIn("private.invalid", result.text)
                self.assertNotIn("12345", result.text)

    def test_only_actual_missing_order_returns_not_found(self):
        with patch(MODULE + ".get_order", side_effect=OrderNotFoundError(ORDER)):
            result = self.post(self.client())
        self.assertEqual(result.status_code, 404)
        self.assertEqual(result.json(), {"detail": "order_not_found"})
        self.assertEqual(result.headers["cache-control"], "no-store")

    def test_invalid_stored_order_mapping_is_not_reported_as_missing(self):
        async def invalid_mapping(*args, **kwargs):
            try:
                raise ValueError("PRIVATE_SYNTHETIC_MAPPING_PAYLOAD")
            except ValueError as cause:
                raise OrderNotFoundError(ORDER) from cause

        live = AsyncMock()
        with patch(MODULE + ".get_order", new=invalid_mapping):
            with self.assertLogs(MODULE, level="WARNING") as logs:
                result = self.post(self.client(live_reader=live))
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json(), {"detail": "status_unavailable"})
        live.assert_not_awaited()
        recorded = " ".join(logs.output)
        self.assertIn("canonical_mapping_failed", recorded)
        self.assertNotIn(ORDER, recorded)
        self.assertNotIn("PRIVATE_SYNTHETIC", recorded)

    def test_source_outage_or_staleness_is_not_missing_order(self):
        for fresh in (False, None, RuntimeError("PRIVATE_FAKE_SOURCE")):
            with self.subTest(fresh=type(fresh).__name__), \
                    patch(MODULE + ".get_order", return_value=record()):
                result = self.post(self.client(fresh=fresh))
                self.assertEqual(result.status_code, 503)
                self.assertEqual(result.json(), {"detail": "status_unavailable"})
        with patch(MODULE + ".get_order", side_effect=RuntimeError("PRIVATE_FAKE_DATABASE")):
            result = self.post(self.client())
        self.assertEqual(result.status_code, 503)
        self.assertNotIn("PRIVATE_FAKE", result.text)

    def test_inexact_unknown_stale_or_future_projection_is_unavailable(self):
        for changed in (
            {"order_number": "731284957"}, {"status_native": "PRIVATE_FAKE_STATUS"},
            {"engine_updated_at": None},
            {"engine_updated_at": datetime.fromtimestamp(NOW - 86401, timezone.utc)},
            {"engine_updated_at": datetime.fromtimestamp(NOW + 301, timezone.utc)},
        ):
            with self.subTest(keys=list(changed)), \
                    patch(MODULE + ".get_order", return_value=record(**changed)):
                result = self.post(self.client())
                self.assertEqual(result.status_code, 503)
                self.assertNotIn("PRIVATE_FAKE", result.text)

    def test_wrong_scope_types_or_extra_fields_never_read_an_order(self):
        for change in (
            {"schema": "amasi_chatwoot_buyer_proof_v1"}, {"order_number": "bad"},
            {"order_number": 731284956}, {"account_id": 2}, {"inbox_id": 3},
            {"account_id": True}, {"inbox_id": True}, {"message_id": True},
            {"conversation_id": True}, {"message_id": 0}, {"requested_at": True},
            {"buyer_mobile": "PRIVATE_FAKE_PHONE"}, {"user_id": "different-merchant"},
            {"buyer_proof": "0" * 64},
        ):
            with self.subTest(change=list(change)), patch(MODULE + ".get_order") as reader:
                result = self.post(self.client(), payload(**change))
                self.assertEqual(result.status_code, 422)
                self.assertEqual(result.headers["cache-control"], "no-store")
                reader.assert_not_called()

    def test_request_clock_must_match_signature_and_be_fresh(self):
        for requested, stamp in ((NOW - 1, NOW), (NOW - 61, NOW - 61), (NOW + 1, NOW + 1)):
            with self.subTest(requested=requested), patch(MODULE + ".get_order") as reader:
                result = self.post(self.client(), payload(requested_at=requested), stamp=stamp)
                self.assertEqual(result.status_code, 422)
                reader.assert_not_called()

    def test_valid_signature_is_scoped_to_path_body_key_and_method(self):
        raw = encode(payload())
        bad = [headers(raw, key=b"X" * 32), headers(raw, path="/api/internal/whatsapp/order-stage/attested-read"),
               headers(raw + b" "), dict(headers(raw), **{"x-amasi-key-id": "unknown"}), {}]
        for auth in bad:
            with self.subTest(keys=list(auth)), patch(MODULE + ".get_order") as reader:
                result = self.client().post(NUMBER_STAGE_PATH, content=raw, headers=auth)
                self.assertEqual(result.status_code, 401)
                self.assertEqual(result.headers["cache-control"], "no-store")
                reader.assert_not_called()
        self.assertEqual(self.client().get(NUMBER_STAGE_PATH).status_code, 405)

    def test_nonce_replay_and_nonce_storage_failure_stop_before_lookup(self):
        web = self.client()
        with patch(MODULE + ".get_order", return_value=record()) as reader:
            self.assertEqual(self.post(web).status_code, 200)
            self.assertEqual(self.post(web).status_code, 401)
            reader.assert_awaited_once()
        with patch(MODULE + ".get_order") as reader:
            self.assertEqual(self.post(self.client(nonce_error=True)).status_code, 401)
            reader.assert_not_called()

    def test_rate_limit_is_required_and_preserved(self):
        for rate, status in ((False, 429), (1, 429), (RuntimeError("PRIVATE_FAKE_RATE"), 503)):
            with self.subTest(status=status), patch(MODULE + ".get_order") as reader:
                result = self.post(self.client(rate=rate))
                self.assertEqual(result.status_code, status)
                self.assertNotIn("PRIVATE_FAKE", result.text)
                reader.assert_not_called()
        with self.assertRaises(ValueError):
            make_whatsapp_order_number_stage_router(
                repository=object(), fixed_owner_id="merchant", active_keys={KID: KEY},
                claim_nonce=lambda *_: True, source_freshness=lambda _: True, rate_limit=None,
            )

    def test_duplicate_fields_invalid_json_and_oversize_are_rejected(self):
        for raw, status in (
            (encode(payload())[:-1] + b',"message_id":21}', 422),
            (b'{"value":NaN}', 422), (b'\xff', 422), (b"x" * 2049, 401),
        ):
            with self.subTest(size=len(raw)), patch(MODULE + ".get_order") as reader:
                result = self.client().post(NUMBER_STAGE_PATH, content=raw, headers=headers(raw))
                self.assertEqual(result.status_code, status)
                reader.assert_not_called()

    def test_pure_projection_rejects_unverified_source_without_buyer_access(self):
        for checked in (NOW - 86401, NOW + 301, True, "now"):
            with self.subTest(checked=checked), self.assertRaises(StageNotVerified):
                number_stage_fact(record(), order_number=ORDER,
                                  source_checked_at=checked, now=NOW)


class LiveStageReaderTests(unittest.IsolatedAsyncioTestCase):
    def source(self, row=None):
        row = row or {
            "id": 76543210, "reference_id": int(ORDER),
            "status": {"name": "بإنتظار المراجعة", "slug": "under_review",
                       "customized": {"name": "بإنتظار المراجعة"}},
            "updated_at": "2026-09-01T12:00:00Z",
            "customer": {"mobile": "0550000001"},
        }
        provider = AsyncMock(return_value={"status": 200, "success": True, "data": row})
        return provider, row

    def reader(self, provider):
        from backend.order_engine.whatsapp_order_number_stage_live import make_live_stage_reader
        return make_live_stage_reader(object(), "fixed-owner", read_source=provider, now_fn=lambda: NOW)

    def local(self, **changes):
        return record(**{"order_id": "76543210", "status_native": "بانتظار المراجعة",
                         "engine_updated_at": None, **changes})

    async def test_fresh_provider_proves_old_unchanged_stage_without_faking_dates(self):
        provider, _ = self.source()
        dto = self.local()
        result = await self.reader(provider)(dto, order_number=ORDER)
        self.assertEqual(set(result), FIELDS)
        self.assertEqual(result["stage"], "awaiting_review")
        self.assertEqual(result["last_mezan_update_utc"], "2026-09-01T12:00:00Z")
        self.assertEqual(provider.await_args.args[1:], ("fixed-owner", "GET", "/orders/76543210"))
        self.assertEqual(provider.await_count, 1)

    async def test_status_conflict_or_inexact_identity_never_becomes_verified(self):
        for edit in (
            {"reference_id": 731284957},
            {"id": 76543211},
            {"status": {"name": "تم التوصيل"}},
            {"status": {"name": "unknown"}},
        ):
            with self.subTest(edit=edit):
                provider, row = self.source()
                row.update(edit)
                with self.assertRaises(StageNotVerified):
                    await self.reader(provider)(self.local(), order_number=ORDER)

    async def test_buyer_scope_requires_both_local_and_live_exact_mobile(self):
        provider, row = self.source()
        dto = self.local(customer=SimpleNamespace(mobile="0550000001"))
        result = await self.reader(provider)(dto, order_number=ORDER, verified_sender="966550000001")
        self.assertEqual(result["stage"], "awaiting_review")
        row["customer"] = {"mobile": "0550000002"}
        with self.assertRaises(StageNotVerified):
            await self.reader(provider)(dto, order_number=ORDER, verified_sender="966550000001")
        provider.reset_mock()
        with self.assertRaises(StageNotVerified):
            await self.reader(provider)(dto, order_number=ORDER, verified_sender="966550000002")
        provider.assert_not_awaited()

    async def test_missing_internal_id_uses_bounded_exact_reference(self):
        provider, row = self.source()
        provider.return_value = {"status": 200, "success": True, "data": [row],
                                 "pagination": {"total": 1}}
        dto = self.local(order_id=ORDER)
        result = await self.reader(provider)(dto, order_number=ORDER)
        self.assertEqual(result["stage"], "awaiting_review")
        self.assertEqual(provider.await_args.args[3], "/orders")
        self.assertEqual(provider.await_args.kwargs["params"]["reference_id"], ORDER)
        provider.return_value["pagination"]["total"] = 2
        with self.assertRaises(StageNotVerified):
            await self.reader(provider)(dto, order_number=ORDER)

    async def test_invalid_or_failed_provider_never_serves_old_cached_stage(self):
        provider, _ = self.source()
        provider.side_effect = TimeoutError()
        with self.assertRaises(StageNotVerified):
            await self.reader(provider)(self.local(), order_number=ORDER)
        provider.side_effect = None
        provider.return_value = {"status": 503, "success": False, "data": {}}
        with self.assertRaises(StageNotVerified):
            await self.reader(provider)(self.local(), order_number=ORDER)


if __name__ == "__main__":
    unittest.main()
