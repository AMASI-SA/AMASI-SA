#!/usr/bin/env python3
"""Read-only deployment gate for the opt-in Mezan product MCP extension.

Credentials are read only from MEZAN_MCP_BEARER_TOKEN. This script never calls
preview, execute, reconcile, or a provider mutation. Catalog visibility does
not establish permission to write or prove that a provider write would succeed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request


READ_SCOPE = "mezan:products:read"
WRITE_SCOPE = "mezan:products:write"
READ_NAMES = frozenset({"mezan_products_capabilities", "mezan_search_products", "mezan_get_product",
                        "mezan_product_categories", "mezan_product_variants", "mezan_product_offers",
                        "mezan_product_proposal"})
WRITE_NAMES = frozenset({"mezan_product_preview", "mezan_product_option_values_preview", "mezan_product_option_manage_preview", "mezan_product_execute", "mezan_product_reconcile", "mezan_product_upload_file_image", "mezan_product_file_image_receipt"})
ALLOWED_READ_CALLS = frozenset({"mezan_products_capabilities", "mezan_search_products", "mezan_get_product"})
OPEN_WORLD_NAMES = frozenset({"mezan_get_product", "mezan_product_categories", "mezan_product_variants",
                              "mezan_product_offers", *WRITE_NAMES})
IDENTIFIER = {"type": "string", "minLength": 1, "maxLength": 128, "pattern": "^[A-Za-z0-9][A-Za-z0-9_.:-]*$"}
PROPOSAL_ID = {"type": "string", "minLength": 32, "maxLength": 32, "pattern": "^[a-f0-9]{32}$"}
PAGE = {"type": "integer", "minimum": 1, "maximum": 10000, "default": 1}
LIMIT = {"type": "integer", "minimum": 1, "maximum": 50, "default": 25}
MAX_RESPONSE_BYTES = 1024 * 1024
# The full reviewed schema is pinned without prose annotations. The simulated
# HTTP tests use actual descriptors, so a contract change requires reviewing and
# updating this digest; the deployment runner needs no backend dependencies.
PREVIEW_SCHEMA_SHA256 = "b69fd1a8c7f5335b2f9a51b9f135fed0ad345263035d7b1b878c9e882cfd440c"


class VerificationError(RuntimeError):
    """A safe, fixed diagnostic without remote bodies or credentials."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, newurl):
        return None


def _https_url(value, *, endpoint=False):
    if not isinstance(value, str) or not value or value != value.strip() or any(ord(c) < 32 for c in value):
        raise VerificationError("A canonical HTTPS URL is required")
    try:
        parsed = urllib.parse.urlparse(value)
        port = parsed.port
    except ValueError:
        raise VerificationError("A canonical HTTPS URL is required") from None
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or port not in (None, 443)):
        raise VerificationError("A canonical HTTPS URL is required")
    if endpoint and parsed.path.rstrip("/") != "/api/ai/mcp":
        raise VerificationError("The endpoint must end with /api/ai/mcp")
    return value.rstrip("/") if endpoint else value


def _request_json(url, *, token="", payload=None):
    _https_url(url)
    headers = {"Accept": "application/json", "User-Agent": "mezan-products-read-verifier/1.0"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if payload is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, method="POST" if payload is not None else "GET", headers=headers,
                                     data=json.dumps(payload).encode() if payload is not None else None)
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    try:
        response = opener.open(request, timeout=20)
    except urllib.error.HTTPError as exc:
        response = exc
    except (OSError, ValueError):
        raise VerificationError("HTTPS request failed; response details were withheld") from None
    try:
        status = int(response.status)
        if 300 <= status < 400:
            raise VerificationError("HTTP redirects are not permitted by the verifier")
        content_type = response.headers.get("Content-Type", "").lower()
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    finally:
        response.close()
    if len(raw) > MAX_RESPONSE_BYTES:
        raise VerificationError("HTTP response exceeded the verification size bound")
    if "application/json" not in content_type:
        raise VerificationError("HTTP response was not JSON")
    try:
        body = json.loads(raw)
    except (UnicodeError, ValueError):
        raise VerificationError("HTTP response contained invalid JSON") from None
    if not isinstance(body, dict):
        raise VerificationError("HTTP response had an invalid JSON object shape")
    return status, body


