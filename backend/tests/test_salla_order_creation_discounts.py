"""V2 coupon binding from signed preparation to one POST and verified checkout."""
import asyncio
from datetime import timedelta

import pytest
from cryptography.fernet import Fernet

from salla_order_creation.discounts import (
    BOUND, DiscountUnavailable, applied_discount, check_eligibility, read_coupon,
)
from salla_order_creation.intent_writer import PrepareDenied
from salla_order_creation.payload import build_pending_order_payload
from salla_order_creation.private_order_builder import prepare_from_private_vault
from salla_order_creation.quote_cipher import decrypt_order_payload
from salla_order_creation.service import order_digest
from tests import test_salla_order_creation_private_order_builder as vault_fixture
from tests import test_salla_order_creation_checkout_readback as checkout
from tests import test_salla_order_creation_service as creation
from tests.test_salla_order_creation_intent_writer import NOW, order
from tests.test_salla_order_creation_private_vault_action import message, signed
from tests.test_salla_order_creation_service import salla_pending_order


def coupon(**changes):
    return dict({
        "id": 55, "code": "Am_5", "status": "active", "is_group": False, "applied_in": "all",
        "type": "percentage", "amount": {"currency": "SAR", "amount": 5},
        "start_date": None, "expiry_date": None, "usage_limit": None, "usage_limit_per_user": None,
        "minimum_amount": None, "include_product_ids": [], "exclude_product_ids": [],
        "include_category_ids": [], "exclude_category_ids": [], "exclude_brands_ids": [],
        "is_sale_products_exclude": False, "exclude_shipping_ids": [], "include_payment_methods": [],
        "include_customer_group_ids": [], "exclude_customer_group_ids": [],
    }, **changes)


def eligibility(**changes):
    o = order().model_copy(update={"discount_code": "Am_5"})
    facts = [{"product_id": 400, "quantity": 2, "provider_list_price_sar": "80.00"}]
    catalog = {400: {"category_ids": [91], "brand_id": 22, "sale_price": {"amount": 0, "currency": "SAR"}}}
    return check_eligibility(coupon(**changes), o, facts, catalog, NOW)


def test_coupon_terms_use_cart_and_merchant_clock():
    eligibility(minimum_amount={"currency": "SAR", "amount": 160}, include_category_ids=["91"],
                include_product_ids=["400"], exclude_product_ids=["401"], include_payment_methods=["all"],
                include_customer_ids=[501], usage_limit=10, statistics={"num_of_usage": 9},
                is_sale_products_exclude=True, expiry_date=(NOW + timedelta(hours=1)).isoformat())


@pytest.mark.parametrize("edit", [
    {"type": "other"}, {"amount": {"currency": "USD", "amount": 5}},
    {"amount": {"currency": "SAR", "amount": 101}}, {"amount": {"currency": "SAR", "amount": 0}},
    {"status": "inactive"}, {"code": "am_5"}, {"expiry_date": NOW.isoformat()},
    {"start_date": (NOW + timedelta(seconds=1)).isoformat()}, {"expiry_date": "bad date"},
    {"usage_limit": 5, "statistics": {"num_of_usage": 5}}, {"usage_limit_per_user": 1},
    {"minimum_amount": "160.01"}, {"minimum_amount": {"currency": "USD", "amount": 1}},
    {"include_category_ids": [90]}, {"exclude_category_ids": [91]}, {"exclude_product_ids": [400]},
    {"include_product_ids": [50]}, {"exclude_brands_ids": ["22"]}, {"exclude_shipping_ids": [220]},
    {"include_payment_methods": ["bank"]}, {"include_customer_ids": [28]}, {"applied_in": "app"},
    {"include_customer_group_ids": [10]}, {"exclude_customer_group_ids": [10]}, {"is_group": True},
    {"beneficiary_domain": "example.com"}, {"include_category_ids": None},
])
def test_ineligible_or_unprovable_rules_do_not_bind(edit):
    with pytest.raises(DiscountUnavailable):
        eligibility(**edit)


