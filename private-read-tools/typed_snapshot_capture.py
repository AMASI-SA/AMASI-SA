"""Private, finite Mongo snapshot capture. No application imports or calculator.

Run ``capture`` only in the temporary credential-holding worker process. The
caller supplies a trusted CaptureConfig before displaying the secure form;
the form supplies only the opaque URI. Nothing in this module is an arbitrary
query endpoint. Receipts contain no owner, database, URI, document, or error text.
"""
from __future__ import annotations

from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import stat
import subprocess
import time
from urllib.parse import parse_qs, urlsplit
import warnings
import zlib

from bson import BSON, Timestamp, json_util
from bson.json_util import CANONICAL_JSON_OPTIONS
from pymongo import MongoClient, timeout
from pymongo.monitoring import CommandListener
from pymongo.errors import (ConfigurationError, ConnectionFailure, ExecutionTimeout,
    NetworkTimeout, OperationFailure, ServerSelectionTimeoutError)


CAPTURE_KIND = "mongodb_readonly_snapshot"
STATE = "operational_balance_states_v1"
STATEMENTS = "operational_provider_statements_v1"
PACKET = "packed_financial_snapshot_v1"
PACKET_MARK = {"stored_in_financial_snapshot_v1": True}
PACKET_FIELDS = frozenset({"facts", "delivery_register", "obligations", "provider_fee_inputs",
    "provider_reports", "cod_reports", "order_versions", "profit_snapshot", "customer_tender_coverage"})
MAX_PACKET_BYTES = 64 * 1024 * 1024
SAFE_COMMANDS = frozenset({"find", "getMore", "killCursors", "endSessions", "hello", "isMaster", "ismaster"})
OWNER_COLLECTIONS = (
    "settings", "mz2_provider_fee_policies_v2", "settlement_entries", "settlement_files",
    "mezan_integrations_v2", "mezan_integration_accounts_v2", "mezan_ad_account_cost_settings_v2",
    "mezan_integration_sync_runs_v2", "mezan_snapchat_accounts_v2", "mezan_snapchat_sync_runs_v2",
    "counterparties", "analyses", "order_status_policy", "mezan_products_v2",
    "mezan_product_cost_profiles_v2", "mezan_product_option_cost_bindings_v2",
    "mezan_product_resource_bindings_v2", "mezan_cost_resources_v2", "mezan_bundle_definitions_v2",
    "mezan_component_consumption_units_v1", "mezan_preparation_pieces_v1",
    "mezan_supplier_receiving_events_v1", "mezan_supplier_invoices_v2", "mezan_suppliers_v2",
    "mezan_supplier_receiving_sessions_v1", "accounting_journal_groups_v2",
    "mezan_employee_salary_contracts_v2", "mezan_employees_v2", "operating_salaries",
    "operating_recurring_obligations_v2", "operating_recurring_invoices_v2",
    "operating_rentals", "operating_prepaid_expenses",
)
DAY_COLLECTIONS = (
    "daily_costs", "tiktok_ads_daily", "meta_ads_daily", "ad_account_ledger",
    "operating_daily_expenses", "daily_expenses", "mezan_snapchat_performance_daily_v2",
    "mezan_meta_performance_daily_v2", "mezan_tiktok_performance_daily_v2",
    "mezan_google_ads_performance_daily_v2",
)
ORDER_COLLECTIONS = (
    "order_payment_transactions_v2", "mezan_order_item_cost_snapshots_v2",
    "mezan_component_order_lifecycle_v1", "mezan_order_cost_corrections_v1",
)
SECRET_KEY = re.compile(r"(?i)^(?:password|passwd|access_token|refresh_token|id_token|client_secret|"
    r"api_key|authorization|cookie|cookies|mongo_uri|mongo_url|mongodb_uri|database_uri|database_url|"
    r"encrypted_access_token|encrypted_refresh_token|credentials)$")
