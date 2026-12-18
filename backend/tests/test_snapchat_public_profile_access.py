"""Profile activation, grants and account sharing remain separate evidence."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import APIRouter, FastAPI, HTTPException
from mongomock_motor import AsyncMongoMockClient

from integrations_control_center import snapchat_media_upload as media
from integrations_control_center import snapchat_oauth_security as oauth
from integrations_control_center import snapchat_connections as connections


def _configure(monkeypatch):
    monkeypatch.setenv("SNAPCHAT_MARKETING_CLIENT_ID", "synthetic-client-id")
    monkeypatch.setenv("SNAPCHAT_MARKETING_CLIENT_SECRET", "synthetic-client-secret")
    monkeypatch.setenv("SNAPCHAT_TOKEN_ENC_KEY", "synthetic-not-used-by-authorization-start")
    monkeypatch.setenv("JWT_SECRET", "synthetic-state-signing-secret")
    monkeypatch.setenv("SNAPCHAT_MARKETING_REDIRECT_URI", "https://mezansalla.com/api/integrations-v2/snapchat/callback")
    monkeypatch.delenv("SNAPCHAT_MARKETING_SCOPES", raising=False)


def test_profile_scope_is_opt_in_until_snap_app_access_is_activated(monkeypatch):
    monkeypatch.delenv("SNAPCHAT_MARKETING_SCOPES", raising=False)
    monkeypatch.delenv("SNAPCHAT_PUBLIC_PROFILE_API_ENABLED", raising=False)
    assert oauth.requested_snapchat_scopes() == (
        "snapchat-marketing-api", "snapchat-offline-conversions-api")
    monkeypatch.setenv("SNAPCHAT_PUBLIC_PROFILE_API_ENABLED", "true")
    assert "snapchat-profile-api" in oauth.requested_snapchat_scopes()
    # An explicit operator scope configuration remains authoritative.
    monkeypatch.setenv("SNAPCHAT_MARKETING_SCOPES", "snapchat-marketing-api")
    assert oauth.requested_snapchat_scopes() == ("snapchat-marketing-api",)


@pytest.mark.asyncio
async def test_profile_reauthorization_requires_configured_app_access_without_creating_state(monkeypatch):
    monkeypatch.delenv("SNAPCHAT_MARKETING_SCOPES", raising=False)
    monkeypatch.delenv("SNAPCHAT_PUBLIC_PROFILE_API_ENABLED", raising=False)
    db = AsyncMongoMockClient().test
    with pytest.raises(HTTPException) as caught:
        await oauth.start_snapchat_connection(db, "owner", require_public_profile=True)
    assert caught.value.detail["code"] == "snapchat_public_profile_app_access_required"
    assert await db[oauth.SNAPCHAT_STATES_COLLECTION].count_documents({}) == 0


@pytest.mark.asyncio
async def test_profile_reauthorization_uses_existing_signed_state_and_browser_binding(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setenv("FRONTEND_URL", "https://mezansalla.com")
    monkeypatch.setenv("SNAPCHAT_PUBLIC_PROFILE_API_ENABLED", "true")
    db = AsyncMongoMockClient().test

    async def current_user():
        return {"id": "owner", "role": "owner"}

    router = APIRouter(prefix="/api/integrations-v2")
    connections.attach_snapchat_connection_routes(router, db, current_user, lambda user: user)
    app = FastAPI()
    app.include_router(router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        response = await client.post("/api/integrations-v2/snapchat/connect/start?public_profile=true")
        assert response.status_code == 200
        query = parse_qs(urlsplit(response.json()["authorization_url"]).query)
        assert "snapchat-profile-api" in query["scope"][0].split()
        assert oauth._decode_state(query["state"][0])["user_id"] == "owner"
        assert connections.SNAPCHAT_BINDING_COOKIE in response.cookies
        assert "HttpOnly" in response.headers["set-cookie"]


@pytest.mark.asyncio
async def test_profile_denial_explains_scope_and_allowlist_without_claiming_the_root_cause(monkeypatch):
    db = AsyncMongoMockClient().test
    await db[oauth.SNAPCHAT_CREDENTIALS_COLLECTION].insert_one({"user_id": "owner", "provider": "snapchat_ads",
        "scope": ["snapchat-marketing-api"], "refresh_token_ciphertext": b"must-not-export"})
    monkeypatch.setenv("SNAPCHAT_PUBLIC_PROFILE_API_ENABLED", "true")
    monkeypatch.delenv("SNAPCHAT_MARKETING_SCOPES", raising=False)
    monkeypatch.setattr(media, "_guard", AsyncMock())
    monkeypatch.setattr(media, "available_public_profile_ids", AsyncMock(side_effect=HTTPException(409, {
        "code": "snapchat_media_profile_permission_required", "provider_http_status": 403})))
    with pytest.raises(HTTPException) as caught:
        await media.get_public_profile_catalog(db, "owner", "account-1", provider=SimpleNamespace())
    diagnosis = caught.value.detail["diagnostics"]
    assert diagnosis["status"] == "provider_permission_denied"
    assert diagnosis["profile_scope_granted"] is False
    assert diagnosis["reauthorization_available"] is True
    assert diagnosis["app_allowlist_verified"] is False
    assert "verify_snap_public_profile_api_allowlist_for_oauth_client" in diagnosis["owner_actions"]
    assert "must-not-export" not in str(caught.value.detail)


@pytest.mark.asyncio
async def test_account_sharing_success_can_work_without_claiming_unobserved_profile_scope(monkeypatch):
    db = AsyncMongoMockClient().test
    monkeypatch.setattr(media, "_guard", AsyncMock())
    monkeypatch.setattr(media, "available_public_profile_ids", AsyncMock(return_value={"profile-1"}))
    result = await media.get_public_profile_catalog(db, "owner", "account-1", provider=SimpleNamespace())
    assert result["complete"] is True and result["profiles"][0]["profile_id"] == "profile-1"
    assert result["diagnostics"]["scope_evidence_available"] is False
    assert result["diagnostics"]["profile_scope_granted"] is None
    assert result["diagnostics"]["status"] == "available"


@pytest.mark.asyncio
async def test_empty_sharing_is_link_action_even_when_profile_grant_exists(monkeypatch):
    db = AsyncMongoMockClient().test
    await db[oauth.SNAPCHAT_CREDENTIALS_COLLECTION].insert_one({"user_id": "owner", "provider": "snapchat_ads",
        "scope": "snapchat-marketing-api snapchat-profile-api"})
    monkeypatch.setattr(media, "_guard", AsyncMock())
    monkeypatch.setattr(media, "available_public_profile_ids", AsyncMock(return_value=set()))
    result = await media.get_public_profile_catalog(db, "owner", "account-1", provider=SimpleNamespace())
    assert result["complete"] is True and result["profiles"] == []
    assert result["diagnostics"]["status"] == "no_profile_linked"
    assert result["diagnostics"]["reauthorization_available"] is False
    assert result["diagnostics"]["owner_actions"] == ["link_public_profile_to_selected_ad_account_in_snap_business_manager"]
