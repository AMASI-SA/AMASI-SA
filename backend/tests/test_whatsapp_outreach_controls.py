"""Owner HTTP, authenticated opt-out and real HTTP-client boundary tests."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from browser_security import BrowserSecurityMiddleware
from mongomock_motor import AsyncMongoMockClient
from pydantic import SecretStr

from whatsapp_outreach import callbacks
from whatsapp_outreach.policy import customer_key
from whatsapp_outreach.provider import MetaProvider
from whatsapp_outreach.provider import ProviderUnavailable
from whatsapp_outreach.routes import make_whatsapp_outreach_router
from whatsapp_outreach.service import OutreachService
import customer_identity

NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("MEZAN_CHANNEL_BINDING_HMAC_KEY", "synthetic-outreach-control-key-123456789")
    monkeypatch.setenv("SALLA_TOKEN_ENC_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(customer_identity, "_fernet", None)
    monkeypatch.setattr(callbacks, "utcnow", lambda: NOW)
    return AsyncMongoMockClient().controls_test


@pytest.mark.asyncio
async def test_owner_edit_and_readback_preserves_reserved_money(env):
    async def owner(request):
        return {"id": "owner-a", "role": "owner"}
    app = FastAPI(); app.include_router(make_whatsapp_outreach_router(env, owner))
    headers = {"Origin": "https://mezansalla.com", "Sec-Fetch-Site": "same-origin",
               "X-Mezan-Outreach-Intent": "manage-whatsapp-outreach-v1"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://mezansalla.com") as client:
        saved = await client.put("/whatsapp-outreach/settings", headers=headers, json={"version": 0, "daily_limit_sar": "10.00"})
        assert saved.status_code == 200
        service = OutreachService(env)
        await service.store.reserve("owner-a", job_id="synthetic-j", cost_halalas=25, now=datetime.now(timezone.utc))
        changed = await client.put("/whatsapp-outreach/settings", headers=headers, json={"version": 1, "daily_limit_sar": "5.00"})
        assert changed.json()["daily_limit_sar"] == "5.00"
        assert changed.json()["reserved_sar"] == "0.25"
        assert changed.json()["remaining_sar"] == "4.75"
        assert changed.json()["enabled"] is False
        assert "token_ciphertext" not in changed.text


@pytest.mark.asyncio
@pytest.mark.parametrize("forwarded_host", [None, "attacker.invalid"])
async def test_owner_cap_save_through_internal_proxy_host_preserves_browser_guards(env, forwarded_host):
    async def owner(request):
        return {"id": "owner-a", "role": "owner"}
    app = FastAPI()
    app.include_router(make_whatsapp_outreach_router(env, owner))
    app.add_middleware(BrowserSecurityMiddleware, trusted_origins={"https://mezansalla.com"})
    headers = {
        "Origin": "https://mezansalla.com",
        "Sec-Fetch-Site": "same-origin",
        "X-Mezan-Outreach-Intent": "manage-whatsapp-outreach-v1",
        "Cookie": "access_token=synthetic-transport-fixture",
    }
    if forwarded_host is not None:
        headers["X-Forwarded-Host"] = forwarded_host
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://backend.internal:8001") as client:
        saved = await client.put("/whatsapp-outreach/settings", headers=headers,
                                 json={"version": 0, "daily_limit_sar": "10.00"})
    assert saved.status_code == 200
    assert saved.json()["version"] == 1
    assert saved.json()["daily_limit_sar"] == "10.00"
    assert saved.json()["enabled"] is False
    assert saved.json()["in_flight_count"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("origin,fetch_site", [
    ("https://attacker.invalid", "same-origin"),
    ("https://mezansalla.com.attacker.invalid", "same-origin"),
    ("http://mezansalla.com", "same-origin"),
    ("https://mezansalla.com:444", "same-origin"),
    ("https://mezansalla.com/", "same-origin"),
    ("https://mezansalla.com/path", "same-origin"),
    (None, "same-origin"),
    ("null", "same-origin"),
    ("https://mezansalla.com", None),
    ("https://mezansalla.com", "cross-site"),
    ("https://mezansalla.com", "same-site"),
    ("https://mezansalla.com", "none"),
])
async def test_proxy_headers_cannot_override_control_origin_or_browser_site(env, origin, fetch_site):
    async def owner(request):
        return {"id": "owner-a", "role": "owner"}
    app = FastAPI()
    app.include_router(make_whatsapp_outreach_router(env, owner))
    headers = {"X-Mezan-Outreach-Intent": "manage-whatsapp-outreach-v1",
               "X-Forwarded-Host": "mezansalla.com", "X-Forwarded-Proto": "https"}
    if origin is not None:
        headers["Origin"] = origin
    if fetch_site is not None:
        headers["Sec-Fetch-Site"] = fetch_site
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://mezansalla.com") as client:
        response = await client.put("/whatsapp-outreach/settings", headers=headers,
                                    json={"version": 0, "daily_limit_sar": "10.00"})
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "same_origin_required"
    assert await OutreachService(env).store.settings("owner-a") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["employee", "foreign_origin", "missing_intent"])
async def test_settings_cannot_be_changed_by_employee_or_cross_site(env, case):
    async def user(request):
        return {"id": "owner-a", "role": "employee" if case == "employee" else "owner"}
    app = FastAPI(); app.include_router(make_whatsapp_outreach_router(env, user))
    headers = {"Origin": "https://attacker.invalid" if case == "foreign_origin" else "https://mezansalla.com",
               "Sec-Fetch-Site": "same-origin",
               "X-Mezan-Outreach-Intent": "" if case == "missing_intent" else "manage-whatsapp-outreach-v1"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://mezansalla.com") as client:
        response = await client.put("/whatsapp-outreach/settings", headers=headers, json={"version": 0, "daily_limit_sar": "100.00"})
        assert response.status_code == 403
    assert await OutreachService(env).store.settings("owner-a") is None


@pytest.mark.asyncio
async def test_submitted_secret_is_not_echoed_in_validation_response(env):
    async def owner(request):
        return {"id": "owner-a", "role": "owner"}
    app = FastAPI(); app.include_router(make_whatsapp_outreach_router(env, owner))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://mezansalla.com") as client:
        response = await client.post("/whatsapp-outreach/connection",
            headers={"Origin": "https://mezansalla.com", "Sec-Fetch-Site": "same-origin",
                     "X-Mezan-Outreach-Intent": "manage-whatsapp-outreach-v1"},
            json={"access_token": "PRIVATE_SYNTHETIC_TOKEN_MUST_NOT_ECHO", "phone_number_id": {}, "authorize_sending": True})
        assert response.status_code == 422
        assert "PRIVATE_SYNTHETIC_TOKEN" not in response.text


@pytest.mark.asyncio
async def test_verified_customer_opt_out_is_persistent_but_staff_echo_is_not(env):
    service = OutreachService(env, clock=lambda: NOW)
    await service.store.create("owner-a", now=NOW)
    await service.store.configure("owner-a", version=0, daily_limit="10.00", now=NOW,
        changes={"channel_id": "channel-a", "merchant_id": "merchant-a", "connection_verified_at": NOW})
    await service.consent("owner-a", "966500000001", granted=True, source="synthetic explicit consent")
    context = SimpleNamespace(user_id="owner-a", channel_id="channel-a", merchant_id="merchant-a")
    values = dict(direction="inbound", sender_type="customer", occurred_at=NOW, customer_mobile=SecretStr("966500000001"),
                  external_customer_id=None, content_payload={"button": {"payload": "mezan_outreach_stop_v1"}})
    await callbacks.observe_verified_message(env, context, SimpleNamespace(**{**values, "direction": "outbound", "sender_type": "employee"}))
    assert await service._consented("owner-a", customer_key("owner-a", "966500000001"))
    await callbacks.observe_verified_message(env, context, SimpleNamespace(**values))
    assert not await service._consented("owner-a", customer_key("owner-a", "966500000001"))
    assert (await service.store.settings("owner-a"))["callback_verified_at"] is not None


@pytest.mark.asyncio
async def test_old_callback_cannot_prove_current_connection(env):
    service = OutreachService(env, clock=lambda: NOW)
    await service.store.create("owner-a", now=NOW)
    await service.store.configure("owner-a", version=0, daily_limit="10.00", now=NOW,
        changes={"channel_id": "channel-a", "merchant_id": "merchant-a", "connection_verified_at": NOW})
    context = SimpleNamespace(user_id="owner-a", channel_id="channel-a", merchant_id="merchant-a")
    message = SimpleNamespace(direction="inbound", sender_type="customer", occurred_at=NOW - timedelta(days=1),
                              content_payload={"text": "synthetic hello"}, customer_mobile=None, external_customer_id=None)
    await callbacks.observe_verified_message(env, context, message)
    assert not (await service.store.settings("owner-a")).get("callback_verified_at")


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["timeout", "invalid_ack", "rejected"])
async def test_actual_meta_http_sender_never_retries_or_follows_redirects(outcome):
    attempts = []
    def transport(request):
        attempts.append(request)
        assert request.url.host == "graph.facebook.com"
        assert request.method == "POST"
        assert "Authorization" in request.headers
        assert "synthetic-token" not in str(request.url)
        if outcome == "timeout":
            raise httpx.ReadTimeout("synthetic", request=request)
        if outcome == "invalid_ack":
            return httpx.Response(200, json={"messages": []})
        return httpx.Response(307, headers={"location": "https://elsewhere.invalid"})
    provider = MetaProvider("synthetic-token-value-for-tests", transport=httpx.MockTransport(transport))
    result = await provider.send_once("111111", {"messaging_product": "whatsapp"})
    assert result["state"] == "uncertain"
    assert len(attempts) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("currency", ["SAR", "USD", "EUR"])
async def test_actual_binding_verifies_membership_and_priced_billing_currency(currency):
    def transport(request):
        if request.url.path.endswith("/phone_numbers"):
            return httpx.Response(200, json={"data": [{"id": "111111", "display_phone_number": "+966 50 000 0000"}]})
        return httpx.Response(200, json={"id": "222222", "currency": currency})
    provider = MetaProvider("synthetic-token-value-for-tests", transport=httpx.MockTransport(transport))
    if currency == "EUR":
        with pytest.raises(ProviderUnavailable, match="billing_currency_not_priced"):
            await provider.binding("222222", "111111")
    else:
        assert await provider.binding("222222", "111111") == "0000"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [None, "pending", "edited_body", "wrong_link"])
async def test_actual_template_read_rejects_unreviewed_or_changed_content(change):
    row = {"id": "123456", "name": "amasi_abandoned_cart_ar", "language": "ar", "category": "MARKETING", "status": "APPROVED",
           "components": [
               {"type": "BODY", "text": "مرحبًا {{1}}، بقيت منتجات في سلتك لدى متجر أماسي. يمكنك العودة وإكمال طلبك من الزر أدناه. إذا احتجت مساعدة، رد علينا."},
               {"type": "BUTTONS", "buttons": [{"type": "URL", "url": "https://shop.example/{{1}}"},
                                                {"type": "QUICK_REPLY", "text": "إيقاف الرسائل"}]},
           ]}
    if change == "pending":
        row["status"] = "PENDING"
    elif change == "edited_body":
        row["components"][0]["text"] = "A different, unreviewed campaign"
    elif change == "wrong_link":
        row["components"][1]["buttons"][0]["url"] = "https://other.invalid/{{1}}"
    provider = MetaProvider("synthetic-token-value-for-tests",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"data": [row]})))
    assert await provider.approved_template({"waba_id": "222222", "store_origin": "https://shop.example"}, "cart") is (change is None)