def test_reader_uses_merchant_read_scope_and_exact_result():
    calls = []
    async def request(db, owner, method, path, **kw):
        calls.append((owner, method, path, kw))
        return {"success": True, "data": [coupon(code="Am_50"), coupon()] if path == "/coupons" else coupon()}
    async def run(scope, transport=request):
        async def integration(db, owner):
            return {"status": "connected", "scope": scope}
        return await read_coupon(None, "owner", "Am_5", request=transport, integration_reader=integration)
    with pytest.raises(DiscountUnavailable):
        asyncio.run(run("orders.read_write"))
    assert calls == []
    assert asyncio.run(run("marketing.read"))["id"] == 55
    assert calls == [("owner", "GET", "/coupons", {"params": {"keyword": "Am_5"}}),
                     ("owner", "GET", "/coupons/55", {})]
    async def incorrect(*args, **kwargs):
        path = args[-1]
        return {"success": True, "data": [coupon()] if path == "/coupons" else coupon(id=78)}
    with pytest.raises(DiscountUnavailable):
        asyncio.run(run("marketing.read", incorrect))


def test_signed_vault_quote_encrypts_exact_code_and_rejects_changed_intent(monkeypatch):
    monkeypatch.setenv("MEZAN_ASSISTED_SALLA_PRIVATE_FIELDS_KEY", Fernet.generate_key().decode())
    db = vault_fixture.DB()
    binding = vault_fixture.vault(db)
    async def lookup(db, owner, code):
        return coupon(code=code)
    monkeypatch.setattr("salla_order_creation.intent_writer.read_coupon", lookup)
    def prepare(code):
        msg = signed(message(discount_code=code, vault_ref=binding["expected_vault_ref"],
                             vault_revision=binding["expected_vault_revision"]))
        return asyncio.run(prepare_from_private_vault(
            db, owner_id="owner", account_id=msg.account_id, inbox_id=msg.inbox_id,
            conversation_id=msg.conversation_id, intent_id=msg.intent_id, contact_id=msg.source_contact_id,
            current_message_id=msg.source_message_id, **binding, selected_rate_id=msg.selected_rate_id,
            enabled=True, now=vault_fixture.NOW, **vault_fixture.params(discount_code=msg.discount_code),
            product_reader=vault_fixture.product_reader, rate_reader=vault_fixture.rate_reader,
            methods_reader=vault_fixture.methods_reader))
    out = prepare("Am_5")
    assert (out["discount_code"], out["discount_state"]) == ("Am_5", BOUND)
    assert out["verified_total_sar"] is out["checkout_url"] is None
    recovered = decrypt_order_payload(db.salla_ai_order_quotes.rows[0]["encrypted_order_payload"],
                                      owner_id="owner", intent_id="intent-0001")
    assert recovered.discount_code == "Am_5"
    assert out["quote_digest"] == order_digest(recovered) != order_digest(recovered.model_copy(update={"discount_code": None}))
    assert prepare("Am_5") == out
    with pytest.raises(PrepareDenied, match="different_cart"):
        prepare("Other")
    async def inactive(*args):
        return coupon(status="inactive")
    monkeypatch.setattr("salla_order_creation.intent_writer.read_coupon", inactive)
    with pytest.raises(PrepareDenied, match="discount_eligibility"):
        prepare("Am_5")
    assert len(db.salla_ai_order_quotes.rows) == 1


def details(**changes):
    return dict({"id": 9876, "reference_id": 302076044, "status": {"slug": "payment_pending"},
        "amounts": {"total": {"amount": "165.00", "currency": "SAR"},
                    "discounts": [{"code": "Am_5", "discount": "5.00", "currency": "SAR"}]}}, **changes)


