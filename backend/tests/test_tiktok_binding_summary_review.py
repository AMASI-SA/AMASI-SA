"""Source-summary funding evidence never certifies a truncated or conflicting group."""
from copy import deepcopy

from fastapi import HTTPException
from mongomock_motor import AsyncMongoMockClient
import pytest

import dashboard_v2_routes as dashboard
from operational_ad_funding import party_id
from operational_balance_store import STATES, initial


OWNER = "synthetic-tiktok-owner"
DAY = "2026-11-27"


def account(identity):
    return {
        "user_id": OWNER, "provider": "tiktok_ads",
        "ad_account_id": identity, "external_account_id": identity,
        "mezan_integration_account_id": "integration-" + identity,
        "display_name": identity, "currency": "SAR", "timezone": "Asia/Riyadh",
        "connection_status": "connected", "connection_provenance": "api_connection",
        "mezan_selected": False,
    }


def binding(identity, **changes):
    return {
        "user_id": OWNER, "platform": "tiktok", "platform_account_id": identity,
        "integration_account_id": "integration-" + identity,
        "confirmed_by": OWNER, "confirmed_at": "2026-11-01T00:00:00+03:00",
        "funding_mode": "prepaid", "status": "active", **changes,
    }


def setting(identity, **changes):
    return {
        "mode": "wallet_first", "platform": "tiktok", "platform_account_id": identity,
        "integration_account_id": "integration-" + identity,
        "currency": "SAR", "timezone": "Asia/Riyadh",
        "confirmed_by": OWNER, "confirmed_at": "2026-11-01T00:00:00+03:00", **changes,
    }


def state_with(*settings):
    state = initial(OWNER)
    state["ad_funding"] = {
        party_id(OWNER, value["integration_account_id"]): value for value in settings
    }
    # The reporting endpoint deliberately shows all owner-connected advertisers.
    # Saved catalog selection is separate and does not create financial membership.
    state["ad_catalog_selection"] = {
        "version": 1, "account_ids": [],
        "known_tiktok_account_ids": ["integration-A", "integration-B"],
    }
    return state


async def fixture(monkeypatch, *, accounts, native, state=None, facts=(), real_source_costs=False):
    db = AsyncMongoMockClient()["tiktok_binding_summary_review"]
    if accounts:
        await db.mezan_integration_accounts_v2.insert_many(deepcopy(accounts))
    if native:
        await db.mz2_ad_account_bindings_v2.insert_many(deepcopy(native))
    if facts:
        await db[dashboard.TIKTOK_FACTS].insert_many(deepcopy(facts))
    await db[STATES].insert_one(deepcopy(state or initial(OWNER)))

    async def provider_rows(*args, **kwargs):
        return []

    async def costed_rows(db, owner, rows):
        assert owner == OWNER
        return {"platform_rows": rows, "coverage": {"complete": True},
                "configuration_read_complete": True}

    async def principal():
        return {"id": OWNER, "role": "owner"}

    def require_owner(user):
        assert user == {"id": OWNER, "role": "owner"}

    if not real_source_costs:
        monkeypatch.setattr(dashboard, "_provider_rows", provider_rows)
        monkeypatch.setattr(dashboard, "apply_mezan_v2_ad_account_costs", costed_rows)
    router = dashboard.make_dashboard_v2_router(db, principal, None, require_owner)
    endpoint = next(route.endpoint for route in router.routes
                    if route.path == "/dashboard-v2/tiktok-accounts-reporting-summary")

    async def run():
        return await endpoint(from_date=DAY, to_date=DAY, user=await principal())

    return db, run


async def saved_rows(db):
    return {name: await db[name].find({}).to_list(length=None)
            for name in sorted(await db.list_collection_names())}


