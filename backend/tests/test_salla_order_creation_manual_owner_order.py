"""Synthetic full manual owner order pilot: no live Salla, payment, or PII."""

import asyncio
from copy import deepcopy
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace as Obj

import pytest
from cryptography.fernet import Fernet
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient

from salla_integration import service as provider
from salla_order_creation import manual_owner_order as manual
from salla_order_creation.manual_confirmation import (
    MANUAL_CHANNEL, MANUAL_INBOX, MANUAL_SOURCE,
)
from salla_order_creation.service import CreationDenied, create_confirmed_salla_order
from salla_order_creation.checkout_readback import resolve_synced_checkout
from salla_order_creation.retention import INDEX_NAME

OWNER = {"id": "owner", "role": "owner", "is_active": True}
INTENT = "manual-" + "a" * 32
BASE = "/manual-draft"


class Rows:
    def __init__(self, ttl_name=INDEX_NAME):
        self.rows = []
        self.ttl_name = ttl_name

    async def find_one(self, query):
        return next((deepcopy(row) for row in self.rows
                     if all(row.get(k) == v for k, v in query.items())), None)

    async def insert_one(self, row):
        if any(x["_id"] == row["_id"] for x in self.rows):
            raise ValueError("duplicate")
        self.rows.append(deepcopy(row))

    async def update_one(self, query, update):
        for row in self.rows:
            if all(row.get(k) == v for k, v in query.items()):
                row.update(update.get("$set", {}))
                return Obj(modified_count=1)
        return Obj(modified_count=0)

    async def index_information(self):
        return {self.ttl_name: {"expireAfterSeconds": 0, "key": [("purge_after", 1)]}}


class DB:
    def __init__(self):
        history = AsyncMongoMockClient().test
        self.salla_shipment_snapshots = history.salla_shipment_snapshots
        self.unified_orders = history.unified_orders
        self.salla_ai_order_quotes = Rows()
        self.salla_ai_order_confirmations = Rows()
        self.salla_ai_order_intents = Rows()
        from salla_order_creation.bank_receipt_retention import EVIDENCE_TTL_NAME, REF_TTL_NAME
        self.salla_ai_bank_receipt_evidence = Rows(EVIDENCE_TTL_NAME)
        self.salla_ai_bank_receipt_refs = Rows(REF_TTL_NAME)
        self.salla_ai_bank_staff_reviews = Rows()
        self.salla_ai_bank_status_intents = Rows()


def order():
    return {
        "customer": {"name": "Synthetic Buyer", "mobile": "0500000000", "email": "buyer@example.invalid"},
        "receiver": {"name": "Synthetic Recipient", "phone": "+966500000001", "country_code": "SA"},
        "courier_id": 220,
        "ship_to": {
            "country": 100, "city": 200, "district": 300, "block": None,
            "street_number": "12", "address_line": "Synthetic street",
            "postal_code": "12345", "short_address": "ABCD1234",
            "building_number": "1234", "additional_number": "4321",
            "geo_coordinates": {"lat": 24.7, "lng": 46.7},
        },
        "accepted_methods": ["mada"],
        "products": [{"identifier_type": "id", "identifier": 400, "quantity": 1,
                      "options": [{"id": 50, "value": ["Synthetic Name"]}]}],
    }


