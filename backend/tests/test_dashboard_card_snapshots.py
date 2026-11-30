"""Independent dashboard cards preserve financial authority and owner scope."""
import asyncio
from collections import Counter
from copy import deepcopy
from datetime import date
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException, Request
from mongomock_motor import AsyncMongoMockClient

import dashboard_v2_routes as dashboard
from dashboard_v2_ad_costs import apply_cost_settings_to_fact_rows
from auth import DEFAULT_PAYMENT_METHODS, PAYMENT_FEE_DEFAULTS_VERSION
from product_cost_revision import bump_product_cost_revision
from product_v2_details_routes import COST_PROFILES
from product_v2_routes import PRODUCTS
from tests.test_dashboard_bundle_cost_authority import (
    OWNER as BUNDLE_OWNER,
    ReadOnlyDB,
    db as bundle_db,
    freeze,
    sale,
    sale_line,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["تم التنفيذ", "ملغي", "مسترجع"])
async def test_light_costs_match_full_frozen_missing_and_status_authority(bundle_db, monkeypatch, status):
    order = sale("frozen", sale_line("bundle-line", 4), order_status=status)
    await freeze(bundle_db, order)
    # A current catalog edit must never reprice this frozen bundle.
    await bundle_db[COST_PROFILES].update_one(
        {"user_id": BUNDLE_OWNER, "salla_product_id": "shawl"}, {"$set": {"base_cost": 999}},
    )
    orders = [
        order,
        sale("missing", {"product_id": "unknown", "quantity": 1, "total": 75}),
        sale("no-products"),
        sale("unverified-fx", sale_line("ordinary", product="plain"), currency="USD"),
    ]
    full = await dashboard.build_mezan_v2_product_cost_cooperative(bundle_db, BUNDLE_OWNER, orders)

    async def no_traffic(*args, **kwargs):
        raise AssertionError("light financial computation must not read product traffic")

    monkeypatch.setattr(dashboard, "load_product_traffic_sources", no_traffic)
    light = await dashboard.build_mezan_v2_product_cost_cooperative(
        bundle_db, BUNDLE_OWNER, orders, include_product_rows=False,
    )
    assert light == {key: value for key, value in full.items() if key not in {"product_rows", "product_profit_summary"}}
    assert light["missing_all_cost_products_count"] > 0
    assert light["no_products_orders_count"] == 1
    assert "historical_cost_authority" in light["source_contract"]


def sample_order(owner, number, day, amount, *, payment="mada", shipping="carrier-a", status="تم التنفيذ"):
    return {
        "user_id": owner, "order_number": number, "order_date": day,
        "currency": "SAR", "total_amount": amount, "order_status": status,
        "payment_method": payment, "shipping_company": shipping,
        "products": [{"product_id": "p", "quantity": 1, "total": amount}],
    }


