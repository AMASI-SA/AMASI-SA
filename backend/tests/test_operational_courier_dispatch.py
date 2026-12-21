"""Fee-only dispatch recognition through real retained Salla source and reducer."""
from copy import deepcopy

import pytest

from operational_balance_engine import reconcile
from operational_balance_sources import collect_sources
from operational_courier_tariffs import terms
from operational_courier_dispatch import apply_events
from test_operational_balance_sources import HardBoundaryDB, run
from test_operational_balance_source_fixes import shipping_data
from test_operational_balance_postopening_courier_status_fee import START, CREATED, OBSERVED, LATER, saved
from shipping_companies import normalize_shipping_company

PARTY = normalize_shipping_company("Synthetic City Courier")[0]


def scenario(city="الرياض", status="out_for_delivery", *, trigger="out_for_delivery"):
    state = saved()
    row = dict(name="Synthetic City Courier", salla_carrier_key="carrier-test", is_deferred=True, cost_per_order=14, vat_percent=15,
               pricing_mode="city", city_rates=[{"cities": ["الرياض"], "cost_per_order": 10}],
               fee_recognition_status=trigger, cod_fee_percent=.01, cod_fee_fixed_per_order=2,
               cod_fee_vat_percent=15)
    state["courier_tariffs"] = [dict(id=PARTY, name=row["name"], keys=["carrier-test"],
        settings_id=PARTY, currency="SAR", payment_mode="deferred", terms=terms(row),
        identity_match="exact", salla_carrier_key="carrier-test", version_id="synthetic-v1",
        effective_from=START, confirmed_at=START, confirmed_by="owner")]
    data = shipping_data(created_at=CREATED, updated_at=OBSERVED, status=status,
                         payment={"method": "card"}, paid_amount="0")
    data["mz2_shipping_setup_v2"] = []
    data["settings"] = [{"user_id": "owner", "shipping_companies": [deepcopy(row)]}]
    source = data["unified_orders"][0]
    raw = source["raw_by_source"]["salla_direct"]
    raw["shipping"].update(company=row["name"], company_code="carrier-test",
                           address={"city": city, "country": "SA"})
    source["salla_shipping_current"] = dict(source_kind="order", company_code="carrier-test",
        company_name=row["name"], status=status, superseded_shipment_ids=[])
    return state, data


def calculate(state, data, at=OBSERVED):
    sources = run(collect_sources(HardBoundaryDB(data), "owner", START, at, operational_state=state))
    return reconcile(deepcopy(state), deepcopy(sources), at), sources


@pytest.mark.parametrize("city,amount", [("الرياض", "11.50"), ("Riyadh", "11.50"), ("جدة", "16.10")])
def test_new_deferred_dispatch_earns_city_base_and_tax_without_delivery_cod_or_cash(city, amount):
    state, data = scenario(city)
    before = deepcopy((state, data))
    result, sources = calculate(state, data)
    assert (state, data) == before
    assert len(sources["dispatch_shipping_events"]) == 1
    assert not sources["delivery_events"]
    base = result["engine"]["obligations"]["shipping:100:base_shipping"]
    assert (base["party_id"], base["confirmed"], base["direction"]) == (PARTY, amount, "payable")
    assert base["payment_mode"] == "deferred" and base["recognition_event"] == "out_for_delivery"
    assert base["business_date"] == "2026-11-26"
    assert not any(k.startswith(("delivery_event:", "cod_collection:", "prepaid_shipping:")) for k in result["engine"]["facts"])
    assert result["movements"] == state["movements"]
    again, _ = calculate(result, data, LATER)
    assert again["engine"]["obligations"]["shipping:100:base_shipping"] == base


