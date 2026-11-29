"""Offline positive acceptance against the unchanged d94 source candidate.

Only the provider boundary and product/rate fixtures are synthetic. Owned
history, explicit approval, encrypted quote, customer confirmation, dispatch
reservation and replay use their real collaborating implementations.
"""
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from cryptography.fernet import Fernet
from mongomock_motor import AsyncMongoMockClient

ROOT = Path(__file__).resolve().parents[3]
SOURCE = "d94d6a4ec238696b2d9e4124669e0ac2541786bd"
sys.path.insert(0, str(ROOT / "backend"))

from salla_order_creation.payment_history import approve_payment_history, payment_history_preview
from salla_order_creation.intent_writer import prepare_salla_unpaid_order_intent
from salla_order_creation.service import create_confirmed_salla_order
from tests.test_salla_order_creation_intent_writer import order, read_product, read_rates


async def accept():
    subprocess.run(["git", "diff", "--exit-code", SOURCE, "--", "backend", "frontend", ".github", "scripts"],
                   cwd=ROOT, check=True, capture_output=True)
    db = AsyncMongoMockClient().history_dispatch_acceptance
    await db.salla_integrations.insert_one({"user_id": "owner", "store_id": 81,
        "status": "connected", "scope": "orders.read_write products.read_write"})
    marker = "old-private-payment-link-must-never-transfer"
    await db.unified_orders.insert_one({"user_id": "owner", "raw_by_source": {"salla_direct": {
        "id": 12, "payment_method": "mada", "payment_status": "paid",
        "payment_actions": {"remaining_action": {"checkout_url": marker}}}}})
    preview = await payment_history_preview(db, "owner")
    assert preview["method_candidates"] == [{"method": "mada", "orders_seen": 1}]
    await approve_payment_history(db, "owner", methods=["mada"],
        history_digest=preview["history_digest"], confirm_active=True)
    selected = order()
    with patch.dict("os.environ", {"MEZAN_ASSISTED_SALLA_PRIVATE_FIELDS_KEY": Fernet.generate_key().decode()}):
        prepared = await prepare_salla_unpaid_order_intent(db, user_id="owner", intent_id="history-positive-0001",
            inbox_id="2", conversation_id="3", order=selected, selected_rate_id=800,
            source_message_id=10, source_contact_id=9, product_reader=read_product, rate_reader=read_rates, enabled=True)
        assert prepared["state"] == "ready_for_customer_confirmation"
        quote = await db.salla_ai_order_quotes.find_one({"user_id": "owner", "intent_id": "history-positive-0001"})
        assert quote["total_sar"] is None and quote["pricing_verified"] is False
        assert quote["payment_method_evidence"]["source"] == "owner_confirmed_salla_order_history"
        await db.salla_ai_order_confirmations.insert_one({
            **{key: quote[key] for key in ("user_id", "intent_id", "inbox_id", "conversation_id", "payload_digest")},
            "source": "chatwoot_customer_inbound_v1", "source_contact_id": 9,
            "confirmed": True, "quote_version": quote["version"], "message_id": "synthetic-customer-confirmation",
            "confirmed_at": datetime.now(timezone.utc),
        })
        calls = []
        async def provider(database, owner, method, path, **kwargs):
            assert database is db and (owner, method, path) == ("owner", "POST", "/orders")
            payload = kwargs["json"]
            assert payload["payment"] == {"status": "pending_payment", "accepted_methods": ["mada"]}
            assert payload["receiver"]["notify"] is False and marker not in json.dumps(payload)
            calls.append(1)
            return {"success": True, "data": {"id": 90001, "reference_id": 80001,
                "amounts": {"total": {"amount": 150, "currency": "SAR"}}}}
        async def dispatch():
            return await create_confirmed_salla_order(db, user_id="owner", actor_id="owner",
                intent_id="history-positive-0001", inbox_id="2", conversation_id="3",
                order=selected, post_salla=provider, enabled=True)
        first = await dispatch()
        replay = await dispatch()
        assert first["state"] == "created_amount_unverified" and first["amount_confirmed"] is False
        assert replay["replayed"] is True and len(calls) == 1
        assert "checkout_url" not in first and marker not in json.dumps(first)
        assert await db.salla_ai_order_intents.count_documents({}) == 1
        assert set(await db.list_collection_names()) == {"salla_integrations", "unified_orders",
            "salla_ai_order_quotes", "salla_ai_order_confirmations", "salla_ai_order_intents"}
    return {"source_git_sha": SOURCE, "result": "passed", "network": "none",
        "payment_list_scope": "absent", "history_method": "mada", "owner_confirmation": "stored and rechecked",
        "native_customer_contact_binding": "matched", "provider_post_calls": 1, "intent_reservations": 1,
        "replay": "reused original result", "new_payment_status": "pending_payment",
        "amount_confirmed": False, "checkout_released": False,
        "old_paid_state_or_link_transferred": False, "financial_collections_or_customer_sends": False,
        "storage": "isolated synthetic Mongo-compatible storage; no production data"}


if __name__ == "__main__":
    report = asyncio.run(accept())
    Path(__file__).with_name("HISTORY-DISPATCH-ACCEPTANCE.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))
