"""Bounded header diagnostics over existing owner-scoped inventory authority.

This reader never compiles eligibility, rebuilds a projection, computes a stock
quantity, or turns a saved generation into a current-native revision.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone

from bson import BSON
from pymongo.read_concern import ReadConcern

from . import finance_read as reads, inventory_read as inventory
from .ads_decision_sources import DecisionCursor, DecisionDatabase, fail
from .finance_projection import alias

IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
MAX_VARIANTS = 8
MAX_LOCATIONS = 2
MAX_ITEMS = 8
MAX_RECEIPTS = 4
MAX_ADOPTED_REFS = MAX_LOCATIONS * MAX_ITEMS
MAX_CANONICAL_PAGES = 5
MAX_SELECTED_PAGES = 2
MAX_NATIVE_BYTES = 256 * 1024
MAX_SELECTED_BYTES = 1024 * 1024


def _size(field):
    return {"$cond": [{"$isArray": "$" + field}, {"$size": "$" + field}, -1]}


def _bounded_array(field, maximum):
    size = _size(field)
    return {"$cond": [{"$and": [{"$gte": [size, 0]}, {"$lte": [size, maximum]}]}, "$" + field, None]}


def _key(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value) if -(2**63) <= value < 2**63 else None
    return value if isinstance(value, str) and IDENTIFIER.fullmatch(value) else None


def _typed(key):
    values = [key]
    digits = key.removeprefix("-")
    if digits.isascii() and digits.isdecimal() and len(digits) <= 19:
        integer = int(key)
        if str(integer) == key and -(2**63) <= integer < 2**63:
            values.append(integer)
    return values


class _Unproven(Exception):
    def __init__(self, reason):
        self.reason = reason


class _WitnessReads:
    """Fixed read operations only; no public DB, collection or query interface."""
    def __init__(self, budget):
        self._budget = budget
        self._native_bytes = self._selected_bytes = 0

    async def _rows(self, operation, query, columns, maximum):
        collections = {
            "catalog_header": "mezan_products_v2", "catalog_variants": "mezan_products_v2",
            "canonical_headers": inventory.PAGES, "selected_headers": inventory.PAGES,
            "selected_contents": inventory.PAGES, "location_headers": "warehouse_locations",
            "location_items": "warehouse_locations", "warehouses": "warehouse_locations_warehouses",
            "receipts": "mezan_inventory_receipts_v2", "count_header": "mz2_inventory_stocktakes",
            "count_lines": "mz2_inventory_stocktakes",
        }
        name = collections[operation]
        owner_field = "owner_id" if name == inventory.PAGES else "user_id"
        if query.get(owner_field) != self._budget.owner:
            fail("tenant_query_denied", 403)
        cursor = self._budget._db[name].find(query, columns, session=self._budget.session)
        cursor = cursor.max_time_ms(min(500, self._budget.remaining_ms())).limit(maximum + 1)
        rows = await DecisionCursor(self._budget, name, cursor).to_list(maximum + 1)
        # The original cursor bills BSON rows/bytes and closes, even on errors.
        self._budget.remaining_ms()
        amount = sum(len(BSON.encode(row)) for row in rows)
        if operation == "selected_contents":
            self._selected_bytes += amount
        else:
            self._native_bytes += amount
        if self._native_bytes > MAX_NATIVE_BYTES or self._selected_bytes > MAX_SELECTED_BYTES:
            fail("source_capacity")
        if len(rows) > maximum:
            raise _Unproven("diagnostic_scope_capacity_unproven")
        return rows

    async def catalog_header(self, *, sku=None, product_id=None):
        query = {"user_id": self._budget.owner, **({"sku": sku} if sku is not None else {"mezan_product_id": product_id})}
        return await self._rows("catalog_header", query, {"_id": 0, "mezan_product_id": 1,
            "salla_product_id": 1, "id": 1, "variant_array_size": _size("variants"),
            "name_present": {"$cond": [{"$eq": [{"$type": "$name"}, "string"]},
                {"$gt": [{"$strLenCP": "$name"}, 0]}, None]}}, 1)

    async def catalog_variants(self, product_id):
        return await self._rows("catalog_variants", {"user_id": self._budget.owner,
            "mezan_product_id": product_id}, {"_id": 0, "mezan_product_id": 1, "variants.id": 1}, 1)

    async def canonical_headers(self, generation):
        return await self._rows("canonical_headers", {"owner_id": self._budget.owner,
            "generation": generation}, {"index": 1, "content_sha256": 1, "row_count": _size("rows")}, MAX_CANONICAL_PAGES)

    async def selected_headers(self, generation, product_ref):
        return await self._rows("selected_headers", {"owner_id": self._budget.owner,
            "generation": generation, "rows.product_id_ref": product_ref},
            {"index": 1, "content_sha256": 1}, MAX_SELECTED_PAGES)

    async def selected_contents(self, generation, keys):
        return await self._rows("selected_contents", {"owner_id": self._budget.owner,
            "generation": generation, "_id": {"$in": keys}},
            {"index": 1, "content_sha256": 1, "rows": 1}, MAX_SELECTED_PAGES)

    async def location_headers(self, product_keys, variant):
        product = {"$or": [{field: {"$in": product_keys}} for field in ("mezan_product_id", "product_id")]}
        match = product if variant is None else {"$and": [product,
            {"$or": [{field: {"$in": _typed(variant)}} for field in ("variant_id", "salla_variant_id")]}]}
        return await self._rows("location_headers", {"user_id": self._budget.owner,
            "occupancy.items": {"$elemMatch": match}}, {"_id": 0, "id": 1,
            "warehouse_id": 1, "item_count": _size("occupancy.items")}, MAX_LOCATIONS)

    async def location_items(self, ids):
        fields = ("id", "item_type", "mezan_product_id", "product_id", "resource_id", "variant_id",
                  "salla_variant_id", "receipt_id", "lot_id", "source_type", "source_id", "source_line_id")
        return await self._rows("location_items", {"user_id": self._budget.owner, "id": {"$in": ids}},
            {"_id": 0, "id": 1, "warehouse_id": 1,
             **{"occupancy.items." + field: 1 for field in fields}}, MAX_LOCATIONS)

    async def warehouses(self, ids):
        return await self._rows("warehouses", {"user_id": self._budget.owner, "id": {"$in": ids}},
            {"_id": 0, "id": 1, "status": 1}, MAX_LOCATIONS)

    async def receipts(self, locations, refs):
        # Exact original all-status/current-reference + opening-adoption shape.
        query = {"user_id": self._budget.owner, "location_id": {"$in": locations}, "$or": [
            {"id": {"$in": refs}}, {"source_type": "opening_inventory", "adopted_receipt_ids": {"$in": refs}}]}
        return await self._rows("receipts", query, {"_id": 1, "id": 1, "location_id": 1,
            "status": 1, "source_type": 1, "source_id": 1, "source_line_id": 1,
            "mezan_product_id": 1, "product_id": 1, "variant_id": 1, "salla_variant_id": 1,
            "adopted_count": _size("adopted_receipt_ids"),
            "adopted_refs": _bounded_array("adopted_receipt_ids", MAX_ADOPTED_REFS)}, MAX_RECEIPTS)

    async def count_header(self, count_id):
        return await self._rows("count_header", {"user_id": self._budget.owner, "_id": count_id},
            {"_id": 1, "id": 1, "schema_version": 1, "status": 1, "revision": 1,
             "line_count": _size("lines")}, 1)

    async def count_lines(self, count_id):
        return await self._rows("count_lines", {"user_id": self._budget.owner, "_id": count_id},
            {"_id": 1, "id": 1, **{"lines." + field: 1 for field in
                ("id", "product_id", "variant_id", "location_id", "warehouse_id", "_item.receipt_id", "_item.lot_id")}}, 1)


def _unique(rows, key, reason):
    values = [_key(row.get(key)) for row in rows]
    if None in values or len(values) != len(set(values)):
        raise _Unproven(reason)
    return dict(zip(values, rows))


_INVALID_VARIANT = object()


def _variant_key(row):
    values = []
    for field in ("variant_id", "salla_variant_id"):
        value = row.get(field)
        if value is None or value == "":
            continue
        key = _key(value)
        if key is None:
            return _INVALID_VARIANT
        values.append(key)
    return values[0] if values and len(set(values)) == 1 else None if not values else _INVALID_VARIANT


def _item_relation(item, product_id, variant, product_keys):
    """Only ambiguity that can intersect this product/variant blocks scope."""
    if not isinstance(item, dict) or item.get("resource_id") or item.get("item_type") == "stock_component":
        return "unrelated"
    values = [item.get(field) for field in ("mezan_product_id", "product_id")
              if item.get(field) is not None and item.get(field) != ""]
    keys = [_key(value) for value in values]
    bound_keys = {_key(value) for value in product_keys}
    potential_keys = (
        _key(member)
        for value in values
        for member in (value if isinstance(value, list) else (value,))
    )
    if not any(key is not None and key in bound_keys for key in potential_keys):
        return "unrelated"
    item_variant = _variant_key(item)
    if item_variant is _INVALID_VARIANT:
        variant_keys = {_key(item[field]) for field in ("variant_id", "salla_variant_id")
                        if item.get(field) is not None and item.get(field) != ""}
        return "unrelated" if None not in variant_keys and variant not in variant_keys else "ambiguous"
    if item_variant != variant:
        return "unrelated"
    native = item.get("mezan_product_id")
    if (None in keys or any(key not in bound_keys for key in keys)
            or native is not None and native != "" and _key(native) != product_id):
        return "ambiguous"
    return "linked"


async def _catalogue(reader, arguments):
    headers = await reader.catalog_header(sku=arguments.get("sku"), product_id=arguments.get("product_id"))
    if len(headers) != 1:
        raise _Unproven("catalog_identity_unresolved")
    header = headers[0]
    pid = header.get("mezan_product_id")
    if not isinstance(pid, str) or _key(pid) is None or header.get("name_present") is not True:
        raise _Unproven("catalog_identity_unresolved")
    # A second exact native-ID read proves that a SKU did not hide a duplicate.
    again = await reader.catalog_header(product_id=pid)
    if len(again) != 1 or again[0] != header:
        raise _Unproven("catalog_identity_unresolved")
    count = header.get("variant_array_size")
    if type(count) is not int or not 0 <= count <= MAX_VARIANTS:
        raise _Unproven("selected_variant_unresolved")
    rows = await reader.catalog_variants(pid)
    if len(rows) != 1 or rows[0].get("mezan_product_id") != pid:
        raise _Unproven("catalog_identity_unresolved")
    variants = rows[0].get("variants")
    if not isinstance(variants, list) or len(variants) != count:
        raise _Unproven("selected_variant_unresolved")
    ids = [_key(row.get("id")) if isinstance(row, dict) else None for row in variants]
    if None in ids or len(ids) != len(set(ids)):
        raise _Unproven("selected_variant_unresolved")
    requested = arguments.get("variant_id")
    if requested is not None and requested not in ids:
        raise _Unproven("selected_variant_unresolved")
    if requested is None and len(ids) > 1:
        raise _Unproven("selected_variant_unresolved")
    variant = requested if requested is not None else ids[0] if ids else None
    keys = list(_typed(pid))
    salla = _key(header.get("salla_product_id"))
    if salla is not None:
        for value in _typed(salla):
            if value not in keys:
                keys.append(value)
    return pid, variant, keys


async def _saved_rows(reader, owner, status, pid, variant):
    generation, count = status["snapshot_generation"], status["total_records"]
    expected = (count + inventory.PAGE_SIZE - 1) // inventory.PAGE_SIZE
    if expected > MAX_CANONICAL_PAGES:
        raise _Unproven("canonical_page_scope_incomplete")
    headers = await reader.canonical_headers(generation)
    hashes = {}
    for header in headers:
        index, checksum = header.get("index"), header.get("content_sha256")
        if (type(index) is not int or not 0 <= index < expected or index in hashes
                or header.get("_id") != inventory.page_key(owner, generation, index)
                or header.get("row_count") != min(inventory.PAGE_SIZE, count - index * inventory.PAGE_SIZE)
                or not isinstance(checksum, str) or re.fullmatch(r"[a-f0-9]{64}", checksum) is None):
            fail("inventory_snapshot_invalid")
        hashes[index] = checksum
    if len(hashes) != expected:
        fail("inventory_snapshot_incomplete")
    product_ref = alias(owner, pid)
    selected = await reader.selected_headers(generation, product_ref)
    indexes = []
    for row in selected:
        index = row.get("index")
        if (type(index) is not int or index not in hashes or index in indexes
                or row.get("_id") != inventory.page_key(owner, generation, index)
                or row.get("content_sha256") != hashes[index]):
            fail("inventory_snapshot_invalid")
        indexes.append(index)
    pages = await reader.selected_contents(generation, [inventory.page_key(owner, generation, i) for i in indexes]) if indexes else []
    seen, row_keys, matching = set(), set(), 0
    for page in pages:
        index = page.get("index")
        rows = page.get("rows")
        inventory.validate_rows(rows)
        if (type(index) is not int or index not in indexes or index in seen
                or page.get("_id") != inventory.page_key(owner, generation, index)
                or page.get("content_sha256") != hashes[index]
                or len(rows) != min(inventory.PAGE_SIZE, count - index * inventory.PAGE_SIZE)
                or inventory.checksum(rows) != hashes[index]):
            fail("inventory_snapshot_invalid")
        seen.add(index)
        for row in rows:
            if row["row_ref"] in row_keys:
                fail("inventory_snapshot_invalid")
            row_keys.add(row["row_ref"])
            if row.get("product_id_ref") == product_ref and row.get("variant_id_ref") == (alias(owner, variant) if variant is not None else None):
                matching += 1
    if seen != set(indexes):
        fail("inventory_snapshot_incomplete")
    return matching


async def _native_links(reader, pid, variant, product_keys):
    headers = await reader.location_headers(product_keys, variant)
    if not headers:
        raise _Unproven("native_item_scope_unproven")
    locations = _unique(headers, "id", "native_item_scope_unproven")
    for row in headers:
        if type(row.get("item_count")) is not int or not 0 <= row["item_count"] <= MAX_ITEMS:
            raise _Unproven("native_item_scope_unproven")
    bodies = await reader.location_items([row["id"] for row in headers])
    loaded = _unique(bodies, "id", "native_item_scope_unproven")
    if set(loaded) != set(locations):
        raise _Unproven("native_item_scope_unproven")
    selected, refs, warehouse_ids = [], set(), {}
    for location_id, row in loaded.items():
        warehouse = _key(row.get("warehouse_id"))
        if warehouse is None or warehouse != _key(locations[location_id].get("warehouse_id")):
            raise _Unproven("native_item_scope_unproven")
        raw_warehouse = row["warehouse_id"]
        if warehouse in warehouse_ids and (type(warehouse_ids[warehouse]) is not type(raw_warehouse) or warehouse_ids[warehouse] != raw_warehouse):
            raise _Unproven("native_item_scope_unproven")
        warehouse_ids[warehouse] = raw_warehouse
        occupancy = row.get("occupancy")
        items = occupancy.get("items") if isinstance(occupancy, dict) else None
        if not isinstance(items, list) or len(items) != locations[location_id]["item_count"]:
            raise _Unproven("native_item_scope_unproven")
        for item in items:
            relation = _item_relation(item, pid, variant, product_keys)
            if relation == "ambiguous":
                raise _Unproven("native_item_scope_unproven")
            if relation != "linked":
                continue
            ref = _key(item.get("receipt_id") or item.get("lot_id"))
            if ref is None:
                raise _Unproven("native_receipt_header_unproven")
            selected.append((location_id, ref));refs.add(ref)
    if not selected or any(n > 1 for n in Counter(selected).values()):
        raise _Unproven("native_item_scope_unproven")
    warehouses = _unique(await reader.warehouses(list(warehouse_ids.values())), "id", "native_item_scope_unproven")
    if set(warehouses) != set(warehouse_ids):
        raise _Unproven("native_item_scope_unproven")
    receipts = await reader.receipts(list(locations), sorted(refs))
    if not receipts:
        raise _Unproven("native_receipt_header_unproven")
    mongo_ids, linked_counts, covered = set(), 0, set()
    for receipt in receipts:
        identity = receipt.get("_id")
        try:
            duplicate = identity is None or identity in mongo_ids
            mongo_ids.add(identity)
        except TypeError:
            raise _Unproven("native_receipt_header_unproven")
        if duplicate or _key(receipt.get("location_id")) not in locations:
            raise _Unproven("native_receipt_header_unproven")
        location = _key(receipt.get("location_id"))
        native_product = receipt.get("mezan_product_id")
        other_product = receipt.get("product_id")
        if (native_product is not None and _key(native_product) != pid
                or native_product is None and _key(other_product) not in {_key(value) for value in product_keys}
                or other_product is not None and _key(other_product) not in {_key(value) for value in product_keys}
                or _variant_key(receipt) != variant):
            raise _Unproven("native_receipt_header_unproven")
        linked_refs = {_key(receipt.get("id"))}
        if receipt.get("source_type") == "opening_inventory":
            size, adopted = receipt.get("adopted_count"), receipt.get("adopted_refs")
            if (type(size) is not int or not 0 <= size <= MAX_ADOPTED_REFS
                    or not isinstance(adopted, list) or len(adopted) != size
                    or any(_key(value) is None for value in adopted)):
                raise _Unproven("native_receipt_header_unproven")
            linked_refs.update(_key(value) for value in adopted)
        targets = {(location, ref) for ref in linked_refs if (location, ref) in selected}
        if not targets:
            raise _Unproven("native_receipt_header_unproven")
        covered.update(targets)
        if receipt.get("source_type") != "inventory_adjustment":
            continue
        count_id, line_id = _key(receipt.get("source_id")), _key(receipt.get("source_line_id"))
        if count_id is None or line_id is None:
            raise _Unproven("native_stocktake_link_unproven")
        raw_count_id = receipt["source_id"]
        count = await reader.count_header(raw_count_id)
        if (len(count) != 1 or count[0].get("_id") != raw_count_id
                or count[0].get("id", raw_count_id) != raw_count_id
                or count[0].get("status") != "posted"
                or type(count[0].get("line_count")) is not int or not 0 <= count[0]["line_count"] <= MAX_ITEMS):
            raise _Unproven("native_stocktake_link_unproven")
        lines = await reader.count_lines(raw_count_id)
        values = lines[0].get("lines") if len(lines) == 1 and lines[0].get("_id") == raw_count_id else None
        if not isinstance(values, list) or len(values) != count[0]["line_count"]:
            raise _Unproven("native_stocktake_link_unproven")
        matching = [line for line in values if isinstance(line, dict) and _key(line.get("id")) == line_id]
        if (len(matching) != 1 or _key(matching[0].get("product_id")) != pid
                or _variant_key(matching[0]) != variant
                or _key(matching[0].get("location_id")) != _key(receipt.get("location_id"))
                or _key(matching[0].get("warehouse_id")) != _key(loaded[location].get("warehouse_id"))):
            raise _Unproven("native_stocktake_link_unproven")
        linked_counts += 1
    if covered != set(selected):
        raise _Unproven("native_receipt_header_unproven")
    # Headers deliberately do not enter the full eligibility/cost compiler.
    return len(selected), len(receipts), linked_counts


async def inspect_product(raw_db, owner, arguments, *, status, deadline, release):
    selected = [name for name in ("sku", "product_id") if arguments.get(name) is not None]
    if (len(selected) != 1 or any(not isinstance(arguments.get(name), str) or IDENTIFIER.fullmatch(arguments[name]) is None
            for name in (*selected, *(("variant_id",) if arguments.get("variant_id") is not None else ())))
            or type(arguments.get("offset", 0)) is not int or arguments.get("offset", 0) != 0
            or type(arguments.get("limit", 25)) is not int or arguments.get("limit", 25) != 25):
        reads.fail("inventory_evidence_selector_invalid", 422)
    evidence = {"diagnostic_enumeration_complete": False, "inventory_coverage_proven": False,
        "unknown_is_zero": False, **dict.fromkeys(("physical", "reserved", "held", "available")),
        "selected_snapshot_scope_complete": False, "selected_snapshot_row_count": None,
        "native_witness_scope_complete": False, "native_snapshot_proven": False,
        "native_item_count": None, "receipt_header_count": None, "linked_stocktake_count": None,
        "quantity_evidence_inspected": False, "observation_equivalence_proven": False,
        "reason": "deeper_native_proof_required"}
    budget = DecisionDatabase(raw_db, owner, deadline=deadline, release=release)
    matching = saved_reason = None
    try:
        async with await raw_db.client.start_session() as session:
            async with session.start_transaction(read_concern=ReadConcern("snapshot")):
                budget.session = session
                budget.remaining_ms()
                reader = _WitnessReads(budget)
                pid, variant, keys = await _catalogue(reader, arguments)
                try:
                    matching = await _saved_rows(reader, owner, status, pid, variant)
                    evidence.update(selected_snapshot_scope_complete=True, selected_snapshot_row_count=matching)
                except _Unproven as exc:
                    # A bounded optional saved scope does not cancel native IDs.
                    saved_reason = exc.reason
                # Absence or incomplete saved scope never short-circuits native IDs.
                native = await _native_links(reader, pid, variant, keys)
        budget.remaining_ms()
        evidence.update(diagnostic_enumeration_complete=matching is not None, native_witness_scope_complete=True,
            native_snapshot_proven=True, native_item_count=native[0], receipt_header_count=native[1],
            linked_stocktake_count=native[2], reason=saved_reason or ("native_and_saved_observations_not_equivalent" if matching == 0 else "deeper_native_proof_required"))
    except _Unproven as exc:
        budget.remaining_ms()
        evidence["reason"] = exc.reason
    except NotImplementedError:
        reads.fail("inventory_native_snapshot_unavailable", 503)
    # Unsupported native transactions/capacity/auth/deadline errors are never
    # caught as success or replaced with timestamp-based atomicity.
    return evidence