@pytest.fixture
def scenario(monkeypatch):
    db = DB()
    asyncio.run(db.salla_shipment_snapshots.insert_one({
        "user_id": "owner", "updated_at": datetime.now(timezone.utc),
        "details": {"order_id": 311, "courier_id": 220, "courier_name": "Synthetic Carrier",
                    "ship_to": {"country_id": 100}},
    }))
    calls = []
    state = {"scope": "orders.read_write metadata.read products.read payments.read",
             "timeout": False, "wrong_destination": False,
             "bank": False, "bank_under_review": False}
    monkeypatch.setenv("MEZAN_ASSISTED_SALLA_OWNER_ID", "owner")
    monkeypatch.setenv("MEZAN_MANUAL_SALLA_ORDER_PILOT_ENABLED", "1")
    monkeypatch.setenv("MEZAN_MANUAL_SALLA_BANK_PILOT_ENABLED", "0")
    monkeypatch.setenv("MEZAN_ASSISTED_SALLA_BANK_REVIEW_READ_ENABLED", "0")
    monkeypatch.setenv("MEZAN_ASSISTED_SALLA_CHECKOUT_ALLOWED_HOSTS", "checkout.salla.sa")
    monkeypatch.setenv("MEZAN_ASSISTED_SALLA_PRIVATE_FIELDS_KEY", Fernet.generate_key().decode())
    # Pilot never depends on enabling AI routes.
    for flag in ("MEZAN_ASSISTED_SALLA_QUOTE_WRITE_ENABLED",
                 "MEZAN_ASSISTED_SALLA_ORDER_POST_ENABLED",
                 "MEZAN_ASSISTED_SALLA_CHECKOUT_READ_ENABLED"):
        monkeypatch.setenv(flag, "0")

    async def integration(database, owner):
        assert database is db and owner == "owner"
        return {"status": "connected", "scope": state["scope"]}

    async def salla(database, owner, method, path, **kwargs):
        assert database is db and owner == "owner"
        calls.append((method, path, deepcopy(kwargs)))
        if method == "POST" and path == "/orders/90001/status":
            assert state["bank"] and kwargs["single_post_attempt"] is True
            assert kwargs["json"] == {"status_id": 780246489, "send_status_sms": False}
            state["bank_under_review"] = True
            return {"success": True, "data": {"id": 90001}}
        if method == "POST":
            assert path == "/orders" and kwargs["single_post_attempt"] is True
            assert len([c for c in calls if c[:2] == ("POST", "/orders")]) == 1
            payload = kwargs["json"]
            assert payload["courier_id"] == "220"
            assert payload["payment"] == (
                {"status": "pending_payment", "accepted_methods": ["bank"], "method": "bank"}
                if state["bank"] else {"status": "pending_payment", "accepted_methods": ["mada"]}
            )
            assert "shipping_price" not in payload and "checkout_url" not in payload
            assert payload["products"][0]["options"] == [{"id": 50, "value": ["Synthetic Name"]}]
            if state["timeout"]:
                raise TimeoutError("provider private text")
            return {"data": {"id": 90001, "reference_id": 80001,
                             "amounts": {"total": {"amount": 145, "currency": "SAR"}}}}
        assert method == "GET"
        if path == "/products/400":
            return {"data": {"id": 400, "status": "sale", "is_available": True,
                            "quantity": 3, "taxed_price": {"amount": 98, "currency": "SAR"},
                            "options": [{"id": 50, "type": "text", "required": True,
                                         "characters_limit": 50, "values": []}]}}
        if path == "/payment/methods":
            return {"data": [{"slug": "bank"}] if state["bank"] else [{"slug": "mada"}]}
        if state["bank"] and path == "/orders/statuses":
            from tests.test_salla_order_creation_bank_status_guard import statuses
            return {"success": True, "data": statuses()}
        if state["bank"] and path == "/orders/90001":
            return {"success": True, "data": {
                "id": 90001, "payment_method": "bank", "paid_amount": 0,
                "status": {"slug": "under_review" if state["bank_under_review"] else "payment_pending",
                           "customized": {"id": 780246489 if state["bank_under_review"] else 1555791576}},
            }}
        raise AssertionError("unexpected provider path")

    async def destination(database, owner_id, **kwargs):
        assert database is db and owner_id == "owner"
        assert kwargs == {"country_code": "SA", "country_id": 100, "city_id": 200, "district_id": 300}
        return {"receiver_country_code": "SA", "country_id": 100,
                "city_id": 999 if state["wrong_destination"] else 200, "district_id": 300}

    monkeypatch.setattr(provider, "get_integration", integration)
    monkeypatch.setattr(provider, "call_salla", salla)
    monkeypatch.setattr(manual, "resolve_selected_destination", destination)

    def client(user=OWNER):
        async def current_user():
            if user is None:
                raise HTTPException(401)
            return user
        router = APIRouter()
        manual.mount_manual_owner_routes(router, db, current_user)
        app = FastAPI()
        app.include_router(router)
        return TestClient(app)

    return db, calls, state, client


def prepare(client, o=None):
    r = client.post(BASE + "/prepare", json={"intent_id": INTENT, "order": o or order()})
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    result = r.json()
    assert result["state"] == "ready_for_owner_confirmation"
    assert result["verified_total_sar"] is None and result["checkout_url"] is None
    return {"intent_id": INTENT, "quote_ref": result["quote_ref"],
            "quote_digest": result["quote_digest"], "quote_version": result["quote_version"],
            "authorize_unpaid_creation": True}


