"""Real inbox/aggregate Mongo transaction tests with a persisted synthetic source.

Strict business dispatcher is stubbed to simulate its completed source write.
The original encrypted queue, lease, retry, settlement, reducer and CAS are real.
"""
from copy import deepcopy
from datetime import timedelta

import pytest
from cryptography.fernet import Fernet

import customer_identity
from operational_balance_sources import instant
from operational_balance_store import read
from operational_courier_transitions import COMPLETED_PROOF
from operational_order_completed_evidence import verified_completed_webhook
from salla_shipping import extract_shipping
from salla_integration import easy_mode_webhook, webhook_inbox as inbox
from salla_integration import operational_shipping_event_posting as posting
from test_operational_completed_shipping_direct import seed, enable
from test_operational_balance_integration import run
from test_operational_balance_prepaid_shipping import COMPLETED
from test_operational_balance_delivery_cutover import START, NOW

AT = instant(NOW)


def configure(monkeypatch):
    enable(monkeypatch)
    monkeypatch.setenv(posting.WEBHOOK_FLAG, "1")
    monkeypatch.setenv("MEZAN_CUSTOMER_PII_ENC_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(customer_identity, "_fernet", None)

    async def dispatch(db, event, *, raise_on_processing_error, expected_user_id):
        assert raise_on_processing_error is True and expected_user_id == "owner"
        return {"ok": True, "capture": {"order_sync": {"synced": True, "order_number": "10"}}}
    monkeypatch.setattr(easy_mode_webhook, "dispatch_event", dispatch)


async def setup(db, *, mismatch=False, missing_proof=False, unallocated=False):
    original = await seed(db)
    source = await db.unified_orders.find_one({"user_id": "owner", "order_number": "10"})
    payload = source["raw_by_source"]["salla_direct"]
    event = {"event": "order.status.updated", "merchant": "synthetic-store", "created_at": COMPLETED,
             "data": {"order": deepcopy(payload), "to_status": "completed",
                      "order_id": "100", "order_number": "10"}}
    from salla_integration.webhook_order_sync import _order_payload
    raw = _order_payload(event)
    current = extract_shipping(raw, event_name=event["event"], event_time=event["created_at"])
    proof = verified_completed_webhook(event, raw, current, "owner")
    assert proof is not None
    if mismatch:
        proof["at"] = NOW
    current[COMPLETED_PROOF] = proof
    await db.unified_orders.update_one({"_id": source["_id"]}, {"$set": {"salla_shipping_current": current}})
    await db.salla_integrations.insert_one({"store_id": "synthetic-store", "user_id": "owner", "updated_at": AT})
    if missing_proof:
        event.pop("created_at")
    await inbox.ensure_indexes(db)
    return original, event


async def enqueue(db, event, at=AT):
    receipt = await inbox.enqueue_verified_event(db, event, now=at)
    return receipt["job_id"]


@pytest.mark.parametrize("retry", [False, True])
def test_real_inbox_commit_and_duplicate_or_failed_settlement(monkeypatch, retry):
    configure(monkeypatch)
    async def scenario(db):
        original, event = await setup(db)
        key = await enqueue(db, event)
        saved_settle = inbox._settle
        if retry:
            async def fail_once(*args, **kwargs):
                return False
            monkeypatch.setattr(inbox, "_settle", fail_once)
            counts = await inbox.run_once(db, now=AT, limit=1)
            assert counts["lease_lost"]
            monkeypatch.setattr(inbox, "_settle", saved_settle)
        else:
            assert (await inbox.run_once(db, now=AT, limit=1))["done"] == 1
        saved = await read(db, "owner")
        assert saved["engine"]["obligations"]["shipping-completed:100"]["confirmed"] == "34.50"
        assert saved["engine"]["as_of"] == original["engine"]["as_of"]
        assert saved["movements"] == original["movements"]
        row = await db[inbox.COLLECTION].find_one({"_id": key})
        assert row[posting.DISPOSITION]["status"] == "posted"
        assert row[posting.DISPOSITION]["revision"] == saved["revision"]
        if retry:
            assert row["state"] == "processing"
            assert (await inbox.run_once(db, now=AT + timedelta(minutes=3), limit=1))["done"] == 1
        assert await enqueue(db, event, AT + timedelta(minutes=4)) == key
        assert (await inbox.run_once(db, now=AT + timedelta(minutes=4), limit=1))["claimed"] == 0
        assert await read(db, "owner") == saved
        row = await db[inbox.COLLECTION].find_one({"_id": key})
        assert row["state"] == "done" and "payload_ciphertext" not in row
        assert row[posting.DISPOSITION]["status"] == "posted"
    run(scenario)


@pytest.mark.parametrize("block", ["disabled", "old_receipt", "old_completion", "mismatch", "missing_proof"])
def test_real_inbox_disabled_or_held_does_not_post(monkeypatch, block):
    configure(monkeypatch)
    async def scenario(db):
        original, event = await setup(db, mismatch=block == "mismatch", missing_proof=block == "missing_proof")
        received = AT
        if block == "disabled":
            monkeypatch.delenv(posting.WEBHOOK_FLAG)
        elif block == "old_receipt":
            received = instant(START) - timedelta(seconds=1)
        elif block == "old_completion":
            monkeypatch.setenv(posting.CUTOFF, NOW)
        key = await enqueue(db, event, received)
        assert (await inbox.run_once(db, now=AT, limit=1))["done"] == 1
        assert await read(db, "owner") == original
        row = await db[inbox.COLLECTION].find_one({"_id": key})
        if block in {"mismatch", "missing_proof"}:
            marker = row[posting.DISPOSITION]
            assert marker["status"] == "held"
            assert marker["reason"] == ("shipping_direct_persisted_proof_mismatch" if block == "mismatch"
                                         else "shipping_direct_completion_proof_missing")
        else:
            assert posting.DISPOSITION not in row
    run(scenario)


def test_real_inbox_financial_disposition_failure_rolls_back_then_retries(monkeypatch):
    configure(monkeypatch)
    async def scenario(db):
        original, event = await setup(db)
        key = await enqueue(db, event)
        real_save = posting._save_disposition
        async def fail_after_post(*args, **kwargs):
            raise RuntimeError("synthetic disposition write failure")
        monkeypatch.setattr(posting, "_save_disposition", fail_after_post)
        assert (await inbox.run_once(db, now=AT, limit=1))["retry"] == 1
        assert await read(db, "owner") == original
        row = await db[inbox.COLLECTION].find_one({"_id": key})
        assert row["state"] == "retry" and posting.DISPOSITION not in row
        assert "payload_ciphertext" in row
        monkeypatch.setattr(posting, "_save_disposition", real_save)
        assert (await inbox.run_once(db, now=AT + timedelta(minutes=3), limit=1))["done"] == 1
        saved = await read(db, "owner")
        assert saved["engine"]["obligations"]["shipping-completed:100"]["confirmed"] == "34.50"
        assert saved["revision"] == original["revision"] + 1
        row = await db[inbox.COLLECTION].find_one({"_id": key})
        assert row[posting.DISPOSITION]["status"] == "posted"
    run(scenario)
