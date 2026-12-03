"""Owner-only destination readback: synthetic provider, no live merchant writes."""

import asyncio

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from salla_order_creation import routes
from salla_order_creation.order_options import resolve_private_destination

PATH = "/orders-v2/assisted-salla/destination-readback"
OWNER = {"id": "synthetic-owner", "role": "owner", "is_active": True}


@pytest.fixture
def probe(monkeypatch):
    calls = []
    state = {"scope": "metadata.read", "city_country_id": 100}

    async def integration(db, owner_id):
        assert owner_id == OWNER["id"]
        return {"status": "connected", "scope": state["scope"],
                "access_token": "SYNTHETIC-SECRET-DO-NOT-RETURN"}

    async def provider(db, owner_id, method, path, **kwargs):
        assert owner_id == OWNER["id"] and method == "GET"
        calls.append((method, path, kwargs))
        if state.get("provider_error"):
            raise RuntimeError("SYNTHETIC-SECRET-DO-NOT-RETURN")
        if state.get("slow"):
            await asyncio.sleep(1)
        page = kwargs["params"]["page"]
        assert page == 1
        if path == "/countries":
            result = {"data": [{"id": 100, "code": "SA"}]}
            if "country_pagination" in state:
                result["pagination"] = state["country_pagination"]
            return result
        assert path == "/countries/100/cities"
        return {"data": [{"id": 200, "name": "الرياض", "name_en": "Riyadh",
                           "country_id": state["city_country_id"],
                           "private_debug": "SYNTHETIC-SECRET-DO-NOT-RETURN"}]}

    async def resolver(db, owner_id, **kwargs):
        return await resolve_private_destination(
            db, owner_id, request=provider, integration_reader=integration, **kwargs,
        )

    monkeypatch.setattr(routes, "resolve_private_destination", resolver)
    return calls, state


def client(user=OWNER):
    async def current_user():
        if user is None:
            raise HTTPException(status_code=401, detail="login_required")
        return user
    app = FastAPI()
    app.include_router(routes.make_assisted_salla_order_router(object(), current_user))
    return TestClient(app)


def test_owner_live_probe_is_fixed_read_only_and_secret_free(probe):
    calls, _ = probe
    response = client().get(PATH + "?owner_id=another&country_code=US&city_name=Other")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "country_code": "SA", "city_name": "الرياض",
        "country_id": 100, "city_id": 200,
        "live_destination_metadata_verified": True, "order_created": False,
    }
    assert calls == [("GET", "/countries", {"params": {"page": 1}}),
                     ("GET", "/countries/100/cities", {"params": {"page": 1}})]
    assert "SYNTHETIC-SECRET" not in response.text


@pytest.mark.parametrize("user,status", [
    (None, 401),
    ({"id": "synthetic-staff", "role": "employee"}, 403),
    ({"role": "owner"}, 403),
    ({"id": "synthetic-owner", "role": "owner", "disabled": True}, 403),
])
def test_no_provider_call_for_unauthorized_actor(probe, user, status):
    calls, _ = probe
    assert client(user).get(PATH).status_code == status
    assert calls == []


def test_missing_metadata_scope_fails_before_provider(probe):
    calls, state = probe
    state["scope"] = "orders.read_write products.read_write"
    response = client().get(PATH)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "metadata_scope_or_source_unavailable"
    assert response.headers["cache-control"] == "no-store"
    assert calls == []


def test_wrong_city_country_fails_closed(probe):
    _, state = probe
    state["city_country_id"] = 999
    response = client().get(PATH)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "salla_destination_city_ambiguous"
    assert "live_destination_metadata_verified" not in response.json()


def test_provider_failure_does_not_leak_exception(probe):
    _, state = probe
    state["provider_error"] = True
    response = client().get(PATH)
    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "destination_readback_unavailable"}}
    assert "SYNTHETIC-SECRET" not in response.text
    assert response.headers["cache-control"] == "no-store"


def test_timeout_fails_without_false_success(probe, monkeypatch):
    _, state = probe
    state["slow"] = True
    monkeypatch.setattr(routes, "OPTIONS_TIMEOUT_SECONDS", 0.01)
    response = client().get(PATH)
    assert response.status_code == 504
    assert response.json()["detail"]["code"] == "destination_readback_timeout"


def test_owner_pagination_diagnostic_is_bounded_and_redacted(probe):
    calls, state = probe
    state["country_pagination"] = {
        "current_page": 1, "last_page": 2,
        "next": "https://evil.invalid/SECRET-PROVIDER-URL",
        "access_token": "SYNTHETIC-SECRET-DO-NOT-RETURN",
    }
    response = client().get(PATH)
    assert response.status_code == 409
    assert response.json()["detail"] == {
        "code": "salla_destination_pagination_unverified",
        "pagination": {
            "endpoint": "countries", "requested_page": 1, "reason": "unknown_fields",
            "pagination_kind": "object",
            "numeric_fields": {"current_page": 1, "last_page": 2},
            "has_next": True, "next_kind": "string",
        },
    }
    assert "SECRET" not in response.text
    assert response.headers["cache-control"] == "no-store"
    assert len(calls) == 1
