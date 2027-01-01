"""Synthetic source-status conflicts at the real projected load_facts seam."""
from copy import deepcopy
import json

import pytest

from mezan_mcp.ads_decision_sources import DecisionDatabase, load_facts
from tests.test_mezan_mcp_profit_accuracy import OWNER, PERIOD, native_db, source


CURRENT = "2026-12-26T10:00:00Z"
EARLIER = "2026-12-26T09:00:00Z"
LATER = "2026-12-26T11:00:00Z"
CONFLICT = "order_status_source_conflict"


def saved_order(status="completed", raw_status="completed", *, raw_version=CURRENT, **changes):
    row = source(status=status, salla_order_id="native-confirmed",
        order_status_slug=status, last_salla_direct_status_source_updated_at=CURRENT,
        g47_salla_snapshot={"source_updated_at": CURRENT})
    row["raw_by_source"] = {"salla_direct": {"id": row["salla_order_id"],
        "reference_id": row["order_number"], "date": CURRENT,
        "updated_at": raw_version, "status": deepcopy(raw_status)}}
    row.update(deepcopy(changes))
    return row


async def read_facts(db, row, policies=()):
    await db.unified_orders.insert_one(deepcopy(row))
    if policies:
        await db.order_status_policy.insert_many([
            {"user_id": OWNER, "status": status, "category": category} for status, category in policies])

    async def records():
        return {name: await db[name].find().sort("_id", 1).to_list(None)
                for name in await db.list_collection_names()}

    before = await records()
    facts, issues = await load_facts(DecisionDatabase(db, OWNER), OWNER, PERIOD)
    assert await records() == before
    assert len(facts) == 1
    return facts[0], issues


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_status", ["under_review", "cancelled",
    {"slug": "under_review", "name": "بإنتظار المراجعة"},
    {"slug": "cancelled", "name": "ملغى"},
    {"slug": "completed", "name": "بانتظار المراجعة"}])
async def test_current_source_review_or_cancel_conflict_cannot_confirm_profit(native_db, raw_status):
    fact, issues = await read_facts(native_db, saved_order(raw_status=raw_status))
    assert fact["status_category"] == "pending" and fact["confirmed"] is False
    assert fact["order_margin_before_shared_operating_expenses_sar"] is None
    assert fact["profit_before_ads_sar"] is None
    assert issues == [CONFLICT]


@pytest.mark.asyncio
@pytest.mark.parametrize("binding", ["foreign_id", "foreign_reference", "refresh_required", "future_raw_version", "no_watermark"])
async def test_unproven_binding_does_not_silently_discard_source_conflict(native_db, binding):
    row = saved_order(raw_status="under_review")
    raw = row["raw_by_source"]["salla_direct"]
    if binding == "foreign_id":
        raw["id"] = "different-native-order"
    elif binding == "foreign_reference":
        raw["reference_id"] = "different-native-reference"
    elif binding == "refresh_required":
        row["g47_salla_snapshot"]["requires_authoritative_refresh"] = True
    elif binding == "future_raw_version":
        raw["updated_at"] = LATER
    else:
        row.pop("g47_salla_snapshot")
    fact, issues = await read_facts(native_db, row)
    assert fact["confirmed"] is False and fact["status_category"] == "pending"
    assert fact["order_margin_before_shared_operating_expenses_sar"] is None
    assert issues == [CONFLICT]


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_status", ["under_review", "cancelled"])
async def test_explicit_later_native_status_version_resolves_old_source_conflict(native_db, raw_status):
    fact, issues = await read_facts(native_db, saved_order(raw_status=raw_status, raw_version=EARLIER))
    assert fact["confirmed"] is True and fact["status_category"] == "confirmed"
    assert fact["order_margin_before_shared_operating_expenses_sar"] == 41.1
    assert not issues


@pytest.mark.asyncio
async def test_generic_order_update_is_not_status_staleness_proof(native_db):
    row = saved_order(raw_status="under_review", raw_version=EARLIER, updated_at=LATER)
    row.pop("last_salla_direct_status_source_updated_at")
    fact, issues = await read_facts(native_db, row)
    assert fact["confirmed"] is False and fact["status_category"] == "pending"
    assert issues == [CONFLICT]


