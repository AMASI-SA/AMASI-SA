"""Synthetic acknowledged WA cart -> owner quote -> canonical native order.

No live Salla, payment, customer, deployment or financial write is exercised.
"""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from types import SimpleNamespace as Obj

from cryptography.fernet import Fernet
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient
import pytest
import pytest_asyncio

from salla_order_creation import manual_handoff as service
from salla_order_creation import manual_handoff_routes as routes
from salla_order_creation.manual_handoff_contract import (HandoffDenied, PATH, RETENTION, canonical_lines,
                                                         linked_native_cart_matches, native_order_matches, parse_handoff, wire)
from salla_order_creation.manual_confirmation import MANUAL_CHANNEL, MANUAL_INBOX, _proof_key
from salla_order_creation.payload import PendingOrder
from salla_order_creation.quote_cipher import encrypt_order_payload
from salla_order_creation.service import intent_storage_id, order_digest

NOW = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
OWNER, REF, INTENT = "synthetic-owner", "a" * 64, "manual-" + "b" * 32
KEY = b"H" * 32


def payload(ref=REF):
    return {"schema": "amasi_sales_handoff_v2", "handoff_ref": ref,
            "observed_at": int(NOW.timestamp()) - 10, "retention_until": int(NOW.timestamp()) - 10 + RETENTION,
            "strategy": "regular_candidate", "lines": [{"product_id": "400", "quantity": 2,
            "options": [{"option_id": "10", "choice_ids": ["11"]}], "private_option_ids": ["50"]}]}


def approved_order():
    return PendingOrder.model_validate({
        "customer": {"name": "Synthetic Buyer", "mobile": "+966500000000", "email": "buyer@example.invalid"},
        "receiver": {"name": "Synthetic Recipient", "phone": "+966500000001", "country_code": "SA"},
        "courier_id": 220,
        "ship_to": {"country": 100, "city": 200, "district": 300, "block": None, "street_number": "12",
                    "address_line": "Synthetic street", "postal_code": "12345", "short_address": "ABCD1234",
                    "building_number": "1234", "additional_number": "4321", "geo_coordinates": {"lat": 24.7, "lng": 46.7}},
        "accepted_methods": ["mada"],
        "products": [{"identifier_type": "id", "identifier": 400, "quantity": 2,
                      "options": [{"id": 10, "value": ["11"]}, {"id": 50, "value": ["اسم تجريبي"]}]}]})


async def catalog(db, owner, product_id):
    assert owner == OWNER and product_id == 400
    return {"source": "salla_product_details", "product_id": 400, "can_use_as_final_quote": False,
            "taxed_base_price_sar": "100.00", "available_quantity": 20,
            "options": [{"option_id": 10, "type": "select", "required": True,
                         "values": [{"value_id": 11, "price_delta_sar": "0.00"}]},
                        {"option_id": 50, "type": "text", "required": True, "characters_limit": 50}]}


async def allowed():
    return True


def native():
    return Obj(order_id="90001", order_number="80001", created_at=NOW,
               source=Obj(fetched_at=NOW + timedelta(seconds=2)),
               items=[Obj(product_id="400", quantity=2.0, custom_fields=[], options_raw=[
                   {"id": 10, "value": "Large", "raw": {"id": 10, "value": {"id": 11, "name": "Large"}}},
                   {"id": 50, "type": "text", "value": "اسم تجريبي"}])])


@pytest_asyncio.fixture
async def scenario(monkeypatch):
    db = AsyncMongoMockClient().handoffs
    await service.install_indexes(db)
    await db.users.insert_one({"id": OWNER, "role": "owner", "is_active": True})
    monkeypatch.setenv("MEZAN_ASSISTED_SALLA_PRIVATE_FIELDS_KEY", Fernet.generate_key().decode())
    order = approved_order()
    quote = {"_id": "quote-row", "user_id": OWNER, "intent_id": INTENT, "inbox_id": MANUAL_INBOX,
             "conversation_id": INTENT, "confirmation_channel": MANUAL_CHANNEL, "prepared_by": OWNER,
             "source_contact_id": None, "source_message_id": None, "carrier_selection_mode": "company_identity",
             "version": 1, "quote_ref": "quote." + "c" * 32, "payload_digest": order_digest(order),
             "encrypted_order_payload": encrypt_order_payload(order, owner_id=OWNER, intent_id=INTENT),
             "products_verified": True, "verified_at": NOW - timedelta(seconds=1), "expires_at": NOW + timedelta(minutes=10)}
    await db.salla_ai_order_quotes.insert_one(quote)
    await service.record_handoff(db, owner=OWNER, body=wire(payload()), now=NOW)
    return db, order, quote