@pytest.mark.asyncio
async def test_mixed_conflict_keeps_surviving_binding_but_requires_group_review(monkeypatch):
    state = state_with(setting("A"))
    original = deepcopy(state)
    db, run = await fixture(monkeypatch, accounts=[account("A"), account("B")],
                            native=[binding("A"), binding("B")], state=state)
    before = await saved_rows(db)
    result = await run()
    assert result["financial_binding_conflicts"] == 1
    assert result["financial_group"]["binding_state"] == "review_required"
    assert {item["account_id"]: item["binding_state"] for item in result["items"]} == {
        "A": "ambiguous", "B": "approved",
    }
    assert result["accounts"] == 2
    assert result["scope"] == "owner_connected_tiktok_advertisers"
    assert result["source_only"] is True
    assert result["posted_to_operational_balances"] is False
    assert state == original
    assert await saved_rows(db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("unrelated", [
    setting("outside", platform="google", mode="invalid-unrelated-mode"),
    setting("disconnected"),
])
async def test_unrelated_platform_or_disconnected_advertiser_cannot_taint_this_summary(monkeypatch, unrelated):
    db, run = await fixture(monkeypatch, accounts=[account("B")],
        native=[binding("B"), binding(unrelated["platform_account_id"], platform=unrelated["platform"])],
        state=state_with(unrelated))
    before = await saved_rows(db)
    result = await run()
    assert result["financial_binding_conflicts"] == 0
    assert result["financial_group"]["binding_state"] == "existing_binding"
    assert [(row["account_id"], row["binding_state"]) for row in result["items"]] == [("B", "approved")]
    assert await saved_rows(db) == before


@pytest.mark.asyncio
async def test_reconnect_conflicts_mark_advertiser_even_when_no_binding_survives(monkeypatch):
    current = setting("A")
    older = setting("A", integration_account_id="old-integration-A")
    db, run = await fixture(monkeypatch, accounts=[account("A")], native=[],
                            state=state_with(current, older))
    before = await saved_rows(db)
    result = await run()
    assert result["financial_binding_conflicts"] == 2
    assert result["financial_group"]["binding_state"] == "review_required"
    assert result["items"][0]["binding_state"] == "ambiguous"
    assert await saved_rows(db) == before


@pytest.mark.asyncio
async def test_competing_native_reconnect_bindings_do_not_approve_one_surviving_identity(monkeypatch):
    _, run = await fixture(monkeypatch, accounts=[account("A")], native=[
        binding("A"), binding("A", integration_account_id="old-integration-A"),
    ])
    result = await run()
    assert result["financial_group"]["binding_state"] == "review_required"
    assert result["items"][0]["binding_state"] == "ambiguous"


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [300, 301])
async def test_binding_limit_reads_an_overflow_sentinel_before_claiming_authority(monkeypatch, count):
    native = [binding("A", status="inactive") for _ in range(299)] + [binding("A")]
    if count == 301:
        native.append(binding("A", funding_mode="postpaid"))
    # Foreign-owner records must not trigger this owner's overflow sentinel.
    native.append(binding("A", user_id="other-owner"))
    db, run = await fixture(monkeypatch, accounts=[account("A")], native=native)
    before = await saved_rows(db)
    if count == 301:
        with pytest.raises(HTTPException) as failure:
            await run()
        assert failure.value.status_code == 409
        assert failure.value.detail == "tiktok_reporting_binding_limit_exceeded"
    else:
        result = await run()
        assert result["financial_group"]["binding_state"] == "existing_binding"
        assert result["items"][0]["binding_state"] == "approved"
    assert await saved_rows(db) == before


@pytest.mark.asyncio
async def test_clean_wallet_binding_keeps_original_identity_without_adding_accounting_membership(monkeypatch):
    state = state_with(setting("A"))
    db, run = await fixture(monkeypatch, accounts=[account("A"), account("B")], native=[], state=state)
    before = await saved_rows(db)
    result = await run()
    assert result["financial_binding_conflicts"] == 0
    assert result["financial_group"]["binding_state"] == "existing_binding"
    assert {item["account_id"]: item["binding_state"] for item in result["items"]} == {
        "A": "approved", "B": "setup_required",
    }
    assert result["posted_to_operational_balances"] is False
    assert await saved_rows(db) == before