@pytest.mark.asyncio
@pytest.mark.parametrize("status_version", ["invalid-status-version", "2026-12-26T10:00:00", "2026-12-28T10:00:00Z"])
async def test_malformed_or_future_native_status_version_cannot_hide_source_conflict(native_db, status_version):
    row = saved_order(raw_status="under_review", raw_version=EARLIER,
        last_salla_direct_status_source_updated_at=status_version)
    fact, issues = await read_facts(native_db, row)
    assert fact["confirmed"] is False and fact["status_category"] == "pending"
    assert issues == [CONFLICT]


@pytest.mark.asyncio
async def test_future_raw_version_and_matching_watermark_cannot_prove_current_confirmation(native_db):
    future = "2026-12-28T10:00:00Z"
    row = saved_order(raw_status="completed", raw_version=future,
        g47_salla_snapshot={"source_updated_at": future})
    fact, issues = await read_facts(native_db, row)
    assert fact["confirmed"] is False and fact["status_category"] == "pending"
    assert fact["order_margin_before_shared_operating_expenses_sar"] is None
    assert issues == [CONFLICT]


@pytest.mark.asyncio
@pytest.mark.parametrize("native_status", ["under_review", "cancelled"])
@pytest.mark.parametrize("raw_version", [EARLIER, CURRENT, LATER])
async def test_completed_source_never_promotes_native_review_or_cancellation(native_db, native_status, raw_version):
    fact, _ = await read_facts(native_db, saved_order(status=native_status, raw_version=raw_version))
    expected = "cancelled" if native_status == "cancelled" else "pending"
    assert fact["status_category"] == expected and fact["confirmed"] is False
    assert fact["order_margin_before_shared_operating_expenses_sar"] is None


@pytest.mark.asyncio
async def test_effective_customized_completion_does_not_inherit_parent_review(native_db):
    status = {"slug": "under_review", "name": "بإنتظار المراجعة",
        "customized": {"slug": "completed", "name": "تم التنفيذ"}}
    fact, issues = await read_facts(native_db, saved_order(raw_status=status))
    assert fact["confirmed"] is True and fact["order_margin_before_shared_operating_expenses_sar"] == 41.1
    assert not issues


@pytest.mark.asyncio
async def test_matching_custom_merchant_policy_retains_its_context(native_db):
    status = {"slug": "under_review", "name": "بإنتظار المراجعة",
        "customized": {"name": "merchant-confirmed"}}
    fact, issues = await read_facts(native_db, saved_order(status="merchant-confirmed", raw_status=status),
        [("merchant-confirmed", "confirmed")])
    assert fact["confirmed"] is True and fact["order_margin_before_shared_operating_expenses_sar"] == 41.1
    assert not issues


@pytest.mark.asyncio
async def test_customized_status_retains_context_when_saved_and_raw_slugs_are_generic_parent(native_db):
    status = {"slug": "under_review", "name": "بإنتظار المراجعة",
        "customized": {"name": "merchant-confirmed"}}
    row = saved_order(status="merchant-confirmed", raw_status=status, order_status_slug="under_review")
    row["raw_by_source"]["salla_direct"]["status_slug"] = "under_review"
    fact, issues = await read_facts(native_db, row, [("merchant-confirmed", "confirmed")])
    assert fact["confirmed"] is True and fact["order_margin_before_shared_operating_expenses_sar"] == 41.1
    assert not issues


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_slug", ["cancelled", "refunded"])
async def test_customized_completion_cannot_hide_independent_terminal_raw_slug(native_db, raw_slug):
    status = {"slug": "under_review", "customized": {"slug": "completed"}}
    row = saved_order(raw_status=status)
    row["raw_by_source"]["salla_direct"]["status_slug"] = raw_slug
    fact, issues = await read_facts(native_db, row)
    assert fact["confirmed"] is False and fact["status_category"] == "pending"
    assert issues == [CONFLICT]


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", ["missing_native_id", "contradictory_raw_reference", "different_raw_id"])
async def test_older_raw_timestamp_does_not_resolve_unbound_identity(native_db, identity):
    row = saved_order(raw_status="under_review", raw_version=EARLIER)
    if identity == "missing_native_id":
        row.pop("order_id")
        row.pop("salla_order_id")
    elif identity == "contradictory_raw_reference":
        row["raw_by_source"]["salla_direct"]["order_number"] = "different-reference"
    else:
        row["raw_by_source"]["salla_direct"]["id"] = "different-id"
    fact, issues = await read_facts(native_db, row)
    assert fact["confirmed"] is False and fact["status_category"] == "pending"
    assert issues == [CONFLICT]


