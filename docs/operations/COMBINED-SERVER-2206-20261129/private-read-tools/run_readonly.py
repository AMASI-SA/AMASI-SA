#!/usr/bin/env python3
"""Private, owner-scoped dashboard reconciliation; no application bootstrap.

Run from a real Emergent terminal. The Mongo URI is accepted ONLY by getpass.
The checkout must be clean and match --expected-source. No .env is loaded.
The database adapter permits only explicit, owner-scoped read capabilities;
all reads use one snapshot session, serialized because sessions are not safe
for concurrent operations. Neither this script nor its output belongs in Git.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import date, datetime, timezone
from decimal import Decimal
import getpass
import hashlib
import io
import json
import logging
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import types
import warnings

DATABASE = "salla-analytics-test_database"
STATE_COLLECTION = "operational_balance_states_v1"
READ_STAGES = frozenset({"$match", "$project", "$group", "$sort", "$limit", "$skip",
                         "$unwind", "$addFields", "$set", "$unset", "$count",
                         "$replaceRoot", "$replaceWith", "$facet", "$sortByCount"})
UNSAFE_OPERATORS = frozenset({"$out", "$merge", "$lookup", "$unionWith", "$graphLookup",
                              "$where", "$function", "$accumulator", "$currentOp",
                              "$changeStream", "$collStats", "$indexStats"})
MUTATORS = frozenset({"insert", "insert_one", "insert_many", "update", "update_one",
                     "update_many", "replace_one", "delete_one", "delete_many", "remove",
                     "save", "bulk_write", "find_one_and_update", "find_one_and_delete",
                     "find_one_and_replace", "find_and_modify", "create_index", "create_indexes",
                     "drop_index", "drop_indexes", "drop", "rename", "create_collection",
                     "drop_collection", "map_reduce", "inline_map_reduce", "watch"})
SAFE_COMMANDS = frozenset({"find", "aggregate", "count", "distinct", "getMore", "killCursors",
                            "ping", "endSessions", "hello", "isMaster", "ismaster"})
PROVIDER_SCOPES = frozenset({"google_ads", "tiktok_ads", "meta_ads", "snapchat_ads"})
SECRET_TEXT = re.compile(r"(?i)(?:mongodb(?:\+srv)?://|\bbearer\s+|\beyJ[\w-]+\."
                         r"[\w-]+\.|\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b)")
CONTACT_TEXT = re.compile(r"(?<!\d)(?:(?:\+|00)?966[ -]?)?0?5(?:[ -]?\d){8}(?!\d)")
PRIVATE_FIELD = re.compile(r"(?i)(?:^|_)(?:password|passwd|secret|token|tokens|credentials?|authorization|"
    r"cookie|cookies|api_key|private_key|encrypted|ciphertext|mongo_uri|mongo_url|database_uri|database_url|"
    r"phone|mobile|email|address|latitude|longitude|customer|recipient|buyer|contact|first_name|last_name|"
    r"full_name|employee_name|iban|card_number|account_number|cvv|national_id)(?:$|_)")


class ReadOnlyViolation(RuntimeError):
    pass


class ScopeViolation(ReadOnlyViolation):
    pass


class PrivateExportViolation(RuntimeError):
    pass


class EnvironmentLoadingBlocked(RuntimeError):
    pass


class SilentOutput(io.TextIOBase):
    def write(self, text):
        return len(text)

    def flush(self):
        return None


def json_value(value):
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise PrivateExportViolation()
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(k): json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_value(v) for v in value]
    # ObjectId and Decimal128 have safe financial/identity representations;
    # binary archives or arbitrary object reprs must never enter the export.
    if type(value).__module__.startswith("bson") and type(value).__name__ in {"ObjectId", "Decimal128"}:
        return str(value)
    raise PrivateExportViolation()


def scrub(value, *, field=""):
    """Retain exact financial structures in private output; remove contacts/secrets.

    Top-level source envelopes are selected separately in export_row. Financial
    inner maps/proof schemas must remain faithful, including unfamiliar policy
    fields: omission must never make an unknown tariff appear known.
    """
    if isinstance(value, dict):
        return {str(k): scrub(v, field=str(k)) for k, v in value.items()
                if not PRIVATE_FIELD.search(str(k)) and not SECRET_TEXT.search(str(k))}
    if isinstance(value, (list, tuple)):
        return [scrub(v, field=field) for v in value]
    if isinstance(value, str):
        if SECRET_TEXT.search(value):
            return "[redacted]"
        if CONTACT_TEXT.search(value) and not (
            field in {"id", "_id", "order_number", "reference", "reference_id", "account_id", "ad_account_id", "fingerprint", "hash", "sha256"}
            or field.endswith(("_id", "_ids", "_number", "_reference", "_references", "_amount", "_hash", "_fingerprint"))
            or field in {"amount", "value", "total", "gross", "net", "spend", "spend_native", "spend_sar"}):
            return "[redacted]"
        return value
    if isinstance(value, (bytes, bytearray)):
        return "[opaque data omitted]"
    return json_value(value)


ORDER_FIELDS = frozenset({
    "_id", "id", "user_id", "order_id", "salla_order_id", "order_number", "order_date", "order_date_raw", "order_date_inferred", "order_status", "order_status_slug",
    "payment_method", "actual_payment_method", "payment_fee_status", "payment_fee", "payment_fees",
    "payment_fee_amount", "payment_fee_vat", "actual_payment_fee", "actual_payment_fees",
    "actual_payment_fee_total", "actual_payment_fee_source", "actual_payment_fee_reference", "actual_payment_vat",
    "actual_gross_amount", "actual_net_amount", "actual_refund_amount", "actual_partial_refund_amount",
    "actual_canceled_amount", "actual_cancelled_amount", "actual_shipping_amount", "actual_order_amount",
    "last_settlement_file_id", "last_settlement_date", "last_settlement_reference", "captured_amount", "payment_verified",
    "settlement_source", "settlement_date", "settlement_reference", "last_settlement_applied_at",
    "pending_refund_amount", "payment_status_provider", "payment", "payment_actions", "accounting",
    "qoyod_paid_amount", "qoyod_payment_id", "qoyod_status", "salla_paid_sar_evidence", "bank_credit",
    "g47_salla_snapshot", "last_salla_direct_status_source_updated_at", "awaiting_payment_proof_shape_valid",
    "awaiting_payment_eligibility",
    "payment_status", "payment_collection_status", "paid_amount", "remaining_amount",
    "has_remaining_amount", "currency", "original_currency", "original_total_amount", "original_total",
    "total_amount", "total_amount_sar", "total", "amount", "exchange_rate", "exchange_rate_to_sar",
    "fx_rate", "fx_rate_to_sar", "currency_conversion", "currency_conversion_source", "currency_verified",
    "accounting_currency", "currency_conversion_status", "currency_conversion_reason", "subtotal", "discount", "tax",
    "total_product_cost", "shipping_company", "shipping_cost", "shipping_fee", "shipping_status",
    "cod_amount", "products", "items", "vat", "vat_amount", "total_vat", "tax_amount",
    "refunded", "refunded_amount", "cancelled", "created_at", "updated_at", "data_source", "data_sources",
    "raw_by_source", "_dashboard_fee_source", "_financial_cohort_eligibility", "_financial_cohort_history",
})
SETTINGS_FIELDS = frozenset({"_id", "user_id", "payment_methods", "payment_fee_defaults_version",
    "shipping_companies", "report_included_statuses", "hide_inferred_date_orders", "net_sales_config",
    "electronic_net_excluded_statuses", "shipping_approved_statuses", "cod_approved_statuses", "updated_at"})
NATIVE_FEE_FIELDS = frozenset({"id", "reference_id", "order_number", "amounts", "total", "total_amount",
    "payment", "payments", "payment_method", "payment_methods", "created_at", "date", "updated_at", "date_updated",
    "currency", "payment_status", "payment_collection_status", "paid_amount", "remaining_amount",
    "has_remaining_amount", "refunds", "cancellations", "refunded_transactions", "pending_refund_amount",
    "cancelled", "refunded", "refunded_amount", "status", "is_pending_payment", "payment_actions", "exchange_rate",
    "captured_amount", "actual_refund_amount", "actual_partial_refund_amount", "qoyod_paid_amount", "accounting",
    "salla_paid_sar_evidence", "bank_credit", "qoyod_payment_id", "payment_status_provider", "qoyod_status",
    "payment_verified", "payment_fee_status", "actual_payment_fee"})
CAPTURE_COLLECTIONS = frozenset({
    "unified_orders", "settings", "mz2_provider_fee_policies_v2", "settlement_entries", "settlement_files",
    "operational_provider_statements_v1", STATE_COLLECTION,
    "mezan_integration_accounts_v2", "mezan_integrations_v2", "mezan_ad_account_cost_settings_v2",
    "mezan_tiktok_performance_daily_v2", "mezan_meta_performance_daily_v2",
    "mezan_snapchat_performance_daily_v2", "mezan_google_ads_performance_daily_v2",
    "daily_costs", "payment_adjustments", "tiktok_ads_daily", "meta_ads_daily",
    "order_payment_transactions_v2", "mezan_integration_sync_runs_v2",
    "mezan_products_v2", "mezan_product_cost_profiles_v2", "mezan_product_option_cost_bindings_v2",
    "mezan_product_resource_bindings_v2", "mezan_cost_resources_v2", "order_status_policy",
    "mezan_order_item_cost_snapshots_v2", "mezan_component_order_lifecycle_v1", "mezan_order_cost_corrections_v1",
    "mezan_bundle_definitions_v2", "mezan_component_consumption_plans_v1", "mezan_component_consumption_units_v1",
    "mezan_preparation_pieces_v1", "mezan_supplier_receiving_events_v1", "mezan_supplier_invoices_v2",
    "mezan_suppliers_v2", "mezan_employee_salary_contracts_v2", "mezan_employees_v2",
    "operating_salaries", "operating_recurring_obligations_v2", "operating_recurring_invoices_v2",
    "operating_rentals", "operating_prepaid_expenses", "operating_daily_expenses", "daily_expenses",
    "analyses", "counterparties", "ad_account_ledger", "accounting_journal_groups_v2",
})
INTEGRATION_FIELDS = frozenset({"_id", "id", "user_id", "provider_id", "integration_id", "account_id",
    "ad_account_id", "external_id", "external_account_id", "status", "is_active", "is_selected",
    "selected", "selected_account_ids", "currency", "timezone", "timezone_name", "connected_at",
    "updated_at", "sync_status", "source_mode", "reporting_timezone", "business_timezone",
    "provider", "mezan_integration_account_id", "connection_status", "connection_provenance",
    "mezan_selected", "account_selection_configured", "account_timezone", "reporting_currency"})


def export_row(collection, row):
    if not isinstance(row, dict):
        return scrub(row)
    value = deepcopy(row)
    if collection == "unified_orders":
        value = {key: item for key, item in value.items() if key in ORDER_FIELDS}
        raw = (value.get("raw_by_source") or {}).get("salla_direct")
        if isinstance(raw, dict):
            value["raw_by_source"] = {"salla_direct": {k: v for k, v in raw.items() if k in NATIVE_FEE_FIELDS}}
        else:
            value.pop("raw_by_source", None)
    elif collection == "settings":
        value = {key: item for key, item in value.items() if key in SETTINGS_FIELDS}
    elif collection in {"mezan_integration_accounts_v2", "mezan_integrations_v2"}:
        value = {key: item for key, item in value.items() if key in INTEGRATION_FIELDS}
    elif collection == STATE_COLLECTION:
        # Decode the same checked read-only financial state only when a full
        # snapshot was actually requested. Export just fee authority evidence.
        if "packed_financial_snapshot_v1" in value or "provider_fee_inputs" in (value.get("engine") or {}):
            from operational_financial_position_state import _report_state
            value = _report_state(value, value.get("owner_id"))
        value = {k: v for k, v in value.items() if k in {
            "_id", "owner_id", "revision", "status", "started_at", "engine", "provider_statement_reconciliation"}}
        if isinstance(value.get("engine"), dict):
            value["engine"] = {k: v for k, v in value["engine"].items()
                               if k in {"as_of", "provider_fee_inputs", "facts", "obligations", "issues"}}
    return scrub(value)


def has_scope(query, field, owner):
    if not isinstance(query, dict):
        return False
    if query.get(field) == owner:
        return True
    if any(has_scope(part, field, owner) for part in query.get("$and", []) if isinstance(part, dict)):
        return True
    branches = query.get("$or")
    return isinstance(branches, list) and bool(branches) and all(has_scope(part, field, owner) for part in branches)


def safe_tree(value):
    if isinstance(value, dict):
        return not (set(value) & UNSAFE_OPERATORS) and all(safe_tree(v) for v in value.values())
    return not isinstance(value, (list, tuple)) or all(safe_tree(v) for v in value)


class Audit:
    def __init__(self):
        self.operations = Counter()
        self.command_types = Counter()
        self.blocked_operations = Counter()
        self.writes_blocked = 0
        self.reads = []
        self.capture_error_types = Counter()
        self.read_error_types = Counter()

    def blocked(self, operation, *, write=False, scope=False):
        self.blocked_operations[operation] += 1
        self.writes_blocked += int(write)
        raise ScopeViolation() if scope else ReadOnlyViolation()

    def begin(self, collection, operation, query, projection=None, stages=None):
        self.operations[f"{collection}.{operation}"] += 1
        provider_values = [query[field] for field in ("provider", "provider_id") if field in query] if isinstance(query, dict) else []
        provider_scope = (provider_values[0] if provider_values
                          and all(isinstance(value, str) and value in PROVIDER_SCOPES for value in provider_values)
                          and len(set(provider_values)) == 1 else None)
        record = {"collection": collection, "operation": operation,
                  "filter_fields": sorted(query) if isinstance(query, dict) else [],
                  "projection_fields": sorted(projection) if isinstance(projection, dict) else [],
                  "pipeline_stages": stages or [], "returned_rows": 0, "rows": [],
                  "requested_lengths": [], "cursor_limits": [], "cursor_skips": [],
                  "outcome": "pending", "provider_scope": provider_scope}
        self.reads.append(record)
        return record

    def succeeded(self, record):
        # Partial-read failures remain visible even if a caller retries the
        # cursor or catches an availability exception and continues computing.
        if record["outcome"] != "failed":
            record["outcome"] = "succeeded"

    def failed(self, record, error):
        record["outcome"] = "failed"
        record["error_type"] = type(error).__name__
        self.read_error_types[type(error).__name__] += 1

    def capture(self, record, rows):
        record["returned_rows"] += len(rows)
        if record["collection"] in CAPTURE_COLLECTIONS:
            try:
                record["rows"].extend(export_row(record["collection"], row) for row in rows)
            except Exception as error:
                self.capture_error_types[type(error).__name__] += 1
                raise PrivateExportViolation() from None


def readonly_database(raw_database, owner, audit, *, session=None):
    """Closure-held delegates: facade/cursor expose no raw DB, collection or client."""
    lock = asyncio.Lock()

    def deny(name):
        audit.blocked(name, write=name in MUTATORS or any(word in name.lower() for word in ("write", "insert", "update", "delete", "drop", "create", "replace", "rename")))

    def check_scope(collection, query):
        fields = ("_id", "owner_id") if collection == STATE_COLLECTION else (
            ("owner_id",) if collection == "operational_provider_statements_v1" else (
                ("_id",) if collection == "mz2_atomic_owners" else ("user_id",)))
        if not safe_tree(query) or not all(has_scope(query, field, owner) for field in fields):
            audit.blocked("owner_scope", scope=True)

    def options(kwargs, allowed):
        if set(kwargs) - allowed or not safe_tree(kwargs):
            audit.blocked("read_options")
        return {**kwargs, **({"session": session} if session is not None else {})}

    def pipeline_ok(pipeline):
        if not isinstance(pipeline, list) or not pipeline or not safe_tree(pipeline):
            return False
        for stage in pipeline:
            if not isinstance(stage, dict) or len(stage) != 1:
                return False
            key, value = next(iter(stage.items()))
            if key not in READ_STAGES:
                return False
            if key == "$facet" and (not isinstance(value, dict) or not all(pipeline_ok(p) for p in value.values())):
                return False
        return True

    def cursor_wrapper(raw_cursor, record):
        class Cursor:
            __slots__ = ()

            def __getattr__(self, name):
                deny(name)

            def sort(self, key_or_list, direction=None):
                if direction is None:
                    raw_cursor.sort(key_or_list)
                else:
                    raw_cursor.sort(key_or_list, direction)
                return self

            def limit(self, count):
                if type(count) is not int or count < 0:
                    audit.blocked("cursor_limit")
                raw_cursor.limit(count)
                record["cursor_limits"].append(count)
                return self

            def skip(self, count):
                if type(count) is not int or count < 0:
                    audit.blocked("cursor_skip")
                raw_cursor.skip(count)
                record["cursor_skips"].append(count)
                return self

            def batch_size(self, count):
                if type(count) is not int or count <= 0:
                    audit.blocked("cursor_batch_size")
                raw_cursor.batch_size(count)
                return self

            def max_time_ms(self, count):
                if type(count) is not int or not 0 < count <= 300000:
                    audit.blocked("cursor_max_time_ms")
                raw_cursor.max_time_ms(count)
                return self

            async def to_list(self, length=None):
                if length is not None and (type(length) is not int or length < 0):
                    audit.blocked("cursor_to_list")
                record["requested_lengths"].append(length)
                try:
                    async with lock:
                        rows = await raw_cursor.to_list(length=length)
                except BaseException as error:
                    audit.failed(record, error)
                    raise
                audit.succeeded(record)
                record.setdefault("length_cap_hits", []).append(length is not None and length > 0 and len(rows) == length)
                audit.capture(record, rows)
                return rows

            def __aiter__(self):
                return self

            async def __anext__(self):
                try:
                    async with lock:
                        row = await raw_cursor.__anext__()
                except StopAsyncIteration:
                    audit.succeeded(record)
                    record["cursor_exhausted"] = True
                    raise
                except BaseException as error:
                    audit.failed(record, error)
                    raise
                audit.succeeded(record)
                audit.capture(record, [row])
                return row

            async def close(self):
                async with lock:
                    return await raw_cursor.close()

        return Cursor()

    def collection_wrapper(name):
        if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name)
                or name in {"client", "database", "delegate", "command", "admin", "system", "get_collection",
                            "collection", "with_options", "list_collections", "list_collection_names", "validate_collection",
                            "read_concern", "read_preference", "write_concern", "codec_options", "name", "aggregate",
                            "dereference", "clone", "get_database", "start_session"}
                or name in MUTATORS):
            deny(str(name))
        raw_collection = raw_database[name]

        class Collection:
            __slots__ = ()

            def __getattr__(self, method):
                deny(method)

            def find(self, filter=None, projection=None, **kwargs):
                check_scope(name, filter)
                if not safe_tree(projection):
                    audit.blocked("projection")
                opts = options(kwargs, {"sort", "limit", "skip", "max_time_ms", "batch_size", "hint", "collation"})
                record = audit.begin(name, "find", filter, projection)
                if "limit" in kwargs:
                    record["cursor_limits"].append(kwargs["limit"])
                if "skip" in kwargs:
                    record["cursor_skips"].append(kwargs["skip"])
                try:
                    cursor = raw_collection.find(filter, projection, **opts)
                except BaseException as error:
                    audit.failed(record, error)
                    raise
                return cursor_wrapper(cursor, record)

            async def find_one(self, filter=None, projection=None, **kwargs):
                check_scope(name, filter)
                if not safe_tree(projection):
                    audit.blocked("projection")
                opts = options(kwargs, {"sort", "skip", "max_time_ms", "hint", "collation"})
                record = audit.begin(name, "find_one", filter, projection)
                try:
                    async with lock:
                        row = await raw_collection.find_one(filter, projection, **opts)
                except BaseException as error:
                    audit.failed(record, error)
                    raise
                audit.succeeded(record)
                audit.capture(record, [] if row is None else [row])
                return row

            async def count_documents(self, filter, **kwargs):
                check_scope(name, filter)
                opts = options(kwargs, {"limit", "skip", "maxTimeMS", "hint", "collation"})
                record = audit.begin(name, "count_documents", filter)
                try:
                    async with lock:
                        count = await raw_collection.count_documents(filter, **opts)
                except BaseException as error:
                    audit.failed(record, error)
                    raise
                audit.succeeded(record)
                record["count"] = count
                return count

            async def distinct(self, key, filter=None, **kwargs):
                check_scope(name, filter)
                opts = options(kwargs, {"maxTimeMS", "collation"})
                record = audit.begin(name, "distinct", filter)
                try:
                    async with lock:
                        rows = await raw_collection.distinct(key, filter, **opts)
                except BaseException as error:
                    audit.failed(record, error)
                    raise
                audit.succeeded(record)
                record["returned_rows"] = len(rows)
                return rows

            def aggregate(self, pipeline, **kwargs):
                if not pipeline_ok(pipeline) or set(pipeline[0]) != {"$match"}:
                    audit.blocked("aggregate_pipeline", write=not safe_tree(pipeline))
                check_scope(name, pipeline[0]["$match"])
                opts = options(kwargs, {"allowDiskUse", "maxTimeMS", "batchSize", "hint", "collation"})
                if opts.get("allowDiskUse", False) is not False:
                    audit.blocked("aggregate_disk_write", write=True)
                opts["allowDiskUse"] = False
                record = audit.begin(name, "aggregate", pipeline[0]["$match"], stages=[next(iter(s)) for s in pipeline])
                try:
                    cursor = raw_collection.aggregate(pipeline, **opts)
                except BaseException as error:
                    audit.failed(record, error)
                    raise
                return cursor_wrapper(cursor, record)

        return Collection()

    class Database:
        __slots__ = ()

        def __getattr__(self, name):
            return collection_wrapper(name)

        def __getitem__(self, name):
            return collection_wrapper(name)

        async def command(self, command, **kwargs):
            if kwargs or command not in ("ping", {"ping": 1}):
                audit.blocked("database_command", write=True)
            audit.operations["database.ping"] += 1
            async with lock:
                return await raw_database.command({"ping": 1}, **({"session": session} if session is not None else {}))

    return Database()


def clean_source(checkout, expected):
    if not re.fullmatch(r"[0-9a-f]{40}", expected):
        raise ValueError()
    def git(*args):
        result = subprocess.run(["git", "-C", str(checkout), *args], capture_output=True, text=True, timeout=30, check=False)
        if result.returncode:
            raise ValueError()
        return result.stdout.strip()
    actual = git("rev-parse", "HEAD")
    if actual != expected or git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError()
    return actual


def block_environment_loading():
    def blocked(*args, **kwargs):
        raise EnvironmentLoadingBlocked()
    dotenv = types.ModuleType("dotenv")
    dotenv.load_dotenv = dotenv.dotenv_values = dotenv.find_dotenv = blocked
    sys.modules["dotenv"] = dotenv
    # No bootstrap can be imported accidentally through a future reader change.
    class ImportBlocker:
        def find_spec(self, fullname, path=None, target=None):
            if fullname in {"server", "backend.server"} or fullname.startswith("dotenv."):
                raise EnvironmentLoadingBlocked()
            return None
    sys.meta_path.insert(0, ImportBlocker())


def compact_response(response):
    totals = response.get("totals") or {}
    fees = response.get("payment_fee_authority") or {}
    ads = response.get("ads_v2") or {}
    bank = ads.get("bank_commissions") or {}
    return {
        "totals": {key: totals.get(key) for key in (
            "total_orders", "financial_eligible_orders", "excluded_unpaid_orders", "review_orders",
            "total_sales", "total_payment_fees", "ad_bank_commission_fees", "total_ads_cost", "net_profit",
            "total_product_cost", "total_shipping_cost", "operating_expenses_total", "net_sales",
            "payment_fees_complete", "total_payment_fees_complete", "financial_cohort_complete",
            "product_cost_complete", "sales_currency_conversion_complete", "ads_spend_data_complete",
            "ads_spend_amount_available", "ads_spend_provisional")},
        "payment_fee_authority": {key: fees.get(key) for key in (
            "basis", "complete", "known_payment_fees_sar", "reason_codes", "review_order_count",
            "review_rows_truncated", "incomplete_buckets", "payment_fees_estimated", "estimated_orders_count")},
        "advertising": {"spend": ads.get("total"), "bank_fee": bank.get("total_fee_sar"),
            "bank_coverage_complete": (bank.get("coverage") or {}).get("complete"),
            "spend_quality": {key: (ads.get("spend_quality") or {}).get(key) for key in (
                "state", "amount_available", "amount_complete", "coverage_complete", "provisional")},
            "providers": {provider: {key: value.get(key) for key in ("spend", "known_spend", "coverage_complete", "accounts_expected", "expected_account_days", "covered_account_days")}
                          for provider, value in (ads.get("providers") or {}).items() if isinstance(value, dict)}},
    }


def timezone_evidence(reads):
    """Report account/day clock differences; never allocate daily values to hours."""
    seen, missing, mismatches = set(), Counter(), Counter()
    rows = []
    for read in reads:
        collection = read["collection"]
        if collection not in {"mezan_integration_accounts_v2", "mezan_tiktok_performance_daily_v2",
                              "mezan_meta_performance_daily_v2", "mezan_snapchat_performance_daily_v2",
                              "mezan_google_ads_performance_daily_v2"}:
            continue
        for row in read["rows"]:
            zone = row.get("timezone") or row.get("account_timezone") or row.get("reporting_timezone")
            proof = row.get("source_close_proof") or {}
            zone = zone or proof.get("timezone")
            identity = (collection, str(row.get("ad_account_id") or row.get("account_id") or row.get("id")),
                        str(row.get("date") or ""), str(zone or ""))
            if identity in seen:
                continue
            seen.add(identity)
            if not zone:
                missing[collection] += 1
            elif zone != "Asia/Riyadh":
                mismatches[collection] += 1
                rows.append({"collection": collection, "ad_account_id": identity[1], "date": identity[2], "timezone": zone})
    return {"expected_timezone": "Asia/Riyadh", "mismatch_rows_by_source": dict(mismatches),
            "missing_timezone_rows_by_source": dict(missing), "daily_values_allocated_to_hours": False}, rows


async def run_candidate(args, uri, source_sha, audit):
    from motor.motor_asyncio import AsyncIOMotorClient
    from pymongo.monitoring import CommandListener
    import dashboard_v2_routes
    import legacy_dashboard_reader

    class Monitor(CommandListener):
        def started(self, event):
            audit.command_types[event.command_name] += 1
        def succeeded(self, event):
            pass
        def failed(self, event):
            pass

    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=20000, connectTimeoutMS=20000,
                               socketTimeoutMS=300000, retryWrites=False, event_listeners=[Monitor()])
    legacy_result = None
    try:
        async with await client.start_session(snapshot=True) as session:
            db = readonly_database(client[DATABASE], args.owner, audit, session=session)
            async def legacy(**options):
                nonlocal legacy_result
                if options.get("persist_settings") is not False or options.get("allow_self_heal") is not False:
                    raise ReadOnlyViolation()
                result = await legacy_dashboard_reader.dashboard(database=db, owner_id=args.owner, **options)
                legacy_result = deepcopy(result)
                return result
            result = await dashboard_v2_routes._compute_dashboard_v2(
                db, legacy, user={"id": args.owner, "role": "owner"},
                from_date=args.from_date, to_date=args.to_date,
                payment_methods=args.payment_methods, shipping_companies=args.shipping_companies,
                report_statuses=args.report_statuses, include_month_kpis=False,
                include_product_rows=False, include_account_results=False, persist_settings=False,
            )
        if audit.blocked_operations or audit.capture_error_types or set(audit.command_types) - SAFE_COMMANDS:
            raise ReadOnlyViolation()
        return result, legacy_result
    finally:
        client.close()


def write_private_export(output, value):
    output = output.resolve()
    if not output.is_dir() or output.is_symlink() or output.stat().st_uid != os.getuid() or stat.S_IMODE(output.stat().st_mode) != 0o700:
        raise PrivateExportViolation()
    path = output / "reconciliation.json"
    payload = json.dumps(json_value(value), ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(payload)
    return path, hashlib.sha256(payload).hexdigest()


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--checkout", type=Path, required=True)
    result.add_argument("--expected-source", required=True)
    result.add_argument("--owner", required=True)
    result.add_argument("--from-date", default="2026-11-23")
    result.add_argument("--to-date", default="2026-11-29")
    result.add_argument("--payment-methods", default=None)
    result.add_argument("--shipping-companies", default=None)
    result.add_argument("--report-statuses", default=None)
    result.add_argument("--output-dir", type=Path, default=None,
                        help="existing owner-only mode-0700 directory outside the checkout; default private /tmp directory")
    return result


def main(argv=None):
    audit = Audit()
    try:
        args = parser().parse_args(argv)
        start, end = date.fromisoformat(args.from_date), date.fromisoformat(args.to_date)
        if end < start or (end - start).days >= 90 or not args.owner.strip() or args.owner.strip() != args.owner:
            raise ValueError()
        checkout = args.checkout.resolve(strict=True)
        source_sha = clean_source(checkout, args.expected_source)
        if not sys.stdin.isatty():
            raise RuntimeError()
        output = args.output_dir or Path(tempfile.mkdtemp(prefix="mezan-readonly-", dir="/tmp"))
        if output.resolve().is_relative_to(checkout):
            raise PrivateExportViolation()
        # No fallback to an echoing stdin reader; a missing terminal is fatal.
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            uri = getpass.getpass("Mongo URI (hidden; never saved): ")
        if not uri.startswith(("mongodb://", "mongodb+srv://")):
            raise ValueError()
        sys.path.insert(0, str(checkout / "backend"))
        sys.dont_write_bytecode = True
        logging.disable(logging.CRITICAL)
        started_at = datetime.now(timezone.utc).isoformat()
        with redirect_stdout(SilentOutput()), redirect_stderr(SilentOutput()):
            block_environment_loading()
            result, legacy = asyncio.run(run_candidate(args, uri, source_sha, audit))
        del uri
        clean_source(checkout, source_sha)
        compact = compact_response(result)
        timezones, private_timezone_rows = timezone_evidence(audit.reads)
        metadata = {"source_sha": source_sha, "from_date": args.from_date, "to_date": args.to_date,
                    "timezone": "Asia/Riyadh", "started_at": started_at,
                    "completed_at": datetime.now(timezone.utc).isoformat(), "snapshot_read_concern": True,
                    "persist_settings": False, "allow_self_heal": False,
                    "month_kpis": False, "financial_export_schema": 1,
                    "financial_export_is_projection": True, "independent_oracle_coverage_validation_required": True,
                    "filters": {key: getattr(args, key) for key in (
                        "payment_methods", "shipping_companies", "report_statuses")}}
        evidence = {"metadata": metadata, "candidate": compact, "legacy": compact_response(legacy),
                    "payment_breakdown": scrub(result.get("payment_breakdown")),
                    "financial_cohort": scrub(result.get("financial_cohort")),
                    "payment_fee_authority": scrub(result.get("payment_fee_authority")),
                    "advertising": scrub(result.get("ads_v2")), "source_reads": audit.reads,
                    "timezone_evidence": timezones, "timezone_mismatch_rows": private_timezone_rows,
                    "audit": {"writes_blocked": audit.writes_blocked,
                              "blocked_operations": dict(audit.blocked_operations),
                              "command_types": dict(audit.command_types), "operations": dict(audit.operations),
                              "read_error_types": dict(audit.read_error_types)}}
        path, digest = write_private_export(output, evidence)
        print(json.dumps({"ok": True, **metadata, **compact,
                          "audit": evidence["audit"], "timezone_evidence": timezones, "private_export": str(path),
                          "private_export_sha256": digest}, ensure_ascii=False, allow_nan=False))
        return 0
    except BaseException as error:
        # Exception messages/tracebacks can contain server addresses, credentials,
        # raw Mongo commands, customer data or arbitrary source strings.
        print(json.dumps({"ok": False, "error_type": type(error).__name__,
                          "writes_blocked": audit.writes_blocked,
                          "blocked_operations": dict(audit.blocked_operations),
                          "command_types": dict(audit.command_types),
                          "read_error_types": dict(audit.read_error_types),
                          "capture_error_types": dict(audit.capture_error_types)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
