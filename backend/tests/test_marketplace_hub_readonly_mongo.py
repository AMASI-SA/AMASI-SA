"""Real Mongo control-plane proof; marketplace HTTP remains MockTransport only.

Reuses the owned loopback process/disposable database fixture. Independent Motor
clients model independent workers; no production URI, secret or business write.
"""
import asyncio
import json
from pathlib import Path
import sys

import pytest
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from marketplace_hub.contract import CHANNELS, ReviewConflict, identity
from marketplace_hub.providers.base import ProviderReadError
from marketplace_hub.readonly import CONNECTIONS, ReadBroker
from marketplace_hub.store import STAGING_COLLECTIONS
from test_marketplace_hub_mongo import marketplace_mongo_uri, real_workspace
from test_marketplace_hub_readonly_integration import Harness, OWNER, SECRETS, TOKEN, WINDOW

pytestmark = pytest.mark.asyncio
PROTECTED = ("orders", "orders_v2", "reservations", "inventory", "journal_entries", "salla_tokens", "erp_outbox", "qoyod_invoices")


class MotorHarness(Harness):
    def __init__(self, database):
        # Deliberately do not invoke Harness.__init__: no MockMongo is created.
        assert isinstance(database, AsyncIOMotorDatabase)
        assert database.name.startswith("marketplace_hub_synthetic_")
        self.database = database
        self.network = True
        self.factory_calls = []
        self.requests = []
        self.status = {channel: 200 for channel in CHANNELS}
        self.before_yield = None
        self.on_read = None
        self.replies = {channel: [] for channel in CHANNELS}
        self.delays = []
        self.broker = ReadBroker(database, secret_resolver=self.secret, allow_network=lambda: self.network,
                                 client_factory=self.clients, sleep=self.sleep)


async def protect(db):
    for name in PROTECTED:
        await db[name].insert_one({"_id": "synthetic-readonly-sentinel", "version": 1, "value": "unchanged"})
    return {name: await db[name].find({}).to_list(length=10) for name in PROTECTED}


async def prove_no_business_or_secret_effect(db, before):
    for name, expected in before.items():
        assert await db[name].find({}).to_list(length=10) == expected
    native_rows = await db[CONNECTIONS].find({}).to_list(length=10)
    stored = json.dumps(native_rows, default=str)
    for credentials in SECRETS.values():
        for value in credentials.values():
            assert value not in stored
    assert TOKEN["access_token"] not in stored
    assert "synthetic-private" not in stored
    assert set(await db.list_collection_names()) == {*PROTECTED, *STAGING_COLLECTIONS, CONNECTIONS}


def configuration(channel, **changes):
    return {"channel": channel, "seller_id": "99999999", "secret_ref": "synthetic-qualified-alias",
            "merchant_code": "STR-SYNTHETIC", "warehouse_code": "SYN-WAREHOUSE-SA", **WINDOW, **changes}


async def finish_pending(task, release):
    release.set()
    if task is not None and not task.done():
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=10)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_real_independent_read_lease_is_exclusive_and_stop_discards_late_native_reply(real_workspace, channel):
    uri, name, db, _ = real_workspace
    before = await protect(db)
    first_client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    second_client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    entered, release, pending = asyncio.Event(), asyncio.Event(), None
    try:
        first, second = MotorHarness(first_client[name]), MotorHarness(second_client[name])
        await first.setup()

        async def delayed_reply(current_channel):
            assert current_channel == channel
            entered.set()
            await release.wait()

        first.on_read = delayed_reply
        pending = asyncio.create_task(first.preview(channel))
        await asyncio.wait_for(entered.wait(), timeout=10)
        held = await db[CONNECTIONS].find_one({"_id": identity(OWNER, channel)})
        assert held["lease_id"]
        with pytest.raises(ReviewConflict, match="readonly_preview_in_progress"):
            await second.preview(channel)
        assert second.factory_calls == [] and second.requests == []
        assert (await db[CONNECTIONS].find_one({"_id": held["_id"]}))["lease_id"] == held["lease_id"]
        await second.broker.stop(OWNER, channel, expected_revision=0)
        release.set()
        with pytest.raises(ProviderReadError, match="disabled"):
            await asyncio.wait_for(pending, timeout=10)
        stopped = await db[CONNECTIONS].find_one({"_id": held["_id"]})
        assert stopped["enabled"] is False and stopped["preview"] is None
        assert stopped["generation"] != held["generation"] and "lease_id" not in stopped
        assert stopped.get("last_read_generation") is None
        other = next(value for value in CHANNELS if value != channel)
        assert (await second.preview(other))["records"]
        assert (await second.broker.connection(OWNER, other))["connection_verified"] is True
        await prove_no_business_or_secret_effect(db, before)
    finally:
        await finish_pending(pending, release)
        first_client.close()
        second_client.close()


