"""Readiness evidence remains per channel and per orders-read scope."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from marketplace_hub.contract import CHANNELS, identity
from marketplace_hub.providers.base import ProviderReadError
from marketplace_hub.readonly import CONNECTIONS
from test_marketplace_hub_readonly_integration import OWNER, WINDOW, harness

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("channel", CHANNELS)
async def test_configured_store_reference_and_credentials_do_not_prove_registration_or_orders_permission(harness, channel):
    connection = await harness.broker.connection(OWNER, channel)
    assert connection["secret_configured"] is True and connection["preview_available"] is True
    readiness = connection["readiness"]
    assert readiness["store_setup"]["state"] == "unverified"
    assert readiness["secret_reference"] == {"state": "saved", "credentials_available": True}
    assert readiness["orders_read_permission"] == {"state": "unproven", "proved_at": None}
    assert readiness["last_successful_read"] is None
    assert connection["connection_verified"] is False


@pytest.mark.parametrize("channel", CHANNELS)
async def test_success_proves_only_that_channel_orders_window_and_retains_explicit_scope(harness, channel):
    result = await harness.preview(channel)
    readiness = result["readiness"]
    assert readiness["orders_read_permission"]["state"] == "proven"
    history = readiness["last_successful_read"]
    assert history["current"] is True
    scope = history["scope"]
    connection = await harness.broker.connection(OWNER, channel)
    assert scope["resource"] == "orders" and scope["country"] == "SA" and scope["channel"] == channel
    assert scope["seller_id"] == connection["config"]["seller_id"]
    assert scope["last_updated_after"] == connection["config"]["last_updated_after"]
    assert scope["last_updated_before"] == connection["config"]["last_updated_before"]
    assert scope["source_version"] == result["source_version"] and scope["record_count"] == len(result["records"])
    assert scope["complete"] is result["complete"]
    assert readiness["other_capabilities"] == {"inventory": "unproven", "shipping": "unproven", "settlement": "unproven"}
    assert readiness["store_setup"]["state"] == "unverified"
    for other in CHANNELS:
        if other != channel:
            assert (await harness.broker.connection(OWNER, other))["readiness"]["orders_read_permission"]["state"] == "unproven"


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("status,code", [(401, "authorization_expired"), (403, "permission_missing")])
async def test_failed_permission_withdraws_current_proof_but_preserves_historical_scope(harness, channel, status, code):
    result = await harness.preview(channel)
    original = result["readiness"]["last_successful_read"]
    harness.status[channel] = status
    with pytest.raises(ProviderReadError, match=code):
        await harness.preview(channel)
    connection = await harness.broker.connection(OWNER, channel)
    readiness = connection["readiness"]
    assert readiness["orders_read_permission"] == {"state": code, "proved_at": None}
    assert readiness["last_successful_read"] == {**original, "current": False}
    assert readiness["secret_reference"]["credentials_available"] is True
    assert connection["connection_verified"] is False


@pytest.mark.parametrize("channel", CHANNELS)
async def test_legacy_boolean_and_wrong_seller_history_never_establish_proof(harness, channel):
    collection = harness.database[CONNECTIONS]
    row = await collection.find_one({"channel": channel})
    await collection.update_one({"_id": row["_id"]}, {"$set": {"last_read_generation": row["generation"],
        "last_read_at": harness.broker.now().isoformat(), "connection_verified": True}})
    assert (await harness.broker.connection(OWNER, channel))["readiness"]["orders_read_permission"]["state"] == "unproven"
    success = await harness.preview(channel)
    wrong = deepcopy(success["readiness"]["last_successful_read"])
    wrong.pop("current")
    wrong["scope"]["seller_id"] = "synthetic-wrong-seller"
    await collection.update_one({"_id": row["_id"]}, {"$set": {"last_successful_read": wrong}})
    connection = await harness.broker.connection(OWNER, channel)
    assert connection["connection_verified"] is False
    assert connection["readiness"]["last_successful_read"] is None


@pytest.mark.parametrize("channel", CHANNELS)
async def test_private_registration_evidence_is_independent_and_survives_same_seller_reconfiguration(harness, channel):
    collection = harness.database[CONNECTIONS]
    row = await collection.find_one({"channel": channel})
    evidence = {"state": "incomplete", "country": "SA", "seller_id": row["config"]["seller_id"],
                "observed_at": harness.broker.now().isoformat()}
    await collection.update_one({"_id": row["_id"]}, {"$set": {"store_setup_evidence": evidence}})
    result = await harness.preview(channel)
    assert result["readiness"]["orders_read_permission"]["state"] == "proven"
    assert result["readiness"]["store_setup"]["state"] == "incomplete"
    configured = await harness.broker.configure(OWNER, {"channel": channel, **row["config"]})
    assert configured["enabled"] is False
    assert configured["readiness"]["store_setup"]["state"] == "incomplete"
    assert configured["readiness"]["orders_read_permission"]["state"] == "unproven"
    assert configured["readiness"]["last_successful_read"]["current"] is False


@pytest.mark.parametrize("stopped", CHANNELS)
async def test_stopping_one_channel_preserves_other_channels_proof_and_preview(harness, stopped):
    for channel in CHANNELS:
        await harness.preview(channel)
    before = {channel: await harness.database[CONNECTIONS].find_one({"channel": channel}) for channel in CHANNELS}
    stopped_state = await harness.broker.stop(OWNER, stopped, expected_revision=0)
    assert stopped_state["readiness"]["orders_read_permission"]["state"] == "unproven"
    assert stopped_state["readiness"]["last_successful_read"]["current"] is False
    for channel in CHANNELS:
        if channel != stopped:
            assert await harness.database[CONNECTIONS].find_one({"channel": channel}) == before[channel]
            assert (await harness.broker.connection(OWNER, channel))["readiness"]["orders_read_permission"]["state"] == "proven"
            assert (await harness.preview(channel))["duplicate_records"] == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_success_metadata_for_another_provider_version_cannot_prove_this_channel(harness, channel):
    await harness.preview(channel)
    row = await harness.database[CONNECTIONS].find_one({"channel": channel})
    history = deepcopy(row["last_successful_read"])
    history["scope"]["source_version"] = "synthetic-unrelated-inventory-provider-v1"
    await harness.database[CONNECTIONS].update_one({"_id": row["_id"]}, {"$set": {"last_successful_read": history}})
    connection = await harness.broker.connection(OWNER, channel)
    assert connection["readiness"]["orders_read_permission"]["state"] == "unproven"
    assert connection["connection_verified"] is False
