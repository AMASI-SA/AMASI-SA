#!/usr/bin/env python3
"""Check Mezan PRODUCT_COMMERCIAL readiness without changing configuration.

Offline by default. ``--probe`` sends one signed, bounded read to the fixed
production origin; the service's nonce/rate counters are its only writes.
Supply 1..5 product IDs already observed by the operator. No server import,
database connection, refresh, order, cost, or deployment operation is used.

JSON output contains status codes and counts, never credentials, owners,
product IDs, source values, response bodies, or exception messages. ``as_of``
proves freshness of the response envelope only. Source freshness is enforced
by the published service projection, which may legitimately return unknowns.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import ssl
import stat
import sys
import urllib.error
import urllib.request


ORIGIN = "https://mezansalla.com"
PATH = "/api/internal/whatsapp/product-commercial/read"
URL = ORIGIN + PATH
SCHEMA = "whatsapp_product_commercial_advisory_v1"
MAX_RESPONSE_BYTES = 32_768
MAX_ENV_BYTES = 1_048_576
TIMEOUT_SECONDS = 10
MAX_ENVELOPE_AGE_SECONDS = 300
MAX_CLOCK_SKEW_SECONDS = 30
ID = re.compile(r"[1-9][0-9]{0,15}\Z", re.ASCII)
KEY_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z", re.ASCII)
NONCE = re.compile(r"[A-Za-z0-9_-]{22,96}\Z", re.ASCII)
PREFIX = "AMASI_WHATSAPP_"
SALES_SCOPES = ("COMMERCIAL", "OFFER_ECONOMICS", "PRODUCT_COMMERCIAL")
# OUTCOME uses its own proof key even when that optional feature is disabled.
KEY_SCOPES = ("STAGE",) + SALES_SCOPES + ("OUTCOME",)
STAGE_FLAGS = ("ORDER_STAGE", "CATALOG", "ORDER_STAGE_ATTESTED", "SENDER_ORDERS")
KNOWN_FIELDS = frozenset(
    ["MONGO_URL", "DB_NAME"]
    + [PREFIX + scope + "_" + field for scope in KEY_SCOPES
       for field in ("KEY_ID", "KEY_HEX", "OWNER_ID")]
    + [PREFIX + scope + "_ENABLED" for scope in SALES_SCOPES + STAGE_FLAGS]
)
WINDOWS = frozenset(("7", "30", "90"))
MARGINS = frozenset(("positive", "negative", "break_even", "unknown"))
STOCK = frozenset(("observed_positive", "observed_zero", "unknown"))
TRENDS = frozenset(("higher_recent_rate", "lower_recent_rate", "similar_rate", "unknown"))
BASES = frozenset(("selected_status_not_paid_net",
                   "dashboard_financial_cohort_not_paid_net",
                   "native_inventory_only_not_sales"))
STOCK_BASES = frozenset(("native_inventory_observation_not_saleability",
                         "native_catalog_inventory_observation_not_saleability"))
ROW_REQUIRED = frozenset(("product_id", "sales_history_basis", "observed_sales_windows",
                          "recent_sales_rate", "physical_stock_signal",
                          "saleability_verified", "profit_verified", "can_commit_offer"))
ROW_OPTIONAL = frozenset(("history_observation_basis", "reported_margin_before_other_costs_by_window",
                          "reported_30d_margin_before_other_costs", "physical_stock_basis",
                          "observed_stock_age_days", "stock_age_basis"))
SAFE_CODES = frozenset((
    "env_file_requires_python_dotenv", "env_file_not_safe_regular_file", "env_file_too_large",
    "env_file_parse_failed", "env_file_unreadable_or_invalid", "redirect_rejected",
    "destination_rejected", "response_too_large", "response_invalid_json",
    "advisory_contract_invalid", "response_transport_invalid", "route_authentication_rejected",
    "route_not_available", "route_http_error", "response_headers_invalid",
    "response_content_type_invalid", "response_cache_policy_invalid", "response_size_invalid",
    "response_binding_invalid", "response_time_invalid", "response_envelope_stale",
    "response_product_coverage_invalid", "probe_clock_invalid", "probe_nonce_invalid",
    "invalid_arguments", "product_ids_require_probe",
))


class SafeProblem(Exception):
    """Only fixed, non-sensitive reason codes may be constructed here."""


@dataclass(frozen=True)
class HTTPResult:
    status: int
    headers: dict
    body: bytes


def _report():
    return {
        "schema": "whatsapp_product_connection_check_v1",
        "config_valid": False,
        "product_commercial_enabled": False,
        "env_overlay_conflict": False,
        "probed": False,
        "route_authenticated": None,
        "contract_valid": None,
        "response_envelope_fresh": None,
        "data_ready": False,
        "coverage_complete": False,
        "requested_product_count": 0,
        "covered_product_count": 0,
        "missing_product_count": 0,
        "useful_product_count": 0,
        "unknown_only_product_count": 0,
        "source_freshness": "enforced_by_service_projection_not_response_as_of",
        "state": "config_invalid",
        "issues": [],
    }


def load_environment(environ, env_file=None):
    """Return relevant settings, preserving dotenv's override=False semantics.

