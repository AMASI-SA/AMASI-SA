"""Restricted, owner-serialized fulfillment and Employee OS setup transactions.

Financial pause is not an operational stop switch. This capability preserves
Mongo atomicity while refusing financial/control writes, including when a
caller catches the refusal. No database or session handle is exposed to callers.
"""
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime, timezone
from time import monotonic
import re

from fastapi import HTTPException
from pymongo import ReadPreference
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern
from mongo_transaction_retry import retry_transaction_call


_ACTIVE = ContextVar("operational_transaction", default=None)
_OWNED = frozenset({
    "order_review_acceptance_config_versions",
    "order_review_workflows", "order_review_events", "order_review_completion_operations", "mezan_fulfillment_decisions_v2",
    "mezan_fulfillment_events_v2", "mezan_fulfillment_batches_v2",
    "mezan_inventory_reservations_v2", "mezan_component_order_lifecycle_v1",
    "mezan_component_consumption_plans_v1", "mezan_component_consumption_units_v1",
    "mezan_component_prebuilt_claims_v1", "mezan_preparation_pieces_v1",
    "mezan_preparation_piece_events_v1", "mezan_stock_preparation_orders_v2",
    "warehouse_location_events", "unified_orders",
})
_STOCK_PDFS = "stock_preparation_documents_v1"
_PROFILES = {
    "inventory_exchange_link": frozenset({"mezan_inventory_exchange_links_v1"}),
    "customer_return_restock": frozenset({"warehouse_locations", "warehouse_location_events", "return_cases"}),
    "warehouse_lifecycle": frozenset({"warehouse_locations_cabinets", "warehouse_locations", "warehouse_location_events"}),
    "purchase_receiving": frozenset({"mz2_inventory_purchase_receipts_v1", "warehouse_locations", "mezan_inventory_receipts_v2", "warehouse_location_events", "operational_balance_states_v1"}),
    "standalone_inventory": frozenset({"mz2_standalone_inventory_entries_v1", "warehouse_locations", "mezan_inventory_receipts_v2", "warehouse_location_events"}),
    "opening_inventory": frozenset({"mz2_operational_inventory_openings_v1", "warehouse_locations", "mezan_inventory_receipts_v2", "warehouse_location_events"}),
    "bundle_catalog": frozenset({"mezan_bundle_definitions_v2"}),
    "bundle_policy": frozenset({"mezan_product_cost_profiles_v2", "mezan_product_operation_profiles_v2"}),
    "bundle_supplier_adoption": frozenset({
        "mezan_bundle_supplier_adoptions_v1", "mezan_component_consumption_plans_v1",
        "mezan_component_consumption_units_v1", "mezan_component_order_lifecycle_v1",
        "mezan_preparation_pieces_v1", "mezan_preparation_piece_events_v1",
        "mezan_supplier_dispatches_v1", "mezan_supplier_dispatch_events_v1", "order_review_events",
        "mezan_products_v2", "mezan_product_cost_profiles_v2", "mezan_bundle_definitions_v2",
        "mezan_product_cost_revisions_v2", "mezan_suppliers_v2", "order_review_workflows",
        "mezan_product_operation_profiles_v2", "mezan_product_resource_bindings_v2",
        "mezan_product_option_cost_bindings_v2", "mezan_cost_resources_v2",
        "unified_orders", "users",
    }),
    "physical_receipt": frozenset({"warehouse_locations", "mezan_inventory_receipts_v2", "warehouse_location_events"}),
    "fulfillment": _OWNED | {_STOCK_PDFS, "warehouse_locations", "mezan_inventory_receipts_v2", "products", "payment_transactions", "tamara_attribution_log", "order_review_auth_sessions_v2"},
    "salla_status_snapshot": frozenset({"unified_orders", "integration_inbox"}),
    "employee_setup": frozenset({
        "mezan_employees_v2", "mezan_employee_salary_contracts_v2",
        "mezan_employee_events_v2",
    }),
    "preparation_assignment": frozenset({
        "mezan_preparation_assignment_requests_v2", "mezan_sequence_counters_v2",
        "mezan_preparation_file_registry_v2", "mezan_preparation_batches_v2",
        "mezan_preparation_unit_allocations_v2", "mezan_preparation_pieces_v1",
        "mezan_preparation_piece_events_v1", "mezan_supplier_dispatches_v1",
        "mezan_supplier_dispatch_events_v1", "order_review_events",
        # These two allow only a metadata fence on an already linked account
        # and grant. No account/permission creation or mutation is admitted.
        "users", "mezan_mobile_app_access_v1",
        "unified_orders", "order_review_workflows",
        "mezan_component_consumption_units_v1",
    }),
    "driver_cash_delivery": frozenset({
        "store_delivery_assignments", "store_delivery_collections", "store_delivery_driver_earnings",
        "store_delivery_delivery_proofs", "store_delivery_events", "unified_orders", "order_review_workflows",
        "store_delivery_customer_conversation_evidence",
    }),
    "driver_cash_attempt": frozenset({"store_delivery_assignments", "unified_orders",
        "order_review_workflows", "store_delivery_events"}),
    "driver_noncash_delivery": frozenset({
        "store_delivery_assignments", "store_delivery_collections", "store_delivery_driver_earnings",
        "store_delivery_delivery_proofs", "store_delivery_receipts", "store_delivery_payment_reviews",
        "store_delivery_customer_conversation_evidence", "store_delivery_events", "unified_orders", "order_review_workflows",
    }),
    "driver_cash_reconciliation": frozenset({"mz2_driver_cash_reconciliations_v1"}),
    "driver_late_delivery_evidence": frozenset({
        "store_delivery_late_evidence_events_v1", "store_delivery_delivery_proofs",
    }),
}
_PROFILES["employee_lifecycle"] = _PROFILES["employee_setup"] | {
    "users", "mezan_role_assignments_v2", "operational_balance_states_v1",
}
_DRIVER_CASH_INSERTS = {
    "store_delivery_collections": frozenset({
        "id", "user_id", "assignment_id", "order_id", "order_number", "driver_id", "amount", "amount_source",
        "payment_method", "cod_custody_amount", "receipt_reference", "receipt_url", "delivery_proof_reference",
        "delivery_proof_url", "bank_account_id", "bank_name_snapshot", "review_status", "accounting_status",
        "financial_handoff_status", "financial_source", "collected_at", "physical_cash_evidence",
        "ledger_txn_group_id", "accounting_operation_id",
    }),
    "store_delivery_driver_earnings": frozenset({
        "id", "user_id", "assignment_id", "order_id", "order_number", "driver_id", "driver_name_snapshot",
        "amount", "status", "accounting_status", "financial_handoff_status", "financial_source", "earned_at",
        "ledger_txn_group_id", "accounting_operation_id",
    }),
    "store_delivery_events": frozenset({
        "id", "user_id", "event_type", "assignment_id", "driver_id", "order_id", "earning_amount",
        "collection_amount", "payment_method", "amount_source", "receipt_reference", "delivery_proof_reference",
        "delivery_proof_url", "salla_status_slug", "occurred_at", "physical_cash_evidence_id",
        "operational_cash_job",
    }),
}
_DRIVER_CASH_SETS = {
    "store_delivery_assignments": frozenset({
        "status", "delivered_at", "updated_at", "collection_amount", "collection_method", "payment_review_status",
        "receipt_reference", "receipt_url", "delivery_proof_reference", "delivery_proof_url", "salla_status_slug",
        "salla_status_updated_at", "accounting_status", "ledger_txn_group_id", "accounting_operation_id",
        "financial_handoff_status", "financial_source",
    }),
    "store_delivery_delivery_proofs": frozenset({"status", "bound_at", "bound_assignment_id"}),
    "unified_orders": frozenset({
        "store_delivery_assignment_id", "store_delivery_driver_id", "store_delivery_status", "store_delivery_delivered_at",
        "store_delivery_collection_amount", "store_delivery_collection_method", "store_delivery_payment_status",
        "store_delivery_payment_review_status", "store_delivery_receipt_reference", "store_delivery_receipt_url",
        "store_delivery_proof_reference", "store_delivery_proof_url", "store_delivery_salla_status_slug",
        "store_delivery_salla_status_updated_at", "store_delivery_updated_at",
    }),
    "order_review_workflows": frozenset({
        "stage", "store_courier_assignment_state", "store_courier_delivered_at", "store_courier_delivered_by_id", "updated_at",
    }),
}
_DRIVER_CASH_UNSETS = {
    "store_delivery_assignments": frozenset({
        "delivery_exception_code", "delivery_exception_note", "delivery_exception_at", "delivery_exception_by_driver_id",
        "delivery_exception_evidence_reference", "delivery_exception_evidence_url",
    }),
    "store_delivery_delivery_proofs": frozenset(),
    "unified_orders": frozenset({
        "store_delivery_exception_code", "store_delivery_exception_note", "store_delivery_exception_at",
        "store_delivery_exception_driver_id", "store_delivery_exception_evidence_reference",
        "store_delivery_exception_evidence_url", "store_delivery_customer_service_attention_required",
    }),
    "order_review_workflows": frozenset({
        "store_courier_exception_code", "store_courier_exception_note", "store_courier_exception_at",
        "store_courier_exception_driver_id", "store_courier_exception_evidence_reference",
        "store_courier_exception_evidence_url", "customer_service_attention_required",
    }),
}
_DRIVER_BANK_IDENTITY_FIELDS = frozenset({"bank_identity_source", "bank_identity_version", "bank_financial_source",
                                          "bank_operational_started_at"})
