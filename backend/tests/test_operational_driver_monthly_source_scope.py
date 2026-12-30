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