def test_manual_owner_approval_separate_and_single_post_replay(scenario):
    db, calls, _, make = scenario
    c = make()
    assert c.get(BASE + "/creation-capability").json()["manual_creation_enabled"] is True
    data = prepare(c)
    assert all(method == "GET" for method, _, _ in calls)
    quote = db.salla_ai_order_quotes.rows[0]
    assert quote["confirmation_channel"] == MANUAL_CHANNEL
    assert quote["inbox_id"] == MANUAL_INBOX and quote["conversation_id"] == INTENT
    assert quote["total_sar"] is None and quote["carrier_selection_mode"] == "company_identity"
    assert b"Synthetic Buyer" not in quote["encrypted_order_payload"]
    assert not db.salla_ai_order_confirmations.rows
    r = c.post(BASE + "/confirm", json=data)
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "created_amount_unverified"
    assert r.json()["amount_confirmed"] is False
    approval = db.salla_ai_order_confirmations.rows[0]
    assert approval["source"] == MANUAL_SOURCE and approval["owner_approved"] is True
    assert approval["payment_confirmed"] is False
    assert "message_id" not in approval
    assert db.salla_ai_order_intents.rows[0]["manual_approval_ref"] == approval["approval_ref"]
    assert "confirmation_message_id" not in db.salla_ai_order_intents.rows[0]
    again = c.post(BASE + "/confirm", json=data)
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert again.json()["salla_order_id"] == 90001
    assert len([x for x in calls if x[0] == "POST"]) == 1
    assert c.get(BASE + "/intent/" + INTENT).json()["reference_id"] == 80001


def test_manual_timeout_cannot_repost(scenario):
    db, calls, state, make = scenario
    c = make()
    data = prepare(c)
    state["timeout"] = True
    r = c.post(BASE + "/confirm", json=data)
    assert r.status_code == 200 and r.json()["state"] == "unknown"
    assert c.get(BASE + "/intent/" + INTENT).json()["needs_reconciliation"] is True
    assert c.post(BASE + "/confirm", json=data).json()["state"] == "unknown"
    assert len([x for x in calls if x[0] == "POST"]) == 1
    assert c.post(BASE + "/prepare", json={"intent_id": INTENT, "order": order()}).status_code == 409


@pytest.mark.parametrize("user,status", [
    (None, 401), ({"id": "staff", "role": "employee"}, 403),
    ({"id": "other", "role": "owner"}, 503),
])
def test_wrong_actor_denied_before_source(scenario, user, status):
    db, calls, _, make = scenario
    c = make(user)
    assert c.post(BASE + "/prepare", json={"intent_id": INTENT, "order": order()}).status_code == status
    assert calls == [] and db.salla_ai_order_quotes.rows == []


def test_manual_disabled_before_source(scenario, monkeypatch):
    db, calls, _, make = scenario
    monkeypatch.setenv("MEZAN_MANUAL_SALLA_ORDER_PILOT_ENABLED", "0")
    c = make()
    assert c.get(BASE + "/creation-capability").json()["manual_creation_enabled"] is False
    assert c.post(BASE + "/prepare", json={"intent_id": INTENT, "order": order()}).status_code == 503
    assert calls == [] and db.salla_ai_order_quotes.rows == []


@pytest.mark.parametrize("edit", ["cod", "bank", "customer_id", "no_email", "wrong_coordinates", "price", "bool_id"])
def test_manual_schema_rejects_untrusted_or_incomplete_fields(scenario, edit):
    db, calls, _, make = scenario
    o = order()
    if edit in ("cod", "bank"):
        o["accepted_methods"] = [edit]
    elif edit == "customer_id":
        o["customer"]["id"] = 123
    elif edit == "no_email":
        o["customer"]["email"] = ""
    elif edit == "wrong_coordinates":
        o["ship_to"]["geo_coordinates"] = {"lat": 0, "lng": 0}
    elif edit == "price":
        o["shipping_price"] = 5
    else:
        o["courier_id"] = True
    r = make().post(BASE + "/prepare", json={"intent_id": INTENT, "order": o})
    assert r.status_code == 400
    assert calls == [] and db.salla_ai_order_quotes.rows == []
    assert "Synthetic" not in r.text and "buyer@example" not in r.text


def test_manual_approval_not_forgeable_or_usable_by_chat_channel(scenario):
    db, calls, _, make = scenario
    c = make()
    data = prepare(c)
    for change in ({"authorize_unpaid_creation": False}, {"quote_digest": "b" * 64},
                   {"quote_version": 2}, {"message_id": 501}):
        r = c.post(BASE + "/confirm", json={**data, **change})
        assert r.status_code in (400, 409)
    assert not db.salla_ai_order_confirmations.rows
    assert all(x[0] == "GET" for x in calls)

    async def no_post(*args, **kwargs):
        raise AssertionError("unapproved channel must not dispatch")
    with pytest.raises(CreationDenied, match="manual_quote_requires_owner_approval"):
        asyncio.run(create_confirmed_salla_order(
            db, user_id="owner", actor_id="owner", intent_id=INTENT,
            inbox_id=MANUAL_INBOX, conversation_id=INTENT, order=manual.parse_manual_order(order()),
            post_salla=no_post, enabled=True,
        ))
    with pytest.raises(CreationDenied, match="independent_manual_owner_approval_required"):
        asyncio.run(create_confirmed_salla_order(
            db, user_id="owner", actor_id="owner", intent_id=INTENT,
            inbox_id=MANUAL_INBOX, conversation_id=INTENT, order=manual.parse_manual_order(order()),
            post_salla=no_post, enabled=True, manual_owner_pilot=True,
        ))