@pytest_asyncio.fixture
async def card_app(monkeypatch):
    db = AsyncMongoMockClient().dashboard_cards_synthetic
    for owner, cost in (("a", 10), ("b", 25)):
        await db.settings.insert_one({
            "user_id": owner, "payment_methods": deepcopy(DEFAULT_PAYMENT_METHODS),
            "payment_fee_defaults_version": PAYMENT_FEE_DEFAULTS_VERSION,
        })
        await db[PRODUCTS].insert_one({"user_id": owner, "salla_product_id": "p", "name": "Synthetic product"})
        await db[COST_PROFILES].insert_one({"user_id": owner, "salla_product_id": "p", "base_cost": cost})
    await db.unified_orders.insert_many([
        sample_order("a", "selected", "2026-11-11", 100),
        sample_order("a", "month", "2026-11-03", 200),
        sample_order("a", "old", "2026-10-03", 999),
        sample_order("a", "other-payment", "2026-11-11", 700, payment="cash"),
        sample_order("a", "other-shipping", "2026-11-11", 800, shipping="carrier-b"),
        sample_order("b", "foreign", "2026-11-11", 1000),
    ])
    calls = Counter()
    reads, costs = [], []
    original_filtered = dashboard._filtered_orders
    original_cost = dashboard.build_mezan_v2_product_cost_cooperative
    state = {"today": date(2026, 11, 11), "ads_spend": 4}

    async def filtered(*args, **kwargs):
        context = kwargs.get("fee_context")
        if context is not None:
            state.setdefault("fee_contexts", []).append(("collector", context))
        # Runtime-only read tasks are deliberately not serializable snapshots.
        recorded = {**kwargs, **({"fee_context": {key: value for key, value in context.items()
                    if key != "_request_fee_reads"}} if context is not None else {})}
        reads.append((args[1], deepcopy(recorded)))
        return await original_filtered(*args, **kwargs)

    async def cost(*args, **kwargs):
        costs.append((args[1], [row["order_number"] for row in args[2]], kwargs.get("include_product_rows", True)))
        return await original_cost(*args, **kwargs)

    async def ads(*args, **kwargs):
        calls["ads"] += 1
        spend = state["ads_spend"]
        # Exercise the fee producer consumed by the card. A bare zero has no
        # coverage evidence and must not authorize a final financial value.
        bank = apply_cost_settings_to_fact_rows(
            {"snapchat": [{"ad_account_id": "snap-test", "date": "2026-11-11",
                           "currency_native": "SAR", "spend_native": spend}]},
            [],
            [{"provider": "snapchat_ads", "external_account_id": "snap-test",
              "native_currency": "SAR", "exchange_rate_to_sar": 1,
              **state.get("commission_policy", {"apply_bank_commission": False})}],
        )
        return {
            "total": spend,
            "breakdown": {"snapchat": spend, "meta": 0, "tiktok": 0, "google_transitional": 0},
            "spend_quality": {"amount_available": True, "amount_complete": True},
            "bank_commissions": {key: value for key, value in bank.items() if key != "platform_rows"},
            "source_contract": {},
            "providers": {
                provider: {"spend": spend if provider == "snapchat" else 0, "orders": 2,
                           "revenue": 0, "roas": 0}
                for provider in ("snapchat", "meta", "tiktok", "google")
            },
        }

    async def recurring(*args, **kwargs):
        calls["recurring"] += 1
        return {"total": 0, "rentals_total": 0, "utilities_total": 0, "renewals_total": 0, "by_type": {}}

    async def legacy(**kwargs):
        calls["legacy"] += 1
        assert kwargs["allow_self_heal"] is False
        if kwargs.get("fee_context") is not None:
            state.setdefault("fee_contexts", []).append(("legacy", kwargs["fee_context"]))
        return {
            "totals": {"total_orders": 1, "total_sales": 100, "total_product_cost": 0,
                       "total_ads_cost": 0, "operating_expenses_total": 0, "operating_salaries_total": 0,
                       "total_payment_fees": 0, "net_profit": 100, "net_sales": 100},
            "payment_breakdown": [], "net_sales_config": {}, "recent_analyses": ["must_be_hidden"],
            **({"payment_fee_authority": state["fee_authority"]} if state.get("fee_authority") else {}),
        }

    async def no_provider(*args, **kwargs):
        raise AssertionError("dashboard card GET must not call a provider")

    async def user(request: Request):
        return {"id": request.headers.get("x-owner", "a"), "role": request.headers.get("x-role", "owner")}

    def require_owner(current):
        if current["role"] != "owner":
            raise HTTPException(status_code=403, detail="owner_only")

    monkeypatch.setattr(dashboard, "_today_riyadh", lambda: state["today"])
    monkeypatch.setattr(dashboard, "_filtered_orders", filtered)
    monkeypatch.setattr(dashboard, "build_mezan_v2_product_cost_cooperative", cost)
    monkeypatch.setattr(dashboard, "build_mezan_v2_ads", ads)
    monkeypatch.setattr(dashboard, "compute_recurring_obligations_for_range", recurring)
    monkeypatch.setattr(dashboard, "call_salla", no_provider)
    app = FastAPI()
    app.include_router(dashboard.make_dashboard_v2_router(ReadOnlyDB(db), user, legacy, require_owner))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield SimpleNamespace(db=db, app=app, client=client, calls=calls, reads=reads, costs=costs, state=state)


PARAMS = {
    "from_date": "2026-11-11", "to_date": "2026-11-11", "payment_methods": "mada",
    "shipping_companies": "carrier-a", "report_statuses": "default",
}


@pytest.mark.asyncio
async def test_top_products_reads_only_selected_costs_and_authorizes_saved_hits(card_app):
    env = card_app
    path = "/dashboard-v2/cards/top-products"
    response = await env.client.get(path, params=PARAMS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"product_cost_v2", "financial_cohort", "snapshot"}
    assert body["snapshot"]["refresh_interval_seconds"] == 1800
    assert body["product_cost_v2"]["total"] == 10
    assert body["product_cost_v2"]["product_rows"][0]["total_sales"] == 100
    assert env.costs == [("a", ["selected"], True)]
    assert len(env.reads) == 1
    assert env.calls == {}
    assert (await env.client.get(path, params=PARAMS)).json() == body
    assert len(env.costs) == 1
    denied = await env.client.get(path, params=PARAMS, headers={"x-role": "staff"})
    assert denied.status_code == 403
    foreign = await env.client.get(path, params=PARAMS, headers={"x-owner": "b"})
    assert foreign.json()["product_cost_v2"]["total"] == 25
    assert foreign.json()["product_cost_v2"]["product_rows"][0]["total_sales"] == 1000
    await env.client.get(path, params={**PARAMS, "refresh": True})
    assert env.costs[-1] == ("a", ["selected"], True)
    assert len(env.costs) == 3


