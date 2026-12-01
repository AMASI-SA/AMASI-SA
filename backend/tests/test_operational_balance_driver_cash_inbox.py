"""Real delivery producer and bounded inbox/financial transaction acceptance."""
import pytest
from copy import deepcopy
from datetime import timedelta

from operational_balance_sources import instant
from operational_balance_store import STATES, initial, read
import operational_new_driver_cash_posting as writer
import store_delivery_cash_post_inbox as inbox
from test_operational_balance_driver_direct_cash import seed, enable
from test_operational_balance_integration import run
from test_operational_balance_delivery_cutover import START, NOW, DELIVERED
from test_operational_balance_driver_fee_writer import prepare_city_courier_delivery
from test_mz2_driver_physical_cash import cash
from test_mz2_driver_pos_manual_review import manual
from test_mz2_shipping_native import OWNER, AT
from accounting_shipping_native_contract import SETUP


def configure(monkeypatch):
    enable(monkeypatch)
    monkeypatch.setenv(inbox.INBOX_FLAG, "1")


async def queued(db, **kwargs):
    original = await seed(db, **kwargs)
    await inbox.ensure_indexes(db)
    await db[inbox.EVENTS].update_one({"user_id": "owner", "id": "delivery-event"},
        {"$set": {inbox.JOB: inbox.initial_job(DELIVERED)}})
    return original


async def event(db):
    return await db[inbox.EVENTS].find_one({"user_id": "owner", "id": "delivery-event"})


def test_disabled_inbox_has_no_io(monkeypatch):
    monkeypatch.delenv(inbox.INBOX_FLAG, raising=False)
    async def scenario(db):
        original = await seed(db)
        assert await inbox.start_worker(None) is None
        assert (await inbox.run_once(None))["claimed"] == 0
        assert inbox.initial_job(DELIVERED) is None
        assert await read(db, "owner") == original
    run(scenario)


def test_new_cash_job_posts_once_and_never_scans_unqueued_history(monkeypatch):
    configure(monkeypatch)
    async def scenario(db):
        original = await queued(db)
        historic = {k: v for k, v in (await event(db)).items()
                    if k not in {"_id", inbox.JOB}}
        historic["id"] = "old-unmarked"
        await db[inbox.EVENTS].insert_one(historic)
        counts = await inbox.run_once(db, clock=lambda: instant(NOW))
        assert counts["done"] == 1 and counts["claimed"] == 1
        saved = await read(db, "owner")
        assert saved["revision"] == original["revision"] + 1
        assert saved["engine"]["obligations"]["shipping:100:base_shipping"]["confirmed"] == "20.00"
        assert saved["engine"]["obligations"]["cod:100"]["confirmed"] == "200.00"
        assert (await event(db))[writer.MARKER]["revision"] == saved["revision"]
        assert (await event(db))[inbox.JOB]["status"] == "done"
        assert inbox.JOB not in await db[inbox.EVENTS].find_one({"id": "old-unmarked"})
        assert (await inbox.run_once(db, clock=lambda: instant(NOW)))["claimed"] == 0
        assert await read(db, "owner") == saved
    run(scenario)


@pytest.mark.parametrize("block", ["variance", "old_order"])
def test_nonposting_disposition_preserves_delivery_and_balance(monkeypatch, block):
    configure(monkeypatch)
    async def scenario(db):
        original = await queued(db, old=block == "old_order",
                                actual="199.00" if block == "variance" else "200.00")
        assert (await inbox.run_once(db, clock=lambda: instant(NOW)))["held"] == 1
        row = await event(db)
        assert row[inbox.JOB]["status"] == "held"
        assert writer.MARKER not in row
        assert await read(db, "owner") == original
        assert (await db.store_delivery_assignments.find_one({"id": "assignment"}))["status"] == "delivered"
    run(scenario)


def test_transient_failure_retains_job_and_retries_after_backoff(monkeypatch):
    configure(monkeypatch)
    async def scenario(db):
        original = await queued(db)
        real = writer.post_cash_delivery_event
        async def unavailable(*args, **kwargs):
            raise RuntimeError("synthetic transient failure")
        monkeypatch.setattr(writer, "post_cash_delivery_event", unavailable)
        assert (await inbox.run_once(db, clock=lambda: instant(NOW)))["retry"] == 1
        assert await read(db, "owner") == original
        assert (await event(db))[inbox.JOB]["status"] == "retry"
        assert (await inbox.run_once(db, clock=lambda: instant(NOW)))["claimed"] == 0
        monkeypatch.setattr(writer, "post_cash_delivery_event", real)
        assert (await inbox.run_once(db, clock=lambda: instant(NOW)+timedelta(minutes=3)))["done"] == 1
        assert (await read(db, "owner"))["revision"] == original["revision"] + 1
    run(scenario)