def test_manual_checkout_waits_for_same_order_and_real_online_payment(scenario):
    db, _, _, make = scenario
    c = make()
    data = prepare(c)
    assert c.post(BASE + "/confirm", json=data).status_code == 200
    proof = db.salla_ai_order_confirmations.rows[0]
    synced = Obj(order_id="90001", order_number="80001", status="waiting",
                 status_native="بانتظار الدفع", totals=Obj(currency="SAR", total=145),
                 payment=Obj(method="mada", status="pending_payment", paid_amount=0,
                             collection_status="unpaid",
                             checkout_url="https://checkout.salla.sa/pay/synthetic"))
    async def load(owner, reference):
        assert owner == "owner" and reference == "80001"
        return synced

    kwargs = dict(owner_id="owner", intent_id=INTENT, inbox_id=MANUAL_INBOX,
                  conversation_id=INTENT, quote_ref=data["quote_ref"],
                  quote_digest=data["quote_digest"], quote_version=data["quote_version"],
                  confirmation_message_id=None, manual_approval_ref=proof["approval_ref"],
                  load_order=load, allowed_hosts=frozenset({"checkout.salla.sa"}))
    result = asyncio.run(resolve_synced_checkout(db, **kwargs))
    assert result["state"] == "ready" and result["total_sar"] == "145.00"
    assert result["amount_verified"] is True
    for edit in ({"manual_approval_ref": "manual." + "b" * 64},
                 {"manual_approval_ref": None, "confirmation_message_id": 501},
                 {"quote_digest": "b" * 64}):
        assert asyncio.run(resolve_synced_checkout(db, **{**kwargs, **edit}))["checkout_url"] is None
    synced.payment.method = "bank"
    assert asyncio.run(resolve_synced_checkout(db, **kwargs))["checkout_url"] is None
    synced.payment.method = "mada"
    synced.order_id = "90002"
    assert asyncio.run(resolve_synced_checkout(db, **kwargs))["checkout_url"] is None


SYNTHETIC_RECEIPT = b"\x89PNG\r\n\x1a\nsynthetic-only-receipt"


def enable_manual_bank(scenario, monkeypatch):
    db, calls, state, make = scenario
    monkeypatch.setenv("MEZAN_MANUAL_SALLA_BANK_PILOT_ENABLED", "1")
    monkeypatch.setenv("MEZAN_ASSISTED_SALLA_BANK_REVIEW_READ_ENABLED", "1")
    state["bank"] = True
    o = order()
    o["accepted_methods"] = ["bank"]
    return db, calls, state, make, o


def upload(c, *, intent_id=INTENT, amount="165.00", content=SYNTHETIC_RECEIPT,
           currency="SAR", mime="image/png"):
    return c.post(BASE + "/" + intent_id + "/receipt", content=content, headers={
        "Content-Type": mime, "X-Mezan-Receipt-Amount": amount,
        "X-Mezan-Receipt-Currency": currency,
    })


def test_manual_bank_receipt_required_and_no_provider_call_before_receipt(scenario, monkeypatch):
    db, calls, _, make, o = enable_manual_bank(scenario, monkeypatch)
    c = make()
    assert c.get(BASE + "/creation-capability").json()["bank_creation_enabled"] is True
    r = c.post(BASE + "/prepare", json={"intent_id": INTENT, "order": o})
    assert r.status_code == 409
    assert calls == []
    assert db.salla_ai_order_quotes.rows == []
    for bad in ({"amount": "0"}, {"amount": "NaN"}, {"content": b"invalid"}):
        assert upload(c, **bad).status_code == 400
    assert db.salla_ai_bank_receipt_evidence.rows == []