_DRIVER_NONCASH_INSERTS = {
    "store_delivery_collections": (_DRIVER_CASH_INSERTS["store_delivery_collections"] - {"physical_cash_evidence"}) | _DRIVER_BANK_IDENTITY_FIELDS,
    "store_delivery_driver_earnings": _DRIVER_CASH_INSERTS["store_delivery_driver_earnings"],
    "store_delivery_payment_reviews": frozenset({"id", "user_id", "assignment_id", "driver_id", "driver_name_snapshot",
        "order_id", "order_number", "amount", "amount_source", "payment_method", "receipt_reference", "receipt_url",
        "bank_account_id", "bank_name_snapshot", "status", "submitted_at"}) | _DRIVER_BANK_IDENTITY_FIELDS,
    "store_delivery_events": (_DRIVER_CASH_INSERTS["store_delivery_events"] - {"operational_cash_job"}) | {
        "order_number", "target_status", "evidence_reference", "evidence_url", "actor_account_user_id",
        "operational_noncash_source", "operational_noncash_job"},
}
_DRIVER_NONCASH_SETS = {
    **_DRIVER_CASH_SETS,
    "store_delivery_assignments": _DRIVER_CASH_SETS["store_delivery_assignments"] | {
        "noncash_delivery_attempt", "out_for_delivery_at", "delivery_status_evidence_reference",
        "delivery_status_evidence_url", "delivery_status_evidence_at"},
    "unified_orders": _DRIVER_CASH_SETS["unified_orders"] | {
        "store_delivery_status_evidence_reference", "store_delivery_status_evidence_url", "store_delivery_status_evidence_at"},
    "store_delivery_receipts": frozenset({"status", "bound_at"}),
    "store_delivery_customer_conversation_evidence": frozenset({"status", "bound_at", "bound_event_id"}),
    "order_review_workflows": _DRIVER_CASH_SETS["order_review_workflows"] | {
        "store_courier_picked_up_at", "store_courier_picked_up_by_id"},
}
_DRIVER_NONCASH_UNSETS = {
    **_DRIVER_CASH_UNSETS,
    "store_delivery_assignments": _DRIVER_CASH_UNSETS["store_delivery_assignments"] | {"noncash_delivery_attempt"},
    "store_delivery_receipts": frozenset(), "store_delivery_customer_conversation_evidence": frozenset(),
}


def _valid_noncash_insert(name, doc):
    if not isinstance(doc, dict) or not set(doc) <= _DRIVER_NONCASH_INSERTS[name]:
        return False
    fields = set(doc) & _DRIVER_BANK_IDENTITY_FIELDS
    if fields:
        if fields != _DRIVER_BANK_IDENTITY_FIELDS or doc.get("payment_method") != "bank_transfer":
            return False
        source, phase = doc.get("bank_identity_source"), doc.get("bank_financial_source")
        if type(doc.get("bank_identity_version")) is not int:
            return False
        if phase == "operational":
            if (doc["bank_identity_version"] != 2 or source not in {"accounts", "mz2_operational_bank_accounts", "mz2_financial_accounts"}
                    or not isinstance(doc.get("bank_operational_started_at"), str) or not doc["bank_operational_started_at"]):
                return False
        elif (phase not in {"native", "unavailable"} or source != "mz2_financial_accounts"
                or doc["bank_identity_version"] != 1 or doc.get("bank_operational_started_at") is not None):
            return False
    if name == "store_delivery_events":
        from store_delivery_noncash_post_inbox import JOB, initial_job, enabled
        if JOB in doc and "operational_noncash_source" not in doc:
            return False
        if "operational_noncash_source" in doc:
            source = doc["operational_noncash_source"]
            method = doc.get("payment_method")
            def valid_id(value):
                return isinstance(value, str) and bool(value) and value == value.strip() and len(value) <= 256 and ":" not in value
            if (doc.get("event_type") != "store_delivery_delivered"
                    or method not in {None, "bank_transfer", "card_terminal"}
                    or "physical_cash_evidence_id" in doc
                    or not isinstance(source, dict)
                    or set(source) != {"version", "collection_id", "earning_id", "review_id"}
                    or type(source["version"]) is not int or source["version"] != 1
                    or not valid_id(source["collection_id"]) or not valid_id(source["earning_id"])
                    or source["collection_id"] == source["earning_id"]):
                return False
            if JOB in doc or enabled():
                try:
                    if doc.get(JOB) != initial_job(doc["occurred_at"]) or (JOB in doc and doc[JOB] is None):
                        return False
                except (KeyError, ValueError, TypeError, OverflowError):
                    return False
            if method is None:
                if source["review_id"] is not None:
                    return False
            elif (not valid_id(source["review_id"])
                    or source["review_id"] in {source["collection_id"], source["earning_id"]}):
                return False
        return doc.get("event_type") in {"store_delivery_out_for_delivery", "store_delivery_delivered", "store_delivery_status_evidence"}
    if name == "store_delivery_payment_reviews":
        return doc.get("status") == "pending" and doc.get("payment_method") in {"bank_transfer", "card_terminal"}
    if (doc.get("accounting_status") != "operational_only" or doc.get("ledger_txn_group_id") is not None
            or doc.get("accounting_operation_id") is not None):
        return False
    if name == "store_delivery_collections":
        return doc.get("payment_method") in {None, "bank_transfer", "card_terminal"} and doc.get("cod_custody_amount") == 0
    return doc.get("status") == "due"