def test_lost_settlement_recovers_without_reposting(monkeypatch):
    configure(monkeypatch)
    async def scenario(db):
        await queued(db)
        real = inbox._settle
        async def lost(*args, **kwargs):
            return "lease_lost"
        monkeypatch.setattr(inbox, "_settle", lost)
        assert (await inbox.run_once(db, clock=lambda: instant(NOW)))["lease_lost"] == 1
        saved = await read(db, "owner")
        row = await event(db)
        assert writer.MARKER in row and row[inbox.JOB]["status"] == "processing"
        old_token = row[inbox.JOB]["token"]
        monkeypatch.setattr(inbox, "_settle", real)
        assert (await inbox.run_once(db, clock=lambda: instant(NOW)+timedelta(minutes=3)))["done"] == 1
        assert await read(db, "owner") == saved
        assert (await event(db))[inbox.JOB]["outcome"] == "already_posted"
        assert not (await inbox._collection(db).find_one(inbox.claim_filter(row, old_token, instant(NOW))))
    run(scenario)


def test_financial_marker_failure_rolls_back_then_real_retry(monkeypatch):
    configure(monkeypatch)
    async def scenario(db):
        original = await queued(db)
        # A lost claim during the final source marker CAS must abort the
        # preceding financial aggregate replacement in the same transaction.
        real = writer.claim_filter
        calls = 0
        def lose_final(row, token, at):
            nonlocal calls
            calls += 1
            query = real(row, token, at)
            if calls == 2:
                query[inbox.JOB+".token"] = "lost-token"
            return query
        monkeypatch.setattr(writer, "claim_filter", lose_final)
        assert (await inbox.run_once(db, clock=lambda: instant(NOW)))["retry"] == 1
        assert await read(db, "owner") == original
        assert writer.MARKER not in await event(db)
        monkeypatch.setattr(writer, "claim_filter", real)
        assert (await inbox.run_once(db, clock=lambda: instant(NOW)+timedelta(minutes=3)))["done"] == 1
        assert (await read(db, "owner"))["revision"] == original["revision"] + 1
    run(scenario)


@pytest.mark.asyncio
async def test_real_mobile_capture_queues_once_and_worker_posts_confirmed_cash(cash, monkeypatch):
    configure(monkeypatch)
    monkeypatch.setenv(inbox.CUTOFF, "2026-09-03T00:00:00+00:00")
    db = cash.db
    # Synthetic fixture ONLY: select independent operational accounting.
    await db.mz2_atomic_owners.update_one({"_id": OWNER},
        {"$set": {"ledger_backend_state": "v2_inactive"}})
    await db.settings.update_one({"user_id": OWNER},
        {"$set": {"mezan2_financial_cutover.status": "inactive"}})
    await db[SETUP].update_one({"user_id": OWNER}, {"$pull": {"contracts": {"party_type": "store_driver"}}})
    original = {**initial(OWNER), "status": "active", "started_at": "2026-09-02T00:00:00+00:00",
                "revision": 1, "engine": {"as_of": "2026-09-02T00:00:00+00:00"}}
    await db[STATES].insert_one(deepcopy(original))
    aid, payload = await prepare_city_courier_delivery(cash, "500.00", "cash")
    result = await cash.driver_http.post("/store-delivery/app/deliveries/status", json=payload)
    assert result.status_code == 200, result.text
    rows = await db[inbox.EVENTS].find({"user_id": OWNER, "assignment_id": aid,
                                      "event_type": "store_delivery_delivered"}).to_list(2)
    assert len(rows) == 1 and rows[0][inbox.JOB]["status"] == "pending"
    repeated = await cash.driver_http.post("/store-delivery/app/deliveries/status", json=payload)
    assert repeated.status_code == 200, repeated.text
    assert await db[inbox.EVENTS].count_documents({"user_id": OWNER, "assignment_id": aid,
                                                  "event_type": "store_delivery_delivered"}) == 1
    await inbox.ensure_indexes(db)
    counts = await inbox.run_once(db, clock=lambda: instant(AT))
    assert counts["done"] == 1, (counts, (await db[inbox.EVENTS].find_one({"_id":rows[0]["_id"]})).get(inbox.JOB))
    saved = await read(db, OWNER)
    assert saved["engine"]["obligations"]["shipping:salla-1:base_shipping"]["confirmed"] == "17.25"
    assert saved["engine"]["obligations"]["cod:salla-1"]["confirmed"] == "500.00"
    assert saved["movements"] == [] and saved["openings"] == {}
