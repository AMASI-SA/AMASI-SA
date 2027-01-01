"""Bounded native-source adapter for decision reads. No DB/provider mutation API."""
import asyncio
import re
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import time

from bson import BSON
from bson.codec_options import CodecOptions
from fastapi import HTTPException

from .finance_projection import project_record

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
    def __init__(self, db, owner, *, session=None, deadline=None, release=None):
        options = getattr(db, "codec_options", None)
        if isinstance(options, CodecOptions):
            # BSON datetime values always encode UTC instants. Decode them as
            # aware values while retaining strict checks on text/caller clocks.
            db = db.with_options(codec_options=options.with_options(tz_aware=True, tzinfo=timezone.utc))
        self._db, self.owner, self.session = db, owner, session
        self.release = deepcopy(release)
        self.deadline = deadline or time.monotonic() + MAX_SECONDS
        self.bytes = self.rows = 0
        self.evidence = {}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self[name]

    def __getitem__(self, name):
        from .ads_decision_marketing import COLLECTION_PROJECTIONS
        from .ai_executive import SAVED_PROJECTIONS
        if name not in NATIVE_COLLECTIONS and name not in COLLECTION_PROJECTIONS and name not in SAVED_PROJECTIONS:
            fail("collection_denied", 403)
        return DecisionCollection(self, name, SAVED_PROJECTIONS.get(name, COLLECTION_PROJECTIONS.get(name)))

    def remaining_ms(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            fail("read_timeout")
        return max(1, min(2000, int(remaining * 1000)))

    def consume(self, name, rows):
        self.rows += len(rows)
        self.bytes += sum(len(BSON.encode(row)) for row in rows)
        self.check_capacity(0, 0)
        evidence = self.evidence.setdefault(name, {"source": name, "records_read": 0,
            "last_source_update": None, "read_at": datetime.now(timezone.utc).isoformat(),
            "freshness_basis": "saved_native_evidence_not_live_provider"})
        evidence["records_read"] += len(rows)
        stats = {"visited": 0, "private_fields_omitted": 0, "unsupported_fields_omitted": 0, "redacted_values": 0}
        dates = [stamp for row in rows for field in
                 ("updated_at", "observed_at", "last_synced_at", "source_updated_at") if row.get(field)
                 if (stamp := project_record(None, {"source_updated_at": row[field]}, stats).get("source_updated_at")) is not None]
        if dates:
            evidence["last_source_update"] = max([evidence["last_source_update"] or "", *dates])

    def check_capacity(self, projected_bytes, projected_rows):
        """Preflight a bounded child read without billing or reserving it."""
        if (type(projected_bytes) is not int or projected_bytes < 0 or type(projected_rows) is not int or projected_rows < 0
                or self.rows + projected_rows > MAX_ROWS or self.bytes + projected_bytes > MAX_BYTES):
            fail("source_capacity")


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
        from .ai_executive import OWNER_DOCUMENTS
        if self.name == "background_worker_status":
            release = self.parent.release
            allowed = (isinstance(query, dict) and isinstance(release, dict)
                and query.get("ai_team_saved_review.user_id") == self.parent.owner
                and type(release.get("source_git_sha")) is str
                and type(release.get("release_id")) is str
                and re.fullmatch(r"[a-f0-9]{40}", release["source_git_sha"]) is not None
                and re.fullmatch(r"rg5-[a-f0-9]{64}", release["release_id"]) is not None
                and query.get("ai_team_saved_review.source_git_sha") == release["source_git_sha"]
                and query.get("ai_team_saved_review.release_id") == release["release_id"])
        elif self.name in OWNER_DOCUMENTS:
            allowed = isinstance(query, dict) and query.get("_id") == self.parent.owner and query.get("owner_id") == self.parent.owner
        else:
            allowed = isinstance(query, dict) and query.get("user_id") == self.parent.owner
        if not allowed:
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
        if self.name == "background_worker_status":
            fail("pipeline_denied", 403)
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


ORDER_FIELDS = "user_id order_number order_id salla_order_id created_at_utc order_created_at source_created_at order_date order_date_raw order_status order_status_slug last_salla_direct_status_source_updated_at payment_method payment_status payment_verified payment_fee_status actual_payment_fee actual_refund_amount actual_partial_refund_amount pending_refund_amount shipping_company shipping_cost shipping_city customer_shipping_amount subtotal discount tax total_amount currency original_currency original_total_amount exchange_rate_to_sar total_amount_sar accounting_currency currency_conversion_status currency_conversion_source products items mezan_profit profit_facts profit updated_at last_salla_direct_sync_at g47_salla_snapshot".split()
ORDER_PROJECTION = {"_id": 0, **{key: 1 for key in ORDER_FIELDS}, "actual_payment_vat": 1,
    **{"raw_by_source.salla_direct." + key: 1 for key in (
        "id", "reference_id", "order_number", "currency", "amounts.total", "amounts.tax", "amounts.shipping", "amounts.discount",
        "exchange_rate", "date", "created_at", "updated_at", "date_updated", "status", "status_slug",
        "payment_method", "payment_status", "paid_amount", "remaining_amount")}}


def _profitability_status_category(status, policy):
    from order_status_policy import DEFAULT_POLICY, default_category_for

    status = str(status or "").strip()
    native = default_category_for(status)
    # A financial policy override cannot revive an explicitly cancelled or
    # returned order. Keep those lifecycle states visible even if payment is
    # still pending or needs review.
    if native in {"cancelled", "refunded"}:
        return native
    configured = policy.get(status or "__none__", native)
    if configured in {"cancelled", "refunded"}:
        return configured
    normalized = " ".join(status.casefold().replace("_", " ").split())
    known_pending = DEFAULT_POLICY.get(status, DEFAULT_POLICY.get(status.casefold())) == "pending"
    awaiting_review = normalized in {
        "under review", "in review", "awaiting review", "waiting review", "waiting for review", "pending review",
        "قيد المراجعة", "انتظار المراجعة", "بانتظار المراجعة", "بإنتظار المراجعة",
        "قيد المراجعه", "انتظار المراجعه", "بانتظار المراجعه", "بإنتظار المراجعه",
    }
    # Known unfinished states cannot be promoted to confirmed sales by a
    # saved mapping. Other merchant-defined statuses retain the native policy.
    if status in {"", "\\N"} or known_pending or awaiting_review:
        return "pending"
    return configured if configured in {"confirmed", "pending"} else "pending"


def _profitability_status_values(value):
    from preparation_receipt_status_message import _values

    # The native selector gives a merchant's customized status precedence over
    # its generic parent. Bound its supported input leaves before selecting;
    # raw labels and malformed values never enter financial output or gaps.
    effective = (value.get("customized") or value) if isinstance(value, dict) else value
    leaves = [effective[key] for key in ("slug", "name", "label") if effective.get(key) is not None] if isinstance(effective, dict) else [effective]
    if not leaves or any(not isinstance(leaf, str) or not leaf.strip() or len(leaf) > 240 for leaf in leaves):
        return None
    return _values(value) or None


def _profitability_source_status_conflict(order, owner, category, policy, *, as_of):
    from operational_payment_evidence import _instant
    from salla_payment_collection import provider_order_page_current

    if category != "confirmed":
        return False  # Source observations never promote an unfinished order.
    raw = (order.get("raw_by_source") or {}).get("salla_direct") or {}
    root_slug = (_profitability_status_values(order["order_status_slug"])
        if order.get("order_status_slug") is not None else set())
    root_consistent = root_slug is not None and (
        not root_slug or {_profitability_status_category(value, policy) for value in root_slug} == {"confirmed"})
    if raw.get("status") is None and raw.get("status_slug") is None:
        return not root_consistent  # Absent source proof cannot hide a saved contradiction.
    snapshot = order.get("g47_salla_snapshot") or {}
    # Only an explicit native status version can prove the embedded raw page
    # predates the saved status. Generic order.updated_at is not that proof.
    native_ids = [order[key] for key in ("order_id", "salla_order_id") if order.get(key) not in (None, "")]
    reference = raw.get("reference_id") or raw.get("order_number")
    same_order = (bool(native_ids) and raw.get("id") not in (None, "")
        and str(raw.get("reference_id") or raw.get("order_number") or "") == str(order.get("order_number") or "")
        and (raw.get("order_number") is None or str(raw["order_number"]) == str(reference))
        and all(str(identity) == str(raw["id"]) for identity in native_ids))
    try:
        raw_version = _instant(raw.get("updated_at") or raw.get("date_updated"))
        status_version = _instant(order.get("last_salla_direct_status_source_updated_at"))
        cutoff = _instant(as_of) if as_of is not None else None
        if cutoff is not None and ((status_version is not None and status_version > cutoff)
                or (raw_version is not None and raw_version > cutoff)):
            return True
        if (same_order and isinstance(snapshot, dict)
                and not any(snapshot.get(key) for key in ("cancelled", "component_pending", "requires_authoritative_refresh"))
                and root_consistent and cutoff is not None and raw_version is not None
                and status_version is not None and raw_version < status_version <= cutoff):
            return False
        if not provider_order_page_current(order, raw, owner=owner,
                order_number=order.get("order_number"), provider_order_id=str(order.get("order_id") or order.get("salla_order_id") or "")):
            return True
    except (ValueError, TypeError, AttributeError):
        return True
    values = set()
    custom = isinstance(raw.get("status"), dict) and raw["status"].get("customized")
    for field in ("status", "status_slug"):
        if raw.get(field) is not None:
            selected = _profitability_status_values(raw[field])
            if selected is None:
                return True
            if custom and field == "status_slug" and selected == {"under_review"}:
                continue
            values.update(selected)
    # A top-level slug is also saved status evidence. As in native tracking,
    # a generic under_review parent cannot override a current customized status.
    if root_slug is None:
        return True
    if root_slug and not (custom and root_slug == {"under_review"}):
        values.update(root_slug)
    return {_profitability_status_category(value, policy) for value in values} != {"confirmed"}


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
        variant = arguments["variant_id"]
        native_ids = [variant]
        digits = variant.removeprefix("-") if isinstance(variant, str) else ""
        if digits.isascii() and digits.isdecimal() and len(digits) <= 19:
            integer = int(variant)
            if str(integer) == variant and -(2**63) <= integer < 2**63:
                native_ids.append(integer)
        # Mongo numeric equality also matches doubles/Decimal128. A native
        # identity must be a scalar string or BSON integer, not an amount.
        selectors.append({"variants": {"$elemMatch": {"id": {"$in": native_ids,
            "$type": ["string", "int", "long"], "$not": {"$type": "array"}}}}})
    if selectors:
        query["$and"] = selectors
    projection = {"_id": 0, **{key: 1 for key in ("salla_product_id", "mezan_product_id", "id", "sku", "name", "price", "sale_price",
        "variants.id", "variants.sku", "unlimited_quantity", "lead_time_days", "supplier_lead_time_days", "last_synced_at", "source_updated_at")}}
    return await db["mezan_products_v2"].find(query, projection).sort("salla_product_id", 1).skip(arguments.get("offset", 0)).limit(arguments.get("limit", 25) + 1).to_list(arguments.get("limit", 25) + 1)


async def load_facts(db, owner, period, arguments=None, products=None):
    from order_cost_authority import load_order_cost_authority, order_items, resolve_order_line_cost
    from order_currency import hydrate_order_currency_fields
    from awaiting_payment_eligibility import financial_cohort_eligibility
    from .ads_decision_profit import order_facts
    from operational_payment_evidence import _instant
    from .ads_order_cost_evidence import IMPORT_ORDER_FIELDS, load_native_order_cost_evidence
    from mezan_attribution_order_ledger import _order_key

    arguments = arguments or {}
    settings = await db["settings"].find_one({"user_id": owner}, {"_id": 0, "shipping_companies": 1, "payment_methods": 1}) or {}
    policies = await db["order_status_policy"].find({"user_id": owner}, {"_id": 0, "status": 1, "category": 1}).to_list(500)
    policy = {row["status"]: row["category"] for row in policies if row.get("status") and row.get("category")}
    configs = {}
    for row in settings.get("shipping_companies") or []:
        name = str(row.get("name") or "").strip().strip("'\"")
        if name:
            configs[name] = configs[name.lower()] = row
    bounds = sorted({(window["start"], window["end"]) for window in (period.get("_source_windows") or [period])})
    merged = []
    for start, end in bounds:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    windows = [{"start": start, "end": end} for start, end in merged]
    date_queries = [{"order_date": {"$gte": (window["start"].date() - timedelta(days=1)).isoformat(),
        "$lt": (window["end"].date() + timedelta(days=1)).isoformat()}} for window in windows]
    # First-writer merge rules can retain an older, well-formed index date
    # after Salla supplies the actual creation instant. Query those timestamp
    # candidates too, once; exact UTC filtering below remains authoritative.
    for window in windows:
        for field in ("created_at_utc", "order_created_at", "source_created_at", "order_date_raw",
                      "raw_by_source.salla_direct.date", "raw_by_source.salla_direct.date.date",
                      "raw_by_source.salla_direct.created_at", "raw_by_source.salla_direct.created_at.date"):
            date_queries.extend([
                {field: {"$gte": window["start"].astimezone(timezone.utc), "$lt": window["end"].astimezone(timezone.utc)}},
                {field: {"$gte": (window["start"].date() - timedelta(days=1)).isoformat(),
                         "$lt": (window["end"].date() + timedelta(days=1)).isoformat()}},
            ])
    # Native Salla normalization permits absent dates and marks guessed dates.
    # Include those records under the same bounds, then use their authoritative
    # creation instant below. Otherwise an empty indexed page can falsely prove
    # zero sales while real completed orders have no usable index date.
    date_queries.extend([
        {"order_date": {"$not": {"$regex": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}}},
        {"order_date_inferred": True},
    ])
    query = {"user_id": owner, "$or": date_queries}
    if arguments.get("order_number"):
        query = {"user_id": owner, "order_number": arguments["order_number"]}
    if products is not None:
        identities = {str(row[key]) for row in products for key in ("id", "salla_product_id", "mezan_product_id") if row.get(key)}
        skus = {str(row.get("sku")) for row in products if row.get("sku")} | {arguments["sku"]} if arguments.get("sku") else {str(row.get("sku")) for row in products if row.get("sku")}
        conditions = [{"products." + key: {"$in": sorted(identities)}} for key in ("product_id", "parent_product_id", "salla_product_id")]
        conditions += [{"products.sku": {"$in": sorted(skus)}}, {"items.sku": {"$in": sorted(skus)}}]
        conditions += [{"items." + key: {"$in": sorted(identities)}} for key in ("product_id", "parent_product_id", "salla_product_id")]
        if "$or" in query:
            query["$and"] = [{"$or": query.pop("$or")}, {"$or": conditions}]
        else:
            query["$or"] = conditions
    projection = {**ORDER_PROJECTION, **dict.fromkeys(IMPORT_ORDER_FIELDS, 1)}
    cursor = db["unified_orders"].find(query, projection).sort("order_number", 1)
    facts, batch, issues, seen, created_instants = [], [], set(), set(), {}
    seen_order_keys = set()
    async def prepare(rows):
        # The native cost reader checks each bounded batch independently.
        # Retain canonical identities for the whole request so another source
        # number cannot count the same order again in a later batch.
        for row in rows:
            key = _order_key(row)
            if not key or key in seen_order_keys:
                fail("duplicate_order_identity", 409)
            seen_order_keys.add(key)
        # The currency hydrator intentionally discards raw input. Keep the
        # narrow original projection for VAT/shipping and payment eligibility.
        originals = {str(row.get("order_number") or ""): row for row in rows}
        native_components = await load_native_order_cost_evidence(db._db, owner, rows, session=db.session,
            expected_state=None, deadline=db.deadline, shared_budget=db, release=db.release)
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
            category = _profitability_status_category(order.get("order_status"), policy)
            if _profitability_source_status_conflict(order, owner, category, policy, as_of=period.get("now")):
                category = "pending"
                issues.add("order_status_source_conflict")
            eligibility = financial_cohort_eligibility(order, (order.get("raw_by_source") or {}).get("salla_direct") or {}, owner=owner)
            if category == "confirmed" and (not eligibility["eligible"] or eligibility["review_required"]):
                category = "pending"
            costs = [resolve_order_line_cost(item, order_number=number, product_id=item.get("parent_product_id") or item.get("product_id"),
                catalog_cost={"historical_cost_verified": False, "calculation_cost_available": False,
                    "missing_cost_reasons": ["historical_cost_snapshot_missing"]}, authority=authority) for item in order_items(order)]
            evidence = native_components["orders"].get(_order_key(originals[number])) or {}
            facts.append({**order_facts(order, costs, settings, configs, category, native_cost_evidence=evidence),
                "order_created_at": created_instants.get(number)})
    async for order in cursor:
        raw = (order.get("raw_by_source") or {}).get("salla_direct") or {}
        instant = next((order.get(key) for key in ("created_at_utc", "order_created_at", "source_created_at") if order.get(key)), None)
        instant = instant or raw.get("date") or raw.get("created_at") or order.get("order_date_raw")
        try:
            created = _instant(instant)
            if created is None:
                raise ValueError("Missing order instant")
        except (ValueError, TypeError):
            issues.add("order_created_instant_missing")
            if arguments.get("order_number"):
                batch.append(order)
            continue
        if not arguments.get("order_number") and not any(window["start"] <= created < window["end"] for window in windows):
            continue
        created_instants[str(order.get("order_number") or "")] = created.isoformat()
        batch.append(order)
        if len(batch) >= 100:
            await prepare(batch)
            batch = []
    if batch:
        await prepare(batch)
    return facts, sorted(issues)