_READS = frozenset({"find", "find_one", "count_documents", "distinct", "aggregate"})
_WRITES = frozenset({"insert_one", "insert_many", "update_one", "update_many",
                     "replace_one", "delete_one", "delete_many", "find_one_and_update"})
_CATALOG = frozenset({
    "id", "user_id", "product_id", "auto_catalog_key", "parent_product_id",
    "sku", "sku_normalized", "barcode", "name", "base_name", "name_lower",
    "variant_key", "variant_label", "variant_attributes", "product_type",
    "category_ids", "category_paths", "image_url", "image_urls", "needs_cost",
    "is_active", "imported", "first_seen_order_number", "last_seen_order_number",
    "last_seen_source", "first_seen_at", "last_seen_at", "seen_order_numbers",
    "created_at", "updated_at",
})
_BILLING_METADATA = frozenset({"billing_eligible_at", "effective_settlement_date", "settlement_source"})
_RECEIPT_FIELDS = frozenset({
    "id", "user_id", "idempotency_key", "payload_fingerprint", "status",
    "source_type", "source_id", "source_line_id", "stock_preparation_order_id",
    "stock_preparation_reference", "supplier_id", "supplier_name",
    "mezan_product_id", "salla_product_id", "salla_variant_id", "variant_name",
    "product_name", "sku", "quantity", "preparation_state", "specifications",
    "configuration_key", "warehouse_id", "location_id", "location_code",
    "retention_mode", "received_by", "created_at", "updated_at", "posted_at",
    "failure_code", "component_provenance",
})
_NEW_STOCK_FIELDS = frozenset({
    "item_type", "component_provenance", "receipt_id", "product_id", "mezan_product_id",
    "salla_variant_id", "variant_name", "product_name", "sku", "quantity",
    "preparation_state", "specifications", "configuration_key", "lot_id", "source_type",
    "source_id", "source_line_id", "supplier_id", "retention_mode", "placed_at", "placed_by",
})


def _reject(state, code="operational_financial_write_forbidden"):
    state["failed"] = True
    raise HTTPException(409, detail={"code": code})