def test_confirm_sends_one_coupon_post_with_or_without_provider_timeout(salla_pending_order):
    for timeout in (False, True):
        o = salla_pending_order.model_copy(update={"discount_code": "Am_5"})
        db = creation.fixture_db(o, quote={"source": "mezan_verified_unpaid_order_intent_v1",
            "state": "authorized_for_pending_creation", "online_only": True, "post_create_salla_total": True,
            "total_sar": None, "pricing_verified": False, "shipping_price_verified": False,
            "carrier_eligibility_verified": True, "discount_code": "Am_5", "discount_state": BOUND})
        calls = []
        async def provider(_db, owner, method, path, **kwargs):
            calls.append((method, path, kwargs))
            if timeout:
                raise TimeoutError()
            return {"success": True, "data": details()}
        with pytest.raises(creation.CreationDenied):
            asyncio.run(creation.call_create(db, o.model_copy(update={"discount_code": None}), provider))
        first = asyncio.run(creation.call_create(db, o, provider))
        replay = asyncio.run(creation.call_create(db, o, provider))
        assert len(calls) == 1 and calls[0][:2] == ("POST", "/orders")
        assert calls[0][2]["single_post_attempt"] is True
        sent = calls[0][2]["json"]
        assert sent["coupon_code"] == "Am_5" and "discount_code" not in sent
        assert sent["payment"]["status"] == "pending_payment"
        assert replay["replayed"] and replay["state"] == first["state"]
        stored = db.salla_ai_order_intents.rows[0]
        if timeout:
            assert first["state"] == "unknown" and "provider_discount" not in stored
        else:
            assert stored["provider_discount"]["total_sar"] == "165.00"
        assert "coupon_code" not in build_pending_order_payload(salla_pending_order)


def test_discounted_checkout_requires_matching_provider_order_code_currency_total_and_unpaid_state():
    db = checkout.DB()
    for row in (db.salla_ai_order_quotes.rows[0], db.salla_ai_order_intents.rows[0]):
        row["discount_code"] = "Am_5"
    def check(data, **fields):
        async def get(_db, owner, method, path):
            assert (owner, method, path) == ("owner", "GET", "/orders/9876")
            return {"success": True, "data": data}
        return checkout.check(db=db, result=checkout.mezan_order(**fields), discount_request=get)
    out = check(details())
    assert (out["state"], out["discount_state"], out["discount_code"], out["total_sar"]) == (
        "ready", "provider_verified", "Am_5", "165.00")
    assert out["checkout_url"] == checkout.mezan_order().payment.checkout_url
    for data in [details(id=9877), details(reference_id=1), details(status={"slug": "completed"}),
                 details(actions={"payable": False}), details(payment_actions={"remaining_action": {
                    "checkout_url": "https://amasi-sa.com/checkout/new"}}),
                 details(payment_actions={"remaining_action": {"paid_amount": {"amount": 1, "currency": "SAR"}}}),
                 details(amounts={}), details(amounts={"total": {"amount": 165, "currency": "SAR"},
                    "discounts": [{"code": "OTHER", "discount": 5, "currency": "SAR"}]})]:
        denied = check(data)
        assert denied["checkout_url"] is None and denied["amount_verified"] is False
    for field, value in [("amount", "160.00"), ("currency", "USD")]:
        data = details()
        data["amounts"]["total"][field] = value
        assert check(data)["checkout_url"] is None
    db.salla_ai_order_intents.rows[0]["discount_code"] = "Other"
    assert check(details())["state"] == "original_discount_binding_mismatch"


@pytest.mark.parametrize("change", [{"discount": "0"}, {"currency": "USD"}, {"discount": "-1"},
                                   {"discount": True}, {"discount": "NaN"}, {"discount": "0.001"}])
def test_no_discount_evidence_from_invalid_money(change):
    data = details()
    data["amounts"]["discounts"][0].update(change)
    assert applied_discount(data, "Am_5") is None


def test_shipping_only_coupon_requires_provider_shipping_saving():
    data = details()
    data["amounts"]["discounts"][0].update(discount="0", discounted_shipping="10.00")
    assert applied_discount(data, "Am_5")["discounted_shipping_sar"] == "10.00"
    data["amounts"]["discounts"] *= 2
    assert applied_discount(data, "Am_5") is None


def test_coupon_bank_keeps_review_unpaid_and_never_exposes_a_link():
    from tests import test_salla_order_creation_bank_review_readback as bank
    db = bank.DB()
    db.salla_ai_order_intents.rows[0]["discount_code"] = "Am_5"
    async def load(*args):
        return bank.order()
    async def run(data):
        async def provider(db, owner, method, path):
            assert (owner, method, path) == ("owner", "GET", "/orders/90001")
            return {"success": True, "data": data}
        return await bank.read_synced_bank_review(db, user_id="owner", intent_id="intent-0001",
                    load_order=load, expected_review_customized_id=780246489, discount_request=provider)
    data = details(id=90001)
    out = asyncio.run(run(data))
    assert out["discount_state"] == "provider_verified" and out["total_sar"] == "165.00"
    assert out["checkout_url"] is None and out["bank_credit_confirmed"] is False
    data["amounts"]["discounts"] = []
    assert asyncio.run(run(data))["state"] == "waiting_for_verified_discount"


