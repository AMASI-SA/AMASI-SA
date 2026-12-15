"""Canonical before/after read composed with the existing complete source reader."""
import asyncio

from . import financial_order_wire as wire
from .financial_binding import FinancialBindingService
from .financial_order_projection import ROOT_FIELDS, PRODUCT_FIELDS, AMOUNT_FIELDS, financial_revision, project_financial_order
from .service import OriginalSourceService, SourceUnavailable
from .vendor import order_source_wire as original_wire


MAX_CANONICAL_BYTES = 65536
ORDER_INDEX = [("user_id", 1), ("order_number", 1)]
ORDER_PROJECTION = {key: 1 for key in ROOT_FIELDS - {"products", "field_sources"}}
ORDER_PROJECTION["field_sources.total_amount"] = 1
ORDER_PROJECTION.update({"products." + key: 1 for key in PRODUCT_FIELDS - {"amounts", "product"}})
ORDER_PROJECTION.update({"products.amounts." + key: 1 for key in AMOUNT_FIELDS})
ORDER_PROJECTION.update({"products.product.id": 1, "products.product.sku": 1})


def canonical_pipeline(owner, number):
    return [{"$match": {"user_id": owner, "order_number": number}}, {"$limit": 2},
        {"$project": ORDER_PROJECTION},
        {"$project": {"_id": 1, "source": {"$cond": [{"$and": [
            {"$lte": [{"$bsonSize": "$$ROOT"}, MAX_CANONICAL_BYTES]},
            {"$lte": [{"$size": {"$ifNull": ["$products", []]}}, wire.MAX_ITEMS]}]}, "$$ROOT", None]}}}]


class MongoCanonicalOrderReader:
    def __init__(self, db):
        self._db = db

    async def read(self, owner, number):
        rows = await self._db.unified_orders.aggregate(canonical_pipeline(owner, number), hint=dict(ORDER_INDEX),
            maxTimeMS=1500, allowDiskUse=False).to_list(length=2)
        if not rows:
            return None
        if len(rows) != 1 or type(rows[0].get("source")) is not dict:
            raise SourceUnavailable("erp_financial_canonical_unavailable")
        return rows[0]["source"]


class FinancialOrderSourceService:
    def __init__(self, db, config, *, clock=None, canonical_reader=None, original_service=None,
                 decrypt=None, reader_factory=None):
        self.config = config
        self._binding = FinancialBindingService(db, config, clock=clock)
        self._canonical = canonical_reader or MongoCanonicalOrderReader(db)
        self._original = original_service or OriginalSourceService(db, config, clock=clock,
                                                                  decrypt=decrypt, reader_factory=reader_factory)

    def now(self):
        return self._binding.now()

    async def read(self, request):
        try:
            wire._request(request)
            if any(request[key] != value for key, value in self.config.expected_scope().items()):
                raise SourceUnavailable("erp_financial_binding_unavailable")
            async with asyncio.timeout(37):
                binding = await self._binding.read()
                before = await self._canonical.read(self.config.owner_id, request["order_number"])
                if before is None:
                    observed_at = self.now().isoformat(timespec="microseconds")
                    result = project_financial_order(None, {"original_order": {}}, request)
                else:
                    previous = financial_revision(before)
                    # Reuse the original service and its unchanged token, store,
                    # complete-item, observation and before/after binding gates.
                    # No second OAuth flow, refresh or client-provided snapshot.
                    source_request = original_wire.make_source_request(**self.config.expected_scope(),
                        order_id=request["order_id"], request_id=request["request_id"], requested_at=request["requested_at"])
                    original_raw = await self._original.read(source_request)
                    verified = original_wire.verify_source_response(original_raw, expected_request=source_request,
                        key_id=self.config.key_id, secret=self.config.secret, now=self.now().isoformat())
                    original = {"original_order": verified["original_order"],
                        **{key: verified["provenance"][key] for key in ("observed_at", "order_sha256", "source_revision")}}
                    observed_at = original["observed_at"]
                    result = project_financial_order(before, original, request)
                    after = await self._canonical.read(self.config.owner_id, request["order_number"])
                    if after is None or financial_revision(after) != previous:
                        if result["status"] == "conflict":
                            observed = result["observed"]
                        else:
                            observed = {"mezan_total_amount": result["canonical"]["total_amount"],
                                "salla_total_amount": result["canonical"]["total_amount"],
                                "mezan_currency": result["canonical"]["currency"], "salla_currency": result["canonical"]["currency"]}
                        result = {"status": "conflict", "order_id": request["order_id"], "order_number": request["order_number"],
                                  "code": "canonical_changed", "observed": observed}
                if await self._binding.read() != binding:
                    raise SourceUnavailable("erp_financial_binding_unavailable")
                exported = self.now()
                raw = wire.seal_response(request, result, key_id=self.config.key_id, secret=self.config.secret,
                    observed_at=observed_at, exported_at=exported.isoformat(timespec="microseconds"))
                wire.verify_response(raw, expected_request=request, key_id=self.config.key_id,
                                     secret=self.config.secret, now=exported)
                return raw
        except asyncio.CancelledError:
            raise
        except SourceUnavailable:
            raise
        except Exception:
            raise SourceUnavailable("erp_financial_order_unavailable") from None
