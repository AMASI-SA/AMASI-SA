"""Synthetic bank transfer quote requires a screened receipt + active Salla bank."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from salla_order_creation.intent_writer import (
    PrepareDenied, prepare_salla_unpaid_order_intent,
)
from salla_order_creation.service import quote_pricing_mode
from salla_order_creation.payload import PendingOrder

NOW=datetime.fromtimestamp(1_800_000_000,tz=timezone.utc)


class Rows:
    def __init__(self,rows=()):
        self.rows=[dict(x) for x in rows]

    async def find_one(self,query):
        for row in self.rows:
            if all(row.get(k)==v for k,v in query.items()):
                return dict(row)
        return None

    async def insert_one(self,row):
        if any(x.get("_id")==row.get("_id") for x in self.rows):
            raise ValueError("synthetic duplicate")
        self.rows.append(dict(row))


class DB:
    def __init__(self,receipt=True):
        self.salla_ai_order_quotes=Rows()
        self.salla_ai_bank_receipt_evidence=Rows([screened_receipt()] if receipt else [])


def screened_receipt(**changes):
    data={
        "_id":"a"*64,"user_id":"owner","intent_id":"intent-0001",
        "inbox_id":"2","conversation_id":"3","source_contact_id":77,
        "bank_id":11,"state":"appearance_plausible",
        "source":"chatwoot_verified_image_bank_receipt_v1",
        "source_attachment_id":9001,"credit_received":False,
        "staff_review_required":True,"receipt_amount_sar":"165.00",
        "expires_at":NOW+timedelta(hours=1),
    }
    data.update(changes)
    return data


def order():
    return PendingOrder.model_validate({
        "customer":{"id":501},
        "receiver":{"name":"Synthetic","phone":"+966500000000",
                    "country_code":"SA"},
        "courier_id":"220",
        "ship_to":{
            "country":1,"city":2,"district":3,"block":None,
            "street_number":"11","address_line":"Synthetic street",
            "postal_code":"12345","short_address":"RHMA3184",
            "building_number":"11","additional_number":"22",
            "geo_coordinates":{"lat":24.7,"lng":46.7},
        },
        "accepted_methods":["bank"],
        "products":[{"identifier_type":"id","identifier":400,"quantity":1}],
    })


async def product_reader(*args,**kwargs):
    return {
        "source":"salla_product_details","product_id":400,
        "can_use_as_final_quote":False,"taxed_base_price_sar":"150.00",
        "available_quantity":5,"options":[],"variants":[],
    }


async def rate_reader(*args,**kwargs):
    return [{
        "rate_id":800,"shipping_company_id":220,
        "destination_country_id":1,"destination_city_id":2,
        "estimated_shipping_sar":"15.00",
        "cod_service_found":False,"cod_fee_estimate_sar":None,
        "source":"salla_shipping_rate_estimate","is_final_cart_quote":False,
    }]


async def methods_reader(*args,**kwargs):
    return {"source":"salla_payment_methods",
            "eligible_create_order_method_candidates":["bank"],
            "can_create_order":False}


async def bank_reader(*args,**kwargs):
    return {"source":"salla_store_payment_banks",
            "bank_id":11,"status":"active",
            "iban":"SA0380000000608010167519"}


@pytest.fixture(autouse=True)
def crypto(monkeypatch):
    monkeypatch.setenv("MEZAN_ASSISTED_SALLA_PRIVATE_FIELDS_KEY",
                       Fernet.generate_key().decode())



def prepare(db=None,o=None,bank_lookup=bank_reader,now=NOW):
    db=db or DB()
    return db,asyncio.run(prepare_salla_unpaid_order_intent(
        db,user_id="owner",intent_id="intent-0001",
        inbox_id="2",conversation_id="3",
        source_message_id=501,source_contact_id=77,
        order=o or order(),selected_rate_id=800,
        enabled=True,product_reader=product_reader,rate_reader=rate_reader,
        methods_reader=methods_reader,bank_reader=bank_lookup,now=now,
    ))


def test_bank_review_quote_never_claims_paid_or_final_amount():
    db,out=prepare()
    assert out["pricing_mode"]=="salla_bank_review"
    assert out["bank_review_required"] is True
    assert out["verified_total_sar"] is None
    assert out["checkout_url"] is None
    q=db.salla_ai_order_quotes.rows[0]
    assert quote_pricing_mode(q)=="salla_bank_review"
    assert q["source"]=="mezan_verified_unpaid_bank_review_intent_v1"
    assert q["staff_review_required"] is True
    assert q["bank_credit_confirmed"] is False
    assert q["receipt_ref"]=="receipt."+"a"*32
    assert q["bank_id"]==11
    assert q["total_sar"] is None
    assert "order_payload" not in q


@pytest.mark.parametrize("kind,attachment", [("text", 0), ("file", 9001)])
def test_all_verified_bank_evidence_formats_can_back_an_unpaid_quote(kind, attachment):
    db = DB()
    db.salla_ai_bank_receipt_evidence.rows[0].update({
        "source_kind": kind,
        "source_attachment_id": attachment,
        "source": f"chatwoot_verified_{kind}_bank_receipt_v1",
    })
    _, result = prepare(db)
    assert result["pricing_mode"] == "salla_bank_review"
    assert result["checkout_url"] is None
    assert db.salla_ai_order_quotes.rows[0]["bank_credit_confirmed"] is False


def test_bank_quote_cannot_exist_without_current_receipt_appearance():
    with pytest.raises(PrepareDenied,match="independent_bank_receipt"):
        prepare(DB(receipt=False))


def test_expired_bank_receipt_cannot_back_create_order():
    db=DB()
    db.salla_ai_bank_receipt_evidence.rows[0]["expires_at"]=NOW-timedelta(seconds=1)
    with pytest.raises(PrepareDenied,match="expired"):
        prepare(db)


def test_bank_account_not_active_denies_quote():
    async def inactive(*args,**kwargs):
        return {"source":"salla_store_payment_banks",
                "bank_id":11,"status":"inactive"}
    with pytest.raises(PrepareDenied,match="active_bank_account"):
        prepare(bank_lookup=inactive)


def test_bank_review_requires_same_customer_contact():
    db=DB()
    db.salla_ai_bank_receipt_evidence.rows[0]["source_contact_id"]=99
    with pytest.raises(PrepareDenied,match="independent_bank_receipt"):
        prepare(db)


def test_bank_review_same_intent_and_receipt_is_immutable():
    db=DB()
    _,one=prepare(db)
    _,two=prepare(db)
    assert one==two
    assert len(db.salla_ai_order_quotes.rows)==1


def test_bank_review_receipt_change_cannot_reuse_intent():
    db=DB()
    prepare(db)
    db.salla_ai_bank_receipt_evidence.rows[0]["_id"]="b"*64
    with pytest.raises(PrepareDenied,match="different_cart"):
        prepare(db)


def test_bank_customer_cannot_choose_online_method_after_receipt_screen():
    x=order()
    x.accepted_methods=["mada"]
    db=DB()
    with pytest.raises(PrepareDenied):
        prepare(db,o=x)
    assert db.salla_ai_order_quotes.rows==[]


@pytest.mark.parametrize("changes", [
    {"source_kind": "text", "source_attachment_id": 0},
    {"source_kind": "file"},
    {"source_kind": "pdf", "source": "chatwoot_verified_pdf_bank_receipt_v1"},
    {"source_kind": "text", "source": "chatwoot_verified_text_bank_receipt_v1"},
    {"source_attachment_id": 0},
    {"source_attachment_id": True},
    {"source": "model_bank_receipt"},
])
def test_evidence_format_and_signed_source_metadata_must_agree(changes):
    db = DB()
    db.salla_ai_bank_receipt_evidence.rows[0].update(changes)
    with pytest.raises(PrepareDenied, match="independent_bank_receipt"):
        prepare(db)
    assert db.salla_ai_order_quotes.rows == []


class PipelineRows(Rows):
    """In-memory persistence boundary with actual scope/CAS behavior."""
    def __init__(self, ttl_name=None):
        super().__init__()
        self.ttl_name = ttl_name

    async def index_information(self):
        return {self.ttl_name: {"key": [("purge_after", 1)], "expireAfterSeconds": 0}}

    async def update_one(self, query, update):
        for row in self.rows:
            if all(row.get(k) in v["$in"] if isinstance(v, dict) and "$in" in v
                   else row.get(k) == v for k, v in query.items()):
                row.update(update.get("$set", {}))
                return SimpleNamespace(modified_count=1)
        return SimpleNamespace(modified_count=0)


class PipelineDB:
    """Only review/intent collections exist: financial writes would fail."""
    def __init__(self):
        from salla_order_creation.bank_receipt_retention import EVIDENCE_TTL_NAME, REF_TTL_NAME
        self.salla_ai_bank_receipt_evidence = PipelineRows(EVIDENCE_TTL_NAME)
        self.salla_ai_bank_receipt_refs = PipelineRows(REF_TTL_NAME)
        self.salla_ai_order_quotes = PipelineRows()
        self.salla_ai_order_confirmations = PipelineRows()
        self.salla_ai_order_intents = PipelineRows()
        self.salla_ai_bank_staff_reviews = PipelineRows()
        self.salla_ai_bank_status_intents = PipelineRows()


class BankProvider:
    def __init__(self, *, timeout=False, change_before_status=None):
        self.calls = []
        self.timeout = timeout
        self.change_before_status = change_before_status
        self.order_reads = 0
        self.custom_id = 1555791576
        self.slug = "payment_pending"
        self.paid_amount = 0

    async def __call__(self, db, owner, method, path, **kwargs):
        from tests.test_salla_order_creation_bank_status_guard import statuses
        assert owner == "owner"
        self.calls.append((method, path, kwargs))
        if method == "POST" and path == "/orders":
            assert kwargs["json"]["payment"] == {
                "status": "pending_payment", "method": "bank", "accepted_methods": ["bank"],
            }
            if self.timeout:
                raise TimeoutError("synthetic ambiguous create")
            return {"success": True, "data": {"id": 90001, "reference_id": 302076044}}
        if method == "GET" and path == "/orders/statuses":
            return {"success": True, "data": statuses()}
        if method == "GET" and path == "/orders/90001":
            self.order_reads += 1
            if self.order_reads == 2 and self.change_before_status == "reviewed":
                self.custom_id, self.slug = 1539366206, "under_review"
            if self.order_reads == 2 and self.change_before_status == "paid":
                self.paid_amount = 165
            return {"success": True, "data": {
                "id": 90001, "payment_method": "bank", "paid_amount": self.paid_amount,
                "status": {"slug": self.slug, "customized": {"id": self.custom_id}},
            }}
        if method == "POST" and path == "/orders/90001/status":
            assert kwargs["json"] == {"status_id": 780246489, "send_status_sms": False}
            self.custom_id, self.slug = 780246489, "under_review"
            return {"success": True, "data": {"id": 90001}}
        raise AssertionError("forbidden provider/payment/accounting operation")


async def prepare_pipeline(kind, *, timeout=False, change_before_status=None, classified=False):
    from salla_order_creation.bank_receipt_stage import stage_bank_receipt
    from salla_order_creation.bank_status_guard import ensure_bank_review_custom_status
    from salla_order_creation.confirmation import SignedCustomerConfirmation, persist_signed_confirmation
    from salla_order_creation.service import create_confirmed_salla_order
    from tests.test_salla_order_creation_bank_receipt_stage import evidence, bank_reader as private_bank

    now = datetime.now(timezone.utc)
    db = PipelineDB()
    o = order()
    source_kind = "file" if kind in ("pdf", "txt") else kind
    if classified:
        from salla_order_creation.bank_receipt_action import SignedBankReceiptClassification
        from salla_order_creation.bank_receipt_stage import stage_classified_bank_receipt
        staged = await stage_classified_bank_receipt(
            db, user_id="owner",
            action=SignedBankReceiptClassification.model_validate({
                "action": "salla.stage_bank_receipt_classification",
                "account_id": 1, "inbox_id": 2, "conversation_id": 3,
                "intent_id": "intent-0001", "source_contact_id": 77,
                "source_message_id": 501, "source_attachment_id": 9001,
                "source_kind": source_kind, "source_id_sha256": "a" * 64,
                "readable": True, "bank_transfer_shown": True,
                "amount": "165.00", "currency": "SAR",
            }),
            reference_secret=b"synthetic-bank-pipeline-fingerprint-secret-0001",
            enabled=True, now=now,
        )
        async def no_beneficiary_lookup(*args, **kwargs):
            raise AssertionError("classification must not require a beneficiary lookup")
        private_bank = no_beneficiary_lookup
    else:
        staged = await stage_bank_receipt(
            db, user_id="owner", intent_id="intent-0001", account_id=1, inbox_id=2,
            conversation_id=3, contact_id=77, message_id=501,
            attachment_id=0 if source_kind == "text" else 9001,
            source_kind=source_kind, source_id_sha256="a" * 64,
            selected_bank_id=11, visible=evidence(timestamp=now - timedelta(minutes=5)),
            reference_secret=b"synthetic-bank-pipeline-fingerprint-secret-0001",
            bank_reader=private_bank, enabled=True, now=now,
        )
    quote = await prepare_salla_unpaid_order_intent(
        db, user_id="owner", intent_id="intent-0001", inbox_id="2", conversation_id="3",
        source_message_id=502, source_contact_id=77, order=o, selected_rate_id=800,
        enabled=True, product_reader=product_reader, rate_reader=rate_reader,
        methods_reader=methods_reader, bank_reader=private_bank,
        # Integral verified_at permits a later canonical message at this second.
        now=now.replace(microsecond=0),
    )
    action = SignedCustomerConfirmation.model_validate({
        "action": "salla.confirm_pending_order", "account_id": 1, "inbox_id": 2,
        "conversation_id": 3, "intent_id": "intent-0001",
        "quote_ref": quote["quote_ref"], "quote_digest": quote["quote_digest"],
        "quote_version": quote["quote_version"], "confirmation_message_id": 503,
        "source_contact_id": 77, "message_created_at": int(now.timestamp()),
        "source_id_sha256": "b" * 64,
    })
    proof = await persist_signed_confirmation(
        db, owner_id="owner", expected_account_id=1, expected_inbox_id=2,
        action=action, now=now,
    )
    assert proof["state"] == "recorded"
    provider = BankProvider(timeout=timeout, change_before_status=change_before_status)
    async def create():
        return await create_confirmed_salla_order(
            db, user_id="owner", actor_id="trusted-native-worker", intent_id="intent-0001",
            inbox_id="2", conversation_id="3", order=o, post_salla=provider,
            bank_review_status_setter=ensure_bank_review_custom_status, enabled=True,
        )
    first = await create()
    second = await create()
    assert len([c for c in provider.calls if c[:2] == ("POST", "/orders")]) == 1
    assert second["replayed"] is True
    assert staged["paid"] is False and staged["bank_credit_confirmed"] is False
    assert "iban" not in str(db.salla_ai_bank_staff_reviews.rows).lower()
    return db, provider, first, second


@pytest.mark.parametrize("kind", ["image", "pdf", "txt", "text"])
def test_real_multiformat_receipt_quote_confirmation_creation_status_and_replay(kind):
    db, provider, first, replay = asyncio.run(prepare_pipeline(kind))
    assert first["state"] == "created_bank_review_pending"
    assert replay["state"] == first["state"]
    assert first["checkout_url"] is None
    assert first["bank_credit_confirmed"] is False
    case = db.salla_ai_bank_staff_reviews.rows[0]
    assert case["account_id"] == 1
    assert case["source_kind"] == ("file" if kind in ("pdf", "txt") else kind)
    assert case["review_state"] == "awaiting_staff_bank_verification"
    assert case["paid"] is False and case["fulfillment_eligible"] is False
    assert provider.custom_id == 780246489
    assert len([c for c in provider.calls if c[:2] == ("POST", "/orders/90001/status")]) == 1


def test_bank_create_timeout_never_reposts_or_emits_review_success():
    db, provider, first, replay = asyncio.run(prepare_pipeline("text", timeout=True))
    assert first["state"] == replay["state"] == "unknown"
    assert first["needs_reconciliation"] is True
    assert db.salla_ai_bank_staff_reviews.rows == []
    assert [c[:2] for c in provider.calls] == [("POST", "/orders")]


@pytest.mark.parametrize("change", ["reviewed", "paid"])
def test_current_bank_order_change_before_status_write_stops_and_never_marks_paid(change):
    db, provider, first, replay = asyncio.run(prepare_pipeline("text", change_before_status=change))
    assert first["state"] == "created_bank_review_status_unverified"
    assert first["needs_reconciliation"] is True
    assert replay["needs_reconciliation"] is True
    assert not any(c[:2] == ("POST", "/orders/90001/status") for c in provider.calls)
    case = db.salla_ai_bank_staff_reviews.rows[0]
    assert case["paid"] is False and case["bank_credit_confirmed"] is False
    assert case["fulfillment_eligible"] is False


@pytest.mark.parametrize("kind", ["image", "pdf"])
def test_visible_amount_only_bank_order_waits_for_staff(kind):
    db, provider, first, replay = asyncio.run(prepare_pipeline(kind, classified=True))
    assert first["state"] == "created_bank_review_pending"
    assert first["bank_credit_confirmed"] is False and first["checkout_url"] is None
    assert replay["replayed"] is True
    assert len(db.salla_ai_bank_receipt_refs.rows) == 0
    quote = db.salla_ai_order_quotes.rows[0]
    assert quote["bank_id"] is None
    assert quote["receipt_screening_policy"] == "receipt_amount_visible_v1"
    assert quote["receipt_beneficiary_verified"] is False
    case = db.salla_ai_bank_staff_reviews.rows[0]
    assert case["receipt_visible_amount"] == "165.00"
    assert case["receipt_amount_sar"] == "165.00"
    assert case["receipt_beneficiary_verified"] is False
    assert case["bank_credit_confirmed"] is False
    assert case["paid"] is False and case["fulfillment_eligible"] is False