@pytest.mark.asyncio
async def test_native_date_updated_alias_can_establish_explicit_stale_source(native_db):
    row = saved_order(raw_status="cancelled", raw_version=EARLIER)
    raw = row["raw_by_source"]["salla_direct"]
    raw["date_updated"] = raw.pop("updated_at")
    fact, issues = await read_facts(native_db, row)
    assert fact["confirmed"] is True and not issues


@pytest.mark.asyncio
async def test_current_matching_source_confirms_only_existing_native_confirmation(native_db):
    fact, issues = await read_facts(native_db, saved_order(raw_status={"slug": "completed", "name": "تم التنفيذ"}))
    assert fact["confirmed"] is True and fact["order_margin_before_shared_operating_expenses_sar"] == 41.1
    assert not issues


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_status", [["DO-NOT-EMIT-STATUS"], {"unexpected": "DO-NOT-EMIT-STATUS"}, True])
async def test_unsupported_source_status_cannot_confirm_or_leak_raw_content(native_db, raw_status):
    fact, issues = await read_facts(native_db, saved_order(raw_status=raw_status))
    assert fact["confirmed"] is False and fact["status_category"] == "pending"
    assert fact["order_margin_before_shared_operating_expenses_sar"] is None
    assert issues == [CONFLICT]
    assert "DO-NOT-EMIT-STATUS" not in json.dumps({"fact": fact, "issues": issues})


@pytest.mark.asyncio
async def test_absent_legacy_source_status_does_not_claim_new_source_authority(native_db):
    row = saved_order()
    row["raw_by_source"]["salla_direct"].pop("status")
    fact, issues = await read_facts(native_db, row)
    assert fact["confirmed"] is True and fact["order_margin_before_shared_operating_expenses_sar"] == 41.1
    assert not issues


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_slug", ["under_review", "cancelled", "unknown-status"])
async def test_absent_raw_status_does_not_hide_conflicting_saved_slug(native_db, saved_slug):
    row = saved_order(order_status_slug=saved_slug)
    row["raw_by_source"]["salla_direct"].pop("status")
    fact, issues = await read_facts(native_db, row)
    assert fact["confirmed"] is False and fact["status_category"] == "pending"
    assert fact["order_margin_before_shared_operating_expenses_sar"] is None
    assert issues == [CONFLICT]


@pytest.mark.asyncio
async def test_generic_saved_review_parent_requires_effective_customized_source_context(native_db):
    row = saved_order(status="merchant-confirmed", order_status_slug="under_review")
    row["raw_by_source"]["salla_direct"].pop("status")
    fact, issues = await read_facts(native_db, row, [("merchant-confirmed", "confirmed")])
    assert fact["confirmed"] is False and issues == [CONFLICT]


@pytest.mark.asyncio
@pytest.mark.parametrize("native_status", ["under_review", "cancelled"])
async def test_absent_raw_with_saved_completed_slug_never_promotes_unfinished_native_status(native_db, native_status):
    row = saved_order(status=native_status, order_status_slug="completed")
    row["raw_by_source"]["salla_direct"].pop("status")
    fact, _ = await read_facts(native_db, row)
    assert fact["confirmed"] is False
    assert fact["status_category"] == ("cancelled" if native_status == "cancelled" else "pending")
