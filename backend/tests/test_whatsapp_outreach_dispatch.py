"""Synthetic Salla-to-dispatch integration with real Mongo query semantics double."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib

from cryptography.fernet import Fernet
from mongomock_motor import AsyncMongoMockClient
import pytest

import customer_identity
import whatsapp_outreach.service as outreach_module
from salla_integration import crypto
from whatsapp_outreach import callbacks
from whatsapp_outreach.policy import customer_key, link_suffix, phone
from whatsapp_outreach.service import OutreachService

NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
RECIPIENT = "966500000001"


class Clock:
    value = NOW
    def __call__(self):
        return self.value


class Provider:
    def __init__(self):
        self.sent = []
        self.approved = True
        self.outcome = {"state": "accepted", "reason": "provider_accepted", "provider_message_key": hashlib.sha256(b"synthetic-provider-id").hexdigest()}
    async def binding(self, *args):
        return "0000"
    async def approved_template(self, settings, kind):
        return self.approved
    async def send_once(self, phone_id, body):
        self.sent.append((phone_id, body))
        return self.outcome


class Resources:
    data = {"id": 12345, "status": "active", "created_at": (NOW + timedelta(seconds=1)).isoformat(),
            "checkout_url": "https://shop.example/cart/recover/private-synthetic-12345",
            "customer": {"mobile": RECIPIENT, "first_name": "اسم اختباري"}}
    async def details(self, owner, kind, resource, *, merchant_id):
        return deepcopy(self.data)


@pytest.fixture
async def setup(monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("SALLA_TOKEN_ENC_KEY", key)
    monkeypatch.setenv("MEZAN_CHANNEL_BINDING_HMAC_KEY", "synthetic-outreach-binding-key-only-12345")
    monkeypatch.setenv("MEZAN_WHATSAPP_INGRESS_ENABLED", "true")
    monkeypatch.setenv("MEZAN_WHATSAPP_APP_SECRET", "synthetic-app-secret")
    monkeypatch.setenv("MEZAN_WHATSAPP_WEBHOOK_VERIFY_TOKEN", "synthetic-verify-token")
    monkeypatch.setattr(crypto, "_fernet", None)
    monkeypatch.setattr(customer_identity, "_fernet", None)
    monkeypatch.setattr(outreach_module, "current_release", lambda: "a" * 40)
    clock, provider, resources = Clock(), Provider(), Resources()
    resources.data = deepcopy(Resources.data)
    db = AsyncMongoMockClient().dispatch_test
    service = OutreachService(db, clock=clock, provider_factory=lambda token: provider, resources=resources)
    store = service.store
    await store.create("owner-a", now=NOW)
    await store.configure("owner-a", version=0, daily_limit="10.00", now=NOW, changes={
        "token_ciphertext": crypto.encrypt_token("synthetic-token-value-for-tests"),
        "phone_number_id": "111111", "waba_id": "222222", "store_origin": "https://shop.example",
        "channel_id": "channel-a", "merchant_id": "merchant-a", "callback_verified_at": NOW,
        "connection_verified_at": NOW,
    })
    await service.activate("owner-a", version=1, enabled=True)
    event = {"event": "abandoned.cart", "merchant": "merchant-a", "created_at": (NOW + timedelta(seconds=1)).isoformat(),
             "data": deepcopy(resources.data)}
    return service, provider, resources, event, clock


async def queue(setup, *, consent=True):
    service, provider, resources, event, clock = setup
    if consent:
        await service.consent("owner-a", RECIPIENT, granted=True, source="synthetic explicit WhatsApp consent")
    assert await service.capture_verified_salla("owner-a", event)
    clock.value = NOW + timedelta(hours=3)
    return service, provider, resources, event, clock


@pytest.mark.asyncio
async def test_verified_new_cart_sends_exact_template_once_and_reserves(setup):
    service, provider, _, event, clock = await queue(setup)
    assert await service.process_one("owner-a") == "accepted"
    assert await service.process_one("owner-a") == "idle"
    assert not await service.capture_verified_salla("owner-a", event)
    assert len(provider.sent) == 1
    body = provider.sent[0][1]
    assert body["to"] == RECIPIENT
    assert body["template"]["name"] == "amasi_abandoned_cart_ar"
    assert body["template"]["components"][1]["parameters"][0]["text"] == "cart/recover/private-synthetic-12345"
    assert (await service.store.status("owner-a", now=clock()))["reserved_sar"] == "0.25"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["purchased", "changed_recipient", "foreign_link", "generic_link", "no_consent", "opted_out", "paused"])
async def test_ineligible_customer_or_cart_is_never_sent_or_charged(setup, change):
    service, provider, resources, _, clock = await queue(setup, consent=change != "no_consent")
    if change == "purchased":
        resources.data["status"] = "purchased"
    elif change == "changed_recipient":
        resources.data["customer"]["mobile"] = "966500000002"
    elif change == "foreign_link":
        resources.data["checkout_url"] = "https://other.example/recover/12345"
    elif change == "generic_link":
        resources.data["checkout_url"] = "https://shop.example/cart"
    elif change == "opted_out":
        await service.consent("owner-a", RECIPIENT, granted=False, source="synthetic opt out")
    elif change == "paused":
        await service.activate("owner-a", version=2, enabled=False)
    assert await service.process_one("owner-a") == "skipped"
    assert provider.sent == []
    assert (await service.store.status("owner-a", now=clock()))["reserved_sar"] == "0.00"


@pytest.mark.asyncio
async def test_unknown_ack_is_durable_and_never_retried_after_restart(setup):
    service, provider, resources, _, clock = await queue(setup)
    provider.outcome = {"state": "uncertain", "reason": "provider_ack_unknown"}
    assert await service.process_one("owner-a") == "uncertain"
    restarted = OutreachService(service.db, clock=clock, provider_factory=lambda token: provider, resources=resources)
    assert await restarted.process_one("owner-a") == "idle"
    assert len(provider.sent) == 1
    assert (await service.store.status("owner-a", now=clock()))["reserved_sar"] == "0.25"


@pytest.mark.asyncio
async def test_unapproved_template_and_exhausted_budget_hold_without_send(setup):
    service, provider, _, _, clock = await queue(setup)
    provider.approved = False
    assert await service.process_one("owner-a") == "held"
    assert provider.sent == []
    provider.approved = True
    clock.value += timedelta(hours=2)
    await service.store.reserve("owner-a", job_id="another-synthetic-campaign", cost_halalas=1000, now=clock())
    assert await service.process_one("owner-a") == "held"
    assert provider.sent == []


@pytest.mark.asyncio
async def test_cross_tenant_old_events_and_earlier_carts_are_not_enqueued(setup):
    service, _, _, event, _ = setup
    other = deepcopy(event); other["merchant"] = "merchant-b"
    assert not await service.capture_verified_salla("owner-a", other)
    old = deepcopy(event); old["created_at"] = (NOW - timedelta(days=1)).isoformat()
    assert not await service.capture_verified_salla("owner-a", old)
    existing = deepcopy(event); existing["data"]["created_at"] = (NOW - timedelta(days=30)).isoformat()
    assert not await service.capture_verified_salla("owner-a", existing)


@pytest.mark.asyncio
async def test_resume_does_not_replay_jobs_queued_before_pause(setup):
    service, provider, _, _, clock = await queue(setup)
    await service.activate("owner-a", version=2, enabled=False)
    clock.value += timedelta(minutes=1)
    await service.activate("owner-a", version=3, enabled=True)
    assert await service.process_one("owner-a") == "skipped"
    assert provider.sent == []


@pytest.mark.asyncio
async def test_same_clock_reactivation_has_distinct_authority(setup):
    service, provider, _, event, clock = setup
    assert await service.capture_verified_salla("owner-a", event)
    await service.activate("owner-a", version=2, enabled=False)
    await service.activate("owner-a", version=3, enabled=True)
    clock.value = NOW + timedelta(hours=3)
    assert await service.process_one("owner-a") == "skipped"
    assert provider.sent == []


@pytest.mark.asyncio
async def test_new_or_unverified_release_cannot_send_from_old_activation(setup):
    service, provider, _, _, _ = await queue(setup)
    service.release_reader = lambda: "b" * 40
    assert await service.process_one("owner-a") == "held"
    assert provider.sent == []


@pytest.mark.asyncio
async def test_unreviewed_future_rate_policy_never_sends(setup):
    service, provider, _, _, clock = await queue(setup)
    clock.value = datetime(2026, 12, 31, tzinfo=timezone.utc)
    assert await service.process_one("owner-a") == "held"
    assert provider.sent == []


@pytest.mark.asyncio
async def test_sparse_delivered_order_uses_fresh_recipient_and_private_link(setup):
    service, provider, resources, _, clock = setup
    await service.consent("owner-a", RECIPIENT, granted=True, source="synthetic WhatsApp approval")
    event = {"event": "order.status.updated", "merchant": "merchant-a",
             "created_at": (NOW + timedelta(seconds=1)).isoformat(), "data": {"id": 12345, "status": {"slug": "delivered"}}}
    assert await service.capture_verified_salla("owner-a", event)
    resources.data.update({"status": {"slug": "delivered"}, "reference_id": "100001",
                           "review_url": "https://shop.example/account/rating?order=synthetic-private-12345"})
    clock.value = NOW + timedelta(hours=49)
    assert await service.process_one("owner-a") == "accepted"
    assert provider.sent[0][1]["template"]["name"] == "amasi_delivered_order_review_ar"


@pytest.mark.asyncio
async def test_missing_private_review_link_does_not_send_generic_rating_page(setup):
    service, provider, resources, _, clock = setup
    await service.consent("owner-a", RECIPIENT, granted=True, source="synthetic WhatsApp approval")
    event = {"event": "order.status.updated", "merchant": "merchant-a",
             "created_at": (NOW + timedelta(seconds=1)).isoformat(), "data": {"id": 12345, "status": "delivered"}}
    assert await service.capture_verified_salla("owner-a", event)
    resources.data.update({"status": "delivered", "reference_id": "100001"})
    clock.value = NOW + timedelta(hours=49)
    assert await service.process_one("owner-a") == "held"
    assert provider.sent == []


@pytest.mark.asyncio
async def test_opaque_signed_status_resolves_unknown_ack_without_another_send(setup):
    from types import SimpleNamespace
    service, provider, _, _, _ = await queue(setup)
    provider.outcome = {"state": "uncertain", "reason": "provider_ack_unknown"}
    assert await service.process_one("owner-a") == "uncertain"
    reference = provider.sent[0][1]["biz_opaque_callback_data"]
    context = SimpleNamespace(user_id="owner-a", channel_id="channel-a", merchant_id="merchant-a")
    event = SimpleNamespace(external_message_id="synthetic-provider-id", delivery_state="delivered", outreach_reference=reference)
    await callbacks.observe_verified_status(service.db, context, event)
    assert (await service.store.rows.find_one({"callback_key": reference}))["state"] == "delivered"
    await callbacks.observe_verified_status(service.db, context, SimpleNamespace(**{**vars(event), "delivery_state": "sent"}))
    assert (await service.store.rows.find_one({"callback_key": reference}))["state"] == "delivered"
    assert len(provider.sent) == 1


@pytest.mark.parametrize("value", ["https://shop.example/cart", "https://shop.example/account/rating", "https://shop.example.evil.test/recover/x", "https://shop.example@evil.test/cart/x", "http://shop.example/cart/x"])
def test_generic_or_foreign_url_is_rejected(value):
    with pytest.raises(ValueError):
        link_suffix(value, "https://shop.example")


def test_only_priced_saudi_recipient_numbers_are_admitted():
    assert phone("0500000001") == RECIPIENT
    with pytest.raises(ValueError):
        phone("+967700000000")