@pytest.mark.parametrize("channel", CHANNELS)
async def test_real_native_identity_deduplication_survives_broker_and_motor_restart(real_workspace, channel):
    uri, name, db, _ = real_workspace
    before = await protect(db)
    initial_client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    restarted_client = None
    try:
        first = MotorHarness(initial_client[name])
        await first.setup()
        original = await first.preview(channel)
        saved = await db[CONNECTIONS].find_one({"_id": identity(OWNER, channel)})
        assert original["duplicate_records"] == 0 and len(saved["seen"]) == 1
        initial_client.close()
        initial_client = None
        restarted_client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
        restarted = MotorHarness(restarted_client[name])
        # No configure/setup call: preserve the persisted generation and receipts.
        replay = await restarted.preview(channel)
        after = await db[CONNECTIONS].find_one({"_id": saved["_id"]})
        assert replay["records"] == original["records"] and replay["duplicate_records"] == 1
        assert after["generation"] == saved["generation"]
        assert after["seen"] == saved["seen"] and len(after["seen"]) == 1
        assert len(after["preview"]["records"]) == 1 and after["revision"] > saved["revision"]
        assert "lease_id" not in after
        await prove_no_business_or_secret_effect(db, before)
    finally:
        if initial_client is not None:
            initial_client.close()
        if restarted_client is not None:
            restarted_client.close()


@pytest.mark.parametrize("channel", CHANNELS)
async def test_real_reconfigure_and_stop_generation_fence_final_publication_without_stopping_other_channel(real_workspace, channel):
    uri, name, db, _ = real_workspace
    before = await protect(db)
    reading_client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    controlling_client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=3000)
    entered, release, pending = asyncio.Event(), asyncio.Event(), None
    try:
        reading = MotorHarness(reading_client[name])
        controlling = MotorHarness(controlling_client[name])
        await reading.setup()

        async def hold_after_native_parse(owner, current_channel, records):
            assert owner == OWNER and current_channel == channel and records
            entered.set()
            await release.wait()
            return None

        reading.broker.impact_resolver = hold_after_native_parse
        old = await db[CONNECTIONS].find_one({"_id": identity(OWNER, channel)})
        pending = asyncio.create_task(reading.preview(channel))
        await asyncio.wait_for(entered.wait(), timeout=10)
        configured = await controlling.broker.configure(OWNER, configuration(channel, last_updated_after="2026-12-29T12:10:00Z"))
        assert configured["enabled"] is False
        await controlling.broker.stop(OWNER, channel, expected_revision=old["revision"])
        control = await db[CONNECTIONS].find_one({"_id": old["_id"]})
        assert control["generation"] != old["generation"]
        assert control["config"]["last_updated_after"] == "2026-12-29T12:10:00+00:00"
        release.set()
        with pytest.raises(ProviderReadError, match="disabled"):
            await asyncio.wait_for(pending, timeout=10)
        after = await db[CONNECTIONS].find_one({"_id": old["_id"]})
        assert after == control
        assert after["preview"] is None and after["seen"] == {} and after["status"] == "disabled"
        assert "lease_id" not in after and after.get("last_read_generation") is None
        other = next(value for value in CHANNELS if value != channel)
        assert (await controlling.preview(other))["records"]
        untouched = await db[CONNECTIONS].find_one({"channel": other})
        assert untouched["enabled"] is True and untouched["status"] == "ready"
        await prove_no_business_or_secret_effect(db, before)
    finally:
        await finish_pending(pending, release)
        reading_client.close()
        controlling_client.close()
