"""Bounded native-source adapter for decision reads. No DB/provider mutation API."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import time

from bson import BSON
from fastapi import HTTPException

MAX_BYTES = 16 * 1024 * 1024
MAX_ROWS = 20000
MAX_SECONDS = 15
BATCH = 32

NATIVE_COLLECTIONS = frozenset({
    "unified_orders", "settings", "order_status_policy", "mezan_products_v2",
    "mezan_bundle_definitions_v2", "mezan_order_item_cost_snapshots_v2",
    "mezan_order_cost_corrections_v1", "mezan_component_order_lifecycle_v1",
    "mezan_component_consumption_plans_v1", "mezan_component_consumption_units_v1",
    "mezan_preparation_pieces_v1", "mezan_supplier_receiving_events_v1",
    "mezan_supplier_receiving_sessions_v1", "mezan_supplier_invoices_v2",
    "mz2_transactions", "mz2_transaction_groups", "mz2_journal_entries",
    "mezan_employees_v2", "mezan_employee_salary_contracts_v2",
    "operating_salaries", "operating_rentals", "operating_prepaid_expenses",
    "operating_daily_expenses", "operating_recurring_obligations_v2", "operating_recurring_invoices_v2",
})


def fail(code, status=503):
    raise HTTPException(status, {"code": "finance_mcp_decision_" + code})


class DecisionDatabase:
    """Positive collection and tenant allowlist, byte/row/time bounds and read stages only."""
    def __init__(self, db, owner, *, session=None, deadline=None):
        self._db, self.owner, self.session = db, owner, session
        self.deadline = deadline or time.monotonic() + MAX_SECONDS
        self.bytes = self.rows = 0
        self.evidence = {}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self[name]

    def __getitem__(self, name):
        from .ads_decision_marketing import COLLECTION_PROJECTIONS
        if name not in NATIVE_COLLECTIONS and name not in COLLECTION_PROJECTIONS:
            fail("collection_denied", 403)
        return DecisionCollection(self, name, COLLECTION_PROJECTIONS.get(name))

    def remaining_ms(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            fail("read_timeout")
        return max(1, min(2000, int(remaining * 1000)))

    def consume(self, name, rows):
        self.rows += len(rows)
        self.bytes += sum(len(BSON.encode(row)) for row in rows)
        if self.rows > MAX_ROWS or self.bytes > MAX_BYTES:
            fail("source_capacity")
        evidence = self.evidence.setdefault(name, {"source": name, "records_read": 0,
            "last_source_update": None, "read_at": datetime.now(timezone.utc).isoformat(),
            "freshness_basis": "saved_native_evidence_not_live_provider"})
        evidence["records_read"] += len(rows)
        dates = [str(row[field]) for row in rows for field in
                 ("updated_at", "observed_at", "last_synced_at", "source_updated_at") if row.get(field)]
        if dates:
            evidence["last_source_update"] = max([evidence["last_source_update"] or "", *dates])


class DecisionCursor:
    def __init__(self, parent, name, cursor):
        self.parent, self.name, self.cursor = parent, name, cursor.batch_size(BATCH)

    def sort(self, *args, **kwargs):
        self.cursor = self.cursor.sort(*args, **kwargs)
        return self

    def limit(self, value):
        self.cursor = self.cursor.limit(min(value, MAX_ROWS + 1))
        return self

    def skip(self, value):
        self.cursor = self.cursor.skip(value)
        return self

    def hint(self, value):
        self.cursor = self.cursor.hint(value)
        return self

    def max_time_ms(self, value):
        self.cursor = self.cursor.max_time_ms(min(value, self.parent.remaining_ms()))
        return self

    async def to_list(self, length=None):
        requested = length if length is not None else MAX_ROWS
        maximum = min(requested + 1, MAX_ROWS + 1)
        rows = []
        try:
            while len(rows) < maximum:
                self.parent.remaining_ms()
                page = await self.cursor.to_list(length=min(BATCH, maximum - len(rows)))
                if not page:
                    break
                self.parent.consume(self.name, page)
                rows.extend(page)
                await asyncio.sleep(0)
            if len(rows) > requested:
                fail("native_source_rows_truncated")
            return rows
        finally:
            await self.cursor.close()

    def __aiter__(self):
        async def iterate():
            try:
                while True:
                    self.parent.remaining_ms()
                    page = await self.cursor.to_list(length=BATCH)
                    if not page:
                        break
                    self.parent.consume(self.name, page)
                    for row in page:
                        yield row
                    await asyncio.sleep(0)
            finally:
                await self.cursor.close()
        return iterate()


class DecisionCollection:
    def __init__(self, parent, name, projection):
        self.parent, self.name, self.projection = parent, name, projection

    def _query(self, query):
        # Internal callers cannot drop or replace the bound owner constraint.
        if not isinstance(query, dict) or query.get("user_id") != self.parent.owner:
            fail("tenant_query_denied", 403)

    def find(self, query, projection=None, **kwargs):
        self._query(query)
        projection = self.projection if self.projection is not None else projection
        cursor = self.parent._db[self.name].find(query, projection, session=self.parent.session,
            **{k: v for k, v in kwargs.items() if k != "session"}).max_time_ms(self.parent.remaining_ms())
        return DecisionCursor(self.parent, self.name, cursor)

    async def find_one(self, query, projection=None, **kwargs):
        rows = await self.find(query, projection, **kwargs).limit(1).to_list(1)
        return rows[0] if rows else None

    def aggregate(self, pipeline, **kwargs):
        allowed = {"$match", "$project", "$limit", "$sort", "$group", "$unwind", "$addFields", "$set", "$count"}
        if not pipeline or set(pipeline[0]) != {"$match"}:
            fail("pipeline_denied", 403)
        self._query(pipeline[0]["$match"])
        if any(not isinstance(stage, dict) or len(stage) != 1 or next(iter(stage)) not in allowed for stage in pipeline):
            fail("pipeline_denied", 403)
        # No lookup, union, function, out or merge; callers never supply pipelines.
        if any(marker in repr(pipeline) for marker in ("$function", "$accumulator", "$where")):
            fail("pipeline_denied", 403)
        cursor = self.parent._db[self.name].aggregate(pipeline, session=self.parent.session,
            maxTimeMS=self.parent.remaining_ms(), allowDiskUse=False)
        return DecisionCursor(self.parent, self.name, cursor)


ORDER_FIELDS = "user_id order_number order_id salla_order_id created_at_utc order_created_at source_created_at order_date order_status payment_method payment_status payment_verified payment_fee_status actual_payment_fee actual_refund_amount actual_partial_refund_amount pending_refund_amount shipping_company shipping_cost shipping_city customer_shipping_amount subtotal discount tax total_amount currency original_currency original_total_amount exchange_rate_to_sar total_amount_sar accounting_currency currency_conversion_status currency_conversion_source products items mezan_profit profit_facts profit updated_at last_salla_direct_sync_at g47_salla_snapshot".split()
ORDER_PROJECTION = {"_id": 0, **{key: 1 for key in ORDER_FIELDS}, "actual_payment_vat": 1,
    **{"raw_by_source.salla_direct." + key: 1 for key in (
        "id", "reference_id", "currency", "amounts.total", "amounts.tax", "amounts.shipping", "amounts.discount",
        "exchange_rate", "date", "created_at", "updated_at", "payment_method", "payment_status", "paid_amount", "remaining_amount")}}


async def catalogue(db, owner, arguments):
    query = {"user_id": owner}
    selectors = []
    if arguments.get("_product_ids") is not None:
        selectors.append({"$or": [{key: {"$in": arguments["_product_ids"]}} for key in ("id", "salla_product_id", "mezan_product_id")]})
    if arguments.get("sku"):
        selectors.append({"$or": [{"sku": arguments["sku"]}, {"variants.sku": arguments["sku"]}]})
    if arguments.get("product_id"):
        selectors.append({"$or": [{key: arguments["product_id"]} for key in ("id", "salla_product_id", "mezan_product_id")]})
    if arguments.get("variant_id"):
        selectors.append({"variants.id": arguments["variant_id"]})
    if selectors:
        query["$and"] = selectors
    projection = {"_id": 0, **{key: 1 for key in ("salla_product_id", "mezan_product_id", "id", "sku", "name", "price", "sale_price",
        "variants.id", "variants.sku", "unlimited_quantity", "lead_time_days", "supplier_lead_time_days", "last_synced_at", "source_updated_at")}}
    return await db["mezan_products_v2"].find(query, projection).sort("salla_product_id", 1).skip(arguments.get("offset", 0)).limit(arguments.get("limit", 25) + 1).to_list(arguments.get("limit", 25) + 1)


async def load_facts(db, owner, period, arguments=None, products=None):
    from order_cost_authority import load_order_cost_authority, order_items, resolve_order_line_cost
    from order_currency import hydrate_order_currency_fields
    from order_status_policy import default_category_for
    from awaiting_payment_eligibility import financial_cohort_eligibility
    from .ads_decision_profit import order_facts
    from operational_payment_evidence import _instant

    arguments = arguments or {}
    settings = await db["settings"].find_one({"user_id": owner}, {"_id": 0, "shipping_companies": 1, "payment_methods": 1}) or {}
    policies = await db["order_status_policy"].find({"user_id": owner}, {"_id": 0, "status": 1, "category": 1}).to_list(500)
    policy = {row["status"]: row["category"] for row in policies if row.get("status") and row.get("category")}
    configs = {}
    for row in settings.get("shipping_companies") or []:
        name = str(row.get("name") or "").strip().strip("'\"")
        if name:
            configs[name] = configs[name.lower()] = row
    query = {"user_id": owner, "order_date": {"$gte": (period["start"].date() - timedelta(days=1)).isoformat(),
        "$lt": (period["end"].date() + timedelta(days=1)).isoformat()}}
    if arguments.get("order_number"):
        query = {"user_id": owner, "order_number": arguments["order_number"]}
    if products is not None:
        identities = {str(row[key]) for row in products for key in ("id", "salla_product_id", "mezan_product_id") if row.get(key)}
        skus = {str(row.get("sku")) for row in products if row.get("sku")} | {arguments["sku"]} if arguments.get("sku") else {str(row.get("sku")) for row in products if row.get("sku")}
        conditions = [{"products." + key: {"$in": sorted(identities)}} for key in ("product_id", "parent_product_id", "salla_product_id")]
        conditions += [{"products.sku": {"$in": sorted(skus)}}, {"items.sku": {"$in": sorted(skus)}}]
        conditions += [{"items." + key: {"$in": sorted(identities)}} for key in ("product_id", "parent_product_id", "salla_product_id")]
        query["$or"] = conditions
    cursor = db["unified_orders"].find(query, ORDER_PROJECTION).sort("order_number", 1)
    facts, batch, issues, seen, created_instants = [], [], set(), set(), {}
    async def prepare(rows):
        # The currency hydrator intentionally discards raw input. Keep the
        # narrow original projection for VAT/shipping and payment eligibility.
        originals = {str(row.get("order_number") or ""): row for row in rows}
        orders = hydrate_order_currency_fields(deepcopy(rows))
        for order in orders:
            original = originals[str(order.get("order_number") or "")]
            order["raw_by_source"] = deepcopy(original.get("raw_by_source") or {})
        authority = await load_order_cost_authority(db, owner, orders, current_profitability_estimate=False)
        for order in orders:
            number = str(order.get("order_number") or "")
            if not number or number in seen:
                fail("duplicate_order_identity", 409)
            seen.add(number)
            category = policy.get(order.get("order_status"), default_category_for(order.get("order_status")))
            eligibility = financial_cohort_eligibility(order, (order.get("raw_by_source") or {}).get("salla_direct") or {}, owner=owner)
            if not eligibility["eligible"] or eligibility["review_required"]:
                category = "pending"
            costs = [resolve_order_line_cost(item, order_number=number, product_id=item.get("parent_product_id") or item.get("product_id"),
                catalog_cost={"historical_cost_verified": False, "calculation_cost_available": False,
                    "missing_cost_reasons": ["historical_cost_snapshot_missing"]}, authority=authority) for item in order_items(order)]
            facts.append({**order_facts(order, costs, settings, configs, category),
                "order_created_at": created_instants.get(number)})
    async for order in cursor:
        raw = (order.get("raw_by_source") or {}).get("salla_direct") or {}
        instant = next((order.get(key) for key in ("created_at_utc", "order_created_at", "source_created_at") if order.get(key)), None)
        instant = instant or raw.get("date") or raw.get("created_at")
        try:
            created = _instant(instant)
            if created is None:
                raise ValueError("Missing order instant")
        except (ValueError, TypeError):
            issues.add("order_created_instant_missing")
            if arguments.get("order_number"):
                batch.append(order)
            continue
        if not arguments.get("order_number") and not period["start"] <= created < period["end"]:
            continue
        created_instants[str(order.get("order_number") or "")] = created.isoformat()
        batch.append(order)
        if len(batch) >= 100:
            await prepare(batch)
            batch = []
    if batch:
        await prepare(batch)
    return facts, sorted(issues)
