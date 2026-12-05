"""Read-only storage metadata capacity diagnosis, using disposable real Mongo."""
from copy import deepcopy

import pytest

from mezan_mcp import finance_read as reads
from operational_state_pages import prepare
from operational_balance_store import initial
from scripts.diagnose_mcp_finance_capacity import diagnose
from tests.test_mezan_mcp_finance_read import h, OWNER, records
from tests.test_google_ads_management import mongo_uri


@pytest.mark.asyncio
async def test_metadata_probe_identifies_limit_without_hydrating(h, monkeypatch):
    state = deepcopy(h.state)
    state["engine"]["audit"] = [{"id": str(i), "note": "private" * 500} for i in range(25)]
    stored, pages = prepare(OWNER, initial(OWNER), initial(OWNER), state, 5000)
    await h.db[reads.STATES].replace_one({"_id": OWNER}, stored)
    await h.db[reads.PAGES].insert_many(pages)
    before = await records(h.db)
    monkeypatch.setattr(reads, "MAX_PAGES", 1)
    probe = await diagnose(h.db)
    failure = probe["first_original_preflight_failure"]
    assert failure["reason"] == "paged_leaf_count"
    assert failure["actual"] > failure["limit"] == 1
    assert probe["source_revision"] == 7 and not probe["hydration_capacity_measured"]
    sizes = probe["report_paged_bytes_by_group"]
    assert set(sizes) == {"movements", "openings", "obligations", "facts", "provider",
                          "coverage_and_recovery", "other_report_inputs"}
    assert all(type(n) is int and n >= 0 for n in sizes.values())
    assert sum(sizes.values()) == probe["report_only_paged_root_bytes"]
    assert probe["report_only_excluded_paged_bytes"] > 0
    assert "private" not in str(probe) and OWNER not in str(probe)
    assert await records(h.db) == before
