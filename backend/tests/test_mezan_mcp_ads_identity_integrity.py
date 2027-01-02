"""Native TikTok identity must stay unique before campaign profit is certified."""
import pytest

from mezan_mcp.ads_decision_marketing import campaign_profitability
from tests.test_mezan_mcp_ads_decision_marketing import (
    DB, NOW, PERIOD, SCOPES, account, ledger, order,
)


KINDS = {"campaign": "campaign", "group": "adgroup", "ad": "ad"}


def entity(level, *, campaign="c", group="g", entity_id=None):
    return {"entity_id": entity_id or {"campaign": "c", "group": "g", "ad": "ad"}[level],
            "campaign_id": campaign, "adgroup_id": group if level == "ad" else None}


def source(level, entities, *, claim_campaign="c", extra_catalogues=(), extra_days=()):
    claim = ledger("one", "tiktok", claim_campaign)
    claim["attribution"].update(ad_group_id="g", ad_id="ad")
    kind = KINDS[level]
    return DB(mezan_integration_accounts_v2=[account("tiktok_ads")],
        mezan_attribution_order_ledger_v1=[claim],
        mezan_tiktok_entities_v2=[{"ad_account_id": "a", "entity_type": kind,
            "complete": True, "observed_at": NOW.isoformat(), "entities": entities}, *extra_catalogues],
        mezan_tiktok_entity_daily_v2=[{"ad_account_id": "a", "entity_type": kind,
            "date": "2026-12-26", "complete": True, "observed_at": NOW.isoformat(),
            "rows": [{"entity_id": {"campaign": "c", "group": "g", "ad": "ad"}[level],
                      "spend_native": 30, "clicks": 10}]}, *extra_days])


async def report(db, level, **filters):
    return await campaign_profitability(db, "owner", PERIOD, [order("one")],
        arguments={"level": level, **filters}, scopes=SCOPES)


def known_spend(result):
    return sum(row["platform_attribution"]["known_spend_subtotal_sar"] or 0
               for row in result["items"])