SECRET_VALUE = re.compile(r"(?i)mongodb(?:\+srv)?://|\bbearer\s+[A-Za-z0-9._~+/-]+")
_WORKER_SHA = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
FAILURE_CODES = frozenset({
    "capture_config_invalid", "capture_identity_or_period_invalid", "capture_filters_invalid",
    "capture_limit_invalid", "capture_paths_invalid", "capture_output_location_invalid",
    "capture_output_not_private", "capture_source_not_clean_and_pinned", "capture_source_check_timeout",
    "capture_connection_input_invalid", "capture_connection_validation_disabled",
    "capture_connection_local_credentials_forbidden", "capture_connection_authentication_unproved",
    "capture_connection_encryption_unproved", "capture_sensitive_source_field", "capture_sensitive_source_value",
    "capture_source_key_invalid", "capture_critical_state_schema_invalid", "capture_critical_packed_state_required",
    "capture_critical_state_marker_conflict", "capture_critical_state_packet_invalid",
    "capture_critical_state_packet_scope_invalid", "capture_order_identity_unproved",
    "capture_order_identity_scope_limit", "capture_manifest_invalid", "capture_encoded_size_limit",
    "capture_deadline_exceeded", "capture_returned_owner_or_identity_invalid",
    "capture_duplicate_physical_identity", "capture_document_size_limit", "capture_source_size_limit",
    "capture_read_audit_failed", "capture_critical_state_missing_or_ambiguous",
    "capture_snapshot_evidence_incomplete", "capture_worker_changed", "capture_authentication_failed",
    "capture_read_not_authorized", "capture_snapshot_unavailable", "capture_connection_configuration_invalid",
    "capture_connection_unavailable", "capture_mongo_read_failed", "capture_private_output_failed", "capture_failed",
})


class CaptureFailure(RuntimeError):
    def __init__(self, code, collection=None):
        self.code = code if code in FAILURE_CODES else "capture_failed"
        self.collection = collection
        super().__init__(code)


def reject(code):
    raise CaptureFailure(code)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def typed(value):
    return json.loads(json_util.dumps(value, json_options=CANONICAL_JSON_OPTIONS,
        ensure_ascii=False, separators=(",", ":"), allow_nan=False))


@dataclass(frozen=True)
class CaptureConfig:
    database: str
    owner_id: str
    source_sha: str
    checkout: Path
    output_dir: Path
    from_date: str = "2026-11-23"
    to_date: str = "2026-11-29"
    filters: dict = field(default_factory=dict)
    timeout_seconds: int = 180
    max_documents_per_collection: int = 100000
    max_total_documents: int = 250000
    max_output_bytes: int = 128 * 1024 * 1024

    def __post_init__(self):
        for key in ("checkout", "output_dir"):
            value = getattr(self, key)
            if isinstance(value, str):
                object.__setattr__(self, key, Path(value))
        if isinstance(self.filters, dict):
            object.__setattr__(self, "filters", dict(self.filters))


class _Quiet(io.TextIOBase):
    def write(self, value):
        return len(value)
    def flush(self):
        return None


