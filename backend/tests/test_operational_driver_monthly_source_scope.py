"""Unknown delivery ownership blocks finality; a different known party does not."""
from copy import deepcopy

import pytest

from operational_balance_store import STATES
from operational_driver_monthly_archive import ARCHIVES
from .test_operational_balance_workspace import run
from .test_operational_driver_monthly_http import MONTHS, setup


@pytest.mark.parametrize("issue, expected_status", [
    pytest.param({"code": "driver_fee_evidence_conflict", "source_id": "unassigned-order",
                  "driver_fee_review": {"order_id": "unassigned-order", "currency": "SAR"}},
                 409, id="unknown-driver-cannot-be-counted-as-complete"),
    pytest.param({"code": "driver_fee_evidence_conflict", "source_id": "another-order",
                  "driver_fee_review": {"order_id": "another-order", "driver_id": "another-driver",
                                        "currency": "SAR"}},
                 200, id="known-other-driver-does-not-block-this-account"),
    pytest.param({"code": "operational_delivery_timestamp_missing", "source_id": "external-order",
                  "courier_fee_review": {"order_id": "external-order", "currency": "SAR"}},
                 200, id="unknown-external-carrier-does-not-block-store-driver"),
])
def test_public_monthly_source_scope_preserves_original_account_and_writes_nothing(issue, expected_status):
    async def scenario(db, client):
        original = await setup(db)
        original["engine"]["issues"] = [deepcopy(issue)]
        await db[STATES].replace_one({"_id": "owner"}, original)

        response = await client.get(MONTHS, params={"month": "2026-12"})

        assert response.status_code == expected_status, response.text
        if expected_status == 409:
            assert response.json()["detail"]["code"] == "operational_driver_month_source_incomplete"
        else:
            assert response.json()["complete"] is True
            assert response.json()["closing"]["net"] == "1010.00"
        assert await db[STATES].find_one({"_id": "owner"}) == original
        assert await db[ARCHIVES].count_documents({}) == 0
        assert await db.general_ledger.count_documents({}) == 0

    run(scenario)


@pytest.mark.parametrize("gap", ["tariff_period", "destination", "destination_country"])
def test_verified_external_courier_pricing_gap_does_not_block_an_unrelated_driver_month(gap):
    from operational_balance_service import report
    from operational_driver_monthly_routes import _require_complete
    from operational_financial_position import build_financial_position
    from .test_operational_courier_dispatch import OBSERVED, calculate, scenario
    from .test_operational_balance_financial_position import table

    state, sources = scenario()
    state["openings"]["driver-opening"] = {
        "id": "driver-opening", "party_type": "store_driver", "party_id": "driver",
        "name": "Synthetic driver", "currency": "SAR", "amount": "50.00", "direction": "for_party",
    }
    if gap == "tariff_period":
        state["courier_tariffs"][0]["effective_from"] = OBSERVED
        expected_issue = "shipping_dispatch_tariff_period_unproven"
    else:
        raw = sources["unified_orders"][0]["raw_by_source"]["salla_direct"]
        raw["shipping"]["address"] = {} if gap == "destination" else {"city": "Riyadh"}
        expected_issue = "shipping_destination_missing" if gap == "destination" else "shipping_destination_country_missing"
    before = deepcopy((state, sources))

    calculated, collected = calculate(state, sources)
    assert any(issue["code"] == expected_issue for issue in collected["issues"])
    position = build_financial_position(calculated)
    driver = next(row for row in table(position, "drivers")["rows"] if row["id"] == "store_driver:driver:SAR")

    assert driver["complete"] is True, "A proved external courier's pricing issue is not an unknown driver delivery"
    assert table(position, "drivers")["unassigned_order_details"] == []
    assert table(position, "couriers")["complete"] is False
    _require_complete(calculated, report(calculated), {"id": "driver", "name": "Synthetic driver"})
    assert (state, sources) == before
    assert calculated["openings"] == state["openings"]
    assert calculated["movements"] == state["movements"]
    assert not collected["dispatch_shipping_events"]
