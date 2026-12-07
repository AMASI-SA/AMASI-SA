import hashlib
import hmac
import json
import unittest
from uuid import uuid4

if __package__:
    from .test_whatsapp_product_commercial_cache import Collection, inputs, NOW
    from .whatsapp_product_commercial_cache import prepare_document
    from .whatsapp_product_commercial_service import (
        ProductCommercialReadService, PRODUCT_COMMERCIAL_PATH, StageServiceUnauthorized, parse_request,
    )
else:
    from test_whatsapp_product_commercial_cache import Collection, inputs, NOW
    from whatsapp_product_commercial_cache import prepare_document
    from whatsapp_product_commercial_service import (
        ProductCommercialReadService, PRODUCT_COMMERCIAL_PATH, StageServiceUnauthorized, parse_request,
    )

SECRET = b"fixture-only-secret-not-a-real-key" * 2
BODY = b'{"action":"read","product_ids":["123"]}'


def signed(body=BODY, path=PRODUCT_COMMERCIAL_PATH, secret=SECRET, nonce=None):
    timestamp, nonce = str(int(NOW.timestamp())), nonce or uuid4().hex
    digest = hashlib.sha256(body).hexdigest()
    message = "\n".join(("POST", path, timestamp, nonce, "fixture-key", digest)).encode("ascii")
    return dict(method="POST", path=path, body=body, timestamp=timestamp, nonce=nonce,
                key_id="fixture-key", signature=hmac.new(secret, message, hashlib.sha256).hexdigest())


class ProductServiceTests(unittest.IsolatedAsyncioTestCase):
    def setup_service(self, *, rate=True, owner="fixture-owner"):
        collection = Collection(prepare_document(**inputs()))
        seen = set()
        def claim(key, ttl):
            if key in seen:
                return False
            seen.add(key)
            return ttl >= 600
        service = ProductCommercialReadService(collection, fixed_owner_id=owner,
             active_keys={"fixture-key": SECRET}, claim_nonce=claim,
             rate_limit=lambda _: rate, clock=lambda: NOW)
        return service, collection

    async def test_signed_read_bound_to_body_and_one_cache_lookup(self):
        service, collection = self.setup_service()
        result = await service.read(**signed())
        self.assertEqual(result["status"], "advisory_only")
        self.assertEqual(result["request_digest"], hashlib.sha256(BODY).hexdigest())
        self.assertEqual(result["products"][0]["product_id"], "123")
        self.assertFalse(result["products"][0]["can_commit_offer"])
        self.assertNotIn("reported_cost_sar", str(result))
        self.assertEqual(len(collection.reads), 1)

    async def test_replay_and_cross_scope_denied(self):
        service, collection = self.setup_service()
        call = signed()
        await service.read(**call)
        for denied in (call, signed(path="/api/internal/whatsapp/commercial-summary/read"),
                       signed(secret=b"x"*32), dict(signed(), body=BODY+b" ")):
            with self.assertRaises(StageServiceUnauthorized):
                await service.read(**denied)
        self.assertEqual(len(collection.reads), 1)

    async def test_rate_limit_and_untrusted_inputs_never_read(self):
        service, collection = self.setup_service(rate=False)
        self.assertEqual((await service.read(**signed()))["status"], "unavailable")
        self.assertEqual(collection.reads, [])
        service, collection = self.setup_service()
        for body in (b'{"action":"read","product_ids":["$where"]}',
                     b'{"action":"read","product_ids":["123"],"owner_id":"other"}',
                     b'{"action":"read","action":"read","product_ids":["123"]}',
                     b'{"action":"read","product_ids":["123","123"]}'):
            self.assertEqual((await service.read(**signed(body)))["status"], "unavailable")
        self.assertEqual(collection.reads, [])

    async def test_fixed_owner_scope(self):
        service, collection = self.setup_service(owner="other-owner")
        result = await service.read(**signed())
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["products"], [])