def test_manual_bank_unpaid_creation_and_shared_staff_case(scenario, monkeypatch):
    from salla_order_creation.manual_bank_receipt import read_manual_review_attachment
    from salla_order_creation.bank_staff_worklist import _source
    db, calls, state, make, o = enable_manual_bank(scenario, monkeypatch)
    c = make()
    first = upload(c)
    assert first.status_code == 200 and first.json()["paid"] is False
    assert upload(c).json() == first.json()
    assert upload(c, amount="166.00").status_code == 400
    row = db.salla_ai_bank_receipt_evidence.rows[0]
    assert SYNTHETIC_RECEIPT not in row["encrypted_receipt"]
    assert row["source_message_id"] is None and row["source_attachment_id"] is None
    assert not db.salla_ai_bank_receipt_refs.rows
    # Owner removed the cross-order duplicate receipt business check.
    assert upload(c, intent_id="manual-" + "b" * 32).status_code == 200
    data = prepare(c, o)
    quote = db.salla_ai_order_quotes.rows[0]
    assert quote["receipt_origin"] == "manual" and quote["bank_id"] is None
    assert quote["receipt_beneficiary_verified"] is False
    assert quote["total_sar"] is None and quote["shipping_price_verified"] is False
    assert all(method == "GET" for method, _, _ in calls)
    result = c.post(BASE + "/confirm", json=data)
    assert result.status_code == 200, result.text
    assert result.json()["state"] == "created_bank_review_pending"
    assert result.json()["bank_credit_confirmed"] is False
    assert result.json()["checkout_url"] is None and result.json()["amount_confirmed"] is False
    assert state["bank_under_review"] is True
    assert c.post(BASE + "/confirm", json=data).json()["replayed"] is True
    assert len([x for x in calls if x[:2] == ("POST", "/orders")]) == 1
    assert len([x for x in calls if x[:2] == ("POST", "/orders/90001/status")]) == 1
    assert all(path != "/payment/banks" for _, path, _ in calls)
    case = db.salla_ai_bank_staff_reviews.rows[0]
    assert case["receipt_origin"] == "manual"
    assert case["paid"] is False and case["fulfillment_eligible"] is False
    assert case["receipt_amount_sar"] == "165.00"
    projected = _source(case)
    assert projected["receipt_origin"] == "manual"
    assert "encrypted_receipt" not in projected
    assert asyncio.run(read_manual_review_attachment(
        db, owner_id="owner", intent_id=INTENT)) == ("image/png", SYNTHETIC_RECEIPT)
    from salla_order_creation.manual_bank_receipt import ManualReceiptDenied
    with pytest.raises(ManualReceiptDenied):
        asyncio.run(read_manual_review_attachment(db, owner_id="other", intent_id=INTENT))


def test_manual_bank_disabled_does_not_stage_file(scenario):
    db, calls, _, make = scenario
    assert upload(make()).status_code == 503
    assert db.salla_ai_bank_receipt_evidence.rows == [] and calls == []


def test_manual_bank_tampered_encrypted_attachment_blocks_creation(scenario, monkeypatch):
    db, calls, _, make, o = enable_manual_bank(scenario, monkeypatch)
    c = make()
    assert upload(c).status_code == 200
    data = prepare(c, o)
    db.salla_ai_bank_receipt_evidence.rows[0]["encrypted_receipt"] += b"tampered"
    result = c.post(BASE + "/confirm", json=data)
    assert result.status_code == 409
    assert not any(method == "POST" for method, _, _ in calls)


def test_owner_coupon_goes_through_authoritative_check_and_one_pending_order(scenario, monkeypatch):
    from tests.test_salla_order_creation_discounts import coupon
    db, calls, state, make = scenario
    c = make()
    o = dict(order(), discount_code="Am_5")
    denied = c.post(BASE + "/prepare", json={"intent_id": INTENT, "order": o})
    assert denied.status_code == 409 and not db.salla_ai_order_quotes.rows
    state["scope"] += " marketing.read"
    old_request = provider.call_salla
    async def request(database, owner, method, path, **kwargs):
        if method == "GET" and path in ("/coupons", "/coupons/55"):
            return {"success": True, "data": [coupon()] if path == "/coupons" else coupon()}
        return await old_request(database, owner, method, path, **kwargs)
    monkeypatch.setattr(provider, "call_salla", request)
    data = prepare(c, o)
    assert db.salla_ai_order_quotes.rows[0]["discount_code"] == "Am_5"
    assert c.post(BASE + "/confirm", json=data).status_code == 200
    assert c.post(BASE + "/confirm", json=data).json()["replayed"] is True
    posts = [kw for method, path, kw in calls if method == "POST" and path == "/orders"]
    assert len(posts) == 1 and posts[0]["single_post_attempt"] is True
    assert posts[0]["json"]["coupon_code"] == "Am_5"
    assert posts[0]["json"]["payment"]["status"] == "pending_payment"