def _rpc(endpoint, token, request_id, method, params=None):
    # Defense in depth: callers cannot turn this deployment gate into an action
    # runner even if a discovered description asks for a write or a reconcile.
    if method not in {"initialize", "tools/list", "tools/call"}:
        raise VerificationError("The verifier rejected a non-read MCP method")
    if method == "tools/call" and (params or {}).get("name") not in ALLOWED_READ_CALLS:
        raise VerificationError("The verifier rejected a non-read tool invocation")
    status, body = _request_json(endpoint, token=token, payload={"jsonrpc": "2.0", "id": request_id,
                                                               "method": method, "params": params or {}})
    if (status != 200 or body.get("jsonrpc") != "2.0" or type(body.get("id")) is not int
            or body.get("id") != request_id or "error" in body):
        raise VerificationError("MCP read request failed; remote error details were withheld")
    result = body.get("result")
    if not isinstance(result, dict):
        raise VerificationError("MCP read request returned an invalid result")
    return result


def _schema(properties=None, required=None):
    return {"type": "object", "properties": properties or {}, "required": required or [], "additionalProperties": False}


EXPECTED_INPUTS = {
    "mezan_products_capabilities": _schema(),
    "mezan_search_products": _schema({"query": {"type": "string", "maxLength": 200, "default": ""},
        "status": {"type": "string", "enum": ["all", "sale", "hidden", "out"], "default": "all"},
        "category_id": {"type": "string", "pattern": "^[0-9]{1,30}$"},
        "offset": {"type": "integer", "minimum": 0, "maximum": 100000, "default": 0}, "limit": LIMIT}),
    "mezan_get_product": _schema({"product_id": IDENTIFIER,
        "source": {"type": "string", "enum": ["mezan", "salla"], "default": "mezan"}}, ["product_id"]),
    "mezan_product_categories": _schema({"page": PAGE, "limit": LIMIT}),
    "mezan_product_variants": _schema({"product_id": IDENTIFIER, "page": PAGE, "limit": LIMIT}, ["product_id"]),
    "mezan_product_offers": _schema({"offer_id": {"type": "string", "pattern": "^[0-9]{1,30}$"}, "page": PAGE, "limit": LIMIT}),
    "mezan_product_proposal": _schema({"proposal_id": PROPOSAL_ID}, ["proposal_id"]),
    "mezan_product_option_values_preview": _schema({
        "product_id": {"type": "string", "pattern": "^[1-9][0-9]{0,29}$"},
        "option_id": {"type": "string", "pattern": "^[1-9][0-9]{0,29}$"},
        "value_names": {"type": "array", "minItems": 1, "maxItems": 100,
                        "items": {"type": "string", "minLength": 1, "maxLength": 100}},
        "option_name": {"type": "string", "minLength": 1, "maxLength": 100},
        "idempotency_key": {"type": "string", "minLength": 8, "maxLength": 128,
                            "pattern": "^[A-Za-z0-9_-]+$"}},
        ["product_id", "option_id", "value_names", "idempotency_key"]),
    "mezan_product_option_manage_preview": _schema({
        "mode": {"type": "string", "enum": ["create", "update", "delete"]},
        "product_id": {"type": "string", "pattern": "^[1-9][0-9]{0,29}$"},
        "option_id": {"type": "string", "pattern": "^[1-9][0-9]{0,29}$"},
        "option_name": {"type": "string", "minLength": 1, "maxLength": 100},
        "required": {"type": "boolean"},
        "value_names": {"type": "array", "minItems": 1, "maxItems": 100,
                        "items": {"type": "string", "minLength": 1, "maxLength": 100}},
        "value_prices": {"type": "array", "minItems": 1, "maxItems": 100,
                         "items": {"type": "number", "minimum": 0, "maximum": 100000000}},
        "idempotency_key": {"type": "string", "minLength": 8, "maxLength": 128,
                            "pattern": "^[A-Za-z0-9_-]+$"}},
        ["mode", "product_id", "idempotency_key"]),
    "mezan_product_reconcile": _schema({"proposal_id": PROPOSAL_ID}, ["proposal_id"]),
    "mezan_product_upload_file_image": _schema({
        "product_id": {"type": "string", "pattern": "^[1-9][0-9]{0,29}$"},
        "file": {"type": "object", "properties": {
            "download_url": {"type": "string"}, "file_id": {"type": "string"},
            "mime_type": {"type": "string"}, "file_name": {"type": "string"}},
            "required": ["download_url", "file_id"], "additionalProperties": False},
        "alt": {"type": "string", "maxLength": 250, "default": ""},
        "sort": {"type": "integer", "minimum": 0, "maximum": 10, "default": 1},
        "is_main": {"type": "boolean", "default": False},
        "idempotency_key": {"type": "string", "minLength": 8, "maxLength": 128, "pattern": "^[A-Za-z0-9_-]+$"}},
        ["product_id", "file", "idempotency_key"]),
    "mezan_product_file_image_receipt": _schema({
        "product_id": {"type": "string", "pattern": "^[1-9][0-9]{0,29}$"},
        "idempotency_key": {"type": "string", "minLength": 8, "maxLength": 128, "pattern": "^[A-Za-z0-9_-]+$"}},
        ["product_id", "idempotency_key"]),
    "mezan_product_execute": _schema({"proposal_id": PROPOSAL_ID,
        "confirmation_digest": {"type": "string", "pattern": "^[a-f0-9]{64}$", "minLength": 64, "maxLength": 64}},
        ["proposal_id", "confirmation_digest"]),
}


