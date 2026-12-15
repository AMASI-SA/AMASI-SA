"""Execute the exact new default-off source hook before the API snapshot."""
import ast
import asyncio
import os
from pathlib import Path
from unittest.mock import patch

from fastapi import APIRouter, FastAPI
import httpx
import pytest

from test_erp_financial_wire import CONFIG


SERVER = Path(__file__).resolve().parents[1] / "server.py"


def statements():
    expected = ast.parse(
        "from erp_order_source.financial_routes import mount_erp_financial_source_if_enabled as mount_erp_financial_source\n"
        "app.state.erp_financial_source_routes_mounted = mount_erp_financial_source(api, db)\n"
        "app.include_router(api)\n").body
    actual = [node for node in ast.parse(SERVER.read_text(encoding="utf-8")).body
              if any(ast.dump(node) == ast.dump(wanted) for wanted in expected)]
    assert [ast.dump(node) for node in actual] == [ast.dump(node) for node in expected], "financial_hook_missing_or_after_snapshot"
    return actual


class NoDatabase:
    def __getattr__(self, name):
        raise AssertionError("mount performed database operation")
    def __getitem__(self, name):
        assert name in {"erp_order_source_nonces", "erp_order_source_rates"}, "mount selected business collection"
        return self


def env():
    return {"MEZAN_ERP_SOURCE_ENABLED": "1", "MEZAN_ERP_FINANCIAL_SOURCE_ENABLED": "1",
            "MEZAN_ERP_SOURCE_OWNER_ID": CONFIG.owner_id, "MEZAN_ERP_SOURCE_KEY_ID": CONFIG.key_id,
            "MEZAN_ERP_SOURCE_HMAC_KEY": CONFIG.secret.hex(), "MEZAN_ERP_SOURCE_TENANT_ID": CONFIG.tenant_id,
            "MEZAN_ERP_SOURCE_COMPANY": CONFIG.company, "MEZAN_ERP_SOURCE_STORE_ID": CONFIG.store_id}


def mount(environment):
    app, api = FastAPI(), APIRouter(prefix="/api")
    with patch.dict(os.environ, environment, clear=True):
        exec(compile(ast.Module(body=statements(), type_ignores=[]), str(SERVER), "exec"),
             {"app": app, "api": api, "db": NoDatabase()})
    return app


def test_actual_hook_is_independently_default_off_and_performs_no_database_operations():
    for environment in ({}, {"MEZAN_ERP_SOURCE_ENABLED": "1"}):
        app = mount(environment)
        assert app.state.erp_financial_source_routes_mounted is False
        assert not any(getattr(route, "path", "").startswith("/api/internal/erp/financial-") for route in app.routes)


def test_enabled_actual_hook_exposes_both_signed_paths_without_database_initialization():
    app = mount(env())
    assert app.state.erp_financial_source_routes_mounted is True
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://synthetic.invalid") as client:
            for path in ("financial-order", "financial-events"):
                response = await client.post("/api/internal/erp/" + path, content=b"{}", headers={"Content-Type": "application/json"})
                assert response.status_code == 401
                assert "no-store" in response.headers["cache-control"]
    asyncio.run(run())


@pytest.mark.parametrize("field,value", [("MEZAN_ERP_FINANCIAL_SOURCE_ENABLED", "yes"),
    ("MEZAN_ERP_FINANCIAL_WINDOW_INDEX_READY", "yes"), ("MEZAN_ERP_SOURCE_ENABLED", "0")])
def test_invalid_or_unbound_financial_enablement_fails_without_database_operations(field, value):
    environment = env()
    environment[field] = value
    with pytest.raises(ValueError):
        mount(environment)
