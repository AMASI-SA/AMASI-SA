"""Synthetic reservations and dispatch tests; no provider/customer calls."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from mongomock_motor import AsyncMongoMockClient

from whatsapp_outreach.store import OutreachStore, money_units, riyadh_day


NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)


@pytest.fixture
def db():
    return AsyncMongoMockClient().outreach_test


@pytest.mark.parametrize("value", ["-1", "NaN", "Infinity", "1.001", True, None, "1e3"])
def test_daily_cap_rejects_invalid_or_ambiguous_money(value):
    with pytest.raises(ValueError):
        money_units(value)


def test_money_is_integer_and_day_is_riyadh_not_utc():
    assert money_units("10.00") == 1000
    assert money_units("0.01") == 1
    assert riyadh_day(datetime(2026, 12, 20, 21, tzinfo=timezone.utc)) == "2026-12-21"


@pytest.mark.asyncio
async def test_parallel_reservations_never_exceed_ten_sar(db):
    store = OutreachStore(db)
    await store.create("owner-a", now=NOW)
    await store.configure("owner-a", version=0, daily_limit="10.00", now=NOW)
    results = await asyncio.gather(*[
        store.reserve("owner-a", job_id=f"job-{i}", cost_halalas=25, now=NOW)
        for i in range(100)
    ])
    assert sum(results) == 40
    state = await store.status("owner-a", now=NOW)
    assert state["reserved_sar"] == "10.00"
    assert state["remaining_sar"] == "0.00"


@pytest.mark.asyncio
async def test_same_message_and_restart_do_not_reserve_twice(db):
    store = OutreachStore(db)
    await store.create("owner-a", now=NOW)
    assert await store.reserve("owner-a", job_id="same-job", cost_halalas=25, now=NOW)
    restarted = OutreachStore(db)
    assert not await restarted.reserve("owner-a", job_id="same-job", cost_halalas=25, now=NOW)
    assert (await restarted.status("owner-a", now=NOW))["reserved_sar"] == "0.25"


@pytest.mark.asyncio
async def test_lowering_limit_does_not_clear_earlier_reservations(db):
    store = OutreachStore(db)
    await store.create("owner-a", now=NOW)
    for i in range(24):
        assert await store.reserve("owner-a", job_id=f"j-{i}", cost_halalas=25, now=NOW)
    await store.configure("owner-a", version=0, daily_limit="5.00", now=NOW)
    assert not await store.reserve("owner-a", job_id="over-cap", cost_halalas=25, now=NOW)
    assert (await store.status("owner-a", now=NOW))["reserved_sar"] == "6.00"
    assert (await store.status("owner-a", now=NOW))["remaining_sar"] == "0.00"


@pytest.mark.asyncio
async def test_tenant_caps_and_days_are_separate(db):
    store = OutreachStore(db)
    for owner in ("owner-a", "owner-b"):
        await store.create(owner, now=NOW)
    assert await store.reserve("owner-a", job_id="j", cost_halalas=1000, now=NOW)
    assert await store.reserve("owner-b", job_id="j", cost_halalas=1000, now=NOW)
    tomorrow = NOW + timedelta(days=1)
    assert await store.reserve("owner-a", job_id="new-j", cost_halalas=25, now=tomorrow)
    assert (await store.status("owner-a", now=tomorrow))["reserved_sar"] == "0.25"
    assert (await store.status("owner-a", now=NOW))["reserved_sar"] == "10.00"


@pytest.mark.asyncio
async def test_edit_limit_with_stale_version_is_rejected(db):
    store = OutreachStore(db)
    await store.create("owner-a", now=NOW)
    await store.configure("owner-a", version=0, daily_limit="5.00", now=NOW)
    with pytest.raises(ValueError, match="settings_changed"):
        await store.configure("owner-a", version=0, daily_limit="20.00", now=NOW)
    assert (await store.status("owner-a", now=NOW))["daily_limit_sar"] == "5.00"


@pytest.mark.asyncio
async def test_budget_rejects_zero_negative_and_boolean_cost(db):
    store = OutreachStore(db)
    await store.create("owner-a", now=NOW)
    for cost in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            await store.reserve("owner-a", job_id="j", cost_halalas=cost, now=NOW)


@pytest.mark.asyncio
async def test_settings_change_and_reservation_share_one_atomic_document(db):
    store = OutreachStore(db)
    await store.create("owner-a", now=NOW)
    # A current-day reservation must consult the persisted limit, rather
    # than an earlier settings read or a limit copied to the daily ledger.
    await store.reserve("owner-a", job_id="j", cost_halalas=25, now=NOW)
    await store.configure("owner-a", version=0, daily_limit="0.25", now=NOW)
    assert not await store.reserve("owner-a", job_id="j2", cost_halalas=25, now=NOW)


@pytest.mark.asyncio
async def test_parallel_same_job_and_new_day_cannot_spend_again(db):
    store = OutreachStore(db)
    await store.create("owner-a", now=NOW)
    results = await asyncio.gather(*[
        store.reserve("owner-a", job_id="same", cost_halalas=25, now=NOW)
        for _ in range(40)
    ])
    assert sum(results) == 1
    assert not await store.reserve("owner-a", job_id="same", cost_halalas=25, now=NOW + timedelta(days=1))


@pytest.mark.asyncio
async def test_definitively_denied_job_can_use_newly_raised_budget(db):
    store = OutreachStore(db)
    await store.create("owner-a", now=NOW)
    assert await store.reserve("owner-a", job_id="first", cost_halalas=1000, now=NOW)
    assert not await store.reserve("owner-a", job_id="held", cost_halalas=25, now=NOW)
    await store.configure("owner-a", version=0, daily_limit="20.00", now=NOW)
    assert await store.reserve("owner-a", job_id="held", cost_halalas=25, now=NOW)
    assert not await store.reserve("owner-a", job_id="held", cost_halalas=25, now=NOW)