def _schema_contract(value):
    """Remove schema prose, preserving properties named title or description."""
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if key in {"title", "description", "examples", "$comment"}:
            continue
        if key in {"properties", "$defs", "definitions", "patternProperties", "dependentSchemas"} and isinstance(item, dict):
            result[key] = {name: _schema_contract(child) for name, child in item.items()}
        elif key in {"anyOf", "oneOf", "allOf", "prefixItems"} and isinstance(item, list):
            result[key] = [_schema_contract(child) for child in item]
        elif key in {"items", "additionalProperties", "contains", "propertyNames", "not", "if", "then", "else", "unevaluatedProperties"}:
            result[key] = _schema_contract(item)
        else:
            result[key] = item
    return result


def _schema_digest(value):
    return hashlib.sha256(json.dumps(_schema_contract(value), sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _verify_catalog(result, write_catalog):
    tools = result.get("tools")
    if not isinstance(tools, list) or result.get("nextCursor"):
        raise VerificationError("Public tool catalog must be a complete list")
    if any(not isinstance(tool, dict) or not isinstance(tool.get("name"), str) for tool in tools):
        raise VerificationError("Public tool catalog has an invalid descriptor")
    names = [tool["name"] for tool in tools]
    if len(names) != len(set(names)):
        raise VerificationError("Public tool catalog has duplicate names")
    expected = READ_NAMES | (WRITE_NAMES if write_catalog else set())
    product_names = {name for name in names if name in READ_NAMES or name.startswith(("mezan_product_", "mezan_products_"))}
    if product_names != expected:
        raise VerificationError("Public product tools do not match the selected catalog mode")
    for tool in tools:
        name = tool["name"]
        if name not in expected:
            continue
        if not all(isinstance(tool.get(key), str) and tool[key].strip() for key in ("title", "description")):
            raise VerificationError("Product descriptor omitted its public documentation")
        schema = tool.get("inputSchema")
        if ((name == "mezan_product_preview" and _schema_digest(schema) != PREVIEW_SCHEMA_SHA256)
                or (name != "mezan_product_preview" and _schema_digest(schema) != _schema_digest(EXPECTED_INPUTS[name]))):
            raise VerificationError("Product input schema differs from the reviewed contract")
        if _schema_digest(tool.get("outputSchema")) != _schema_digest({"type": "object", "additionalProperties": True}):
            raise VerificationError("Product output schema differs from the reviewed contract")
        annotations = {"readOnlyHint": name not in WRITE_NAMES, "destructiveHint": name in {"mezan_product_execute", "mezan_product_upload_file_image"},
                       "idempotentHint": True, "openWorldHint": name in OPEN_WORLD_NAMES}
        if (tool.get("annotations") != annotations
                or any(type(tool["annotations"].get(key)) is not bool for key in annotations)):
            raise VerificationError("Product tool effect annotations differ from the reviewed contract")
        scopes = ["mezan:read", READ_SCOPE] + ([WRITE_SCOPE] if name in WRITE_NAMES else [])
        security = [{"type": "oauth2", "scopes": scopes}]
        if tool.get("securitySchemes") != security or (tool.get("_meta") or {}).get("securitySchemes") != security:
            raise VerificationError("Product tool OAuth metadata differs from the reviewed contract")
        file_params = (tool.get("_meta") or {}).get("openai/fileParams")
        expected_file_params = ["file"] if name == "mezan_product_upload_file_image" else None
        if file_params != expected_file_params:
            raise VerificationError("Product file attachment metadata differs from the reviewed contract")
    return len(expected)


def _unauthenticated_boundary(endpoint, name, request_id, product_id=""):
    arguments = {"limit": 1} if name == "mezan_search_products" else {}
    if name == "mezan_get_product":
        arguments = {"product_id": product_id or "mcp-verifier-probe", "source": "salla"}
    result = _rpc(endpoint, "", request_id, "tools/call", {"name": name, "arguments": arguments})
    if (set(result) != {"content", "isError", "_meta"} or result.get("isError") is not True
            or result.get("content") != [{"type": "text", "text": "Authentication is required to call this Mezan tool."}]
            or not isinstance(result.get("_meta"), dict) or set(result["_meta"]) != {"mcp/www_authenticate"}):
        raise VerificationError("Unauthenticated product call exposed data or omitted the OAuth boundary")
    challenges = result["_meta"]["mcp/www_authenticate"]
    if not isinstance(challenges, list) or len(challenges) != 1 or not isinstance(challenges[0], str):
        raise VerificationError("Unauthenticated product call omitted one OAuth challenge")
    match = re.fullmatch(r'Bearer resource_metadata="([^"]+)", scope="mezan:read", error="invalid_token", error_description="Authenticate with OAuth and grant the mezan:read scope\."', challenges[0])
    if not match:
        raise VerificationError("Product OAuth challenge did not match the reviewed boundary")
    url = _https_url(match.group(1))
    if urllib.parse.urlparse(url).netloc != urllib.parse.urlparse(endpoint).netloc:
        raise VerificationError("Product OAuth challenge points outside the resource origin")
    return url


def _verify_metadata(endpoint, advertised_url, write_catalog):
    parsed = urllib.parse.urlparse(endpoint)
    origin = parsed.scheme + "://" + parsed.netloc
    urls = list(dict.fromkeys([advertised_url, origin + "/.well-known/oauth-protected-resource",
                              origin + "/api/.well-known/oauth-protected-resource"]))
    metadata = None
    for url in urls:
        status, document = _request_json(url)
        if status != 200 or (metadata is not None and document != metadata):
            raise VerificationError("Protected-resource metadata aliases are unavailable or inconsistent")
        metadata = document
    scopes = metadata.get("scopes_supported")
    if not isinstance(scopes, list) or any(not isinstance(scope, str) for scope in scopes) or len(set(scopes)) != len(scopes):
        raise VerificationError("Protected-resource metadata has invalid scopes")
    expected = {READ_SCOPE, WRITE_SCOPE} if write_catalog else {READ_SCOPE}
    if (metadata.get("resource") != endpoint or metadata.get("bearer_methods_supported") != ["header"]
            or "mezan:read" not in scopes or {scope for scope in scopes if scope.startswith("mezan:products:")} != expected):
        raise VerificationError("Protected-resource product policy differs from the selected catalog")
    issuers = metadata.get("authorization_servers")
    if not isinstance(issuers, list) or len(issuers) != 1:
        raise VerificationError("Protected-resource metadata must identify one authorization server")
    issuer = _https_url(issuers[0])
    parsed_issuer = urllib.parse.urlparse(issuer)
    candidates = list(dict.fromkeys([issuer.rstrip("/") + "/.well-known/openid-configuration",
        parsed_issuer.scheme + "://" + parsed_issuer.netloc + "/.well-known/oauth-authorization-server" + parsed_issuer.path.rstrip("/"),
        issuer.rstrip("/") + "/.well-known/oauth-authorization-server"]))
    discovery = None
    for url in candidates:
        try:
            status, document = _request_json(url)
        except VerificationError:
            continue
        if status == 200:
            discovery = document
            break
    if not discovery or discovery.get("issuer") != issuer:
        raise VerificationError("Authorization-server discovery did not confirm the exact issuer")
    for field in ("authorization_endpoint", "token_endpoint", "registration_endpoint"):
        _https_url(discovery.get(field))
    for field, required in (("response_types_supported", "code"), ("grant_types_supported", "authorization_code"),
                            ("code_challenge_methods_supported", "S256"), ("token_endpoint_auth_methods_supported", "none")):
        if not isinstance(discovery.get(field), list) or required not in discovery[field]:
            raise VerificationError("Authorization server did not confirm DCR, code flow, public clients and PKCE S256")


def _call_tool(endpoint, token, request_id, name, arguments=None):
    result = _rpc(endpoint, token, request_id, "tools/call", {"name": name, "arguments": arguments or {}})
    structured = result.get("structuredContent")
    content = result.get("content")
    if (result.get("isError") is not False or not isinstance(structured, dict)
            or not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict)
            or set(content[0]) != {"type", "text"} or content[0]["type"] != "text"):
        raise VerificationError("Authenticated product read returned an error or an invalid result shape")
    try:
        echoed = json.loads(content[0]["text"])
    except (TypeError, ValueError):
        raise VerificationError("Authenticated product read omitted matching structured output") from None
    if echoed != structured:
        raise VerificationError("Authenticated product read contained inconsistent output")
    return structured


def verify(endpoint, *, write_catalog=False, product_id=""):
    endpoint = _https_url(endpoint, endpoint=True)
    if product_id and (not isinstance(product_id, str) or len(product_id) > 128 or not re.fullmatch(IDENTIFIER["pattern"], product_id)):
        raise VerificationError("The optional product identifier has an invalid format")
    initialized = _rpc(endpoint, "", 1, "initialize")
    if (initialized.get("serverInfo", {}).get("name") != "Mezan MCP Gateway"
            or not isinstance(initialized.get("capabilities", {}).get("tools"), dict)):
        raise VerificationError("Public initialize did not confirm the expected MCP server")
    print("PASS public product MCP initialize")
    count = _verify_catalog(_rpc(endpoint, "", 2, "tools/list"), write_catalog)
    print("PASS exact product tool schemas, effect annotations and OAuth scope metadata")
    metadata_url = _unauthenticated_boundary(endpoint, "mezan_products_capabilities", 3)
    if _unauthenticated_boundary(endpoint, "mezan_search_products", 4) != metadata_url:
        raise VerificationError("Unauthenticated product tools disagree on OAuth metadata")
    if _unauthenticated_boundary(endpoint, "mezan_get_product", 8, product_id) != metadata_url:
        raise VerificationError("Unauthenticated product tools disagree on OAuth metadata")
    print("PASS unauthenticated product reads expose no catalog or account data")
    _verify_metadata(endpoint, metadata_url, write_catalog)
    print("PASS resource metadata aliases and OAuth authorization-code/PKCE discovery")
    token = os.environ.get("MEZAN_MCP_BEARER_TOKEN", "").strip()
    if not token or len(token) > 8192 or any(c.isspace() or ord(c) < 32 for c in token):
        raise VerificationError("Set a valid MEZAN_MCP_BEARER_TOKEN in the secure runner environment; command-line credentials are not accepted")
    capabilities = _call_tool(endpoint, token, 5, "mezan_products_capabilities")
    if (capabilities.get("source") != "mezan_native_products" or capabilities.get("owner_bound") is not True
            or type(capabilities.get("writes_available")) is not bool or type(capabilities.get("salla_connected")) is not bool
            or capabilities.get("stock_updates") is not False or capabilities.get("accounting_cost_updates") is not False
            or capabilities.get("creation_weight_unit") != "kg" or capabilities.get("special_offer_types") != ["buy_x_get_y"]
            or any(not isinstance(capabilities.get(key), list) or not capabilities[key]
                   or any(not isinstance(field, str) for field in capabilities[key]) for key in ("create_fields", "update_fields"))):
        raise VerificationError("Authenticated capabilities did not confirm the supported product and owner boundary")
    print("PASS authenticated product capabilities and owner binding")
    search = _call_tool(endpoint, token, 6, "mezan_search_products", {"query": "", "status": "all", "offset": 0, "limit": 1})
    items = search.get("items")
    if (search.get("source") != "mezan_saved_catalogue" or search.get("live_provider_read") is not False
            or not isinstance(items, list) or len(items) > 1 or any(not isinstance(item, dict) for item in items)
            or type(search.get("matches_total")) is not int or search["matches_total"] < len(items)
            or type(search.get("offset")) is not int or search["offset"] != 0 or type(search.get("complete")) is not bool
            or (search["complete"] and search.get("next_offset") is not None)
            or (not search["complete"] and (type(search.get("next_offset")) is not int or search["next_offset"] < 1))):
        raise VerificationError("Authenticated product search did not return bounded catalog evidence")
    print("PASS authenticated bounded saved-catalog search; product data withheld")
    if product_id:
        detail = _call_tool(endpoint, token, 7, "mezan_get_product", {"product_id": product_id, "source": "salla"})
        if (detail.get("source") != "salla_live" or not isinstance(detail.get("product"), dict)
                or type(detail["product"].get("id")) not in (str, int) or not str(detail["product"]["id"])
                or detail.get("details_complete") is not True
                or detail.get("embedded_variants_complete") is not False or detail.get("variants_tool") != "mezan_product_variants"):
            raise VerificationError("Authenticated product get did not confirm a live bounded provider read")
        print("PASS optional live product read; product identifier and body withheld")
    print("PASS product read checks; write readiness and provider mutations were not tested")
    return {"product_tool_count": count, "authenticated_reads_verified": True,
            "live_product_read_verified": bool(product_id), "write_catalog_visible": bool(write_catalog),
            "write_execution_tested": False, "provider_write_readiness_verified": False}


class SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's default error echoes unknown arguments, potentially a token.
        self.exit(2, "Invalid arguments; use --help. Supply credentials only through MEZAN_MCP_BEARER_TOKEN.\n")


def main():
    parser = SafeArgumentParser(description="Verify Mezan product discovery and authenticated reads without running product actions.")
    parser.add_argument("endpoint", help="Canonical HTTPS deployment URL ending in /api/ai/mcp")
    parser.add_argument("--write-catalog", action="store_true", help="Expect the ten-tool catalog; this does not execute writes or establish write readiness")
    parser.add_argument("--product-id", default="", help="Optional owned product identifier for one live Salla read; never printed")
    args = parser.parse_args()
    try:
        verify(args.endpoint, write_catalog=args.write_catalog, product_id=args.product_id)
    except VerificationError as exc:
        print("FAIL " + str(exc), file=sys.stderr)
        return 1
    except Exception:
        print("FAIL verification could not complete; sensitive details were withheld", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