def test_later_delivery_or_city_and_tariff_edit_never_reprices_or_repeats_the_base():
    state, data = scenario()
    first, _ = calculate(state, data)
    base = deepcopy(first["engine"]["obligations"]["shipping:100:base_shipping"])
    source = data["unified_orders"][0]
    raw = source["raw_by_source"]["salla_direct"]
    raw["status"] = "delivered"
    raw["shipping"]["address"]["city"] = "جدة"
    raw["updated_at"] = LATER
    source["salla_shipping_current"]["status"] = "delivered"
    next_version = deepcopy(first["courier_tariffs"][0])
    next_version.update(version_id="synthetic-v2", effective_from="2026-11-27T00:00:00+00:00")
    next_version["terms"]["city_rates"][0]["cost_per_order"] = "12.00"
    first["courier_tariffs"].append(next_version)
    later, _ = calculate(first, data, LATER)
    assert later["engine"]["obligations"]["shipping:100:base_shipping"] == base
    assert sum(r["kind"] == "shipping" and r.get("fee_component") == "base_shipping"
               and r["confirmed"] != "0.00" for r in later["engine"]["obligations"].values()) == 1
    assert later["movements"] == first["movements"]


@pytest.mark.parametrize("status", ["completed", "in_progress", "canceled"])
def test_other_statuses_never_earn_dispatch_fee(status):
    state, data = scenario(status=status)
    result, sources = calculate(state, data)
    assert not sources["dispatch_shipping_events"]
    assert "dispatch_shipping:100" not in result["engine"]["facts"]


@pytest.mark.parametrize("status", ["delivered", "out_for_delivery"])
@pytest.mark.parametrize("external_policy", [True, False])
def test_unassigned_internal_delivery_keeps_driver_gap_without_external_dispatch_review(status, external_policy):
    state, data = scenario(status=status)
    if not external_policy:
        state["courier_tariffs"] = []
    source = data["unified_orders"][0]
    raw = source["raw_by_source"]["salla_direct"]
    raw["shipping"].update(company="مندوب الرياض", company_code="mandoob_riyadh")
    source["salla_shipping_current"].update(company_name="مندوب الرياض", company_code="mandoob_riyadh")

    result, sources = calculate(state, data)

    assert not sources["dispatch_shipping_events"]
    assert not any(issue.get("required_action", "").startswith("راجع مدينة التوصيل")
                   for issue in sources["issues"]), "A courier tariff must not review an internal driver's fee"
    if status == "delivered":
        assert any(issue["code"] == "operational_delivery_driver_assignment_required"
                   for issue in sources["issues"]), "The missing actual driver must remain unresolved"
    assert "dispatch_shipping:100" not in result["engine"]["facts"]
    assert result["movements"] == state["movements"]


@pytest.mark.parametrize("status", ["delivering", "جاري التوصيل", {"slug": "out_for_delivery"},
                                    {"slug": "completed", "customized": {"slug": "delivering"}}])
def test_salla_status_shapes_share_the_explicit_dispatch_rule(status):
    state, data = scenario(status=status)
    result, _ = calculate(state, data)
    assert result["engine"]["obligations"]["shipping:100:base_shipping"]["confirmed"] == "11.50"


def test_cancellation_after_dispatch_does_not_erase_an_already_earned_fee():
    state, data = scenario()
    first, _ = calculate(state, data)
    data["unified_orders"][0]["raw_by_source"]["salla_direct"]["status"] = "canceled"
    later, _ = calculate(first, data, LATER)
    assert later["engine"]["obligations"]["shipping:100:base_shipping"] == first["engine"]["obligations"]["shipping:100:base_shipping"]


def test_default_delivered_contract_still_waits_for_delivery():
    state, data = scenario(trigger="delivered")
    result, sources = calculate(state, data)
    assert not sources["dispatch_shipping_events"]
    assert not any(r.get("confirmed") == "11.50" for r in result["engine"]["obligations"].values())
    data["unified_orders"][0]["raw_by_source"]["salla_direct"]["status"] = "delivered"
    data["unified_orders"][0]["salla_shipping_current"]["status"] = "delivered"
    delivered, _ = calculate(result, data, LATER)
    assert delivered["engine"]["obligations"]["shipping:100:base_shipping"]["confirmed"] == "11.50"