def validate_config(config):
    if type(config) is not CaptureConfig:
        reject("capture_config_invalid")
    if (not isinstance(config.database, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", config.database)
            or config.database in {"admin", "local", "config"}
            or not isinstance(config.owner_id, str) or not 1 <= len(config.owner_id) <= 128
            or config.owner_id != config.owner_id.strip() or any(ord(c) < 32 for c in config.owner_id)
            or not isinstance(config.source_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", config.source_sha)
            or (config.from_date, config.to_date) != ("2026-11-23", "2026-11-29")):
        reject("capture_identity_or_period_invalid")
    if (not isinstance(config.filters, dict) or set(config.filters) - {"payment_methods", "shipping_companies", "report_statuses"}
            or any(v is not None and (not isinstance(v, str) or len(v) > 1024) for v in config.filters.values())):
        reject("capture_filters_invalid")
    for value, minimum, maximum in ((config.timeout_seconds, 10, 300),
            (config.max_documents_per_collection, 1, 100000), (config.max_total_documents, 1, 250000),
            (config.max_output_bytes, 1024, 256 * 1024 * 1024)):
        if type(value) is not int or not minimum <= value <= maximum:
            reject("capture_limit_invalid")
    if not isinstance(config.checkout, Path) or not isinstance(config.output_dir, Path):
        reject("capture_paths_invalid")
    checkout = config.checkout.resolve(strict=True)
    output = config.output_dir.resolve(strict=True)
    if (config.output_dir.is_symlink() or output.is_relative_to(checkout)
            or output.is_relative_to(Path("/app"))):
        reject("capture_output_location_invalid")
    info = config.output_dir.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        reject("capture_output_not_private")
    return checkout, output


def _clean_source(checkout, expected):
    for arguments, expected_output in ((["rev-parse", "HEAD"], expected),
            (["status", "--porcelain", "--untracked-files=all"], "")):
        result = subprocess.run(["git", "-C", str(checkout), *arguments], capture_output=True,
            text=True, timeout=15, check=False)
        if result.returncode or result.stdout.strip() != expected_output:
            reject("capture_source_not_clean_and_pinned")


def _validate_uri(uri):
    if (not isinstance(uri, str) or not 1 <= len(uri) <= 16384 or uri != uri.strip()
            or any(ord(c) < 32 for c in uri)):
        reject("capture_connection_input_invalid")
    try:
        parsed = urlsplit(uri)
        # Reject ambiguous aliases/separators before the driver's URI parser.
        # Security options must have one unambiguous, case-insensitive value.
        if ";" in parsed.query:
            reject("capture_connection_input_invalid")
        options = {}
        for key, values in parse_qs(parsed.query, keep_blank_values=True).items():
            key = key.casefold()
            if key in options or len(values) != 1:
                reject("capture_connection_input_invalid")
            options[key] = values
    except Exception:
        reject("capture_connection_input_invalid")
    if parsed.scheme not in {"mongodb", "mongodb+srv"} or not parsed.netloc or parsed.fragment:
        reject("capture_connection_input_invalid")
    # This temporary worker may use only the credentials supplied in the URI.
    # No local certificate/key/CA/CRL file, ticket, cloud identity or callback.
    local_options = {"tlscertificatekeyfile", "tlscertificatekeyfilepassword", "tlscafile", "tlscrlfile",
        "ssl_certfile", "ssl_keyfile", "ssl_ca_certs", "ssl_crlfile", "ssl_pem_passphrase"}
    if set(options) & local_options:
        reject("capture_connection_local_credentials_forbidden")
    mechanisms = options.get("authmechanism", ["DEFAULT"])
    if (not parsed.username or not parsed.password
            or mechanisms not in (["DEFAULT"], ["SCRAM-SHA-1"], ["SCRAM-SHA-256"])
            or set(options) & {"authmechanismproperties", "gssapiservicename"}
            or options.get("authsource") == ["$external"]):
        reject("capture_connection_authentication_unproved")
    for name in ("tlsinsecure", "tlsallowinvalidcertificates", "tlsallowinvalidhostnames",
                 "tlsdisablecertificaterevocationcheck", "tlsdisableocspendpointcheck"):
        if name in options and options[name] != ["false"]:
            reject("capture_connection_validation_disabled")
    for name in ("tls", "ssl"):
        if name in options and options[name] != ["true"]:
            reject("capture_connection_encryption_unproved")
    if parsed.scheme == "mongodb" and options.get("tls") != ["true"] and options.get("ssl") != ["true"]:
        reject("capture_connection_encryption_unproved")


def _sensitive(value, *, key=""):
    if SECRET_KEY.fullmatch(key) and value not in (None, "", {}, []):
        reject("capture_sensitive_source_field")
    if isinstance(value, str) and SECRET_VALUE.search(value):
        reject("capture_sensitive_source_value")
    if isinstance(value, dict):
        for name, child in value.items():
            if not isinstance(name, str):
                reject("capture_source_key_invalid")
            _sensitive(child, key=name)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _sensitive(child)


def validate_packed_state(state, owner):
    if (not isinstance(state, dict) or state.get("_id") != owner or state.get("owner_id") != owner
            or type(state.get("revision")) is not int or state["revision"] < 0
            or not isinstance(state.get("status"), str) or not state["status"]
            or not isinstance(state.get("engine"), dict)):
        reject("capture_critical_state_schema_invalid")
    packet, engine = state.get(PACKET), state["engine"]
    fields = packet.get("fields") if isinstance(packet, dict) else None
    if (not isinstance(packet, dict) or type(packet.get("version")) is not int or packet["version"] != 1
            or not isinstance(fields, list) or not fields or any(not isinstance(k, str) for k in fields)
            or fields != sorted(set(fields)) or not set(fields) <= PACKET_FIELDS
            or type(packet.get("size")) is not int or not 0 < packet["size"] <= MAX_PACKET_BYTES
            or not isinstance(packet.get("data"), bytes)
            or not isinstance(packet.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", packet["sha256"])):
        reject("capture_critical_packed_state_required")
    marked = {key for key in PACKET_FIELDS if engine.get(key) == PACKET_MARK}
    if marked != set(fields):
        reject("capture_critical_state_marker_conflict")
    try:
        decoder = zlib.decompressobj()
        raw = decoder.decompress(packet["data"], packet["size"] + 1)
        if (len(raw) != packet["size"] or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail
                or hashlib.sha256(raw).hexdigest() != packet["sha256"]):
            reject("capture_critical_state_packet_invalid")
        restored = BSON(raw).decode()
    except CaptureFailure:
        raise
    except Exception:
        reject("capture_critical_state_packet_invalid")
    values = restored.get("fields")
    if (restored.get("owner_id") != owner or not isinstance(values, dict) or sorted(values) != fields
            or any(value == PACKET_MARK for value in values.values())):
        reject("capture_critical_state_packet_scope_invalid")
    _sensitive(restored)


def _order_values(orders):
    result = {}
    for order in orders:
        value = order.get("order_number")
        if isinstance(value, bool) or not isinstance(value, (str, int)) or not value or str(value) != str(value).strip():
            reject("capture_order_identity_unproved")
        for candidate in (value, str(value)):
            result[canonical(typed(candidate))] = candidate
        if re.fullmatch(r"[0-9]{1,18}", str(value)):
            candidate = int(str(value))
            result[canonical(typed(candidate))] = candidate
    if len(result) > 40000:
        reject("capture_order_identity_scope_limit")
    return [result[key] for key in sorted(result)]


def build_manifest(config, orders):
    owner = {"user_id": config.owner_id}
    period = {"$gte": config.from_date, "$lte": config.to_date}
    identities = _order_values(orders)
    specs = [(STATE, {"_id": config.owner_id, "owner_id": config.owner_id}),
             ("unified_orders", {**owner, "order_date": period}),
             (STATEMENTS, {"owner_id": config.owner_id})]
    specs.extend((name, dict(owner)) for name in OWNER_COLLECTIONS)
    specs.extend((name, {**owner, "date": period}) for name in DAY_COLLECTIONS)
    # settlements_routes.SettlementIn stores adjusted_at as YYYY-MM-DD;
    # aggregate_settlements_by_provider and legacy reader use inclusive bounds.
    specs.append(("payment_adjustments", {**owner, "adjusted_at": period}))
    specs.extend((name, {**owner, "order_number": {"$in": identities}}) for name in ORDER_COLLECTIONS)
    specs.append(("mezan_component_consumption_plans_v1", {**owner, "order_id": {"$in": identities}}))
    specs.extend((name, {**owner, "report_date": period}) for name in (
        "mezan_snapchat_daily_projections_v2", "mezan_snapchat_reconciliation_v2"))
    # manual_spend.fetch_manual_spend stores scope/date_from/date_to on each
    # snapshot as well as job_id. This captures the full period superset before
    # the reader applies publication/account/job/observation-age proof gates.
    specs.extend((name, {**owner, "scope": "snapchat_spend_only", "date_from": config.from_date,
        "date_to": config.to_date}) for name in (
        "mezan_snapchat_manual_spend_jobs_v2", "mezan_snapchat_manual_spend_snapshots_v2"))
    if len({name for name, _ in specs}) != len(specs):
        reject("capture_manifest_invalid")
    return specs


class _Audit(CommandListener):
    def __init__(self, database):
        self.database = database
        self.commands = Counter()
        self.errors = Counter()
        self.expected = None
        self.cluster_time = None
        self.find_started = 0
        self.find_succeeded = 0

    def started(self, event):
        try:
            name, command = event.command_name, event.command
            self.commands[name] += 1
            if name not in SAFE_COMMANDS:
                self.errors["unexpected_command"] += 1
            if name == "find":
                self.find_started += 1
                actual = (event.database_name, command.get("find"), canonical(typed(command.get("filter"))))
                if self.expected != actual:
                    self.errors["scope_dispatch_mismatch"] += 1
                concern = command.get("readConcern") or {}
                if concern.get("level") != "snapshot":
                    self.errors["snapshot_read_concern_missing"] += 1
                if self.cluster_time is not None and concern.get("atClusterTime") != self.cluster_time:
                    self.errors["snapshot_timestamp_changed"] += 1
        except Exception:
            self.errors["command_audit_invalid"] += 1

    def succeeded(self, event):
        try:
            if event.command_name == "find":
                self.find_succeeded += 1
                reply = event.reply
                point = (reply.get("cursor") or {}).get("atClusterTime", reply.get("atClusterTime"))
                if point is not None:
                    if not isinstance(point, Timestamp) or point.time <= 0:
                        self.errors["snapshot_timestamp_invalid"] += 1
                    elif self.cluster_time is not None and point != self.cluster_time:
                        self.errors["snapshot_timestamp_changed"] += 1
                    else:
                        self.cluster_time = point
        except Exception:
            self.errors["command_audit_invalid"] += 1

    def failed(self, event):
        self.errors["mongo_read_failed"] += 1


def _write_private(output, value, cap, filename="typed_snapshot.json", *, deadline=None):
    if filename not in {"typed_snapshot.json", "failure.json"}:
        reject("capture_private_output_failed")
    # Keep source document field order, including nested documents and arrays.
    # Only audit/manifest hashes use the separately sorted canonical() helper.
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    if len(payload) > cap:
        reject("capture_encoded_size_limit")
    if deadline is not None and time.monotonic() >= deadline:
        reject("capture_deadline_exceeded")
    dirfd = os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    made = False
    try:
        info = os.fstat(dirfd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            reject("capture_output_not_private")
        fd = os.open(filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600, dir_fd=dirfd)
        made = True
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        if made:
            os.unlink(filename, dir_fd=dirfd)
        raise
    finally:
        os.close(dirfd)
    return output / filename, hashlib.sha256(payload).hexdigest(), len(payload)


def _failure_code(error):
    if isinstance(error, CaptureFailure):
        return error.code
    if isinstance(error, OperationFailure):
        return {18: "capture_authentication_failed", 13: "capture_read_not_authorized",
            246: "capture_snapshot_unavailable", 286: "capture_snapshot_unavailable"}.get(
                error.code, "capture_mongo_read_failed")
    if isinstance(error, (ExecutionTimeout, NetworkTimeout, TimeoutError)):
        return "capture_deadline_exceeded"
    if isinstance(error, ConfigurationError):
        return "capture_connection_configuration_invalid"
    if isinstance(error, (ServerSelectionTimeoutError, ConnectionFailure)):
        return "capture_connection_unavailable"
    if isinstance(error, subprocess.TimeoutExpired):
        return "capture_source_check_timeout"
    if isinstance(error, OSError):
        return "capture_private_output_failed"
    if isinstance(error, MemoryError):
        return "capture_source_size_limit"
    return "capture_failed"


def _failure_artifact(config, error):
    try:
        _, output = validate_config(config)
        names = {name for name, _ in build_manifest(config, [])}
        name = getattr(error, "collection", None)
        value = {"failure_code": _failure_code(error), "collection": name if name in names else None}
        _write_private(output, value, 4096, "failure.json")
    except BaseException:
        pass  # Failed diagnostics never expose data or overwrite an earlier result.


def _capture(uri, config):
    checkout, output = validate_config(config)
    started, deadline = datetime.now(timezone.utc), time.monotonic() + config.timeout_seconds
    _clean_source(checkout, config.source_sha)
    _validate_uri(uri)
    audit = _Audit(config.database)
    slices, total_bytes, total_rows = {}, 0, 0
    outcomes = Counter()

    def budget():
        if time.monotonic() >= deadline:
            reject("capture_deadline_exceeded")

    client = MongoClient(uri, appname="mezan-private-week-snapshot", connect=False,
        serverSelectionTimeoutMS=min(config.timeout_seconds * 1000, 10000), connectTimeoutMS=10000,
        socketTimeoutMS=min(config.timeout_seconds * 1000, 30000), retryWrites=False, retryReads=False,
        event_listeners=[audit])
    try:
        with timeout(max(0.001, deadline-time.monotonic())):
            with client.start_session(snapshot=True, causal_consistency=False) as session:
                def read(name, query):
                    nonlocal total_bytes, total_rows
                    budget()
                    # The only driver operation in the credential-holding worker.
                    # Names/filters originate exclusively in this fixed manifest.
                    audit.expected = (config.database, name, canonical(typed(query)))
                    cursor = client[config.database][name].find(query, session=session,
                        max_time_ms=min(10000, max(1, int((deadline-time.monotonic())*1000))))
                    records, raw_rows, seen = [], [], set()
                    try:
                        cursor = cursor.limit(config.max_documents_per_collection + 1)
                        for row in cursor:
                            budget()
                            fields = ("_id", "owner_id") if name == STATE else (("owner_id",) if name == STATEMENTS else ("user_id",))
                            if not isinstance(row, dict) or any(row.get(key) != config.owner_id for key in fields) or "_id" not in row:
                                reject("capture_returned_owner_or_identity_invalid")
                            key = hashlib.sha256(BSON.encode({"_id": row["_id"]})).hexdigest()
                            if key in seen:
                                reject("capture_duplicate_physical_identity")
                            seen.add(key)
                            _sensitive(row)
                            encoded = typed(row)
                            size = len(canonical(encoded).encode())
                            if size > 24 * 1024 * 1024:
                                reject("capture_document_size_limit")
                            total_bytes += size
                            total_rows += 1
                            if (len(records) >= config.max_documents_per_collection
                                    or total_rows > config.max_total_documents
                                    or total_bytes > config.max_output_bytes):
                                reject("capture_source_size_limit")
                            records.append({"source_record_key": key, "encoding": "canonical_extended_json",
                                "unknown_types": [], "value": encoded})
                            raw_rows.append(row)
                        outcomes["succeeded"] += 1
                    except BaseException as error:
                        outcomes["failed"] += 1
                        raise CaptureFailure(_failure_code(error), name) from None
                    finally:
                        cursor.close()
                    if audit.errors:
                        reject("capture_read_audit_failed")
                    slices[name] = [{"scope": typed(query), "complete": True, "exhausted": True,
                        "expected_count": len(records), "ordering": "source_query", "documents": records}]
                    return raw_rows

                initial = build_manifest(config, [])[:2]
                state_rows = read(*initial[0])
                if len(state_rows) != 1:
                    reject("capture_critical_state_missing_or_ambiguous")
                validate_packed_state(state_rows[0], config.owner_id)
                orders = read(*initial[1])
                specs = build_manifest(config, orders)
                for name, query in specs[2:]:
                    read(name, query)
    finally:
        client.close()
        uri = None
    budget()
    if (audit.errors or audit.cluster_time is None or audit.find_started != len(specs)
            or audit.find_succeeded != len(specs) or outcomes["failed"] or outcomes["succeeded"] != len(specs)):
        reject("capture_snapshot_evidence_incomplete")
    _clean_source(checkout, config.source_sha)
    budget()
    if hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != _WORKER_SHA:
        reject("capture_worker_changed")
    manifest = [{"collection": name, "scope": typed(query)} for name, query in specs]
    manifest_sha = hashlib.sha256(canonical(manifest).encode()).hexdigest()
    evidence = {"session_mode": "snapshot", "snapshot_requested": True, "serialized_reads": True,
        "session_count": 1, "read_methods": ["find"], "command_types": dict(audit.commands),
        "read_count": len(specs), "read_outcomes": {"succeeded": outcomes["succeeded"], "failed": 0},
        "all_cursors_exhausted": True, "manifest_sha256": manifest_sha, "worker_sha256": _WORKER_SHA,
        "selected_at_cluster_time": typed(audit.cluster_time), "cluster_time_consistent": True}
    value = {"schema_version": 1, "metadata": {"capture_kind": CAPTURE_KIND, "atomic_snapshot": True,
        "owner_id": config.owner_id, "database": config.database, "source_sha": config.source_sha,
        "timezone": "Asia/Riyadh", "from_date": config.from_date, "to_date": config.to_date,
        "started_at": started.isoformat(), "completed_at": datetime.now(timezone.utc).isoformat(),
        "filters": dict(config.filters), "snapshot_evidence": evidence},
        "capture_manifest": manifest, "collections": slices}
    _path, digest, length = _write_private(output, value, config.max_output_bytes, deadline=deadline)
    return {"source_git_sha": config.source_sha, "snapshot_read_concern": True,
        "collections": len(specs), "documents": total_rows, "bytes": length, "sha256": digest}


def capture(uri, config):
    """Return a sanitized receipt; never raise/print driver or source details.

    The caller MUST run this in a disposable process with core dumps disabled
    and a hard parent timeout (configured deadline plus a short shutdown grace).
    Successful capture proves a finite read snapshot, not financial acceptance.
    """
    previous = logging.root.manager.disable
    try:
        logging.disable(logging.CRITICAL)
        with redirect_stdout(_Quiet()), redirect_stderr(_Quiet()), warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return _capture(uri, config)
    except BaseException as error:
        _failure_artifact(config, error)
        return {}
    finally:
        uri = None
        logging.disable(previous)
