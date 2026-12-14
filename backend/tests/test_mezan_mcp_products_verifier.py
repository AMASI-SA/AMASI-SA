"""Deployment checks use simulated HTTP; no provider or deployment is contacted."""
import copy
import importlib.util
import io
import json
from pathlib import Path
import sys
import urllib.error

import pytest

from mezan_mcp.gateway import _tool
from mezan_mcp.products import descriptors


SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verify_mezan_mcp_products.py"
SPEC = importlib.util.spec_from_file_location("product_deployment_verifier", SCRIPT)
verifier = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verifier)

ENDPOINT = "https://store.example.test/api/ai/mcp"
ISSUER = "https://identity.example.test/"
TOKEN = "simulated-secret-bearer"
PRODUCT_ID = "sensitive-product-id"


class Response(io.BytesIO):
    def __init__(self, body, status=200, headers=None):
        super().__init__(json.dumps(body).encode())
        self.status = status
        self.headers = headers or {"Content-Type": "application/json"}


class Server:
    def __init__(self, tools, write_catalog):
        self.tools = tools
        self.calls = []
        self.leak_unauthenticated = False
        self.reject_authenticated = False
        self.redirect_authenticated = False
        self.challenge_origin = "https://store.example.test"
        scopes = ["mezan:read", "mezan:products:read", "mezan:finance:read", "mezan:google_ads:read"]
        if write_catalog:
            scopes.append("mezan:products:write")
        self.metadata = {"resource": ENDPOINT, "scopes_supported": scopes,
                         "bearer_methods_supported": ["header"], "authorization_servers": [ISSUER]}

    def open(self, request, timeout):
        headers = {key.lower(): value for key, value in request.header_items()}
        payload = json.loads(request.data) if request.data else None
        self.calls.append((request.full_url, request.get_method(), headers, payload))
        if request.get_method() == "GET":
            assert "authorization" not in headers
            if request.full_url.startswith("https://store.example.test/"):
                return Response(copy.deepcopy(self.metadata))
            assert request.full_url == ISSUER + ".well-known/openid-configuration"
            return Response({"issuer": ISSUER, "authorization_endpoint": ISSUER + "authorize",
                             "token_endpoint": ISSUER + "token", "registration_endpoint": ISSUER + "register",
                             "grant_types_supported": ["authorization_code"], "response_types_supported": ["code"],
                             "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["none"]})
        assert request.full_url == ENDPOINT
        method = payload["method"]
        result = None
        if method == "initialize":
            assert "authorization" not in headers
            result = {"serverInfo": {"name": "Mezan MCP Gateway", "version": "test"},
                      "protocolVersion": "2025-03-26", "capabilities": {"tools": {"listChanged": False}}}
        elif method == "tools/list":
            assert "authorization" not in headers
            result = {"tools": self.tools}
        else:
            assert method == "tools/call"
            name = payload["params"]["name"]
            assert name in {"mezan_products_capabilities", "mezan_search_products", "mezan_get_product"}, "Verifier attempted a non-read action"
            if "authorization" not in headers:
                challenge = ('Bearer resource_metadata="' + self.challenge_origin + '/.well-known/oauth-protected-resource", '
                             'scope="mezan:read", error="invalid_token", '
                             'error_description="Authenticate with OAuth and grant the mezan:read scope."')
                result = {"content": [{"type": "text", "text": "Authentication is required to call this Mezan tool."}],
                          "isError": True, "_meta": {"mcp/www_authenticate": [challenge]}}
                if self.leak_unauthenticated:
                    result["structuredContent"] = {"product_id": PRODUCT_ID}
            else:
                assert headers["authorization"] == "Bearer " + TOKEN
                if self.redirect_authenticated:
                    return Response({}, 302, {"Location": "https://other.example.test/"})
                if self.reject_authenticated:
                    return Response({"jsonrpc": "2.0", "id": payload["id"],
                                     "error": {"code": TOKEN, "message": PRODUCT_ID}})
                if name == "mezan_products_capabilities":
                    content = {"source": "mezan_native_products", "owner_bound": True, "writes_available": False,
                               "salla_connected": False, "provider_scopes": [], "creation_weight_unit": "kg",
                               "stock_updates": False, "accounting_cost_updates": False,
                               "special_offer_types": ["buy_x_get_y"], "create_fields": ["name", "description"],
                               "update_fields": ["name", "price"], "observed_at": "2026-12-12T12:00:00+00:00"}
                elif name == "mezan_search_products":
                    assert payload["params"]["arguments"] == {"query": "", "status": "all", "offset": 0, "limit": 1}
                    content = {"source": "mezan_saved_catalogue", "live_provider_read": False,
                               "items": [{"salla_product_id": PRODUCT_ID, "name": "Private catalogue name"}],
                               "matches_total": 1, "offset": 0, "next_offset": None, "complete": True,
                               "observed_at": "2026-12-12T12:00:00+00:00"}
                else:
                    assert payload["params"]["arguments"] == {"product_id": PRODUCT_ID, "source": "salla"}
                    content = {"source": "salla_live", "product": {"id": PRODUCT_ID, "name": "Private catalogue name"},
                               "details_complete": True, "embedded_variants_complete": False,
                               "variants_tool": "mezan_product_variants", "observed_at": "2026-12-12T12:00:00+00:00"}
                result = {"content": [{"type": "text", "text": json.dumps(content)}],
                          "structuredContent": content, "isError": False}
        return Response({"jsonrpc": "2.0", "id": payload["id"], "result": result})


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("MEZAN_MCP_REQUIRED_SCOPE", "mezan:read")
    monkeypatch.setenv("MEZAN_MCP_PRODUCTS_READ_ENABLED", "true")
    monkeypatch.setenv("MEZAN_MCP_BEARER_TOKEN", TOKEN)

    def create(write_catalog=False):
        monkeypatch.setenv("MEZAN_MCP_PRODUCTS_WRITE_ENABLED", str(write_catalog).lower())
        tools = descriptors(_tool)
        # Installed extensions may coexist; global tool counts are deliberately irrelevant.
        tools.extend([{"name": "mezan_finance_balances"}, {"name": "mezan_google_ads_accounts"}])
        result = Server(copy.deepcopy(tools), write_catalog)
        def opener(*handlers):
            assert any(isinstance(handler, verifier.NoRedirect) for handler in handlers)
            return result
        monkeypatch.setattr(verifier.urllib.request, "build_opener", opener)
        return result
    return create


@pytest.mark.parametrize("write_catalog", [False, True])
def test_expected_catalog_and_authenticated_reads_never_mutate(server, capsys, write_catalog):
    simulated = server(write_catalog)
    result = verifier.verify(ENDPOINT, write_catalog=write_catalog,
                             product_id=PRODUCT_ID if write_catalog else "")
    assert result["product_tool_count"] == (13 if write_catalog else 7)
    assert result["write_execution_tested"] is False
    assert result["provider_write_readiness_verified"] is False
    assert result["live_product_read_verified"] is write_catalog
    invoked = [payload["params"]["name"] for _, _, _, payload in simulated.calls
               if payload and payload["method"] == "tools/call"]
    assert set(invoked) <= {"mezan_products_capabilities", "mezan_search_products", "mezan_get_product"}
    out = capsys.readouterr()
    assert all(secret not in out.out + out.err for secret in (TOKEN, PRODUCT_ID, "Private catalogue name"))
    assert "write readiness" in out.out.lower()


@pytest.mark.parametrize("fault", ["missing", "extra_product", "duplicate", "schema", "schema_number", "annotation", "annotation_number", "scope", "metadata_scope"])
def test_contract_drift_is_rejected_before_authenticated_read(server, fault):
    simulated = server(True)
    row = next(tool for tool in simulated.tools if tool["name"] == "mezan_search_products")
    if fault == "missing":
        simulated.tools.remove(row)
    elif fault == "extra_product":
        simulated.tools.append({"name": "mezan_product_direct_write"})
    elif fault == "duplicate":
        simulated.tools.append(copy.deepcopy(row))
    elif fault == "schema":
        row["inputSchema"]["additionalProperties"] = True
    elif fault == "schema_number":
        row["inputSchema"]["additionalProperties"] = 0
    elif fault == "annotation":
        row["annotations"]["readOnlyHint"] = False
    elif fault == "annotation_number":
        row["annotations"]["readOnlyHint"] = 1
    elif fault == "scope":
        row["securitySchemes"][0]["scopes"].append("mezan:products:write")
    else:
        simulated.metadata["scopes_supported"].remove("mezan:products:write")
    with pytest.raises(verifier.VerificationError):
        verifier.verify(ENDPOINT, write_catalog=True)
    assert not any("authorization" in headers for _, _, headers, _ in simulated.calls)


def test_preview_full_schema_is_pinned(server):
    simulated = server(True)
    row = next(tool for tool in simulated.tools if tool["name"] == "mezan_product_preview")
    row["inputSchema"]["$defs"]["VariantFields"]["properties"]["cost_price"] = {"type": "number"}
    with pytest.raises(verifier.VerificationError):
        verifier.verify(ENDPOINT, write_catalog=True)


@pytest.mark.parametrize("fault", ["data", "metadata_origin"])
def test_unauthenticated_checks_reject_data_or_cross_origin_metadata(server, fault):
    simulated = server()
    if fault == "data":
        simulated.leak_unauthenticated = True
    else:
        simulated.challenge_origin = "https://untrusted.example.test"
    with pytest.raises(verifier.VerificationError):
        verifier.verify(ENDPOINT)
    assert not any("authorization" in headers for _, _, headers, _ in simulated.calls)


def test_readonly_allowlist_rejects_mutating_rpc_before_http(server):
    simulated = server(True)
    for name in ("mezan_product_preview", "mezan_product_execute", "mezan_product_reconcile"):
        with pytest.raises(verifier.VerificationError):
            verifier._rpc(ENDPOINT, TOKEN, 1, "tools/call", {"name": name, "arguments": {}})
    assert simulated.calls == []


@pytest.mark.parametrize("fault", ["redirect", "remote_error", "missing_token"])
def test_cli_failures_never_print_credentials_or_remote_bodies(server, monkeypatch, capsys, fault):
    simulated = server()
    if fault == "redirect":
        simulated.redirect_authenticated = True
    elif fault == "remote_error":
        simulated.reject_authenticated = True
    else:
        monkeypatch.delenv("MEZAN_MCP_BEARER_TOKEN")
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), ENDPOINT])
    assert verifier.main() == 1
    out = capsys.readouterr()
    assert all(secret not in out.out + out.err for secret in (TOKEN, PRODUCT_ID, "Private catalogue name"))
    assert all(url.startswith(("https://store.example.test/", ISSUER)) for url, _, _, _ in simulated.calls)


def test_cli_rejects_token_argument_without_echoing_it(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), ENDPOINT, "--token", TOKEN])
    with pytest.raises(SystemExit) as exc:
        verifier.main()
    assert exc.value.code == 2
    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err