def native_spend(amount=10.0):
    from integrations_control_center.ad_daily_close_proof import close_proof

    return {
        "user_id": OWNER, "provider": "tiktok_ads", "ad_account_id": "A", "date": DAY,
        "currency_native": "USD", "spend_native": amount, "spend_sar": amount * 3.75,
        "account_timezone": "Asia/Riyadh", "observed_at": DAY + "T12:00:00+03:00",
        "source_mode": "tiktok_marketing_reporting_v2",
        "source_close_proof": close_proof(
            account_id="A", business_date=DAY, timezone="Asia/Riyadh", currency="USD",
            spend=amount, provider_row_count=1, complete_response=True,
            explicit_spend_present=True, identity_proven=True,
            source_mode="tiktok_marketing_reporting_v2", observed_at=DAY + "T12:00:00+03:00",
        ),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "complete_positive", "confirmed_zero", "bank_fee_unknown", "fx_unresolved",
    "settings_overflow", "accounts_overflow",
])
async def test_source_summary_preserves_real_cost_coverage_including_overflow(monkeypatch, case):
    from ads_manager.account_cost_settings import COLLECTION as COST_SETTINGS
    from dashboard_v2_ad_costs import apply_mezan_v2_ad_account_costs

    row = native_spend(0.0 if case == "confirmed_zero" else 10.0)
    db, run = await fixture(
        monkeypatch, accounts=[{**account("A"), "currency": "USD"}], native=[binding("A")],
        facts=[row], real_source_costs=True,
    )
    cost_setting = {
        "user_id": OWNER, "provider": "tiktok_ads", "external_account_id": "A",
        "mezan_integration_account_id": "integration-A", "native_currency": "USD",
        "exchange_rate_to_sar": 4.0, "bank_commission_pct": 0, "apply_bank_commission": False,
    }
    if case == "bank_fee_unknown":
        cost_setting.update(apply_bank_commission=True, bank_commission_pct=None)
    elif case == "fx_unresolved":
        cost_setting["native_currency"] = "SAR"
    elif case == "settings_overflow":
        # The actual target FX configuration is beyond the bounded read. The
        # returned fallback numeric row cannot be certified as its true amount.
        await db[COST_SETTINGS].insert_many([
            {"user_id": OWNER, "provider": "meta_ads", "external_account_id": str(index)}
            for index in range(501)
        ])
    elif case == "accounts_overflow":
        await db.mezan_integration_accounts_v2.insert_many([
            {**account(str(index)), "provider": "meta_ads"} for index in range(500)
        ])
    await db[COST_SETTINGS].insert_one(cost_setting)
    before = await saved_rows(db)
    costed = await apply_mezan_v2_ad_account_costs(
        db, OWNER, {"snapchat": [], "meta": [], "tiktok": [deepcopy(row)]},
    )
    result = await run()
    incomplete = case in {"fx_unresolved", "settings_overflow", "accounts_overflow"}
    assert costed["coverage"]["complete"] is not incomplete
    if incomplete:
        assert result["coverage_complete"] is False
        assert result["total_source_spend_sar"] is None
        assert result["known_subtotal_sar"] is None
        assert result["verified_account_days"] == 0
        assert result["items"][0]["source_spend_sar"] is None
        assert result["items"][0]["data_state"] == "incomplete"
        if case.endswith("overflow"):
            assert costed["coverage"]["unresolved_rows"] == 0
            assert costed["platform_rows"]["tiktok"][0]["effective_spend_sar"] > 0
    else:
        expected = 0.0 if case == "confirmed_zero" else 40.0
        assert result["coverage_complete"] is True
        assert result["total_source_spend_sar"] == expected
        assert result["known_subtotal_sar"] == expected
        assert result["verified_account_days"] == 1
        assert result["items"][0]["source_spend_sar"] == expected
        if case == "bank_fee_unknown":
            assert costed["coverage"]["bank_commission_complete"] is False
    assert result["cost_settings_coverage"] == {
        **costed["coverage"], "configuration_read_complete": costed["configuration_read_complete"],
    }
    assert result["financial_group"]["binding_state"] == "existing_binding"
    assert result["source_only"] is True
    assert result["posted_to_operational_balances"] is False
    assert result["accounts"] == 1
    assert await saved_rows(db) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", [10.0, 0.0])