@pytest.mark.asyncio
@pytest.mark.parametrize("level", KINDS)
async def test_unique_native_identity_preserves_profitable_campaign_control(level):
    result = await report(source(level, [entity(level)]), level)
    assert result["complete"] is True
    assert len(result["items"]) == 1
    row = result["items"][0]
    assert row["spend_sar"] == 30 and row["profit_after_advertising_sar"] == 70
    assert row["eligible_to_scale"] is True
    assert row["salla"]["confirmed_orders"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("level", KINDS)
@pytest.mark.parametrize("conflicting", [False, True])
async def test_duplicate_catalogue_identity_cannot_pick_a_profitable_parent(level, conflicting):
    first = entity(level)
    second = entity(level, campaign="other" if conflicting else "c")
    result = await report(source(level, [first, second],
        claim_campaign="other" if conflicting else "c"), level)
    assert result["complete"] is False
    assert all(row["spend_sar"] is None and row["eligible_to_scale"] is False
               for row in result["items"])
    assert any("entity_catalogue_identity_ambiguous" in row["gaps"] for row in result["items"])
    # One native reporting row is still a known amount once; it cannot be
    # distributed to both competing parent campaigns.
    assert known_spend(result) == 30
    assert sum(row["salla"]["confirmed_orders"] for row in result["items"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("level", KINDS)
async def test_missing_catalogue_cannot_certify_native_parent_identity(level):
    result = await report(source(level, []), level)
    assert result["complete"] is False
    assert not any(row["eligible_to_scale"] for row in result["items"])
    assert any("entity_parent_identity_unproven" in row["gaps"] for row in result["items"])
    assert known_spend(result) == 30


@pytest.mark.asyncio
async def test_campaign_native_entity_id_is_valid_when_optional_parent_copy_is_absent():
    value = entity("campaign")
    value.pop("campaign_id")
    result = await report(source("campaign", [value]), "campaign")
    assert result["complete"] is True
    assert result["items"][0]["campaign_id"] == "c"
    assert result["items"][0]["profit_after_advertising_sar"] == 70


@pytest.mark.asyncio
@pytest.mark.parametrize("level,field", [("group", "campaign_id"), ("ad", "campaign_id"), ("ad", "adgroup_id")])
async def test_missing_required_native_parent_stays_unknown(level, field):
    value = entity(level)
    value.pop(field)
    result = await report(source(level, [value]), level)
    assert result["complete"] is False
    assert all(not row["eligible_to_scale"] for row in result["items"])
    assert any("entity_parent_identity_unproven" in row["gaps"] for row in result["items"])
    assert known_spend(result) == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("level", KINDS)
async def test_foreign_owner_and_account_cannot_contaminate_catalogue_identity(level):
    foreign = {"user_id": "another-owner", "ad_account_id": "a", "entity_type": KINDS[level],
               "complete": True, "entities": [entity(level, campaign="wrong")]}
    other_account = {**foreign, "user_id": "owner", "ad_account_id": "another-account"}
    result = await report(source(level, [entity(level)], extra_catalogues=[foreign, other_account]), level)
    assert result["complete"] is True
    assert result["items"][0]["spend_sar"] == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("level", KINDS)
async def test_selected_campaign_does_not_return_another_campaign_performance(level):
    db = source(level, [entity(level), entity(level, campaign="other", entity_id="other-entity")])
    db.rows["mezan_tiktok_entity_daily_v2"][0]["rows"].append(
        {"entity_id": "other-entity", "spend_native": 900, "clicks": 1})
    result = await report(db, level, campaign_id="c")
    assert len(result["items"]) == 1
    assert result["items"][0]["campaign_id"] == "c"
    assert known_spend(result) == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("level,filter_name", [("group", "group_id"), ("ad", "ad_id")])
async def test_selected_native_entity_does_not_return_another_entity(level, filter_name):
    db = source(level, [entity(level), entity(level, entity_id="other-entity")])
    db.rows["mezan_tiktok_entity_daily_v2"][0]["rows"].append(
        {"entity_id": "other-entity", "spend_native": 900, "clicks": 1})
    result = await report(db, level, **{filter_name: "g" if level == "group" else "ad"})
    assert len(result["items"]) == 1
    assert known_spend(result) == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("level", KINDS)
async def test_conflicting_parent_does_not_leak_into_selected_campaign(level):
    result = await report(source(level, [entity(level), entity(level, campaign="other")]),
                          level, campaign_id="c")
    assert all(row["campaign_id"] == "c" for row in result["items"])
    assert result["complete"] is False
    assert not any(row["eligible_to_scale"] for row in result["items"])


@pytest.mark.asyncio
@pytest.mark.parametrize("level", KINDS)
async def test_missing_reporting_identity_cannot_certify_attributed_order(level):
    db = source(level, [entity(level)])
    db.rows["mezan_tiktok_entity_daily_v2"][0]["rows"][0].pop("entity_id")
    result = await report(db, level)
    assert result["complete"] is False
    assert known_spend(result) == 0
    assert not any(row["eligible_to_scale"] for row in result["items"])


@pytest.mark.asyncio
async def test_single_campaign_catalogue_cannot_reparent_a_native_campaign_amount():
    result = await report(source("campaign", [entity("campaign", campaign="other")]), "campaign")
    assert all(row["campaign_id"] == "c" for row in result["items"])
    assert result["complete"] is False
    assert known_spend(result) == 30
    assert "entity_parent_identity_unproven" in result["items"][0]["gaps"]
    assert result["items"][0]["spend_sar"] is None


@pytest.mark.asyncio
async def test_duplicate_ad_with_conflicting_adgroup_cannot_pick_either_group():
    result = await report(source("ad", [entity("ad"), entity("ad", group="other-group")]), "ad")
    assert result["complete"] is False
    assert not any(row["eligible_to_scale"] for row in result["items"])
    assert known_spend(result) == 30
    unresolved = [row for row in result["items"]
                  if "entity_catalogue_identity_ambiguous" in row["gaps"]]
    assert len(unresolved) == 1
    assert unresolved[0]["group_id"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("level", KINDS)
async def test_missing_platform_scope_does_not_read_tiktok_catalogue_or_performance(level):
    db = source(level, [entity(level)])
    result = await campaign_profitability(db, "owner", PERIOD, [order("one")],
        arguments={"level": level}, scopes=frozenset({"mezan:snapchat_ads:read"}))
    assert result["complete"] is False
    assert result["items"] == []
    assert not any(name in {"mezan_tiktok_entities_v2", "mezan_tiktok_entity_daily_v2"}
                   for name, *_ in db.reads)