def _inventory_exchange_link_document(doc, owner):
    """One immutable relationship, with no financial/stock mutation capability."""
    fields = {"_id", "id", "user_id", "schema_version", "case_id", "case_revision",
        "original_order_id", "original_order_number", "replacement_order_id", "replacement_order_number",
        "source_revision", "source_updated_at", "lines", "return_case_id", "request_id", "request_hash",
        "linked_by", "linked_at", "effect"}
    if (not isinstance(doc, dict) or set(doc) != fields or doc.get("user_id") != owner
            or doc.get("linked_by") != owner or type(doc.get("schema_version")) is not int
            or doc["schema_version"] != 1 or doc.get("effect") != "metadata_only"
            or type(doc.get("source_revision")) is not int or doc["source_revision"] < 1):
        return False
    def identifier(value):
        return isinstance(value, str) and value == value.strip() and 0 < len(value) <= 256 and not re.search(r"[\x00-\x1f\x7f]", value)
    if (any(not isinstance(doc.get(k), str) or not re.fullmatch(r"[0-9a-f]{64}", doc[k])
            for k in ("_id", "id", "case_revision", "request_hash")) or doc["_id"] != doc["id"]
            or not isinstance(doc.get("request_id"), str) or not re.fullmatch(
                r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", doc["request_id"])
            or any(not identifier(doc.get(k)) for k in ("case_id", "original_order_id", "original_order_number",
                "replacement_order_id", "replacement_order_number"))
            or doc["original_order_number"] == doc["replacement_order_number"]
            or doc["return_case_id"] is not None and not identifier(doc["return_case_id"])):
        return False
    for key in ("linked_at", "source_updated_at"):
        if key == "source_updated_at" and doc[key] is None:
            continue
        try:
            stamp = doc[key] if isinstance(doc[key], datetime) else datetime.fromisoformat(doc[key].replace("Z", "+00:00"))
            if stamp.tzinfo is None or stamp.utcoffset() is None:
                return False
        except (AttributeError, TypeError, ValueError):
            return False
    if not isinstance(doc["lines"], list) or not 1 <= len(doc["lines"]) <= 100:
        return False
    for line in doc["lines"]:
        if (not isinstance(line, dict) or set(line) != {"original_item_id", "source_line_id", "order_item_id",
                "quantity", "product_id", "variant_id"}
                or any(not identifier(line[k]) for k in ("original_item_id", "source_line_id", "order_item_id", "product_id"))
                or line["variant_id"] is not None and not identifier(line["variant_id"])
                or type(line["quantity"]) is not int or not 1 <= line["quantity"] <= 100000):
            return False
    return True


def reject_financial_entry():
    """Financial helpers cannot escalate a restricted transaction capability."""
    state = _ACTIVE.get()
    if state is not None:
        _reject(state)


def _read_pipeline(value):
    if isinstance(value, dict):
        return not ({"$out", "$merge"} & value.keys()) and all(_read_pipeline(v) for v in value.values())
    return not isinstance(value, list) or all(_read_pipeline(v) for v in value)


class _Cursor:
    __slots__ = ("__cursor",)

    def __init__(self, cursor):
        self.__cursor = cursor

    async def to_list(self, *args, **kwargs):
        return await self.__cursor.to_list(*args, **kwargs)

    def sort(self, *args, **kwargs):
        self.__cursor = self.__cursor.sort(*args, **kwargs)
        return self

    def limit(self, *args, **kwargs):
        self.__cursor = self.__cursor.limit(*args, **kwargs)
        return self

    def skip(self, *args, **kwargs):
        self.__cursor = self.__cursor.skip(*args, **kwargs)
        return self

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.__cursor.__anext__()


class _Collection:
    __slots__ = ("__collection", "__session", "__state", "__owner")

    def __init__(self, collection, session, state, owner):
        self.__collection, self.__session = collection, session
        self.__state, self.__owner = state, owner

    def __getattr__(self, method):
        if method in _READS:
            def read(*args, **kwargs):
                if "session" in kwargs or (method == "aggregate" and not _read_pipeline(args[0])):
                    _reject(self.__state)
                if args and isinstance(args[0], dict):
                    query = args[0]
                    if self.__state["profile"] in {"fulfillment", "preparation_assignment"} and self.__collection.name == "mezan_mobile_app_access_v1":
                        # Source refresh reauthorizes the employee inside this
                        # transaction. Here user_id identifies the employee;
                        # owner_user_id, not user_id, is the tenant boundary.
                        if (method != "find_one" or set(query) != {"owner_user_id", "user_id"}
                                or query.get("owner_user_id") != self.__owner
                                or not isinstance(query.get("user_id"), str)
                                or not query["user_id"].strip()):
                            _reject(self.__state, "operational_owner_scope_conflict")
                    elif self.__state["profile"] in {"physical_receipt", "fulfillment"} and self.__collection.name == "mezan_role_assignments_v2":
                        # Employee id is the subject, never the merchant. Only the two exact
                        # find_role_assignment selectors are admitted, read-only.
                        subject = query.get("user_id")
                        if (method != "find_one" or not isinstance(subject, str) or not subject.strip()
                                or query not in ({"owner_user_id": self.__owner, "user_id": subject},
                                                 {"owner_user_id": None, "created_by": self.__owner, "user_id": subject})):
                            _reject(self.__state, "operational_owner_scope_conflict")
                    elif self.__state["profile"] in {"employee_setup", "employee_lifecycle"} and self.__collection.name in {
                            "mezan_role_assignments_v2", "mezan_mobile_app_access_v1"}:
                        # Here user_id is the employee's login, not the tenant.
                        # Existing management response reads use explicit owner
                        # scope (or the bounded legacy created_by fallback).
                        if (query.get("owner_user_id") != self.__owner and not (
                                self.__collection.name == "mezan_role_assignments_v2"
                                and query.get("owner_user_id") is None
                                and query.get("created_by") == self.__owner)):
                            _reject(self.__state, "operational_owner_scope_conflict")
                    elif "user_id" in query and query["user_id"] != self.__owner:
                        _reject(self.__state, "operational_owner_scope_conflict")
                result = getattr(self.__collection, method)(*args, session=self.__session, **kwargs)
                return _Cursor(result) if method in {"find", "aggregate"} else result
            return read
        if method not in _WRITES:
            _reject(self.__state)

        async def write(*args, **kwargs):
            if "session" in kwargs or not args:
                _reject(self.__state)
            name = self.__collection.name
            if name not in _PROFILES[self.__state["profile"]]:
                _reject(self.__state)
            if self.__state["profile"] == "inventory_exchange_link":
                if (method != "insert_one" or kwargs or len(args) != 1
                        or not _inventory_exchange_link_document(args[0], self.__owner)):
                    _reject(self.__state)
                return await self.__collection.insert_one(args[0], session=self.__session)
            if self.__state["profile"] == "customer_return_restock":
                from customer_return_restock import authorized
                expected = "insert_one" if name == "warehouse_location_events" else "update_one"
                if (method != expected or kwargs or args[0].get("user_id") != self.__owner
                        or not authorized(self.__state["db"], name, method, args)):
                    _reject(self.__state)
                return await getattr(self.__collection, method)(*args, session=self.__session)
            if name == _STOCK_PDFS:
                # Only the immutable document bound to the workflow in this
                # transaction. Keep PDFs out of the general _OWNED write set.
                if method != "insert_one" or len(args) != 1 or kwargs:
                    _reject(self.__state)
                doc = args[0]
                if (not isinstance(doc, dict)
                        or set(doc) != {"_id", "user_id", "order_number", "stock_route", "file_number", "pdf"}
                        or doc["user_id"] != self.__owner
                        or doc["stock_route"] not in ("full", "mixed")
                        or not all(isinstance(doc[k], str) and doc[k].strip()
                                   for k in ("_id", "order_number", "file_number"))
                        or not re.fullmatch(r"[0-9a-f]{32}", doc["_id"])
                        or not isinstance(doc["pdf"], bytes) or not doc["pdf"].startswith(b"%PDF-")
                        or len(doc["pdf"]) > 15_000_000):
                    _reject(self.__state)
                linked = await self.__state["db"].order_review_workflows.find_one({
                    "user_id": self.__owner, "order_number": doc["order_number"],
                    "stock_route": doc["stock_route"], "stock_file.batch_id": doc["_id"],
                    "stock_file.file_number": doc["file_number"],
                }, {"_id": 1})
                if not linked:
                    _reject(self.__state)
            if self.__state["profile"] == "warehouse_lifecycle":
                expected = "insert_one" if name == "warehouse_location_events" else "update_one"
                if method != expected or kwargs or len(args) != (1 if expected == "insert_one" else 2):
                    _reject(self.__state)
            if self.__state["profile"] == "bundle_supplier_adoption":
                if method not in {"insert_one", "update_one"} or kwargs or len(args) != (1 if method == "insert_one" else 2):
                    _reject(self.__state)
                if name == "users":
                    # Account documents use id/created_by, not tenant user_id.
                    # This capability only fences existing active identities.
                    from bundle_supplier_adoption import validate_adoption_update
                    if method != "update_one" or not await validate_adoption_update(
                            self.__state["db"], self.__owner, name, args[0], args[1]):
                        _reject(self.__state)
                    return await self.__collection.update_one(*args, session=self.__session)
            if self.__state["profile"] == "preparation_assignment" and name in {"users", "mezan_mobile_app_access_v1"}:
                return await self._preparation_access_fence(name, method, args, kwargs)
            if self.__state["profile"] == "preparation_assignment" and name == "mezan_component_consumption_units_v1":
                from bundle_supplier_pieces import validate_supplier_materialization_update
                if (method != "update_one" or len(args) != 2 or kwargs
                        or not isinstance(args[0], dict) or args[0].get("user_id") != self.__owner
                        or not validate_supplier_materialization_update(args[0], args[1])):
                    _reject(self.__state)
                return await self.__collection.update_one(*args, session=self.__session)
            if self.__state["profile"] == "preparation_assignment" and name in {"unified_orders", "order_review_workflows"}:
                # Revalidation must conflict with a source/review change which
                # races the snapshot. It cannot advance an order or edit money.
                query = args[0] if args and isinstance(args[0], dict) else {}
                if (method != "update_one" or len(args) != 2 or kwargs
                        or set(query) != {"user_id", "order_number"} or query.get("user_id") != self.__owner
                        or not isinstance(query.get("order_number"), str) or not query["order_number"]
                        or args[1] != {"$inc": {"preparation_assignment_fence": 1}}):
                    _reject(self.__state)
                return await self.__collection.update_one(*args, session=self.__session)
            if name == "order_review_auth_sessions_v2":
                binding = self.__state.get("review_session")
                expected = ({"_id": binding["origin_session_ref"], "user_id": self.__owner,
                             "actor_id": binding["actor_id"], "epoch": binding["origin_session_epoch"],
                             "state": "active"} if binding else None)
                # No authority creation, revoke, expiry, actor/owner mutation,
                # arbitrary row choice or upsert through this capability.
                query = args[0] if args and isinstance(args[0], dict) else {}
                expires = query.get("expires_at", {})
                cutoff = expires.get("$gt") if isinstance(expires, dict) else None
                if (method != "update_one" or len(args) != 2 or kwargs or not expected
                        or {k: v for k, v in query.items() if k != "expires_at"} != expected
                        or not isinstance(expires, dict) or set(expires) != {"$gt"} or not isinstance(cutoff, datetime)
                        or cutoff.tzinfo is None or args[1] != {"$inc": {"fence": 1}}):
                    _reject(self.__state, "operational_review_session_scope_conflict")
                # A caller cannot backdate this fence to reuse an expired row.
                args = ({**query, "expires_at": {"$gt": max(cutoff, datetime.now(timezone.utc))}}, args[1])
            if self.__state["profile"] == "salla_status_snapshot" and (method != "update_one" or len(args) != 2):
                _reject(self.__state)
            if self.__state["profile"] == "driver_cash_reconciliation" and method != "insert_one":
                _reject(self.__state)
            if self.__state["profile"] == "driver_late_delivery_evidence" and method != "insert_one":
                _reject(self.__state)
            if self.__state["profile"] == "driver_cash_delivery":
                allowed = {"insert_one"} if name in _DRIVER_CASH_INSERTS else {"update_one", "find_one_and_update"}
                if method not in allowed:
                    _reject(self.__state)
            if self.__state["profile"] == "driver_noncash_delivery":
                allowed = {"insert_one"} if name in _DRIVER_NONCASH_INSERTS else {"update_one", "find_one_and_update"}
                if method not in allowed:
                    _reject(self.__state)
            if self.__state["profile"] == "driver_cash_attempt":
                if method != ('insert_one' if name == 'store_delivery_events' else 'update_one'):
                    _reject(self.__state)
            if self.__state["profile"] in {"employee_setup", "employee_lifecycle"}:
                if method not in {"insert_one", "update_one"} or (
                        name == "mezan_employee_events_v2" and method != "insert_one"):
                    _reject(self.__state)
            if name == "tamara_attribution_log" and method != "insert_one":
                _reject(self.__state)
            if self.__state["profile"] in {"opening_inventory", "standalone_inventory"} and (method != "update_one" if name == "warehouse_locations" else method != "insert_one"):
                _reject(self.__state)
            if self.__state["profile"] == "purchase_receiving" and (method != "update_one" if name in {"warehouse_locations", "operational_balance_states_v1"} else method != "insert_one"):
                _reject(self.__state)
            if self.__state["profile"] == "physical_receipt" and method not in {"insert_one", "update_one"}:
                _reject(self.__state)
            args = list(deepcopy(args))
            if self.__state["profile"] == "purchase_receiving" and name == "operational_balance_states_v1":
                # Receiving may fence an existing operational snapshot, but it
                # has no capability to edit its invoices, debt, cash or audit.
                if (method != "update_one" or len(args) != 2 or kwargs
                        or not isinstance(args[0], dict)
                        or set(args[0]) != {"_id", "owner_id", "revision"}
                        or args[0]["_id"] != self.__owner or args[0]["owner_id"] != self.__owner
                        or type(args[0]["revision"]) is not int or args[0]["revision"] < 1
                        or args[1] != {"$inc": {"revision": 1}}):
                    _reject(self.__state)
                return await self.__collection.update_one(*args, session=self.__session)
            if self.__state["profile"] == "employee_lifecycle" and name == "operational_balance_states_v1":
                if (method != "update_one" or len(args) != 2 or kwargs
                        or not isinstance(args[0], dict)
                        or set(args[0]) != {"_id", "owner_id", "revision"}
                        or args[0]["_id"] != self.__owner or args[0]["owner_id"] != self.__owner
                        or type(args[0]["revision"]) is not int or args[0]["revision"] < 0
                        or args[1] != {"$inc": {"revision": 1, "salary_contract_revision": 1}}):
                    _reject(self.__state)
                return await self.__collection.update_one(*args, session=self.__session)
            if self.__state["profile"] == "employee_lifecycle" and name in {"users", "mezan_role_assignments_v2"}:
                return await self._employee_access(name, method, args, kwargs)
            if method.startswith("insert"):
                documents = [args[0]] if method == "insert_one" else args[0]
                if not isinstance(documents, list) or not documents:
                    _reject(self.__state)
                for doc in documents:
                    if not isinstance(doc, dict) or doc.get("user_id") != self.__owner:
                        _reject(self.__state, "operational_owner_scope_conflict")
                    self._document(name, doc)
            else:
                query = args[0]
                if not isinstance(query, dict) or ("user_id" in query and query["user_id"] != self.__owner):
                    _reject(self.__state, "operational_owner_scope_conflict")
                # Immutable per-owner identities remain valid when an existing
                # caller addresses a plan/claim by _id only.
                args[0] = {**query, "user_id": self.__owner}
                if name == "mezan_inventory_receipts_v2":
                    args[0]["source_type"] = "operational_physical_receipt" if self.__state["profile"] == "physical_receipt" else "stock_preparation_order"
                if name == "payment_transactions":
                    if query.get("provider", "tamara") != "tamara":
                        _reject(self.__state)
                    args[0]["provider"] = "tamara"
                if method == "replace_one":
                    if name not in _OWNED or args[1].get("user_id") != self.__owner:
                        _reject(self.__state)
                elif method in {"update_one", "update_many", "find_one_and_update"}:
                    await self._update(name, args[0], args[1], kwargs)
                elif name not in _OWNED:
                    _reject(self.__state)
            return await getattr(self.__collection, method)(*args, session=self.__session, **kwargs)
        return write

    async def _preparation_access_fence(self, name, method, args, kwargs):
        """Conflict with concurrent account/grant revocation without changing it."""
        if (method != "update_one" or len(args) != 2 or kwargs
                or not isinstance(args[0], dict)
                or args[1] != {"$inc": {"preparation_assignment_fence": 1}}):
            _reject(self.__state)
        query = args[0]
        if name == "users":
            subject = query.get("id")
            if set(query) != {"id"} or not isinstance(subject, str) or not subject:
                _reject(self.__state, "operational_owner_scope_conflict")
            row = await self.__collection.find_one(query, session=self.__session)
            if (not row or row.get("disabled") is True or row.get("is_active") is False
                    or row.get("deleted_at")):
                _reject(self.__state, "preparation_assignment_account_unavailable")
            linked = (subject == self.__owner and (row.get("role") == "owner" or row.get("is_owner") is True))
            if subject != self.__owner:
                linked = row.get("created_by") == self.__owner
                if not row.get("created_by"):
                    linked = bool(await self.__state["db"]["mezan_employees_v2"].find_one(
                        {"user_id": self.__owner, "account_user_id": subject}, {"_id": 0, "id": 1}))
            if not linked:
                _reject(self.__state, "operational_owner_scope_conflict")
            self.__state.setdefault("preparation_fenced_accounts", set()).add(subject)
        else:
            subject = query.get("user_id")
            if (query != {"owner_user_id": self.__owner, "user_id": subject}
                    or subject not in self.__state.get("preparation_fenced_accounts", set())):
                _reject(self.__state, "operational_owner_scope_conflict")
        return await self.__collection.update_one(query, args[1], session=self.__session)

    async def _employee_access(self, name, method, args, kwargs):
        """Suspend/restore an existing login; never grant a role or password."""
        if (method != "update_one" or len(args) != 2 or set(kwargs) - {"upsert"}
                or kwargs.get("upsert") or not isinstance(args[0], dict)
                or not isinstance(args[1], dict) or set(args[1]) != {"$set"}
                or not isinstance(args[1]["$set"], dict)):
            _reject(self.__state)
        query, values = args[0], args[1]["$set"]
        owner = self.__owner
        if name == "users":
            subject = query.get("id")
            if (not isinstance(subject, str) or not subject or subject == owner
                    or query != {"id": subject, "created_by": owner, "role": {"$ne": "owner"}}):
                _reject(self.__state, "operational_owner_scope_conflict")
            active = values.get("is_active")
            if (type(active) is not bool or set(values) != {
                    "disabled", "is_active", "employee_access_state", "employee_access_reason",
                    "employee_access_updated_at", "employee_access_updated_by"}
                    or type(values.get("disabled")) is not bool or values["disabled"] != (not active)
                    or values["employee_access_state"] != ("active" if active else "disabled")
                    or values["employee_access_updated_by"] != owner
                    or not isinstance(values["employee_access_reason"], str)
                    or not isinstance(values["employee_access_updated_at"], str)):
                _reject(self.__state)
            result = await self.__collection.update_one(query, args[1], session=self.__session)
            if result.matched_count:
                self.__state.setdefault("employee_access", {})[subject] = active
            return result
        subject = query.get("user_id")
        if (not isinstance(subject, str) or not subject or subject == owner
                or query not in ({"owner_user_id": owner, "user_id": subject},
                                 {"owner_user_id": None, "created_by": owner, "user_id": subject})
                or subject not in self.__state.get("employee_access", {})):
            _reject(self.__state, "operational_owner_scope_conflict")
        if not set(values) <= {"owner_user_id", "user_id", "enabled", "effective_permissions",
                               "suspended_by_employee_v2", "enabled_before_employee_suspension",
                               "updated_at", "updated_by"}:
            _reject(self.__state)
        before = await self.__collection.find_one(query, session=self.__session)
        if before is None:
            # Preserve write_role_assignment's canonical retry after legacy promotion.
            return await self.__collection.update_one(query, {"$set": {}}, session=self.__session)
        active = self.__state["employee_access"][subject]
        from ai_store_access_contract import effective_permissions
        enabled = (bool(before.get("enabled_before_employee_suspension", False))
                   if before.get("suspended_by_employee_v2") else bool(before.get("enabled", False)))
        expected = {"owner_user_id": owner, "user_id": subject, "enabled": enabled if active else False,
                    "effective_permissions": effective_permissions({**before, "enabled": enabled}) if active else [],
                    "suspended_by_employee_v2": not active, "updated_by": owner,
                    "updated_at": values.get("updated_at")}
        if not active:
            expected["enabled_before_employee_suspension"] = enabled
        if values != expected or not isinstance(values.get("updated_at"), str):
            _reject(self.__state)
        return await self.__collection.update_one(query, args[1], session=self.__session)

    def _document(self, name, doc):
        if name == "warehouse_location_events" and doc.get("event_type") == "customer_return_restock":
            _reject(self.__state)
        if self.__state["profile"] == "warehouse_lifecycle":
            from warehouse_cabinet_lifecycle import validate_insert
            if not validate_insert(name, doc):
                _reject(self.__state)
            return
        if self.__state["profile"] == "bundle_supplier_adoption":
            from bundle_supplier_adoption import validate_adoption_insert
            if not validate_adoption_insert(name, doc):
                _reject(self.__state)
            return
        if self.__state["profile"] == "purchase_receiving":
            from operational_inventory_purchase_receipts import validate_insert
            if not validate_insert(name, doc):
                _reject(self.__state)
            return
        if self.__state["profile"] == "standalone_inventory":
            from standalone_inventory_entry import validate_insert
            if not validate_insert(name, doc):
                _reject(self.__state)
            return
        if self.__state["profile"] == "opening_inventory":
            from operational_opening_inventory import validate_insert
            if not validate_insert(name, doc):
                _reject(self.__state)
            return
        if self.__state["profile"] == "physical_receipt":
            from operational_physical_receipts import validate_insert
            if not validate_insert(name, doc):
                _reject(self.__state)
            return
        if self.__state["profile"] == "driver_late_delivery_evidence":
            if name == "store_delivery_late_evidence_events_v1":
                from store_delivery_late_evidence import verify_event
                verify_event(doc, self.__owner)
            elif (not set(doc) <= {"token", "user_id", "driver_id", "assignment_id", "evidence_kind",
                    "origin", "filename", "content_type", "size", "sha256", "content", "status",
                    "created_at", "created_by_account_user_id"}
                    or doc.get("origin") != "late_attachment" or doc.get("evidence_kind") != "delivery_proof"
                    or doc.get("status") != "uploaded"):
                _reject(self.__state)
        if self.__state["profile"] == "driver_cash_delivery":
            from store_delivery_cash_attempt_contract import valid_completion_insert
            if name == 'store_delivery_events' and doc.get('event_type') == 'store_delivery_status_evidence':
                if not valid_completion_insert(name, doc, self.__owner):
                    _reject(self.__state)
                return
            if not set(doc) <= _DRIVER_CASH_INSERTS[name]:
                _reject(self.__state)
            if name == "store_delivery_events":
                from store_delivery_cash_post_inbox import JOB, initial_job
                if (doc.get("event_type") != "store_delivery_delivered"
                        or doc.get(JOB) != initial_job(doc.get("occurred_at"))
                        or (JOB in doc and (doc.get("payment_method") != "cash"
                            or doc.get(JOB) is None))):
                    _reject(self.__state)
            elif (doc.get("accounting_status") != "operational_only" or doc.get("ledger_txn_group_id") is not None
                    or doc.get("accounting_operation_id") is not None):
                _reject(self.__state)
            if name == "store_delivery_collections":
                from store_delivery_cash_evidence import validate_evidence
                if not validate_evidence(doc, self.__owner, doc.get("driver_id")):
                    _reject(self.__state)
        if self.__state["profile"] == "driver_cash_attempt":
            from store_delivery_cash_attempt_contract import valid_insert
            if not valid_insert(name, doc, self.__owner):
                _reject(self.__state)
        if self.__state["profile"] == "driver_noncash_delivery" and not _valid_noncash_insert(name, doc):
            _reject(self.__state)
        if self.__state["profile"] == "driver_cash_reconciliation":
            if not set(doc) <= {"_id", "id", "user_id", "driver_id", "request_id", "request_hash", "source",
                    "allocations", "reason", "recorded_by", "recorded_at", "financial_effect", "seal"}:
                _reject(self.__state)
            from store_delivery_cash_evidence import validate_link
            validate_link(doc, self.__owner, doc.get("driver_id"))
        if name == "tamara_attribution_log" and not set(doc) <= {
            "user_id", "txn_id", "provider_id", "order_reference_id", "old_source", "new_source", "old_effective", "new_effective", "at",
        }:
            _reject(self.__state)
        if name == "products":
            values = {k: v for k, v in doc.items() if k not in {"cost_current", "cost_avg", "cost_history"}}
            if (not set(values) <= _CATALOG or doc.get("cost_current") is not None
                    or doc.get("cost_avg") is not None or doc.get("cost_history", []) != []):
                _reject(self.__state)
        elif name == "mezan_inventory_receipts_v2":
            if doc.get("source_type") != "stock_preparation_order" or not set(doc) <= _RECEIPT_FIELDS:
                _reject(self.__state)
        elif name in {"warehouse_locations", "payment_transactions"}:
            _reject(self.__state)

    async def _update(self, name, query, update, kwargs):
        if self.__state["profile"] == "warehouse_lifecycle":
            from warehouse_cabinet_lifecycle import validate_update
            if kwargs or not await validate_update(self.__state["db"], self.__owner, name, query, update):
                _reject(self.__state)
            return
        if self.__state["profile"] == "salla_status_snapshot":
            from salla_integration.status_snapshot_completion import validate_update
            if not await validate_update(self.__state["db"], self.__owner, name, query, update, kwargs):
                _reject(self.__state)
            return
        if self.__state["profile"] == "bundle_supplier_adoption":
            from bundle_supplier_adoption import validate_adoption_update
            if kwargs or not await validate_adoption_update(self.__state["db"], self.__owner, name, query, update):
                _reject(self.__state)
            return
        if self.__state["profile"] == "purchase_receiving":
            from operational_inventory_purchase_receipts import validate_update
            if kwargs.get("upsert") or not await validate_update(self.__state["db"], self.__owner, name, query, update):
                _reject(self.__state)
            return
        if self.__state["profile"] == "standalone_inventory":
            from standalone_inventory_entry import validate_update
            if kwargs.get("upsert") or not await validate_update(self.__state["db"], self.__owner, name, query, update):
                _reject(self.__state)
            return
        if self.__state["profile"] == "opening_inventory":
            from operational_opening_inventory import validate_update
            if kwargs.get("upsert") or not await validate_update(self.__state["db"], self.__owner, name, query, update):
                _reject(self.__state)
            return
        if self.__state["profile"] == "physical_receipt":
            from operational_physical_receipts import validate_update
            if kwargs.get("upsert") or not await validate_update(self.__state["db"], self.__owner, name, query, update):
                _reject(self.__state)
            return
        if (not isinstance(update, dict) or not update or
                not set(update) <= {"$set", "$unset", "$inc", "$push", "$pull", "$addToSet", "$setOnInsert"}):
            _reject(self.__state)
        fields = {field for values in update.values() for field in values}
        if any((field == "user_id" and (op not in {"$set", "$setOnInsert"} or value != self.__owner))
               or field.startswith("user_id.")
               for op, values in update.items() for field, value in values.items()):
            _reject(self.__state, "operational_owner_scope_conflict")
        if self.__state["profile"] == "driver_cash_delivery":
            from store_delivery_cash_attempt_contract import completion_fields
            extra_sets, extra_unsets = completion_fields(name, query, update)
            if (kwargs.get("upsert") or not set(update) <= {"$set", "$unset"}
                    or not set(update.get("$set", {})) <= _DRIVER_CASH_SETS.get(name, frozenset()) | extra_sets
                    or not set(update.get("$unset", {})) <= _DRIVER_CASH_UNSETS.get(name, frozenset()) | extra_unsets):
                _reject(self.__state)
            values = update.get("$set", {})
            if name == "store_delivery_assignments" and (
                    query.get("status") != "out_for_delivery" or values.get("status") != "delivered"
                    or values.get("accounting_status") != "operational_only"
                    or values.get("ledger_txn_group_id") is not None or values.get("accounting_operation_id") is not None):
                _reject(self.__state)
            if name == "store_delivery_delivery_proofs" and (
                    query.get("status") != "uploaded" or values.get("status") != "bound"):
                _reject(self.__state)
        if self.__state["profile"] == "driver_cash_attempt":
            from store_delivery_cash_attempt_contract import valid_update
            if not valid_update(name, query, update, self.__owner, kwargs):
                _reject(self.__state)
        if self.__state["profile"] == "driver_noncash_delivery":
            if (kwargs.get("upsert") or not set(update) <= {"$set", "$unset"}
                    or not set(update.get("$set", {})) <= _DRIVER_NONCASH_SETS[name]
                    or not set(update.get("$unset", {})) <= _DRIVER_NONCASH_UNSETS[name]):
                _reject(self.__state)
            values = update.get("$set", {})
            if name == "store_delivery_assignments":
                if query.get("status") not in {"assigned", "out_for_delivery"} or query.get("active") is not True or not query.get("driver_id"):
                    _reject(self.__state)
                if "noncash_delivery_attempt" in values:
                    attempt = values["noncash_delivery_attempt"]
                    pickup = (query.get("status") == "assigned" and values.get("status") == "out_for_delivery"
                              and query.get("noncash_delivery_attempt.token"))
                    if ((not pickup and (set(values) != {"noncash_delivery_attempt"} or update.get("$unset")))
                            or (pickup and set(values) != {"status", "out_for_delivery_at", "updated_at",
                                "salla_status_slug", "salla_status_updated_at", "noncash_delivery_attempt"})
                            or not isinstance(attempt, dict)
                            or not set(attempt) <= {"token", "fingerprint", "state", "phase", "provider_status",
                                "started_at", "lease_until", "collection", "earning", "confirmed_at",
                                "request_payload", "workflow_binding"}
                            or attempt.get("phase", "delivery") not in {"pickup", "delivery"}
                            or (attempt.get("provider_status") is not None and attempt["provider_status"] not in {"delivering", "delivered"})
                            or attempt.get("state") not in {"dispatching", "reconciling", "uncertain", "confirmed"}
                            or not re.fullmatch(r"[a-f0-9]{32}", str(attempt.get("token", "")))
                            or not re.fullmatch(r"[a-f0-9]{64}", str(attempt.get("fingerprint", "")))):
                        _reject(self.__state)
                    for field, collection in (("collection", "store_delivery_collections"), ("earning", "store_delivery_driver_earnings")):
                        row = attempt.get(field)
                        if (not _valid_noncash_insert(collection, row) or row.get("user_id") != self.__owner
                                or row.get("assignment_id") != query.get("id") or row.get("driver_id") != query.get("driver_id")):
                            _reject(self.__state)
                    from store_delivery_noncash_retry import _saved_request
                    if "request_payload" in attempt and _saved_request(attempt) is None:
                        _reject(self.__state)
                    binding = attempt.get("workflow_binding", {"present": False})
                    if (not isinstance(binding, dict) or type(binding.get("present")) is not bool
                            or set(binding) - {"present", "row_id", "row_id_type", "order_number", "assignment_id", "driver_profile_id"}
                            or (binding["present"] and binding.get("assignment_id") != query.get("id"))):
                        _reject(self.__state)
                elif (query.get("status") != "out_for_delivery" or values.get("status") != "delivered" or values.get("accounting_status") != "operational_only"
                        or values.get("ledger_txn_group_id") is not None or values.get("accounting_operation_id") is not None):
                    _reject(self.__state)
            if name in {"store_delivery_delivery_proofs", "store_delivery_receipts", "store_delivery_customer_conversation_evidence"}:
                if query.get("status") != "uploaded" or values.get("status") != "bound":
                    _reject(self.__state)
        if name == "payment_transactions":
            # Existing Tamara order-status attribution is metadata only. Never
            # authorize amounts, balances, inserts, or provider/accounting work.
            if set(update) != {"$set"} or not fields <= _BILLING_METADATA or kwargs.get("upsert"):
                _reject(self.__state)
        elif name == "products":
            if not fields <= _CATALOG or not set(update) <= {"$set", "$addToSet"}:
                _reject(self.__state)
        elif name == "mezan_inventory_receipts_v2":
            if (not fields <= _RECEIPT_FIELDS or not set(update) <= {"$set", "$unset"}
                    or kwargs.get("upsert") or update.get("$set", {}).get("source_type", "stock_preparation_order") != "stock_preparation_order"):
                _reject(self.__state)
        elif name == "warehouse_locations":
            if kwargs.get("upsert") or not set(update) <= {"$set", "$inc", "$push"}:
                _reject(self.__state)
            for op, values in update.items():
                for field, value in values.items():
                    if op == "$inc" and (field == "occupancy.total_quantity" or re.fullmatch(r"occupancy\.items\.(?:\d+|\$\[stock\])\.quantity", field)):
                        if not isinstance(value, (int, float)) or isinstance(value, bool) or value > 0:
                            # Positive placement updates its item and quantity
                            # together through the audited receipt primitive.
                            if not (field == "occupancy.total_quantity" and update.get("$push", {}).get("occupancy.items", {}).get("quantity") == value):
                                _reject(self.__state)
                    elif op == "$set" and field in {"updated_at", "state", "last_verified_scan", "last_scan_verified_at", "occupancy.total_quantity"}:
                        if field == "occupancy.total_quantity" and value != 0:
                            _reject(self.__state)
                    elif op == "$set" and field == "occupancy":
                        before = await self.__collection.find_one(query, session=self.__session)
                        old = (before or {}).get("occupancy")
                        if old is None:
                            if value != {"items": [], "total_quantity": 0}:
                                _reject(self.__state)
                        else:
                            def without_quantities(occupancy):
                                data = deepcopy(occupancy)
                                data.pop("total_quantity", None)
                                for item in data.get("items", []):
                                    item.pop("quantity", None)
                                return data
                            if not isinstance(value, dict) or without_quantities(old) != without_quantities(value):
                                _reject(self.__state)
                            if any(new.get("quantity", 0) < 0 or new.get("quantity", 0) > previous.get("quantity", 0)
                                   for previous, new in zip(old.get("items", []), value.get("items", []))):
                                _reject(self.__state)
                    elif op == "$push" and field == "occupancy.items":
                        if (not isinstance(value, dict) or not set(value) <= _NEW_STOCK_FIELDS
                                or value.get("source_type") != "stock_preparation_order"):
                            _reject(self.__state)
                    else:
                        _reject(self.__state)


class OperationalDatabase:
    __slots__ = ("__database", "__session", "__state", "__owner")

    def __init__(self, db, session, state, owner):
        self.__database, self.__session, self.__state, self.__owner = db, session, state, owner

    def __getitem__(self, name):
        return _Collection(self.__database[name], self.__session, self.__state, self.__owner)

    def __getattr__(self, name):
        if name.startswith("_") or name in {"client", "command", "get_collection", "get_database"}:
            _reject(self.__state)
        return self[name]


async def employee_setup_atomic_owner(db, owner, callback):
    """Employee + salary contract + append-only audit, including during pause.

    Uses the financial owner's same serialization row and a real Mongo
    snapshot/majority transaction. The callback receives only the restricted
    employee_setup capability, never a raw DB/session or a financial bypass.
    Financial history may be read; financial/control/login writes are denied.
    Only the boundary itself increments mz2_atomic_owners.revision; it never
    changes writes_paused or grants financial activation to a missing owner.
    """
    return await operational_owner(db, owner, callback, profile="employee_setup")


async def employee_lifecycle_atomic_owner(db, owner, callback):
    """Atomically change employee history and suspend/restore existing access.

    Unlike setup this permits only the existing account access policy writes,
    with role restoration bounded to permissions already held before suspension.
    """
    return await operational_owner(db, owner, callback, profile="employee_lifecycle")


async def operational_owner(db, owner, callback, *, profile="fulfillment", review_session=None):
    """Execute audited local work, retaining owner serialization while paused."""
    from accounting_atomic import SessionDatabase
    from accounting_write_control import AccountingDatabase
    if isinstance(db, AccountingDatabase):
        db = db.current()
    active = _ACTIVE.get()
    if active is not None:
        if (active["owner"] != owner or db is not active["db"] or active["profile"] != profile
                or (review_session is not None and active.get("review_session") != review_session)):
            _reject(active, "operational_transaction_scope_conflict")
        return await callback(db)
    if not isinstance(owner, str) or not owner:
        raise HTTPException(409, detail={"code": "operational_owner_required"})
    from inventory_write_gate import ACTIVE as INVENTORY_ADMISSION
    admission = INVENTORY_ADMISSION.get()
    independent_profiles = {"standalone_inventory", "purchase_receiving"}
    if admission and len(admission) > 2 and admission[2] and profile not in independent_profiles:
        raise HTTPException(409, detail={"code": "standalone_inventory_profile_required"})
    if profile in {"opening_inventory", "customer_return_restock", *independent_profiles}:
        if (admission is None or admission[0] != owner
                or (bool(admission[2]) if len(admission) > 2 else False) != (profile in independent_profiles)):
            raise HTTPException(409, detail={"code": "opening_inventory_admission_required"})
    if profile not in _PROFILES:
        raise HTTPException(409, detail={"code": "operational_profile_invalid"})
    if review_session is not None:
        from review_session_fence import _REFERENCE
        if (profile != "fulfillment" or not isinstance(review_session, dict)
                or set(review_session) != {"actor_id", "origin_session_ref", "origin_session_epoch"}
                or not isinstance(review_session["actor_id"], str) or not review_session["actor_id"]
                or not isinstance(review_session["origin_session_ref"], str)
                or not _REFERENCE.fullmatch(review_session["origin_session_ref"])
                or type(review_session["origin_session_epoch"]) is not int
                or review_session["origin_session_epoch"] != 1):
            raise HTTPException(409, detail={"code": "operational_review_session_scope_conflict"})
        review_session = deepcopy(review_session)

    async def run(root, session):
        state = {"owner": owner, "failed": False, "profile": profile, "review_session": review_session}
        scoped = OperationalDatabase(root, session, state, owner)
        state["db"] = scoped
        token = _ACTIVE.set(state)
        try:
            result = await callback(scoped)
            if state["failed"]:
                _reject(state)
            return result
        finally:
            _ACTIVE.reset(token)

    if isinstance(db, SessionDatabase):
        if db._owner != owner:
            raise HTTPException(409, detail={"code": "operational_transaction_scope_conflict"})
        return await run(db._db, db._session)
    hello = await db.command("hello")
    if not hello.get("setName") or hello.get("logicalSessionTimeoutMinutes") is None:
        raise HTTPException(503, "accounting_requires_transactional_replica_set")
    async with await db.client.start_session() as session:
        async def commit(active_session):
            from inventory_write_gate import fence
            await fence(db, owner, active_session)
            # Only serialization metadata is initialized. Missing financial
            # controls remain missing and therefore financially fail closed.
            await db.mz2_atomic_owners.update_one(
                {"_id": owner}, {"$inc": {"revision": 1}}, upsert=True, session=active_session)
            return await run(db, active_session)
        return await retry_transaction_call(
            lambda: session.with_transaction(commit, read_concern=ReadConcern("snapshot"),
                write_concern=WriteConcern("majority", j=True), read_preference=ReadPreference.PRIMARY),
            clock=monotonic,
        )