@pytest.mark.parametrize("truncated", [False, True])
async def test_local_cost_failure_keeps_other_verified_account_unless_configuration_read_is_truncated(
    monkeypatch, amount, truncated,
):
    from ads_manager.account_cost_settings import COLLECTION as COST_SETTINGS
    from dashboard_v2_ad_costs import apply_mezan_v2_ad_account_costs
    from integrations_control_center.ad_daily_close_proof import close_proof

    first = native_spend(amount)
    second = {**native_spend(5.0), "ad_account_id": "B"}
    second["source_close_proof"] = close_proof(
        account_id="B", business_date=DAY, timezone="Asia/Riyadh", currency="USD",
        spend=5.0, provider_row_count=1, complete_response=True,
        explicit_spend_present=True, identity_proven=True,
        source_mode=second["source_mode"], observed_at=second["observed_at"],
    )
    db, run = await fixture(
        monkeypatch, accounts=[{**account(name), "currency": "USD"} for name in ("A", "B")],
        native=[binding("A")], facts=[first, second], real_source_costs=True,
    )
    await db[COST_SETTINGS].insert_many([
        {"user_id": OWNER, "provider": "tiktok_ads", "external_account_id": name,
         "mezan_integration_account_id": "integration-" + name,
         "native_currency": "USD" if name == "A" else "SAR",
         "exchange_rate_to_sar": 4.0 if name == "A" else 1.0,
         "apply_bank_commission": False, "bank_commission_pct": 0}
        for name in ("A", "B")
    ])
    if truncated:
        await db[COST_SETTINGS].insert_many([
            {"user_id": OWNER, "provider": "meta_ads", "external_account_id": str(index)}
            for index in range(499)
        ])
    before = await saved_rows(db)
    costed = await apply_mezan_v2_ad_account_costs(
        db, OWNER, {"snapchat": [], "meta": [], "tiktok": [deepcopy(first), deepcopy(second)]},
    )
    assert costed["coverage"]["complete"] is False
    assert costed["coverage"]["unresolved_rows"] == 1
    result = await run()
    items = {item["account_id"]: item for item in result["items"]}
    assert result["coverage_complete"] is False
    assert result["total_source_spend_sar"] is None
    assert items["B"]["source_spend_sar"] is None
    assert items["B"]["covered_days"] == 0
    if truncated:
        assert items["A"]["source_spend_sar"] is None
        assert result["known_subtotal_sar"] is None
        assert result["verified_account_days"] == 0
    else:
        assert items["A"]["source_spend_sar"] == amount * 4.0
        assert items["A"]["covered_days"] == 1
        assert items["A"]["data_state"] == "complete"
        assert result["known_subtotal_sar"] == amount * 4.0
        assert result["verified_account_days"] == 1
    assert costed["configuration_read_complete"] is not truncated
    assert result["cost_settings_coverage"]["configuration_read_complete"] is not truncated
    assert result["posted_to_operational_balances"] is False
    assert await saved_rows(db) == before


@pytest.mark.asyncio
async def test_configuration_read_metadata_stays_out_of_existing_dashboard_contract(monkeypatch):
    from ads_manager.account_cost_settings import COLLECTION as COST_SETTINGS
    from dashboard_v2_ad_costs import apply_mezan_v2_ad_account_costs

    row = native_spend()
    db, _ = await fixture(
        monkeypatch, accounts=[{**account("A"), "currency": "USD"}], native=[],
        facts=[row], real_source_costs=True,
    )
    await db[COST_SETTINGS].insert_one({
        "user_id": OWNER, "provider": "tiktok_ads", "external_account_id": "A",
        "native_currency": "USD", "exchange_rate_to_sar": 4.0,
        "apply_bank_commission": False, "bank_commission_pct": 0,
    })

    async def complete_snapchat(*args, **kwargs):
        return {
            "total_sar": 0.0, "known_total_sar": 0.0, "rows": [],
            "daily_sar": {DAY: 0.0}, "hourly_sar": {},
            "quality": {"amount_available": True, "amount_complete": True, "provisional": False},
            "bank_commissions": {"accounts": [], "total_fee_sar": 0.0,
                                 "coverage": {"complete": True}},
        }

    monkeypatch.setattr(dashboard, "load_unified_marketing_dashboard_spend", complete_snapchat)
    costed = await apply_mezan_v2_ad_account_costs(
        db, OWNER, {"snapchat": [], "meta": [], "tiktok": [deepcopy(row)]},
    )
    assert costed["configuration_read_complete"] is True
    assert "configuration_read_complete" not in costed["coverage"]
    result = await dashboard.build_mezan_v2_ads(db, OWNER, from_date=DAY, to_date=DAY)
    assert result["total"] == 40.0
    assert result["bank_commissions"]["total_fee_sar"] == 0.0
    assert "configuration_read_complete" not in result["bank_commissions"]
    assert "configuration_read_complete" not in result["spend_quality"]["meta_tiktok_cost_coverage"]
    assert result["spend_quality"]["meta_tiktok_cost_coverage"] == costed["coverage"]