def test_lookup_uses_coupon_statistics_only_when_limits_are_present():
    calls = []
    async def request(db, owner, method, path, **kwargs):
        calls.append((method, path))
        return {"success": True, "data": {
            "/coupons": [coupon()], "/coupons/55": coupon(usage_limit_per_user=1),
            "/coupons/statistics/55": {"num_of_usage": 0},
        }[path]}
    async def integration(db, owner):
        return {"status": "connected", "scope": "marketing.read"}
    row = asyncio.run(read_coupon(None, "owner", "Am_5", request=request, integration_reader=integration))
    eligibility(**row)
    assert calls[-1] == ("GET", "/coupons/statistics/55")


def test_keyword_lookup_continues_to_the_exact_code_on_the_next_page():
    calls = []
    async def request(db, owner, method, path, **kw):
        calls.append((path, kw))
        if path == "/coupons/55":
            return {"success": True, "data": coupon()}
        page = kw["params"].get("page", 1)
        return {"success": True, "data": [coupon(code="Am_50")] if page == 1 else [coupon()],
                "pagination": {"currentPage": page, "totalPages": 2}}
    async def integration(*_):
        return {"status": "connected", "scope": "marketing.read"}
    assert asyncio.run(read_coupon(None, "owner", "Am_5", request=request, integration_reader=integration))["id"] == 55
    assert len(calls) == 3 and calls[1][1]["params"] == {"keyword": "Am_5", "page": 2}


def test_combined_coupon_checkout_and_private_payment_observation_are_independent():
    """The real discount readback feeds a private payment signal, never a sale."""
    from datetime import datetime, timezone
    from order_engine.whatsapp_payment_observation_journal import build_observation
    db=checkout.DB()
    for row in (db.salla_ai_order_quotes.rows[0],db.salla_ai_order_intents.rows[0]):
        row["discount_code"]="Am_5"
    calls=[]
    async def provider(_db,owner,method,path):
        assert (owner,method,path)==("owner","GET","/orders/9876")
        calls.append(path)
        return {"success":True,"data":details()}
    async def wrong_coupon(_db,owner,method,path):
        return {"success":True,"data":details(amounts={"total":{"amount":"165.00","currency":"SAR"},
                    "discounts":[{"code":"OTHER","discount":"5.00","currency":"SAR"}]})}
    order=checkout.mezan_order()
    order.payment.method="mada"
    order.payment.method_native="mada"
    def observe(result):
        return build_observation(secret=b"synthetic-distinct-commercial-key",owner="owner",
            intent_id="intent-1234",result=result,observed_at=datetime.now(timezone.utc))
    denied=checkout.check(db=db,result=order,discount_request=wrong_coupon)
    assert denied["checkout_url"] is None and observe(denied) is None
    result=checkout.check(db=db,result=order,discount_request=provider)
    assert result["discount_state"]=="provider_verified" and result["payment_state"]=="pending"
    first=observe(result)
    assert first["payment_observation"]=="pending"
    assert not first["retained_outcome_verified"] and not first["contribution_verified"]
    assert "Am_5" not in str(first) and "checkout_url" not in first
    order.status="completed"
    order.status_native="تم التوصيل"
    order.payment.status="paid"
    order.payment.collection_status="paid"
    order.payment.paid_amount=165.00
    paid=checkout.check(db=db,result=order,discount_request=provider)
    assert paid["checkout_url"] is None and paid["payment_state"]=="paid"
    second=observe(paid)
    assert first["_id"]==second["_id"] and first["opportunity_ref"]==second["opportunity_ref"]
    assert not second["retained_outcome_verified"] and not second["contribution_verified"]
    assert calls==["/orders/9876"]  # no second discount/provider request after payment