@pytest.mark.parametrize('status', ['under_review', 'pending_payment', 'in_progress', 'completed', 'out_for_delivery'])
def test_unassigned_internal_order_without_earned_service_has_no_missing_earned_fee(status):
    state, data = scenario(status=status)
    source = data['unified_orders'][0]
    source['raw_by_source']['salla_direct']['shipping'].update(company='مندوب الرياض', company_code='mandoob_riyadh')
    source['salla_shipping_current'].update(company_name='مندوب الرياض', company_code='mandoob_riyadh')
    result, sources = calculate(state, data)
    assert not any(i['code'] == 'shipping_identity_or_rate_incomplete' for i in sources['issues'])
    assert 'shipping:100:base_shipping' not in result['engine']['obligations']
    assert result['movements'] == state['movements']
    source['raw_by_source']['salla_direct']['status'] = 'delivered'
    source['salla_shipping_current']['status'] = 'delivered'
    delivered, fresh = calculate(result, data, LATER)
    assert any(i['code'] == 'operational_delivery_driver_assignment_required' for i in fresh['issues'])
    assert 'shipping:100:base_shipping' not in delivered['engine']['obligations']


def test_a_later_delivered_contract_does_not_inherit_an_expired_dispatch_rule():
    state, data = scenario()
    next_version = deepcopy(state["courier_tariffs"][0])
    next_version.update(version_id="synthetic-delivered-v2", effective_from="2026-11-22T00:00:00+00:00")
    next_version["terms"].pop("fee_recognition_status")
    state["courier_tariffs"].append(next_version)
    data["unified_orders"][0]["raw_by_source"]["salla_direct"]["created_at"] = "2026-11-23T00:00:00+00:00"
    result, sources = calculate(state, data)
    assert not sources["dispatch_shipping_events"]
    assert not any(i["code"].startswith("shipping_dispatch_") for i in sources["issues"])
    assert "dispatch_shipping:100" not in result["engine"]["facts"]


@pytest.mark.parametrize("change", ["city", "country", "stale", "old_order", "new_tariff", "foreign_owner"])
def test_unproven_destination_source_or_tariff_is_never_charged(change):
    state, data = scenario()
    source = data["unified_orders"][0]
    raw = source["raw_by_source"]["salla_direct"]
    if change == "city": raw["shipping"]["address"]["city"] = ""
    elif change == "country": raw["shipping"]["address"]["country"] = "AE"
    elif change == "stale": source["g47_salla_snapshot"] = {"requires_authoritative_refresh": True}
    elif change == "old_order": raw["created_at"] = "2026-10-01T00:00:00+00:00"
    elif change == "new_tariff": state["courier_tariffs"][0]["effective_from"] = "2026-11-22T00:00:00+00:00"
    elif change == "foreign_owner": state["courier_tariffs"][0]["confirmed_by"] = "other"
    result, sources = calculate(state, data)
    assert not sources["dispatch_shipping_events"]
    assert "dispatch_shipping:100" not in result["engine"]["facts"]


def test_reducer_rejects_an_amount_or_owner_tampered_after_collection():
    state, data = scenario()
    _, sources = calculate(state, data)
    for change in (dict(amount="99.00"), dict(owner_id="other")):
        event = dict(sources["dispatch_shipping_events"][0], **change)
        result = reconcile(deepcopy(state), {"dispatch_shipping_events": [event]}, OBSERVED)
        assert "dispatch_shipping:100" not in result["engine"]["facts"]
        assert not any(r["kind"] == "shipping" for r in result["engine"]["obligations"].values())


def test_two_concurrent_refreshes_persist_one_deferred_fee_without_a_cash_movement():
    import asyncio
    from test_operational_balance_workspace import run as workspace_run
    from operational_balance_service import refresh
    from operational_balance_store import initial, read, STATES

    async def check(db, client):
        state, data = scenario()
        for collection, rows in data.items():
            if rows:
                await db[collection].insert_many(deepcopy(rows))
        await db[STATES].replace_one({"_id": "owner"}, {**initial("owner"), **state}, upsert=True)
        await asyncio.gather(refresh(db, "owner", clock=OBSERVED), refresh(db, "owner", clock=OBSERVED))
        stored = await read(db, "owner")
        assert stored["engine"]["obligations"]["shipping:100:base_shipping"]["confirmed"] == "11.50"
        assert stored["movements"] == []
        await refresh(db, "owner", clock=LATER)
        again = await read(db, "owner")
        assert again["engine"]["obligations"] == stored["engine"]["obligations"]
        assert again["engine"]["facts"]["dispatch_shipping:100"] == stored["engine"]["facts"]["dispatch_shipping:100"]
    workspace_run(check)