async def select(scenario, **changes):
    db, _, quote = scenario
    fields = dict(owner=OWNER, handoff_ref=REF, intent_id=INTENT, quote_ref=quote["quote_ref"],
                  quote_digest=quote["payload_digest"], quote_version=1, source_summary_reviewed=True,
                  private_options_reviewed=True, authorize=allowed, product_reader=catalog, now=NOW)
    fields.update(changes)
    return await service.select_handoff(db, **fields)


async def dispatched(db, **changes):
    row = {"_id": intent_storage_id(OWNER, INTENT), "user_id": OWNER, "actor_id": OWNER,
           "intent_id": INTENT, "inbox_id": MANUAL_INBOX, "conversation_id": INTENT,
           "confirmation_channel": MANUAL_CHANNEL, "state": "created_amount_unverified",
           "payload_digest": order_digest(approved_order()), "quote_version": 1,
           "manual_approval_ref": "manual." + _proof_key(OWNER, INTENT), "created_at": NOW + timedelta(seconds=1),
           "salla_order_id": 90001, "reference_id": 80001}
    row.update(changes)
    await db.salla_ai_order_intents.insert_one(row)


@pytest.mark.asyncio
async def test_full_owner_selection_exact_native_link_and_idempotent_replay(scenario):
    db, _, _ = scenario
    selected = await select(scenario)
    assert selected["basis"] == "owner_attested_private_options"
    assert selected["handoff_private_text_machine_verified"] is False
    assert await select(scenario) == selected
    await dispatched(db)

    async def reader(owner, number):
        assert owner == OWNER and number == "80001"
        return native()

    results = await asyncio.gather(*[service.link_selected_order(db, owner=OWNER, intent_id=INTENT, secret=KEY,
        authorize=allowed, load_order=reader, now=NOW + timedelta(seconds=3)) for _ in range(5)])
    assert all(result["status"] == "linked" for result in results)
    assert await db[service.LINKS].count_documents({}) == 1
    link = await db[service.LINKS].find_one({})
    assert link["order_number"] == "80001" and link["approved_private_text_order_verified"] is True
    assert "اسم تجريبي" not in str(link)
    assert "buyer@example.invalid" not in str(link)
    assert linked_native_cart_matches(native(), link, secret=KEY, owner=OWNER)
    changed = native(); changed.items[0].options_raw[1]["value"] = "different text"
    assert not linked_native_cart_matches(changed, link, secret=KEY, owner=OWNER)
    assert not linked_native_cart_matches(native(), link, secret=b"J" * 32, owner=OWNER)
    replay = await service.link_selected_order(db, owner=OWNER, intent_id=INTENT, secret=KEY, authorize=allowed,
                                                now=NOW + timedelta(seconds=4))
    assert replay["replayed"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("source_summary_reviewed", False), ("private_options_reviewed", False),
                                         ("quote_version", True), ("quote_digest", "d" * 64)])
async def test_owner_review_and_quote_binding_fail_closed(scenario, field, value):
    with pytest.raises(HandoffDenied):
        await select(scenario, **{field: value})
    assert await scenario[0][service.SELECTIONS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_wrong_owner_or_revoked_owner_does_not_select(scenario):
    async def denied(): return False
    with pytest.raises(HandoffDenied):
        await select(scenario, authorize=denied)
    with pytest.raises(HandoffDenied):
        await select(scenario, owner="another-owner")


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["quantity", "product", "choice", "private", "group"])
async def test_cart_mismatch_including_private_declaration_and_option_group(scenario, changed):
    db, _, _ = scenario
    body = payload("d" * 64)
    line = body["lines"][0]
    if changed == "quantity": line["quantity"] = 1
    if changed == "product": line["product_id"] = "401"
    if changed == "choice": line["options"][0]["choice_ids"] = ["12"]
    if changed == "private": line["private_option_ids"] = []
    if changed == "group": line["options"][0]["option_id"] = "20"
    await service.record_handoff(db, owner=OWNER, body=wire(body), now=NOW)
    with pytest.raises(HandoffDenied, match="cart_mismatch"):
        await select(scenario, handoff_ref="d" * 64)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["optional", "hidden"])
