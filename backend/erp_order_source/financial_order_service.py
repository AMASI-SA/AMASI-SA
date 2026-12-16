"""Canonical before/after read composed with the existing complete source reader."""
import asyncio
import logging

from pymongo.errors import PyMongoError

from . import financial_order_wire as wire
from .financial_binding import FinancialBindingService
from .financial_order_projection import ROOT_FIELDS, PRODUCT_FIELDS, AMOUNT_FIELDS, financial_revision, project_financial_order
from .service import OriginalSourceService, SourceUnavailable
from .vendor import order_source_wire as original_wire


MAX_CANONICAL_BYTES = 65536
ORDER_INDEX = [("user_id", 1), ("order_number", 1)]
MAX_CANONICAL_INDEXES = 64  # MongoDB's finite per-collection index limit.
_LOGGER = logging.getLogger(__name__)
_DIAGNOSTIC_STAGES = frozenset({"canonical_index_metadata", "canonical_index_selection", "canonical_aggregate"})
_EXCEPTION_CLASSES = frozenset({"SourceUnavailable", "OperationFailure", "ExecutionTimeout", "NetworkTimeout",
    "ServerSelectionTimeoutError", "AutoReconnect", "ConnectionFailure", "TimeoutError", "TypeError", "ValueError"})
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


def _existing_index_name(indexes):
    if type(indexes) is not dict or not 0 < len(indexes) <= MAX_CANONICAL_INDEXES:
        raise SourceUnavailable("erp_financial_canonical_index_unavailable")
    candidates = []
    for name, spec in indexes.items():
        if type(name) is not str or not name or type(spec) is not dict:
            continue
        keys = spec.get("key")
        if (type(keys) not in (list, tuple) or len(keys) != len(ORDER_INDEX)
                or any(type(pair) not in (list, tuple) or len(pair) != 2
                       or type(pair[0]) is not str or type(pair[1]) is not int for pair in keys)
                or [tuple(pair) for pair in keys] != ORDER_INDEX):
            continue
        if (spec.get("hidden") or spec.get("sparse") or "partialFilterExpression" in spec
                or "expireAfterSeconds" in spec):
            continue
        collation = spec.get("collation")
        if collation is not None and (type(collation) is not dict or collation.get("locale") != "simple"):
            continue
        # Prefer existing uniqueness, then a stable name independent of catalog
        # order. Never create an index or fall back to an unhinted business read.
        candidates.append((spec.get("unique") is not True, name))
    if not candidates:
        raise SourceUnavailable("erp_financial_canonical_index_unavailable")
    return min(candidates)[1]


def _canonical_unavailable(stage, error):
    # Closed server-log fields only. Neither exception text/details, an index
    # name, a query, source contents nor a request/credential enter diagnostics.
    exception_class = type(error).__name__
    code = getattr(error, "code", None) if isinstance(error, PyMongoError) else None
    _LOGGER.warning("erp_financial_order_read_failed stage=%s exception_class=%s code=%s",
        stage if stage in _DIAGNOSTIC_STAGES else "canonical_aggregate",
        exception_class if exception_class in _EXCEPTION_CLASSES else "Exception",
        code if type(code) is int and 0 <= code <= 2**31 - 1 else None)
    return SourceUnavailable("erp_financial_canonical_unavailable")


class MongoCanonicalOrderReader:
    def __init__(self, db):
        self._db = db

    async def read(self, owner, number):
        collection = self._db.unified_orders
        try:
            # This API accepts session/comment, not maxTimeMS. Match the
            # supported Motor/PyMongo signature under an explicit await bound.
            indexes = await asyncio.wait_for(collection.index_information(), timeout=1.5)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            raise _canonical_unavailable("canonical_index_metadata", error) from None
        try:
            name = _existing_index_name(indexes)
        except Exception as error:
            raise _canonical_unavailable("canonical_index_selection", error) from None
        try:
            rows = await collection.aggregate(canonical_pipeline(owner, number), hint=name,
                maxTimeMS=1500, allowDiskUse=False).to_list(length=2)
            if not rows:
                return None
            if len(rows) != 1 or type(rows[0].get("source")) is not dict:
                raise SourceUnavailable("erp_financial_canonical_unavailable")
            return rows[0]["source"]
        except asyncio.CancelledError:
            raise
        except Exception as error:
            raise _canonical_unavailable("canonical_aggregate", error) from None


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