@pytest.mark.asyncio
async def test_period_summary_uses_month_cohort_and_light_selected_cost_without_full_dashboard(card_app):
    env = card_app
    response = await env.client.get("/dashboard-v2/cards/period-summary", params=PARAMS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["snapshot"]["refresh_interval_seconds"] == 18000
    assert body["month_kpis"]["total_orders"] == 2
    assert body["month_kpis"]["total_sales"] == 300
    assert body["month_kpis"]["from_date"] == "2026-11-01"
    assert body["month_kpis"]["to_date"] == "2026-11-11"
    assert body["product_cost_v2"]["total"] == 10
    assert "product_rows" not in body["product_cost_v2"]
    snap = body["ads_v2"]["executive_breakdown"]["providers"]["snapchat"]
    assert snap["platform_reported_orders"] == 2
    assert snap["platform_cost_per_order_sar"] == 2
    assert env.costs == [("a", ["selected"], False)]
    assert env.calls == {"ads": 1}
    assert len(env.reads) == 2
    for owner, scope in env.reads:
        assert owner == "a"
        assert scope["payment_methods"] == "mada"
        assert scope["shipping_companies"] == "carrier-a"
        assert scope["report_statuses"] == "default"


@pytest.mark.asyncio
async def test_top_products_matches_original_rows_with_raw_salla_attribution(card_app):
    env = card_app
    await env.db.unified_orders.update_one({"user_id": "a", "order_number": "selected"}, {"$set": {
        "raw_by_source": {"salla_direct": {"utm_source": "snapchat", "utm_campaign": "synthetic-campaign"}},
    }})
    full = await env.client.get("/dashboard-v2", params=PARAMS)
    card = await env.client.get("/dashboard-v2/cards/top-products", params=PARAMS)
    assert full.status_code == card.status_code == 200
    assert card.json()["product_cost_v2"] == full.json()["product_cost_v2"]
    row = card.json()["product_cost_v2"]["product_rows"][0]
    assert row["traffic_sources"][0]["platform"] == "snapchat"
    assert row["traffic_sources"][0]["units_sold"] == 1


@pytest.mark.asyncio
async def test_unknown_order_fx_stays_unknown_in_all_card_financial_results(card_app):
    env = card_app
    await env.db.unified_orders.update_one({"user_id": "a", "order_number": "selected"}, {"$set": {"currency": "USD"}})
    full = (await env.client.get("/dashboard-v2", params=PARAMS)).json()
    executive = (await env.client.get("/dashboard-v2/cards/executive", params=PARAMS)).json()
    top = (await env.client.get("/dashboard-v2/cards/top-products", params=PARAMS)).json()
    summary = (await env.client.get("/dashboard-v2/cards/period-summary", params=PARAMS)).json()
    assert executive["totals"] == full["totals"]
    assert executive["totals"]["net_profit"] is None
    assert executive["totals"]["total_sales"] is None
    assert top["product_cost_v2"]["product_rows"][0]["total_sales"] is None
    assert top["product_cost_v2"]["product_rows"][0]["net_profit"] is None
    assert summary["month_kpis"]["total_sales"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("scope,expected_sales", [
    ({"from_date": "2026-11-03", "to_date": "2026-11-03"}, 200),
    ({"report_statuses": "reviewed"}, None),
])
async def test_date_and_explicit_status_have_distinct_actual_card_cohorts(card_app, scope, expected_sales):
    env = card_app
    await env.client.get("/dashboard-v2/cards/top-products", params=PARAMS)
    response = await env.client.get("/dashboard-v2/cards/top-products", params={**PARAMS, **scope})
    assert response.status_code == 200, response.text
    rows = response.json()["product_cost_v2"]["product_rows"]
    if expected_sales is None:
        assert rows == []
    else:
        assert rows[0]["total_sales"] == expected_sales
    assert len(env.costs) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("policy,fee,profit", [
    ({"apply_bank_commission": True, "bank_commission_pct": 5}, 0.20, 85.80),
    ({"apply_bank_commission": True}, None, None),
])
async def test_card_charges_verified_bank_fee_once_and_withholds_unpriced_fee(card_app, policy, fee, profit):
    card_app.state["commission_policy"] = policy
    for path in ("/dashboard-v2/cards/executive", "/dashboard-v2"):
        response = await card_app.client.get(path, params=PARAMS)
        assert response.status_code == 200
        totals = response.json()["totals"]
        assert totals["total_payment_fees"] == fee
        assert totals["net_profit"] == profit


@pytest.mark.asyncio
async def test_executive_matches_full_financials_omits_rich_work_and_cost_edits_invalidate(card_app, monkeypatch):
    env = card_app
    full_response = await env.client.get("/dashboard-v2", params=PARAMS)
    assert full_response.status_code == 200, full_response.text
    full = full_response.json()
    assert "month_kpis" in full and "product_rows" in full["product_cost_v2"]
    assert full["recent_analyses"] == []
    env.reads.clear()

    async def forbidden_traffic(*args, **kwargs):
        raise AssertionError("executive must not perform rich product traffic work")

    monkeypatch.setattr(dashboard, "load_product_traffic_sources", forbidden_traffic)
    path = "/dashboard-v2/cards/executive"
    response = await env.client.get(path, params=PARAMS)
    assert response.status_code == 200, response.text
    light = response.json()
    assert light["totals"] == full["totals"]
    assert light["totals"]["net_profit"] == 86
    assert "month_kpis" not in light
    assert "product_rows" not in light["product_cost_v2"]
    assert "product_profit_summary" not in light["product_cost_v2"]
    assert len(env.reads) == 1
    assert light["snapshot"]["refresh_interval_seconds"] == 60
    previous_calls = env.calls.copy()
    assert (await env.client.get(path, params=PARAMS)).json() == light
    assert env.calls == previous_calls

    await env.db[COST_PROFILES].update_one({"user_id": "a", "salla_product_id": "p"}, {"$set": {"base_cost": 20}})
    await bump_product_cost_revision(env.db, "a")
    edited = (await env.client.get(path, params=PARAMS)).json()
    assert edited["totals"]["total_product_cost"] == 20
    assert edited["totals"]["net_profit"] == 76
    env.state["ads_spend"] = 8
    refreshed = (await env.client.get(path, params={**PARAMS, "refresh": True})).json()
    assert refreshed["totals"]["net_profit"] == 72


@pytest.mark.asyncio
async def test_saved_key_changes_for_scope_policy_settings_and_riyadh_day(card_app):
    env = card_app
    path = "/dashboard-v2/cards/top-products"
    await env.client.get(path, params=PARAMS)
    without_shipping = {**PARAMS, "shipping_companies": ""}
    assert (await env.client.get(path, params=without_shipping)).json()["product_cost_v2"]["total"] == 20
    assert len(env.costs) == 2
    await env.db.order_status_policy.insert_one({"user_id": "a", "status": "تم التنفيذ", "category": "cancelled"})
    assert (await env.client.get(path, params=PARAMS)).json()["product_cost_v2"]["total"] == 0
    assert len(env.costs) == 3
    await env.db.settings.update_one({"user_id": "a"}, {"$set": {"report_included_statuses": ["تم الشحن"]}})
    assert (await env.client.get(path, params=PARAMS)).json()["product_cost_v2"]["product_rows"] == []
    assert len(env.costs) == 4
    env.state["today"] = date(2026, 11, 12)
    await env.client.get(path, params=PARAMS)
    assert len(env.costs) == 5


@pytest.mark.asyncio
async def test_executive_discovers_unconfigured_methods_outside_filters_without_writes(card_app):
    env = card_app
    await env.db.unified_orders.insert_many([
        sample_order("a", "unconfigured-old-method", "2025-01-01", 120, payment="paypal"),
        sample_order("b", "other-tenant-method", "2025-01-01", 250, payment="another_gateway"),
    ])
    before = await env.db.settings.find_one({"user_id": "a"})
    response = await env.client.get("/dashboard-v2/cards/executive", params=PARAMS)
    assert response.status_code == 200, response.text
    setup = response.json()["payment_method_setup"]
    assert setup["complete"] is True
    pending = {row["name"] for row in setup["items"] if row["status"] == "needs_commission"}
    assert "paypal" in pending
    assert "another_gateway" not in pending
    paypal = next(row for row in setup["items"] if row["name"] == "paypal")
    assert all(paypal[field] is None for field in ("commission_percent", "fixed_fee", "vat_percent"))
    assert await env.db.settings.find_one({"user_id": "a"}) == before
    # The owner-wide setup read does not change the selected sales cohort.
    assert response.json()["totals"]["total_orders"] == 1
    assert len(env.reads) == 1


@pytest.mark.asyncio
async def test_fee_content_changes_invalidate_executive_even_without_revision_or_timestamp(card_app):
    env = card_app
    await env.db.unified_orders.insert_one(
        sample_order("a", "method-to-configure", "2025-01-01", 120, payment="paypal"),
    )
    path = "/dashboard-v2/cards/executive"
    first = (await env.client.get(path, params=PARAMS)).json()
    initial_calls = env.calls["legacy"]
    assert (await env.client.get(path, params=PARAMS)).json() == first
    assert env.calls["legacy"] == initial_calls

    # Simulates the pre-existing settings writer, which knows no new revision.
    await env.db.settings.update_one({"user_id": "a"}, {"$push": {"payment_methods": {
        "name": "paypal", "commission_percent": 3.4, "fixed_fee": 1.5, "vat_percent": 15,
    }}})
    configured = (await env.client.get(path, params=PARAMS)).json()["payment_method_setup"]
    assert env.calls["legacy"] == initial_calls + 1
    assert configured["revision"] != first["payment_method_setup"]["revision"]
    paypal = next(row for row in configured["items"] if row["name"] == "paypal")
    assert paypal["status"] == "configured"
    assert paypal["commission_percent"] == 3.4

    methods = (await env.db.settings.find_one({"user_id": "a"}))["payment_methods"]
    methods[-1]["commission_percent"] = 4.1
    await env.db.settings.update_one({"user_id": "a"}, {"$set": {"payment_methods": methods}})
    edited = (await env.client.get(path, params=PARAMS)).json()["payment_method_setup"]
    assert env.calls["legacy"] == initial_calls + 2
    assert edited["revision"] != configured["revision"]


@pytest.mark.asyncio
async def test_dated_tariff_changes_invalidate_executive_setup_without_legacy_edit(card_app):
    from accounting_onboarding_ssot import POLICIES, _key
    from tests.test_payment_method_fee_status import tariff
    env = card_app
    await env.db.unified_orders.insert_many([
        sample_order("a", "emkan-upper", "2025-01-01", 120, payment="EmkanInstallment"),
        sample_order("a", "emkan-lower", "2025-01-01", 120, payment="emkan_installment"),
        sample_order("a", "unselected", "2025-01-01", 120, payment="waiting"),
    ])
    # Duplicate old definitions cannot override a new canonical tariff.
    await env.db.settings.update_one({"user_id": "a"}, {"$push": {"payment_methods": {
        "name": "EmkanInstallment", "commission_percent": 1, "fixed_fee": 0, "vat_percent": 0,
    }}})
    path = "/dashboard-v2/cards/executive"
    first = (await env.client.get(path, params=PARAMS)).json()["payment_method_setup"]
    assert "waiting" not in {row["name"] for row in first["items"]}
    initial_calls = env.calls["legacy"]
    policy = tariff(user_id="a")
    await env.db[POLICIES].insert_one({"user_id": "a", "policies": [policy]})
    current = (await env.client.get(path, params=PARAMS)).json()["payment_method_setup"]
    assert current["revision"] == first["revision"]
    assert current["fee_revision"] != first["fee_revision"]
    assert env.calls["legacy"] == initial_calls + 1
    aliases = [row for row in current["items"] if (row.get("fee_scope") or {}).get("provider") == "emkan"]
    assert len(aliases) == 2 and all(row["status"] == "configured" for row in aliases)

    # Expiry and source mode are also authoritative cache inputs, without refresh.
    await env.db[POLICIES].update_one({"policies": {"$exists": True}},
        {"$set": {"policies.0.effective_to": "2026-11-10"}})
    expired = (await env.client.get(path, params=PARAMS)).json()["payment_method_setup"]
    assert env.calls["legacy"] == initial_calls + 2
    assert all(row["status"] == "needs_commission" for row in expired["items"]
               if (row.get("fee_scope") or {}).get("provider") == "emkan")
    await env.db[POLICIES].insert_one({"_id": _key("a", "fee_source_mode"), "user_id": "a",
                                     "fee_source_mode": "mz2_policies"})
    switched = (await env.client.get(path, params=PARAMS)).json()["payment_method_setup"]
    assert switched["fee_revision"] != expired["fee_revision"]
    assert next(row for row in switched["items"] if row["name"] == "mada")["status"] == "needs_commission"


@pytest.mark.asyncio
@pytest.mark.parametrize("plan_id", ["Installments3Months", None])
async def test_accepted_statement_revision_rebuilds_incomplete_executive_without_refresh(card_app, plan_id):
    from accounting_onboarding_ssot import POLICIES
    from operational_balance_store import STATES
    from tests.test_payment_method_fee_status import tariff

    env = card_app
    await env.db[POLICIES].insert_one({"user_id": "a", "policies": [
        tariff("tabby", user_id="a", **({"plan_id": plan_id} if plan_id else {})),
    ]})
    await env.db[STATES].insert_many([
        {"_id": owner, "owner_id": owner, "status": "active", "revision": 7,
         "started_at": "2026-11-01T00:00:00Z", "provider_statement_reconciliation": {}}
        for owner in ("a", "b")
    ])
    env.state["fee_authority"] = {"complete": False, "incomplete_buckets": ["tabby"],
        "reason_codes": ["provider_payment_plan_required"]}
    path = "/dashboard-v2/cards/executive"
    first = (await env.client.get(path, params=PARAMS)).json()
    initial_calls = env.calls["legacy"]
    assert first["totals"]["payment_fees_complete"] is False
    assert first["totals"]["net_profit"] is None

    # A foreign upload and an unchanged local source cannot discard this cache.
    await env.db[STATES].update_one({"_id": "b"}, {"$inc": {"revision": 1}})
    assert (await env.client.get(path, params=PARAMS)).json() == first
    assert env.calls["legacy"] == initial_calls

    # The statement writer commits acceptance and one aggregate revision in a
    # single CAS. Simulate the resulting fee response at the existing seam.
    env.state["fee_authority"] = {"complete": True, "incomplete_buckets": [], "reason_codes": []}
    await env.db[STATES].update_one({"_id": "a"}, {"$inc": {"revision": 1}})
    current = (await env.client.get(path, params=PARAMS)).json()
    assert env.calls["legacy"] == initial_calls + 1
    assert current["totals"]["payment_fees_complete"] is True
    assert current["totals"]["net_profit"] is not None
    assert current["payment_method_setup"]["fee_revision"] == first["payment_method_setup"]["fee_revision"]
    assert (await env.client.get(path, params=PARAMS)).json() == current
    assert env.calls["legacy"] == initial_calls + 1


@pytest.mark.asyncio
@pytest.mark.parametrize("policy_overrides", [
    None,
    {"provider": "emkan", "plan_id": "plan"},
    {"provider": "tabby", "plan_id": "plan", "status": "inactive"},
    {"provider": "tabby", "plan_id": "plan", "event_type": "refund"},
])
async def test_unaffected_cards_do_not_read_weekly_statement_state(card_app, monkeypatch, policy_overrides):
    from accounting_onboarding_ssot import POLICIES
    import provider_fee_weekly_sources
    from tests.test_payment_method_fee_status import tariff

    env = card_app
    if policy_overrides is not None:
        await env.db[POLICIES].insert_one({"user_id": "a", "policies": [tariff(user_id="a", **policy_overrides)]})

    async def no_weekly_source(*args, **kwargs):
        raise AssertionError("unaffected card must not load statement acceptance state")

    monkeypatch.setattr(provider_fee_weekly_sources, "load_weekly_fee_source_state", no_weekly_source)
    for section in ("executive", "top-products", "period-summary"):
        response = await env.client.get("/dashboard-v2/cards/" + section, params=PARAMS)
        assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_weekly_source_failure_preserves_tariffs_and_recovery_rebuilds_snapshot(card_app, monkeypatch):
    from accounting_onboarding_ssot import POLICIES
    import provider_fee_weekly_sources
    from tests.test_payment_method_fee_status import tariff

    env = card_app
    await env.db[POLICIES].insert_one({"user_id": "a", "policies": [
        tariff("tabby", user_id="a", plan_id="Installments3Months"),
    ]})
    env.state["fee_authority"] = {"complete": True, "incomplete_buckets": [], "reason_codes": []}
    original = provider_fee_weekly_sources.load_weekly_fee_source_state

    async def unavailable(*args, **kwargs):
        raise ValueError("weekly_statement_source_unavailable")

    monkeypatch.setattr(provider_fee_weekly_sources, "load_weekly_fee_source_state", unavailable)
    path = "/dashboard-v2/cards/executive"
    response = await env.client.get(path, params=PARAMS)
    assert response.status_code == 200, response.text
    failed_source = response.json()
    assert failed_source["totals"]["payment_fees_complete"] is True
    assert failed_source["payment_method_setup"]["complete"] is True
    initial_calls = env.calls["legacy"]
    assert (await env.client.get(path, params=PARAMS)).json() == failed_source
    assert env.calls["legacy"] == initial_calls

    monkeypatch.setattr(provider_fee_weekly_sources, "load_weekly_fee_source_state", original)
    recovered = (await env.client.get(path, params=PARAMS)).json()
    assert env.calls["legacy"] == initial_calls + 1
    assert recovered["payment_method_setup"]["fee_revision"] == failed_source["payment_method_setup"]["fee_revision"]
    assert recovered["totals"]["payment_fees_complete"] is True


@pytest.mark.asyncio
async def test_executive_fee_read_sharing_and_knowledge_cutoff_are_request_local(card_app):
    from datetime import datetime

    env = card_app
    path = "/dashboard-v2/cards/executive"
    first = await env.client.get(path, params=PARAMS)
    assert first.status_code == 200, first.text
    contexts = dict(env.state["fee_contexts"])
    assert contexts["legacy"] is contexts["collector"]
    shared = contexts["legacy"]["_request_fee_reads"]
    knowledge = contexts["legacy"]["evidence_as_of"]
    assert isinstance(shared, dict) and isinstance(knowledge, datetime) and knowledge.tzinfo is not None
    assert "_request_fee_reads" not in first.text
    shared["synthetic-marker"] = True

    # A cache hit does not create another computation or a new task context.
    assert (await env.client.get(path, params=PARAMS)).json() == first.json()
    assert len(env.state["fee_contexts"]) == 2
    refreshed = await env.client.get(path, params={**PARAMS, "refresh": True})
    assert refreshed.status_code == 200, refreshed.text
    next_contexts = dict(env.state["fee_contexts"][2:])
    assert next_contexts["legacy"] is next_contexts["collector"]
    assert next_contexts["legacy"]["_request_fee_reads"] is not shared
    assert "synthetic-marker" not in next_contexts["legacy"]["_request_fee_reads"]
    assert next_contexts["legacy"]["evidence_as_of"] >= knowledge
    assert refreshed.json()["payment_method_setup"]["fee_revision"] == first.json()["payment_method_setup"]["fee_revision"]


@pytest.mark.asyncio
async def test_executive_collector_receives_scoped_payment_proof_and_same_policy_context(card_app):
    from dashboard_ads_costs import DashboardAdsCostCollector
    from tests.test_payment_method_fee_status import tariff
    env = card_app
    order = sample_order("a", "fee-source", "2026-11-11", 100, payment="emkan_installment")
    order["raw_by_source"] = {"salla_direct": {
        "created_at": "2026-11-11T01:00:00Z", "payment_method": "EmkanInstallment", "currency": "SAR",
        "payment": {"captures": [{"id": "synthetic-capture", "amount": 100, "currency": "SAR",
                                     "captured_at": "2026-11-11T01:00:00Z"}]},
        "customer": {"private": "must not hydrate"},
    }}
    await env.db.unified_orders.insert_one(deepcopy(order))
    before = await env.db.unified_orders.find_one({"order_number": "fee-source"})
    collector = DashboardAdsCostCollector()
    context = {"policies": [tariff(user_id="a")], "source_mode": "mz2_policies", "complete": True}
    selected = await dashboard._filtered_orders(env.db, "a", from_date="2026-11-11", to_date="2026-11-11",
        payment_methods="emkan_installment", shipping_companies=None,
        cost_collector=collector, fee_context=context)
    assert len(selected) == 1 and selected[0]["order_number"] == "fee-source"
    assert selected[0]["_dashboard_fee_source"]["payment"]["captures"]
    assert "customer" not in selected[0]["_dashboard_fee_source"]
    assert "raw_by_source" not in selected[0]
    assert collector.fee_context["policies"] == context["policies"]
    fees = await collector.summary(selected, scope_complete=True)
    assert fees["payment_fees_complete"] is True and fees["payment_fees_sar"] == 9.76, fees
    assert await env.db.unified_orders.find_one({"order_number": "fee-source"}) == before


@pytest.mark.asyncio
async def test_v2_profit_adjustments_cannot_turn_incomplete_fee_authority_into_a_number(card_app):
    env = card_app
    env.state["fee_authority"] = {"complete": False, "incomplete_buckets": ["emkan"],
        "electronic_complete": False, "reason_codes": ["provider_payment_plan_required"]}
    response = await env.client.get("/dashboard-v2/cards/executive", params=PARAMS)
    assert response.status_code == 200, response.text
    result = response.json()
    for key in ("net_profit", "net_sales", "total_payment_fees", "emkan_fees"):
        assert result["totals"][key] is None
    assert result["totals"]["payment_fees_complete"] is False
    assert result["totals"]["payment_fee_review_reasons"] == ["provider_payment_plan_required"]
    assert "dated_provider_policy" in result["source_contract"]["payment_gateway_fees"]


@pytest.mark.asyncio
async def test_method_discovery_is_exclusive_to_executive_card_build(card_app, monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("product and period cards must not add method discovery")

    monkeypatch.setattr(dashboard, "load_payment_method_setup", forbidden)
    for section in ("top-products", "period-summary"):
        response = await card_app.client.get("/dashboard-v2/cards/" + section, params=PARAMS)
        assert response.status_code == 200, response.text
        assert "payment_method_setup" not in response.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("section", ["top-products", "period-summary", "executive"])
@pytest.mark.parametrize("bad", [{"from_date": "not-a-date"}, {"to_date": "2026-11-10"}, {"report_statuses": "unsupported"}])
async def test_card_validation_precedes_any_computation(card_app, section, bad):
    env = card_app
    response = await env.client.get("/dashboard-v2/cards/" + section, params={**PARAMS, **bad})
    assert response.status_code == 422
    assert env.calls == {} and env.costs == [] and env.reads == []


@pytest.mark.asyncio
async def test_snapshot_timeout_returns_retryable_incomplete_http_result(card_app, monkeypatch):
    async def timeout(*args, **kwargs):
        raise dashboard.DashboardSnapshotTimeout("synthetic_timeout")

    monkeypatch.setattr(dashboard.DashboardSnapshotCache, "get", timeout)
    response = await card_app.client.get("/dashboard-v2/cards/top-products", params=PARAMS)
    assert response.status_code == 504
    assert response.json()["detail"] == {
        "code": "dashboard_snapshot_timeout", "retryable": True, "data_complete": False,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("section", ["period-summary", "executive"])
async def test_failed_component_cancels_and_drains_cost_work_before_releasing_card(card_app, monkeypatch, section):
    env = card_app
    started, released, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original_cost = dashboard.build_mezan_v2_product_cost_cooperative
    original_ads = dashboard.build_mezan_v2_ads

    async def pending_cost(*args, **kwargs):
        started.set()
        try:
            await released.wait()
        except asyncio.CancelledError:
            # Cancellation must drain actual async cleanup too, not just send
            # a cancellation signal and free the admission immediately.
            await asyncio.sleep(0)
            cancelled.set()
            raise

    async def failed_ads(*args, **kwargs):
        await started.wait()
        raise RuntimeError("synthetic_ads_failure")

    monkeypatch.setattr(dashboard, "build_mezan_v2_product_cost_cooperative", pending_cost)
    monkeypatch.setattr(dashboard, "build_mezan_v2_ads", failed_ads)
    path = "/dashboard-v2/cards/" + section
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=env.app, raise_app_exceptions=False), base_url="http://test",
        ) as client:
            failed = await client.get(path, params=PARAMS)
        assert failed.status_code == 500
        assert cancelled.is_set()
    finally:
        released.set()
    monkeypatch.setattr(dashboard, "build_mezan_v2_product_cost_cooperative", original_cost)
    monkeypatch.setattr(dashboard, "build_mezan_v2_ads", original_ads)
    assert (await env.client.get(path, params=PARAMS)).status_code == 200


@pytest.mark.asyncio
async def test_initial_read_failure_and_parent_cancellation_drain_all_siblings():
    started, cleanup = asyncio.Event(), asyncio.Event()

    async def pending():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            cleanup.set()

    original_error = RuntimeError("synthetic_initial_read_failure")

    async def failing():
        await started.wait()
        raise original_error

    with pytest.raises(RuntimeError) as caught:
        await dashboard._gather_dashboard_reads(pending(), failing())
    assert caught.value is original_error
    assert cleanup.is_set()
    started.clear()
    cleanup.clear()
    parent = asyncio.create_task(dashboard._gather_dashboard_reads(pending()))
    await started.wait()
    parent.cancel()
    with pytest.raises(asyncio.CancelledError):
        await parent
    assert cleanup.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["snapchat_ads", "tiktok_ads", "meta_ads", "google_ads"])
async def test_saved_commission_history_changes_only_financial_card_bindings(card_app, monkeypatch, provider):
    """Use the real owner-scoped writer, dated selector and card binding."""
    from ads_manager import account_cost_settings as costs
    from dashboard_card_builder import prepare_dashboard_card

    env = card_app
    clock = {"now": "2026-11-10T09:00:00+00:00"}
    monkeypatch.setattr(costs, "_now", lambda: clock["now"])
    for owner in ("a", "b"):
        await env.db[costs.ACCOUNT_COLLECTION].insert_one({
            "user_id": owner, "provider": provider, "connection_provenance": "api_connection",
            "mezan_integration_account_id": owner + "-bank", "external_account_id": owner + "-external",
            "currency": "USD",
        })

    async def save(owner, pct):
        return await costs.save_account_cost_settings(
            env.db, owner, owner + "-bank",
            costs.AccountCostSettingsInput(native_currency="USD", exchange_rate_to_sar=3.75,
                                           bank_commission_pct=pct, apply_bank_commission=True),
        )

    async def keys():
        result = {}
        for section in ("executive", "period-summary", "top-products"):
            binding = await prepare_dashboard_card(
                env.db, owner_id="a", section=section,
                from_date="2026-11-10", to_date="2026-11-11",
            )
            result[section] = binding["key"]
        return result

    await save("a", 2)
    before = await keys()
    clock["now"] = "2026-11-11T09:00:00+00:00"
    await save("a", 3)
    changed = await keys()
    row = await env.db[costs.COLLECTION].find_one({
        "user_id": "a", "mezan_integration_account_id": "a-bank",
    })
    assert costs.commission_policy_for_day(row, provider, "2026-11-10") == {
        "bank_commission_pct": 2, "apply_bank_commission": True,
    }
    assert costs.commission_policy_for_day(row, provider, "2026-11-11") == {
        "bank_commission_pct": 3, "apply_bank_commission": True,
    }
    assert row["exchange_rate_to_sar"] == 3.75

    clock["now"] = "2026-11-11T10:00:00+00:00"
    await save("a", 3)
    reopened = await env.db[costs.COLLECTION].find_one({
        "user_id": "a", "mezan_integration_account_id": "a-bank",
    })
    assert reopened["bank_commission_revisions"] == row["bank_commission_revisions"]
    assert reopened["bank_commission_baseline"] == row["bank_commission_baseline"]
    assert await keys() == changed
    await save("b", 7)
    assert await keys() == changed

    # A valid dated save must change the same-period cache and demand binding
    # without discarding unrelated product-only snapshots.
    assert changed["executive"] != before["executive"]
    assert changed["period-summary"] != before["period-summary"]
    assert changed["top-products"] == before["top-products"]

    # Same-day reversal recreates the prior history, but must not allow
    # a computation started under that history to certify a newer event.
    clock["now"] = "2026-11-11T11:00:00+00:00"
    await save("a", 4)
    clock["now"] = "2026-11-11T12:00:00+00:00"
    await save("a", 3)
    reverted = await keys()
    assert reverted["executive"] != changed["executive"]
    assert reverted["period-summary"] != changed["period-summary"]
    assert reverted["top-products"] == changed["top-products"]
    final = await env.db[costs.COLLECTION].find_one({
        "user_id": "a", "mezan_integration_account_id": "a-bank",
    })
    assert final["bank_commission_revisions"] == row["bank_commission_revisions"]
    assert final["bank_commission_baseline"] == row["bank_commission_baseline"]
    assert final["exchange_rate_to_sar"] == 3.75

    # Simulate a meaningful save while the financial builder is in flight.
    # The old result must not be admitted to either cache implementation.
    import dashboard_card_builder as builder

    binding = await builder.prepare_dashboard_card(
        env.db, owner_id="a", section="executive",
        from_date="2026-11-10", to_date="2026-11-11",
    )
    build_calls = []

    async def save_during_build(*args, **kwargs):
        build_calls.append(True)
        clock["now"] = "2026-11-11T13:00:00+00:00"
        await save("a", 5)
        return {"totals": {"synthetic": True}}

    monkeypatch.setattr(builder, "_build_dashboard_card", save_during_build)
    for _ in range(2):
        with pytest.raises(HTTPException) as stale:
            await builder.build_dashboard_card(
                env.db, None, owner_id="a", section="executive", binding=binding,
            )
        assert stale.value.status_code == 409
        assert stale.value.detail["code"] == "read_source_changed"
    assert build_calls == [True]

@pytest.mark.asyncio
@pytest.mark.parametrize("section", ["executive", "period-summary"])
async def test_direct_financial_warm_hit_rechecks_commission(card_app, monkeypatch, section):
    """A saved hit does not invoke the builder; fence the response itself."""
    from ads_manager import account_cost_settings as costs
    import dashboard_card_builder as builder

    env = card_app
    clock = {"now": "2026-11-10T09:00:00+00:00"}
    monkeypatch.setattr(costs, "_now", lambda: clock["now"])
    await env.db[costs.ACCOUNT_COLLECTION].insert_one({
        "user_id": "a", "provider": "snapchat_ads", "connection_provenance": "api_connection",
        "mezan_integration_account_id": "a-bank", "external_account_id": "a-external",
        "currency": "USD",
    })

    async def save(pct):
        await costs.save_account_cost_settings(
            env.db, "a", "a-bank",
            costs.AccountCostSettingsInput(native_currency="USD", exchange_rate_to_sar=3.75,
                                           bank_commission_pct=pct, apply_bank_commission=True),
        )

    await save(2)
    path = "/dashboard-v2/cards/" + section
    params = {**PARAMS, "from_date": "2026-11-10"}
    assert (await env.client.get(path, params=params)).status_code == 200
    warmed_calls = env.calls["ads"]
    assert (await env.client.get(path, params=params)).status_code == 200
    assert env.calls["ads"] == warmed_calls

    prepare = builder.prepare_dashboard_card
    changed = False

    async def prepare_then_save(*args, **kwargs):
        nonlocal changed
        binding = await prepare(*args, **kwargs)
        if not changed:
            changed = True
            clock["now"] = "2026-11-11T09:00:00+00:00"
            await save(3)
        return binding

    monkeypatch.setattr(builder, "prepare_dashboard_card", prepare_then_save)
    stale = await env.client.get(path, params=params)
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "read_source_changed"
    assert env.calls["ads"] == warmed_calls
    assert (await env.client.get(path, params=params)).status_code == 200
    assert env.calls["ads"] == warmed_calls + 1

    row = await env.db[costs.COLLECTION].find_one({"user_id": "a", "mezan_integration_account_id": "a-bank"})
    assert costs.commission_policy_for_day(row, "snapchat_ads", "2026-11-10")["bank_commission_pct"] == 2
    assert costs.commission_policy_for_day(row, "snapchat_ads", "2026-11-11")["bank_commission_pct"] == 3
    assert row["exchange_rate_to_sar"] == 3.75