async def test_private_optional_or_inactive_omission_is_explicitly_owner_attested(scenario, kind):
    db, order, quote = scenario
    order.products[0].options = order.products[0].options[:1]
    quote["payload_digest"] = order_digest(order)
    quote["encrypted_order_payload"] = encrypt_order_payload(order, owner_id=OWNER, intent_id=INTENT)
    await db.salla_ai_order_quotes.update_one({"_id": quote["_id"]}, {"$set": quote})
    async def current_catalog(*args):
        data = await catalog(*args)
        private = data["options"][1]
        if kind == "optional": private["required"] = False
        else: private.update(visibility="on_condition", visibility_condition_type="=",
                             visibility_condition_option=10, visibility_condition_value=12)
        return data
    changed = (db, order, quote)
    with pytest.raises(HandoffDenied, match="private_review_required"):
        await select(changed, product_reader=current_catalog, private_options_reviewed=False)
    result = await select(changed, product_reader=current_catalog)
    assert result["basis"] == "owner_attested_private_options"
    selected = await db[service.SELECTIONS].find_one({})
    assert selected["lines"][0]["private_option_ids"] == []
    assert selected["source_cart_digest"] != selected["selected_cart_digest"]
    await dispatched(db, payload_digest=quote["payload_digest"])
    async def final_order(*_):
        result = native(); result.items[0].options_raw = result.items[0].options_raw[:1]
        return result
    result = await service.link_selected_order(db, owner=OWNER, intent_id=INTENT, secret=KEY,
        authorize=allowed, load_order=final_order, now=NOW + timedelta(seconds=3))
    assert result["status"] == "linked" and result["handoff_private_text_machine_verified"] is False


@pytest.mark.asyncio
async def test_owner_attestation_cannot_omit_a_required_active_private_option(scenario):
    db, order, quote = scenario
    order.products[0].options = order.products[0].options[:1]
    quote["payload_digest"] = order_digest(order)
    quote["encrypted_order_payload"] = encrypt_order_payload(order, owner_id=OWNER, intent_id=INTENT)
    await db.salla_ai_order_quotes.update_one({"_id": quote["_id"]}, {"$set": quote})
    with pytest.raises(HandoffDenied, match="cart_unverified"):
        await select((db, order, quote))
    assert await db[service.SELECTIONS].count_documents({}) == 0


@pytest.mark.parametrize("mutation", ["quantity", "product", "choice", "text", "missing", "extra", "labels", "custom", "fraction"])
def test_final_native_cart_exactness(mutation):
    dto = native()
    item = dto.items[0]
    if mutation == "quantity": item.quantity = 1
    if mutation == "product": item.product_id = "401"
    if mutation == "choice": item.options_raw[0]["raw"]["value"]["id"] = 12
    if mutation == "text": item.options_raw[1]["value"] = "اسم مختلف"
    if mutation == "missing": item.options_raw.pop()
    if mutation == "extra": item.options_raw.append({"id": 99, "value": ["123"]})
    if mutation == "labels": item.options_raw[0] = {"id": 10, "value": "Large"}
    if mutation == "custom": item.custom_fields = [{"text": "unrepresented"}]
    if mutation == "fraction": item.quantity = 1.5
    assert not native_order_matches(dto, approved_order(), payload()["lines"])


def test_preserved_provider_ids_and_private_numeric_text_do_not_use_labels():
    assert native_order_matches(native(), approved_order(), payload()["lines"])
    order, dto = approved_order(), native()
    order.products[0].options[1].value = ["12345"]
    dto.items[0].options_raw[1]["value"] = "12345"
    assert native_order_matches(dto, order, payload()["lines"])


