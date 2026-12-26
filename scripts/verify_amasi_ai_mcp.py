#!/usr/bin/env python3
"""Verify selected AMASI MCP contracts and read-only calls; never execute writes."""
import argparse
from datetime import datetime
import os
import sys

try:
    from scripts import verify_mezan_mcp_gateway as transport
except ImportError:
    import verify_mezan_mcp_gateway as transport

FINANCE = {"mezan_" + name for name in ("product_profitability", "order_profitability", "business_profitability",
    "campaign_profitability", "inventory_availability", "ads_budget_monitor", "ads_decision_dashboard", "ai_executive_dashboard")}
TEAM_READ = {"mezan_ai_" + name for name in ("memory_search", "memory_get", "decisions_history", "experiments_history", "team_activity", "tasks", "schedules")}
TEAM_WRITE = {"mezan_ai_" + name for name in ("memory_save", "task_enqueue", "task_schedule")}
AUTHORITY_READ = {"mezan_ai_ads_authority_status"}
AUTHORITY_WRITE = {"mezan_ai_ads_authority_prepare"}
MARKET_READ = {"mezan_" + name for name in ("market_opportunities", "competitor_monitor", "product_candidates", "supplier_comparison", "product_development", "product_experiment_results", "creative_assets")}
MARKET_WRITE = {"mezan_market_save", "mezan_creative_asset_register"}
PROVIDERS = {provider: {f"mezan_{provider}_ads_{name}" for name in ("accounts", "workspace", "campaign")} for provider in ("meta", "tiktok")}


def contracts(options):
    result = {}
    def add(names, *, scopes=("mezan:read", "mezan:finance:read"), write=False):
        for name in names:
            result[name] = {"scopes": list(scopes), "write": write}
    if options.get("finance"):
        add(FINANCE)
    if options.get("team") or options.get("memory_write"):
        add(TEAM_READ)
    if options.get("memory_write"):
        add(TEAM_WRITE, scopes=("mezan:read", "mezan:finance:read", "mezan:ai:memory:write"), write=True)
    if options.get("authority"):
        add(AUTHORITY_READ)
        add(AUTHORITY_WRITE, scopes=("mezan:read", "mezan:finance:read", "mezan:ai:memory:write"), write=True)
    if options.get("market") or options.get("market_write"):
        add(MARKET_READ)
    if options.get("market_write"):
        add(MARKET_WRITE, scopes=("mezan:read", "mezan:finance:read", "mezan:ai:memory:write"), write=True)
    for provider, names in PROVIDERS.items():
        if options.get(provider):
            add(names, scopes=("mezan:read", "mezan:finance:read", f"mezan:{provider}:read"))
    if options.get("google_diagnostics"):
        add({"mezan_google_ads_conversion_diagnostics"}, scopes=("mezan:read", "mezan:google_ads:read"))
    return result


def verify(endpoint, token, options, *, check_data=False, sku=None, from_date=None, to_date=None):
    endpoint = transport._canonical_endpoint(endpoint)
    expected = contracts(options)
    if not expected:
        raise transport.VerificationError("Select at least one expected capability profile")
    response = transport._rpc(endpoint, "", 1, "tools/list")
    tools = response.get("tools") or []
    names = [tool.get("name") for tool in tools if isinstance(tool, dict)]
    if len(names) != len(set(names)):
        raise transport.VerificationError("Duplicate tool descriptors")
    indexed = {tool["name"]: tool for tool in tools if isinstance(tool, dict) and tool.get("name")}
    for name, contract in expected.items():
        tool = indexed.get(name)
        if tool is None:
            raise transport.VerificationError("Missing selected tool: " + name)
        effects = tool.get("annotations") or {}
        security = [{"type": "oauth2", "scopes": contract["scopes"]}]
        if (effects.get("readOnlyHint") is not (not contract["write"]) or effects.get("destructiveHint") is not False
                or effects.get("idempotentHint") is not True or tool.get("securitySchemes") != security
                or (tool.get("_meta") or {}).get("securitySchemes") != security
                or (tool.get("inputSchema") or {}).get("additionalProperties") is not False):
            raise transport.VerificationError("Unsafe selected tool contract: " + name)
    print(f"PASS {len(expected)} selected tool descriptors, scopes and effects")
    if not check_data:
        return {"catalogue_verified": True, "read_calls_verified": False, "financial_accuracy_verified": False}
    if not token:
        raise transport.VerificationError("MEZAN_MCP_BEARER_TOKEN is required for read-only acceptance")
    calls = []
    if options.get("finance"):
        calls.append(("mezan_ads_budget_monitor", {}))
        if sku:
            args = {"sku": sku, "limit": 1}
            if from_date:
                datetime.fromisoformat(from_date)
                args["from_date"] = from_date
            if to_date:
                datetime.fromisoformat(to_date)
                args["to_date"] = to_date
            calls.append(("mezan_product_profitability", args))
    if options.get("team") or options.get("memory_write"):
        calls.append(("mezan_ai_team_activity", {"limit": 1}))
    if options.get("authority"):
        calls.append(("mezan_ai_ads_authority_status", {}))
    if options.get("market") or options.get("market_write"):
        calls.append(("mezan_product_candidates", {"limit": 1, "include_native_context": False}))
    for provider in PROVIDERS:
        if options.get(provider):
            calls.append((f"mezan_{provider}_ads_accounts", {"limit": 1}))
    for index, (name, arguments) in enumerate(calls, start=10):
        if expected[name]["write"]:
            raise transport.VerificationError("Verifier must never execute a write tool")
        payload = transport._call_tool(endpoint, token, index, name, arguments)
        if payload.get("read_only") is not True:
            raise transport.VerificationError("Read-only evidence missing: " + name)
        print("PASS read-only result: " + name)
    return {"catalogue_verified": True, "read_calls_verified": bool(calls), "financial_accuracy_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("endpoint")
    for name in ("finance", "team", "memory-write", "authority", "market", "market-write", "meta", "tiktok", "google-diagnostics"):
        parser.add_argument("--" + name, action="store_true")
    parser.add_argument("--check-data", action="store_true")
    parser.add_argument("--sku")
    parser.add_argument("--from-date")
    parser.add_argument("--to-date")
    args = vars(parser.parse_args())
    endpoint = args.pop("endpoint")
    read_options = {key: args.pop(key) for key in ("check_data", "sku", "from_date", "to_date")}
    try:
        verify(endpoint, os.environ.get("MEZAN_MCP_BEARER_TOKEN", ""), args, **read_options)
        return 0
    except (transport.VerificationError, ValueError):
        # Never echo a response, token, product/order payload or exception text.
        print("FAIL selected MCP acceptance; inspect authorized server diagnostics", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