No process-environment mutation occurs. Expansion matches python-dotenv:
previous file assignments are visible, but existing process values win. Only
known integration settings survive into the returned mapping. File parsing
errors and paths are never written to output.
    """
    selected = {name: environ[name] for name in KNOWN_FIELDS if name in environ}
    disabled = environ.get("PYTHON_DOTENV_DISABLED", "")
    if env_file is None or (type(disabled) is str and disabled.casefold() in {"1", "true", "t", "yes", "y"}):
        return selected, False
    try:
        from dotenv.parser import parse_stream
        from dotenv.variables import parse_variables
    except ImportError:
        raise SafeProblem("env_file_requires_python_dotenv") from None
    fd = None
    try:
        fd = os.open(env_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022 or info.st_size > MAX_ENV_BYTES:
            raise SafeProblem("env_file_not_safe_regular_file")
        with os.fdopen(fd, "rb") as source:
            fd = None
            content = source.read(MAX_ENV_BYTES + 1)
        if len(content) > MAX_ENV_BYTES:
            raise SafeProblem("env_file_too_large")
        resolved = {}
        for binding in parse_stream(io.StringIO(content.decode("utf-8"))):
            if binding.error:
                raise SafeProblem("env_file_parse_failed")
            if binding.key is None:
                continue
            value = binding.value
            if value is not None:
                expansion = dict(resolved)
                expansion.update(environ)
                value = "".join(atom.resolve(expansion) for atom in parse_variables(value))
            resolved[binding.key] = value
        conflict = any(name in environ and value is not None and environ[name] != value
                       for name, value in resolved.items() if name in KNOWN_FIELDS)
        for name, value in resolved.items():
            if name in KNOWN_FIELDS and name not in selected and value is not None:
                selected[name] = value
        return selected, conflict
    except SafeProblem:
        raise
    except (OSError, UnicodeError, ValueError, TypeError):
        raise SafeProblem("env_file_unreadable_or_invalid") from None
    finally:
        if fd is not None:
            os.close(fd)


def check_configuration(environ):
    """Validate activation prerequisites without inspecting external systems.