def test_city_contract_approval_freezes_price_status_and_retains_old_version_after_edit():
    from test_operational_balance_workspace import run as workspace_run
    from operational_courier_tariffs import catalog, approve
    from operational_balance_store import initial, read, STATES

    async def check(db, client):
        state, _ = scenario()
        state["courier_tariffs"] = []
        await db[STATES].replace_one({"_id": "owner"}, {**initial("owner"), **state}, upsert=True)
        company = dict(name="Synthetic City Courier", salla_carrier_key="carrier-test", is_deferred=True,
            payment_mode="deferred", cost_per_order=14, vat_percent=15, pricing_mode="city",
            city_rates=[{"cities": ["الرياض"], "cost_per_order": 10}], fee_recognition_status="out_for_delivery")
        await db.settings.insert_one({"user_id": "owner", "shipping_companies": [deepcopy(company)]})
        candidate = (await catalog(db, "owner"))["items"][0]
        await approve(db, "owner", "owner", dict(party_id=candidate["id"], source_hash=candidate["source_hash"],
            confirmed=True, effective_from=START, request_id="city-policy-1", reason="synthetic contract"))
        original = deepcopy((await read(db, "owner"))["courier_tariffs"][0])
        assert original["terms"]["city_rates"][0]["cost_per_order"] == "10.00"
        assert original["terms"]["fee_recognition_status"] == "out_for_delivery"
        assert original["payment_mode"] == "deferred" and "cash_account" not in original
        await db.settings.update_one({"user_id": "owner"}, {"$set": {"shipping_companies.0.city_rates.0.cost_per_order": 12}})
        assert (await catalog(db, "owner"))["items"][0]["same_terms"] is False
        assert (await read(db, "owner"))["courier_tariffs"][0] == original
    workspace_run(check)


def test_native_courier_ledger_labels_dispatch_fee_without_claiming_a_delivery():
    from test_operational_balance_workspace import run as workspace_run, BASE
    from operational_balance_service import refresh
    from operational_balance_store import initial, STATES

    async def check(db, client):
        state, data = scenario()
        for collection, rows in data.items():
            if rows:
                await db[collection].insert_many(deepcopy(rows))
        await db[STATES].replace_one({"_id": "owner"}, {**initial("owner"), **state}, upsert=True)
        await refresh(db, "owner", clock=OBSERVED)
        response = await client.get(BASE + "/ledger/courier/" + PARTY)
        assert response.status_code == 200, response.text
        ledger = response.json()
        row = next(row for row in ledger["items"] if row["id"] == "shipping:100:base_shipping")
        assert (row["amount"], row["side"], row["business_date"]) == ("11.50", "for_party", "2026-11-26")
        assert row["description"] == "أجرة شحن عند جاري التوصيل" and row["system_recorded"] is True
        assert row.get("automatic_history") != "delivery"
        assert row["order_number"] == "10"
    workspace_run(check)


def test_dated_delivery_can_earn_cod_commission_without_earning_another_base():
    state, data = scenario()
    source = data["unified_orders"][0]
    raw = source["raw_by_source"]["salla_direct"]
    raw["payment"] = {"method": "cod"}
    first, _ = calculate(state, data)
    key = "shipping:100:base_shipping"
    base = deepcopy(first["engine"]["obligations"][key])
    at = "2026-11-27T01:00:00+00:00"
    raw.update(status="delivered", status_changed_at=at, updated_at=LATER)
    raw["shipping"].update(shipment_id="test-shipment", tracking_number="SYNTH-AWB",
        status="delivered", delivered_at=at)
    raw["shipments"] = [dict(id="test-shipment", tracking_number="SYNTH-AWB", company={"code": "carrier-test"},
                            status="delivered", delivered_at=at)]
    source["salla_shipping_current"].update(source_kind="shipment", shipment_id="test-shipment",
                                           tracking_number="SYNTH-AWB", status="delivered")
    delivered, _ = calculate(first, data, LATER)
    assert delivered["engine"]["obligations"][key] == base
    assert delivered["engine"]["obligations"]["shipping:100:cod_commission"]["confirmed"] == "5.75"
    assert delivered["movements"] == []
