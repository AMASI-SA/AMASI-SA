import pytest

from scripts import verify_amasi_ai_mcp as verifier


def descriptors(options):
    from mezan_mcp.gateway import tool_descriptors
    return {"tools": tool_descriptors()}


def enable(monkeypatch):
    for name in ("FINANCE_READ", "AI_MEMORY_WRITE", "AI_MARKET_READ", "AI_MARKET_WRITE", "AI_ADS_AUTHORITY", "META_ADS_READ", "TIKTOK_ADS_READ", "GOOGLE_ADS_READ"):
        monkeypatch.setenv("MEZAN_MCP_" + name + "_ENABLED", "true")


def test_all_selected_live_catalogue_profiles_validate_the_actual_descriptors(monkeypatch):
    enable(monkeypatch)
    options = {key: True for key in ("finance", "team", "memory_write", "authority", "market", "market_write", "meta", "tiktok", "google_diagnostics")}
    monkeypatch.setattr(verifier.transport, "_rpc", lambda *args: descriptors(options))
    result = verifier.verify("https://mezan.test/api/ai/mcp", "", options)
    assert result["catalogue_verified"] and not result["financial_accuracy_verified"]


@pytest.mark.parametrize("broken", ["missing", "duplicates", "write_disguised_as_read", "scope_removed"])
def test_deployment_verifier_rejects_bad_catalogue_without_any_tool_call(monkeypatch, broken):
    enable(monkeypatch)
    options = {"finance": True}
    catalogue = descriptors(options)
    selected = next(tool for tool in catalogue["tools"] if tool["name"] == "mezan_product_profitability")
    if broken == "missing":
        catalogue["tools"].remove(selected)
    elif broken == "duplicates":
        catalogue["tools"].append(selected)
    elif broken == "write_disguised_as_read":
        selected["annotations"]["readOnlyHint"] = False
    else:
        selected["securitySchemes"] = [{"type": "oauth2", "scopes": ["mezan:read"]}]
    monkeypatch.setattr(verifier.transport, "_rpc", lambda *args: catalogue)
    monkeypatch.setattr(verifier.transport, "_call_tool", lambda *args: pytest.fail("rejected catalogue executed a tool"))
    with pytest.raises(verifier.transport.VerificationError):
        verifier.verify("https://mezan.test/api/ai/mcp", "fixture-token", options, check_data=True)


def test_data_probe_executes_only_reads_even_when_write_scope_is_selected(monkeypatch, capsys):
    enable(monkeypatch)
    options = {"finance": True, "team": True, "memory_write": True, "authority": True, "market_write": True}
    monkeypatch.setattr(verifier.transport, "_rpc", lambda *args: descriptors(options))
    calls = []
    def call(endpoint, token, index, name, arguments):
        calls.append(name)
        assert "save" not in name and "prepare" not in name and "enqueue" not in name
        return {"read_only": True, "complete": False, "profit_sar": None}
    monkeypatch.setattr(verifier.transport, "_call_tool", call)
    result = verifier.verify("https://mezan.test/api/ai/mcp", "fixture-sensitive-token", options, check_data=True, sku="AMS10998")
    assert len(calls) == 5 and result["read_calls_verified"]
    assert "fixture-sensitive-token" not in capsys.readouterr().out