Configured disabled scopes participate in key/ID separation. A disabled
PRODUCT_COMMERCIAL scope is not a ready activation configuration. Missing
database settings cannot prove a valid mount; no database connection is made.
    """
    result = _report()
    errors = set()
    flags = {}
    for scope in SALES_SCOPES + STAGE_FLAGS:
        value = environ.get(PREFIX + scope + "_ENABLED", "0")
        if type(value) is not str or value not in ("0", "1"):
            errors.add("invalid_enabled_flag")
        flags[scope] = value == "1"
    result["product_commercial_enabled"] = flags["PRODUCT_COMMERCIAL"]
    if not flags["PRODUCT_COMMERCIAL"]:
        errors.add("product_commercial_disabled")
    if flags["ORDER_STAGE"] and flags["ORDER_STAGE_ATTESTED"]:
        errors.add("conflicting_stage_modes")
    if flags["SENDER_ORDERS"] and not flags["ORDER_STAGE_ATTESTED"]:
        errors.add("sender_orders_requires_attested_stage")
    for name in ("MONGO_URL", "DB_NAME"):
        if type(environ.get(name)) is not str or not environ[name].strip():
            errors.add("database_configuration_missing")
    key_values, key_ids, owners = set(), set(), set()
    for scope in KEY_SCOPES:
        prefix = PREFIX + scope + "_"
        required = (any(flags[x] for x in STAGE_FLAGS) if scope == "STAGE"
                    else flags.get(scope, False))
        for suffix in ("OWNER_ID", "KEY_ID", "KEY_HEX"):
            value = environ.get(prefix + suffix, "")
            if type(value) is not str:
                errors.add("invalid_scope_configuration")
                continue
            if not value:
                if required:
                    errors.add("enabled_scope_configuration_missing")
                continue
            if suffix == "OWNER_ID":
                if not 1 <= len(value) <= 200 or any(ord(c) < 32 for c in value):
                    errors.add("invalid_owner_configuration")
                owners.add(value)
            elif suffix == "KEY_ID":
                if KEY_ID.fullmatch(value) is None:
                    errors.add("invalid_scope_key_id")
                if value in key_ids:
                    errors.add("scope_key_ids_not_distinct")
                key_ids.add(value)
            else:
                try:
                    secret = bytes.fromhex(value)
                except ValueError:
                    errors.add("invalid_scope_key_hex")
                    continue
                if not 32 <= len(secret) <= 128:
                    errors.add("invalid_scope_key_length")
                if secret in key_values:
                    errors.add("scope_keys_not_distinct")
                key_values.add(secret)
    if len(owners) > 1:
        errors.add("scope_owners_do_not_match")
    result["issues"] = sorted(errors)
    result["config_valid"] = not errors
    result["state"] = "not_probed" if not errors else "config_invalid"
    return result


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SafeProblem("redirect_rejected")


def _https_transport(*, url, body, headers, timeout):
    if url != URL:
        raise SafeProblem("destination_rejected")
    # Disable ambient proxy handlers; never forward the signed request to a
    # caller-selected endpoint. Default TLS context checks hostname and CA.
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    request = urllib.request.Request(URL, data=body, headers=headers, method="POST")
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.geturl() != URL:
                raise SafeProblem("destination_rejected")
            payload = response.read(MAX_RESPONSE_BYTES + 1)
            if len(payload) > MAX_RESPONSE_BYTES:
                raise SafeProblem("response_too_large")
            return HTTPResult(response.status, dict(response.headers), payload)
    except urllib.error.HTTPError as exc:
        # Do not read or report error bodies, reason strings, or Location.
        status = exc.code
        exc.close()
        if 300 <= status < 400:
            raise SafeProblem("redirect_rejected") from None
        return HTTPResult(status, {}, b"")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SafeProblem("response_invalid_json")
        result[key] = value
    return result


def _invalid_constant(value):
    raise SafeProblem("response_invalid_json")


def _validate_row(row):
    if (type(row) is not dict or not ROW_REQUIRED <= row.keys()
            or not row.keys() <= ROW_REQUIRED | ROW_OPTIONAL
            or type(row["product_id"]) is not str or ID.fullmatch(row["product_id"]) is None
            or type(row["sales_history_basis"]) is not str or row["sales_history_basis"] not in BASES
            or type(row["recent_sales_rate"]) is not str or row["recent_sales_rate"] not in TRENDS
            or type(row["physical_stock_signal"]) is not str or row["physical_stock_signal"] not in STOCK
            or any(row[key] is not False for key in ("saleability_verified", "profit_verified", "can_commit_offer"))):
        raise SafeProblem("advisory_contract_invalid")
    windows = row["observed_sales_windows"]
    if (type(windows) is not dict or set(windows) != WINDOWS
            or any(type(v) is not str or v not in ("observed", "unknown") for v in windows.values())):
        raise SafeProblem("advisory_contract_invalid")
    if row["recent_sales_rate"] != "unknown" and any(windows[k] != "observed" for k in ("7", "30")):
        raise SafeProblem("advisory_contract_invalid")
    basis = row["sales_history_basis"]
    by_window = row.get("reported_margin_before_other_costs_by_window")
    history_basis = row.get("history_observation_basis")
    if "reported_margin_before_other_costs_by_window" in row or "history_observation_basis" in row:
        if (basis != "dashboard_financial_cohort_not_paid_net"
                or history_basis != "independent_completed_windows_not_common_revision"
                or type(by_window) is not dict or not by_window or not by_window.keys() <= WINDOWS
                or any(type(v) is not str or v not in MARGINS or windows[k] != "observed"
                       for k, v in by_window.items())):
            raise SafeProblem("advisory_contract_invalid")
    if "reported_30d_margin_before_other_costs" in row:
        margin = row["reported_30d_margin_before_other_costs"]
        if type(margin) is not str or margin not in MARGINS:
            raise SafeProblem("advisory_contract_invalid")
        if by_window is not None and "30" in by_window and by_window["30"] != margin:
            raise SafeProblem("advisory_contract_invalid")
    if basis == "dashboard_financial_cohort_not_paid_net":
        observed = {k for k, value in windows.items() if value == "observed"}
        independent = bool(observed & {"7", "90"})
        if (not observed or row["recent_sales_rate"] != "unknown"
                or ("30" in observed) != ("reported_30d_margin_before_other_costs" in row)
                or independent != (by_window is not None)
                or (by_window is not None and set(by_window) != observed)):
            raise SafeProblem("advisory_contract_invalid")
    if "physical_stock_basis" in row:
        value = row["physical_stock_basis"]
        if type(value) is not str or value not in STOCK_BASES:
            raise SafeProblem("advisory_contract_invalid")
    if "observed_stock_age_days" in row or "stock_age_basis" in row:
        age = row.get("observed_stock_age_days")
        if (type(age) is not int or not 0 <= age <= 36500
                or row.get("stock_age_basis") != "original_posted_intake_weighted_available_units"
                or row["physical_stock_signal"] != "observed_positive"
                or "physical_stock_basis" not in row):
            raise SafeProblem("advisory_contract_invalid")
    if basis == "native_inventory_only_not_sales" and (
            any(v != "unknown" for v in windows.values()) or row["recent_sales_rate"] != "unknown"
            or row.get("physical_stock_basis") != "native_catalog_inventory_observation_not_saleability"
            or any(k in row for k in ("history_observation_basis", "reported_30d_margin_before_other_costs",
                                      "reported_margin_before_other_costs_by_window"))):
        raise SafeProblem("advisory_contract_invalid")
    return (any(v == "observed" for v in windows.values())
            or row["physical_stock_signal"] != "unknown"
            or row.get("reported_30d_margin_before_other_costs", "unknown") != "unknown")


def _validate_response(response, *, digest, product_ids, now, result):
    if type(response) is not HTTPResult or type(response.status) is not int:
        raise SafeProblem("response_transport_invalid")
    if response.status != 200:
        if response.status in (401, 403):
            raise SafeProblem("route_authentication_rejected")
        if response.status == 404:
            raise SafeProblem("route_not_available")
        if 300 <= response.status < 400:
            raise SafeProblem("redirect_rejected")
        raise SafeProblem("route_http_error")
    if type(response.headers) is not dict or any(type(k) is not str or type(v) is not str
                                               for k, v in response.headers.items()):
        raise SafeProblem("response_headers_invalid")
    headers = {k.lower(): v for k, v in response.headers.items()}
    if headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise SafeProblem("response_content_type_invalid")
    if "no-store" not in [x.strip().lower() for x in headers.get("cache-control", "").split(",")]:
        raise SafeProblem("response_cache_policy_invalid")
    if type(response.body) is not bytes or not 0 < len(response.body) <= MAX_RESPONSE_BYTES:
        raise SafeProblem("response_size_invalid")
    try:
        payload = json.loads(response.body.decode("utf-8"), object_pairs_hook=_unique,
                             parse_constant=_invalid_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise SafeProblem("response_invalid_json") from None
    if (type(payload) is not dict or set(payload) != {"schema", "request_digest", "as_of", "status", "products"}
            or payload["schema"] != SCHEMA or type(payload["request_digest"]) is not str
            or not hmac.compare_digest(payload["request_digest"], digest)):
        raise SafeProblem("response_binding_invalid")
    try:
        raw_time = payload["as_of"]
        if type(raw_time) is not str or len(raw_time) > 64:
            raise ValueError
        stamp = datetime.fromisoformat(raw_time.replace("Z", "+00:00"))
        if stamp.utcoffset() is None:
            raise ValueError
        age = (now - stamp.astimezone(timezone.utc)).total_seconds()
    except (ValueError, TypeError, OverflowError):
        raise SafeProblem("response_time_invalid") from None
    fresh = -MAX_CLOCK_SKEW_SECONDS <= age <= MAX_ENVELOPE_AGE_SECONDS
    result["response_envelope_fresh"] = fresh
    if not fresh:
        raise SafeProblem("response_envelope_stale")
    products, status = payload["products"], payload["status"]
    if (type(products) is not list or len(products) > len(product_ids)
            or type(status) is not str or status not in ("advisory_only", "unavailable")
            or (status == "unavailable" and products) or (status == "advisory_only" and not products)):
        raise SafeProblem("advisory_contract_invalid")
    seen, useful = set(), 0
    for row in products:
        has_evidence = _validate_row(row)
        pid = row["product_id"]
        if pid not in product_ids or pid in seen:
            raise SafeProblem("response_product_coverage_invalid")
        seen.add(pid)
        useful += int(has_evidence)
    complete = len(seen) == len(product_ids)
    ready = complete and useful == len(product_ids)
    result.update(route_authenticated=True, contract_valid=True,
                  covered_product_count=len(seen), missing_product_count=len(product_ids) - len(seen),
                  useful_product_count=useful, unknown_only_product_count=len(seen) - useful,
                  coverage_complete=complete, data_ready=ready)
    if status == "unavailable":
        result.update(state="authenticated_data_unavailable", issues=["product_data_unavailable"])
    elif not complete:
        result.update(state="authenticated_partial_coverage", issues=["requested_products_missing"])
    elif not ready:
        result.update(state="authenticated_unknown_evidence", issues=["product_evidence_unknown"])
    else:
        result.update(state="ready", issues=[])


def probe_product_connection(environ, product_ids, *, transport=None, now=None, nonce_factory=None):
    """Perform at most one read. Injectable transport/clock are test seams only."""
    result = check_configuration(environ)
    if not result["config_valid"]:
        return result
    if (type(product_ids) not in (list, tuple) or not 1 <= len(product_ids) <= 5
            or any(type(pid) is not str or ID.fullmatch(pid) is None for pid in product_ids)
            or len(set(product_ids)) != len(product_ids)):
        result.update(state="probe_input_invalid", issues=["observed_product_ids_required"])
        return result
    result.update(requested_product_count=len(product_ids), missing_product_count=len(product_ids))
    try:
        request_time = now if now is not None else datetime.now(timezone.utc)
        if not isinstance(request_time, datetime) or request_time.utcoffset() is None:
            raise SafeProblem("probe_clock_invalid")
        timestamp = str(int(request_time.timestamp()))
        if re.fullmatch(r"[0-9]{10,11}", timestamp, re.ASCII) is None:
            raise SafeProblem("probe_clock_invalid")
        nonce = (nonce_factory or (lambda: secrets.token_urlsafe(24)))()
        if type(nonce) is not str or NONCE.fullmatch(nonce) is None:
            raise SafeProblem("probe_nonce_invalid")
        body = json.dumps({"action": "read", "product_ids": list(product_ids)},
                          separators=(",", ":"), ensure_ascii=True).encode("ascii")
        digest = hashlib.sha256(body).hexdigest()
        key_id = environ[PREFIX + "PRODUCT_COMMERCIAL_KEY_ID"]
        key = bytes.fromhex(environ[PREFIX + "PRODUCT_COMMERCIAL_KEY_HEX"])
        message = "\n".join(("POST", PATH, timestamp, nonce, key_id, digest)).encode("ascii")
        signature = hmac.new(key, message, hashlib.sha256).hexdigest()
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "Cache-Control": "no-store", "User-Agent": "mezan-commercial-readiness/1",
                   "x-amasi-timestamp": timestamp, "x-amasi-nonce": nonce,
                   "x-amasi-key-id": key_id, "x-amasi-signature": signature}
        result.update(probed=True, route_authenticated=False, contract_valid=False)
        response = (transport or _https_transport)(url=URL, body=body, headers=headers, timeout=TIMEOUT_SECONDS)
        response_time = now if now is not None else datetime.now(timezone.utc)
        _validate_response(response, digest=digest, product_ids=product_ids, now=response_time, result=result)
    except SafeProblem as exc:
        # SafeProblem instances come only from local validation, except a test
        # transport seam. Restrict output even if that seam raises arbitrary text.
        code = str(exc)
        if code not in SAFE_CODES:
            code = "probe_failed"
        result.update(state="probe_rejected", issues=[code])
    except Exception:
        result.update(state="probe_failed", issues=["probe_transport_or_validation_failed"])
    return result


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes user-provided values; never echo secrets.
        raise SafeProblem("invalid_arguments")


def main(argv=None, *, environ=None, transport=None, stdout=None):
    output = stdout if stdout is not None else sys.stdout
    parser = _ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--env-file", metavar="PATH", help="optional private dotenv file; process values win")
    parser.add_argument("--probe", action="store_true", help="send one signed production advisory read")
    parser.add_argument("--product-id", action="append", default=[], metavar="OBSERVED_ID",
                        help="previously observed product ID; repeat for 1..5 IDs, never printed")
    try:
        args = parser.parse_args(argv)
        effective, conflict = load_environment(os.environ if environ is None else environ, args.env_file)
        if args.product_id and not args.probe:
            raise SafeProblem("product_ids_require_probe")
        result = (probe_product_connection(effective, args.product_id, transport=transport)
                  if args.probe else check_configuration(effective))
        result["env_overlay_conflict"] = conflict
        if conflict:
            result["issues"].append("process_environment_overrides_file")
        disabled = (os.environ if environ is None else environ).get("PYTHON_DOTENV_DISABLED", "")
        if args.env_file is not None and type(disabled) is str and disabled.casefold() in {"1", "true", "t", "yes", "y"}:
            result["issues"].append("env_file_disabled_by_process")
    except SafeProblem as exc:
        result = _report()
        result["issues"] = [str(exc) if str(exc) in SAFE_CODES else "configuration_read_failed"]
    except Exception:
        result = _report()
        result["issues"] = ["configuration_read_failed"]
    output.write(json.dumps(result, sort_keys=True, separators=(",", ":")) + "\n")
    if not result["config_valid"] or result["state"] in ("probe_input_invalid", "probe_rejected", "probe_failed"):
        return 2
    if result["probed"] and not result["data_ready"]:
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