@pytest.mark.asyncio
async def test_missing_native_sync_returns_pending_without_inserting_link(scenario):
    db, _, _ = scenario
    await select(scenario)
    await dispatched(db)
    async def unavailable(*_): raise LookupError()
    result = await service.link_selected_order(db, owner=OWNER, intent_id=INTENT, secret=KEY, authorize=allowed,
                                              load_order=unavailable, now=NOW + timedelta(seconds=3))
    assert result["status"] == "waiting_for_order_sync"
    assert await db[service.LINKS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_no_late_selection_after_dispatch_or_legacy_approval(scenario):
    db, _, _ = scenario
    await dispatched(db)
    with pytest.raises(HandoffDenied, match="select_before_dispatch"):
        await select(scenario)
    assert await db[service.SELECTIONS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_uniqueness_same_handoff_cannot_select_two_intents(scenario):
    db, order, quote = scenario
    other = "manual-" + "d" * 32
    duplicate = {**quote, "_id": "other-quote", "intent_id": other, "conversation_id": other,
                 "encrypted_order_payload": encrypt_order_payload(order, owner_id=OWNER, intent_id=other)}
    await db.salla_ai_order_quotes.insert_one(duplicate)
    results = await asyncio.gather(select(scenario), select((db, order, duplicate), intent_id=other), return_exceptions=True)
    assert sum(isinstance(value, dict) for value in results) == 1
    assert await db[service.SELECTIONS].count_documents({}) == 1


@pytest.mark.asyncio
async def test_ambiguous_human_display_prefix_never_guesses_customer_or_cart(scenario):
    db, _, _ = scenario
    colliding = REF[:12] + "e" * 52
    await service.record_handoff(db, owner=OWNER, body=wire(payload(colliding)), now=NOW)
    with pytest.raises(HandoffDenied, match="display_reference_ambiguous"):
        await select(scenario)
    assert await db[service.SELECTIONS].count_documents({}) == 0


@pytest.mark.asyncio
async def test_release_fences_before_removing_selection_and_late_confirm_never_posts(scenario, monkeypatch):
    from salla_order_creation import manual_owner_order as manual
    from salla_integration import service as provider
    db, _, quote = scenario
    await select(scenario)
    called = []
    async def no_provider(*args, **kwargs):
        called.append(True)
        raise AssertionError("aborted intent must never call provider")
    monkeypatch.setattr(provider, "call_salla", no_provider)
    result = await service.release_unsubmitted_selection(db, owner=OWNER, intent_id=INTENT, authorize=allowed, now=NOW)
    assert result["selection_released"] is True and result["order_created"] is False
    assert await db[service.SELECTIONS].count_documents({}) == 0
    fence = await db.salla_ai_order_intents.find_one({"_id": intent_storage_id(OWNER, INTENT)})
    assert fence["state"] == "aborted_before_dispatch" and fence["dispatch_prohibited"] is True
    confirmation = {"intent_id": INTENT, "quote_ref": quote["quote_ref"], "quote_digest": quote["payload_digest"],
                    "quote_version": 1, "authorize_unpaid_creation": True}
    late = await manual._confirm(db, OWNER, confirmation)
    assert late["state"] == "aborted_before_dispatch" and late["replayed"] is True
    assert called == []
    assert (await service.release_unsubmitted_selection(db, owner=OWNER, intent_id=INTENT, authorize=allowed, now=NOW))["selection_released"] is True
    status = await service.selection_status(db, owner=OWNER, intent_id=INTENT, authorize=allowed, now=NOW)
    assert status["status"] == "aborted_before_dispatch" and status["selection_released"] is True
    assert (await service.list_handoffs(db, owner=OWNER, authorize=allowed, now=NOW))["handoffs"][0]["status"] == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("dispatch_first", [False, True])
async def test_abort_races_real_manual_dispatch_writer_only_one_wins(scenario, monkeypatch, dispatch_first):
    from salla_order_creation import manual_owner_order as manual
    from salla_integration import service as provider
    db, _, quote = scenario
    await select(scenario)
    current = datetime.now(timezone.utc)
    # Real creation service uses its process clock. Give the synthetic quote
    # the complete normal unpaid-owner contract without changing its cart.
    await db.salla_ai_order_quotes.update_one({"_id": quote["_id"]}, {"$set": {
        "source": "mezan_verified_unpaid_order_intent_v1", "state": "authorized_for_pending_creation",
        "post_create_salla_total": True, "pricing_verified": False, "shipping_price_verified": False,
        "online_only": True, "total_sar": None, "carrier_eligibility_verified": True,
        "payment_methods_verified": True, "verified_at": current - timedelta(seconds=1),
        "expires_at": current + timedelta(minutes=5)}})
    calls = []
    async def post(database, owner, method, path, **kwargs):
        calls.append((method, path))
        assert database is db and owner == OWNER and method == "POST" and path == "/orders"
        assert kwargs["single_post_attempt"] is True
        await asyncio.sleep(0)  # Permit the competing abort after reservation.
        return {"data": {"id": 90001, "reference_id": 80001}}
    monkeypatch.setattr(provider, "call_salla", post)
    confirmation = {"intent_id": INTENT, "quote_ref": quote["quote_ref"], "quote_digest": quote["payload_digest"],
                    "quote_version": 1, "authorize_unpaid_creation": True}
    operations = [service.release_unsubmitted_selection(db, owner=OWNER, intent_id=INTENT, authorize=allowed, now=current),
                  manual._confirm(db, OWNER, confirmation)]
    if dispatch_first: operations.reverse()
    results = await asyncio.gather(*operations, return_exceptions=True)
    fence = await db.salla_ai_order_intents.find_one({"_id": intent_storage_id(OWNER, INTENT)})
    if dispatch_first:
        assert calls == [("POST", "/orders")]
    if fence["state"] == "aborted_before_dispatch":
        assert calls == []
        assert await db[service.SELECTIONS].count_documents({}) == 0
        assert (await manual._confirm(db, OWNER, confirmation))["state"] == "aborted_before_dispatch"
        assert calls == []
    else:
        assert fence["state"] in {"created", "created_amount_unverified"}
        assert calls == [("POST", "/orders")]
        assert await db[service.SELECTIONS].count_documents({}) == 1
        assert any(isinstance(result, HandoffDenied) for result in results)
    assert await db.salla_ai_order_intents.count_documents({}) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["sending", "unknown", "created", "created_amount_unverified"])
async def test_release_never_deletes_or_changes_existing_dispatch(scenario, state):
    db, _, _ = scenario
    await select(scenario)
    await dispatched(db, state=state)
    before = await db.salla_ai_order_intents.find_one({})
    with pytest.raises(HandoffDenied, match="dispatch_already_reserved"):
        await service.release_unsubmitted_selection(db, owner=OWNER, intent_id=INTENT, authorize=allowed, now=NOW)
    assert await db.salla_ai_order_intents.find_one({}) == before
    assert await db[service.SELECTIONS].count_documents({}) == 1


@pytest.mark.asyncio
async def test_ingest_idempotency_conflicting_body_ttl_and_required_indexes(scenario):
    db, _, _ = scenario
    replay = await service.record_handoff(db, owner=OWNER, body=wire(payload()), now=NOW)
    assert replay["status"] == "already_recorded"
    altered = payload(); altered["lines"][0]["quantity"] = 1
    with pytest.raises(HandoffDenied, match="reference_conflict"):
        await service.record_handoff(db, owner=OWNER, body=wire(altered), now=NOW)
    await db[service.LINKS].drop_index("wa_handoff_link_ref_v2")
    with pytest.raises(HandoffDenied, match="indexes_unavailable"):
        await service.record_handoff(db, owner=OWNER, body=wire(payload("d" * 64)), now=NOW)


@pytest.mark.parametrize("mutation", ["future", "expired", "ttl", "pii", "duplicate", "ambiguous", "noncanonical"])
def test_closed_bounded_handoff_contract(mutation):
    data = payload()
    if mutation == "future":
        data["observed_at"] += 1000; data["retention_until"] += 1000
    if mutation == "expired":
        data["observed_at"] -= RETENTION; data["retention_until"] -= RETENTION
    if mutation == "ttl": data["retention_until"] += 1
    if mutation == "pii": data["customer_phone"] = "+966500000000"
    if mutation == "duplicate": data["lines"].append(deepcopy(data["lines"][0]))
    if mutation == "ambiguous": data["lines"][0]["private_option_ids"] = ["10"]
    if mutation == "noncanonical": data["lines"][0]["product_id"] = "0400"
    with pytest.raises(HandoffDenied): parse_handoff(wire(data), now=int(NOW.timestamp()))


def signed(body, *, nonce="n" * 32, path=PATH, key=KEY):
    stamp, key_id = str(int(NOW.timestamp())), "sales-handoff-test"
    signature = hmac.new(key, "\n".join(("POST", path, stamp, nonce, key_id,
        hashlib.sha256(body).hexdigest())).encode("ascii"), hashlib.sha256).hexdigest()
    return {"content-type": "application/json", "x-amasi-timestamp": stamp, "x-amasi-nonce": nonce,
            "x-amasi-key-id": key_id, "x-amasi-signature": signature}


def test_internal_http_transport_scope_replay_and_uniform_auth(monkeypatch):
    db = AsyncMongoMockClient().wire
    asyncio.run(service.install_indexes(db))
    claimed = set()
    def claim(value, ttl):
        assert ttl >= 601
        if value in claimed: return False
        claimed.add(value); return True
    app = FastAPI()
    ingest = routes.SalesHandoffRecordService(db, fixed_owner_id=OWNER, active_keys={"sales-handoff-test": KEY},
        claim_nonce=claim, rate_limit=lambda _: True, clock=lambda: NOW)
    app.include_router(routes.make_internal_router(ingest), prefix="/api")
    client, body = TestClient(app), wire(payload())
    response = client.post(PATH, content=body, headers=signed(body))
    assert response.status_code == 200 and response.json()["status"] == "accepted"
    assert response.headers["cache-control"] == "no-store"
    assert client.post(PATH, content=body, headers=signed(body)).status_code == 401
    assert client.post(PATH, content=body, headers=signed(body, nonce="m" * 32)).json()["status"] == "already_recorded"
    for kwargs in ({"path": "/api/internal/whatsapp/catalog/read"}, {"key": b"X" * 32}):
        assert client.post(PATH, content=body, headers=signed(body, nonce="q" * 32, **kwargs)).status_code == 401
    assert client.post(PATH, content=body + b" ", headers=signed(body, nonce="r" * 32)).status_code == 401
    assert client.post(PATH + "?owner=other", content=body, headers=signed(body, nonce="s" * 32)).status_code == 401


def test_default_off_configuration_and_owner_only_routes(monkeypatch):
    db = AsyncMongoMockClient().owners
    monkeypatch.setenv("AMASI_WHATSAPP_SALES_HANDOFF_ENABLED", "0")
    assert routes.mount_internal_if_enabled(APIRouter(), db) is False
    app, router = FastAPI(), APIRouter()
    identity = {"id": OWNER, "role": "owner", "is_active": True}
    async def current_user(): return identity
    routes.mount_owner_routes(router, db, current_user)
    app.include_router(router)
    client = TestClient(app)
    assert client.get("/manual-draft/handoffs/capability").json()["sales_handoff_enabled"] is False
    assert client.get("/manual-draft/handoffs").status_code == 503
    identity["role"] = "staff"
    assert client.get("/manual-draft/handoffs").status_code == 403
    identity.update(role="owner", is_active=False)
    assert client.get("/manual-draft/handoffs/capability").status_code == 403


@pytest.mark.asyncio
async def test_actual_owner_http_flow_fresh_permission_and_server_bound_financial_scope(scenario, monkeypatch):
    from salla_order_creation import readers
    from order_engine import whatsapp_financial_outcome as financial
    db, _, quote = scenario
    for key, value in {"AMASI_WHATSAPP_SALES_HANDOFF_ENABLED": "1", "AMASI_WHATSAPP_SALES_HANDOFF_OWNER_ID": OWNER,
                       "AMASI_WHATSAPP_SALES_HANDOFF_KEY_ID": "handoff", "AMASI_WHATSAPP_SALES_HANDOFF_KEY_HEX": KEY.hex(),
                       "MEZAN_ASSISTED_SALLA_OWNER_ID": OWNER, "AMASI_WHATSAPP_OUTCOME_OWNER_ID": OWNER,
                       "AMASI_WHATSAPP_OUTCOME_KEY_HEX": (b"F" * 32).hex()}.items():
        monkeypatch.setenv(key, value)
    clock = [NOW]
    original_moment = service.moment
    monkeypatch.setattr(service, "moment", lambda now=None: original_moment(now or clock[0]))
    monkeypatch.setattr(readers, "read_exact_product", catalog)
    async def native_reader(database, owner, number):
        assert database is db and owner == OWNER and number == "80001"
        return native()
    monkeypatch.setattr(service, "load_canonical_order", native_reader)
    seen = []
    async def finance_read(database, **scope):
        assert database is db and "authorize" not in scope
        assert scope["validate_order"](native()) is True
        changed = native(); changed.items[0].quantity = 1
        assert scope["validate_order"](changed) is False
        seen.append(scope)
        return {"status": "available", "review_status": "unreviewed", "can_certify": False}
    monkeypatch.setattr(financial, "read_financial_outcome", finance_read)
    app, router = FastAPI(), APIRouter()
    identity = {"id": OWNER, "role": "owner", "is_active": True}
    async def current_user(): return identity
    routes.mount_owner_routes(router, db, current_user)
    app.include_router(router)
    client = TestClient(app)
    assert client.get("/manual-draft/handoffs/capability").json()["sales_handoff_enabled"] is True
    listing = client.get("/manual-draft/handoffs").json()
    assert listing["handoffs"][0]["handoff_ref"] == REF
    body = {"intent_id": INTENT, "quote_ref": quote["quote_ref"], "quote_digest": quote["payload_digest"],
            "quote_version": 1, "source_summary_reviewed": True, "private_options_reviewed": True}
    path = "/manual-draft/handoffs/" + REF
    assert client.post(path + "/select", json={**body, "order_id": 90001}).status_code == 400
    assert client.post(path + "/select", json=body).json()["status"] == "selected"
    await db.users.update_one({"id": OWNER}, {"$set": {"disabled": True}})
    assert client.get("/manual-draft/handoffs").status_code == 403
    await db.users.update_one({"id": OWNER}, {"$set": {"disabled": False}})
    await dispatched(db)
    clock[0] = NOW + timedelta(seconds=3)
    link = client.post("/manual-draft/intent/" + INTENT + "/handoff/link", json={})
    assert link.status_code == 200 and link.json()["status"] == "linked"
    assert client.get(path + "/outcome").json()["status"] == "available"
    assert seen[0]["owner"] == OWNER and seen[0]["order_id"] == 90001 and seen[0]["order_number"] == "80001"
    assert seen[0]["strategy"] == "regular_price" and seen[0]["secret"] == b"F" * 32
    assert seen[0]["retention_until"].utcoffset() == timedelta(0)
    assert client.post(path + "/outcome/certify", json={"profit_sar": 500}).status_code == 400
    async def changed_evidence(*args, **kwargs):
        from order_engine.whatsapp_financial_outcome_sources import EvidenceUnavailable
        raise EvidenceUnavailable("outcome_evidence_changed_review_again")
    monkeypatch.setattr(financial, "certify_financial_outcome", changed_evidence)
    review = client.post(path + "/outcome/certify", json={"evidence_digest": "f" * 64,
        "finality_confirmed": True, "costs_complete_confirmed": True})
    assert review.status_code == 409 and review.json()["detail"]["code"] == "outcome_evidence_changed_review_again"
    release_path = "/manual-draft/intent/" + INTENT + "/handoff/release"
    assert client.post(release_path, json={"release_unsubmitted_selection": 1}).status_code == 400
    assert client.post(release_path, json={"release_unsubmitted_selection": True}).status_code == 409
    other = "f" * 64
    assert client.get("/manual-draft/handoffs/" + other + "/outcome").status_code == 404


def test_handoff_key_and_owner_are_independent_of_other_services(monkeypatch):
    settings = {"AMASI_WHATSAPP_SALES_HANDOFF_ENABLED": "1", "AMASI_WHATSAPP_SALES_HANDOFF_OWNER_ID": OWNER,
                "AMASI_WHATSAPP_SALES_HANDOFF_KEY_ID": "handoff", "AMASI_WHATSAPP_SALES_HANDOFF_KEY_HEX": KEY.hex(),
                "MEZAN_ASSISTED_SALLA_OWNER_ID": OWNER}
    for key, value in settings.items(): monkeypatch.setenv(key, value)
    assert routes.configuration()["owner"] == OWNER
    monkeypatch.setenv("AMASI_WHATSAPP_STAGE_KEY_HEX", KEY.hex())
    with pytest.raises(RuntimeError, match="distinct_sales_handoff_key_required"): routes.configuration()
    monkeypatch.delenv("AMASI_WHATSAPP_STAGE_KEY_HEX")
    monkeypatch.setenv("AMASI_WHATSAPP_OUTCOME_OWNER_ID", "another-owner")
    with pytest.raises(RuntimeError, match="owner_mismatch"): routes.configuration()
