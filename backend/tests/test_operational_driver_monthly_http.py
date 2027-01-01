"""Public month/closing/statement contracts against isolated synthetic Mongo."""
import asyncio
from copy import deepcopy

import pytest

from operational_balance_store import STATES, digest
from operational_driver_monthly_archive import ARCHIVES, PAGES, ROOT
from .test_operational_balance_workspace import BASE, grant, resource, run

MONTHS = BASE + "/courier-months/driver"


@pytest.fixture(autouse=True)
def monthly_http_clock(monkeypatch):
    """Own the synthetic business clock; leave global product clocks intact."""
    import operational_balance_workspace as workspace
    import operational_driver_monthly_routes as routes

    clock = {"now": "2026-12-20T12:00:00+00:00"}
    monkeypatch.setattr(routes, "now", lambda: clock["now"])
    monkeypatch.setattr(workspace, "now", lambda: clock["now"])
    return clock


async def setup(db):
    await db.store_drivers.insert_one({"user_id": "owner", "id": "driver", "name": "موصل تجريبي", "status": "active"})
    state = await db[STATES].find_one({"_id": "owner"})
    state["openings"]["driver-opening"] = {"id": "driver-opening", "party_type": "store_driver", "party_id": "driver",
        "currency": "SAR", "name": "موصل تجريبي", "amount": "1000.00", "direction": "for_party"}
    obligations = {}
    for key, kind, amount, day, number in [("nov-fee", "shipping", "200.00", "2026-11-20", "ONE"),
            ("nov-cash", "cod", "100.00", "2026-11-20", "ONE"),
            ("dec-fee", "shipping", "50.00", "2026-12-01", "TWO"),
            ("dec-cash", "cod", "200.00", "2026-12-03", "TWO")]:
        obligations[key] = {"id": key, "kind": kind, "party_type": "store_driver", "party_id": "driver",
            "currency": "SAR", "confirmed": amount, "expected": "0.00", "business_date": day,
            "direction": "payable" if kind == "shipping" else "receivable", "order_number": number,
            "order_id": number, "delivered_at": day + "T09:00:00+00:00"}
    state["engine"].update(as_of="2026-12-20T12:00:00+00:00", obligations=obligations, issues=[])
    for key, kind, direction, amount, day in [("paid", "payment", "outgoing", "20.00", "2026-12-03"),
            ("remitted", "collection", "incoming", "80.00", "2026-12-04")]:
        state["movements"].append({"id": key, "party_type": "store_driver", "party_id": "driver", "currency": "SAR",
            "name": "موصل تجريبي", "kind": kind, "direction": direction, "amount": amount,
            "allocations": [], "actual_fee_amount": "0.00", "bank_id": "bank", "bank_kind": "bank",
            "actor_id": "owner", "business_date": day, "occurred_at": day + "T12:00:00+00:00",
            "reference": "REAL-VOUCHER-" + key})
    await db[STATES].replace_one({"_id": "owner"}, state)
    return state


def test_assignment_month_never_overrides_the_actual_completed_delivery_month():
    async def scenario(db, client):
        await setup(db)
        await db[STATES].update_one({"_id": "owner"}, {"$set": {
            "engine.obligations.nov-fee.delivered_at": "2026-11-30T21:00:00+00:00"}})
        model = await monthly(client)
        assert model["opening"]["net"] == "900.00" and model["monthly"]["fees"] == "250.00"
        assert model["closing"]["net"] == "1010.00"
        page = await entries(client, model, "entitlement")
        fee = next(row for row in page.json()["items"] if row["id"] == "nov-fee")
        assert fee["business_date"] == "2026-12-01" and fee["delivered_at"] == "2026-11-30T21:00:00+00:00"
    run(scenario)


def close_payload(model, request="synthetic-close-november"):
    return {"request_id": request, "expected_revision": model["revision"], "snapshot_id": model["snapshot_id"],
            "expected_session_scope": model["session_scope"]}


async def monthly(client, month="2026-12", headers=None):
    response = await client.get(MONTHS, params={"month": month}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def entries(client, model, kind="ledger", **extra):
    return await client.get(MONTHS + "/entries", params={"month": model["month"], "kind": kind,
        "snapshot_id": model["snapshot_id"], "expected_revision": model["revision"], **extra})


def test_monthly_get_is_read_only_matches_statement_and_preserves_vouchers():
    async def scenario(db, client):
        original = await setup(db)
        result = await monthly(client)
        assert result["opening"]["net"] == "1100.00"
        assert result["monthly"]["fees"] == "50.00" and result["monthly"]["paid"] == "20.00"
        assert result["monthly"]["cash"] == "120.00" and result["monthly"]["net"] == "-90.00"
        assert result["closing"]["net"] == "1010.00"
        page = await entries(client, result)
        assert page.status_code == 200, page.text
        assert page.json()["total"] == 4 and page.json()["items"][0]["balance_after"] == "1010.00"
        remitted = next(row for row in page.json()["items"] if row["id"] == "remitted")
        assert remitted["reference"] == "REAL-VOUCHER-remitted" and remitted["order_number"] is None
        statement = await client.get(BASE + "/statements/store_driver/driver", params={"date_from": "2026-12-01", "date_to": "2026-12-31"})
        assert statement.status_code == 200, statement.text
        assert statement.json()["opening_balance"] == result["opening"]["net"]
        assert statement.json()["closing_balance"] == result["closing"]["net"]
        assert await db[STATES].find_one({"_id": "owner"}) == original
        assert await db[ARCHIVES].count_documents({}) == 0 and await db.general_ledger.count_documents({}) == 0
    run(scenario)


def test_first_page_binding_stale_revision_and_foreign_scope_are_refused():
    async def scenario(db, client):
        await setup(db)
        model = await monthly(client)
        absent = await client.get(MONTHS + "/entries", params={"month": "2026-12"})
        assert absent.status_code == 422
        await db[STATES].update_one({"_id": "owner"}, {"$inc": {"revision": 1}})
        assert (await entries(client, model)).status_code == 409
        assert (await client.get(BASE + "/courier-months/foreign", params={"month": "2026-12"})).status_code == 404
        denied = await client.get(MONTHS, params={"month": "2026-12"}, headers={"x-test-user": "other"})
        assert denied.status_code == 404
    run(scenario)


@pytest.mark.parametrize("change", ["balance", "report", "movements"])
def test_monthly_requires_explicit_full_reporting_grants(change):
    async def scenario(db, client):
        await setup(db)
        access = {**resource("store_driver", "driver", movements="all", balance=True), "report": True, "print": True}
        access[change] = "own" if change == "movements" else False
        await grant(db, operations=["courier.review"], resources=[access])
        response = await client.get(MONTHS, params={"month": "2026-12"}, headers={"x-test-user": "staff"})
        assert response.status_code == 403, response.text
        assert await db[ARCHIVES].count_documents({}) == 0
    run(scenario)


def test_close_is_idempotent_immutable_carries_gross_components_and_never_posts_money():
    async def scenario(db, client):
        before = await setup(db)
        november = await monthly(client, "2026-11")
        body = close_payload(november)
        first = await client.post(MONTHS + "/2026-11/close", json=body)
        assert first.status_code == 200, first.text
        assert (await client.post(MONTHS + "/2026-11/close", json=body)).json() == first.json()
        saved = await db[STATES].find_one({"_id": "owner"})
        assert saved["revision"] == before["revision"] + 1
        assert saved["movements"] == before["movements"] and saved["openings"] == before["openings"]
        assert saved["engine"] == before["engine"] and list(saved[ROOT]["driver"]) == ["2026-11"]
        from operational_balance_engine import reconcile
        refreshed = reconcile(saved, {}, saved["engine"]["as_of"])
        assert refreshed[ROOT] == saved[ROOT]
        frozen = await monthly(client, "2026-11")
        assert frozen["status"] == "closed" and frozen["snapshot_id"] == november["snapshot_id"]
        december = await monthly(client)
        assert december["opening"] == november["closing"]
        assert december["predecessor_snapshot_id"] == november["snapshot_id"]
        assert december["closing"]["net"] == "1010.00"
        assert await db[ARCHIVES].count_documents({}) == 1 and await db.general_ledger.count_documents({}) == 0
        assert await db.store_delivery_settlements.count_documents({}) == 0
        assert (await client.post(MONTHS + "/2026-12/close", json=close_payload(december, "cannot-close-current"))).status_code == 409
    run(scenario)


def test_concurrent_closes_one_archive_one_cas_and_late_correction_stays_explicit():
    async def scenario(db, client):
        before = await setup(db)
        november = await monthly(client, "2026-11")
        attempts = await asyncio.gather(*(client.post(MONTHS + "/2026-11/close",
            json=close_payload(november, f"concurrent-close-{i}")) for i in range(3)))
        assert all(response.status_code == 200 for response in attempts), [r.text for r in attempts]
        state = await db[STATES].find_one({"_id": "owner"})
        assert state["revision"] == before["revision"] + 1
        assert await db[ARCHIVES].count_documents({"_id": state[ROOT]["driver"]["2026-11"]["id"]}) == 1
        frozen = await monthly(client, "2026-11")
        await db[STATES].update_one({"_id": "owner"}, {"$set": {"engine.obligations.nov-fee.confirmed": "250.00"}, "$inc": {"revision": 1}})
        assert await monthly(client, "2026-11") == frozen
        december = await monthly(client)
        assert december["opening"]["net"] == "1100.00" and december["closing"]["net"] == "1060.00"
        page = await entries(client, december)
        adjustments = [row for row in page.json()["items"] if row["reason"] == "late_period_adjustment"]
        assert len(adjustments) == 1 and adjustments[0]["amount"] == "50.00"
        assert adjustments[0]["source_entry_id"] == "nov-fee" and adjustments[0]["source_month"] == "2026-11"
        assert adjustments[0]["effective_month"] == "2026-12"
    run(scenario)


def test_stale_close_and_incomplete_source_do_not_finalize_partial_month():
    async def scenario(db, client):
        await setup(db)
        november = await monthly(client, "2026-11")
        await db[STATES].update_one({"_id": "owner"}, {"$inc": {"revision": 1}})
        stale = await client.post(MONTHS + "/2026-11/close", json=close_payload(november))
        assert stale.status_code == 409, stale.text
        assert await db[ARCHIVES].count_documents({}) == 0
        await db[STATES].update_one({"_id": "owner"}, {"$set": {"engine.issues": [{"code": "operational_source_timeout"}]}})
        failed = await client.get(MONTHS, params={"month": "2026-11"})
        assert failed.status_code == 409 and "source_incomplete" in failed.text
        assert await db[ARCHIVES].count_documents({}) == 0
    run(scenario)


def test_rollover_closes_all_eligible_months_in_order_and_tampered_page_fails_closed():
    async def scenario(db, client):
        await setup(db)
        account = await monthly(client)
        assert account["can_rollover"] and account["rollover_months"] == ["2026-11"]
        result = await client.post(MONTHS + "/rollover", json=close_payload(account, "rollover-test-months"))
        assert result.status_code == 200, result.text
        assert (await client.post(MONTHS + "/rollover", json=close_payload(account, "rollover-test-months"))).json() == result.json()
        assert [row["month"] for row in result.json()["closed"]] == ["2026-11"]
        assert (await monthly(client, "2026-11"))["status"] == "closed"
        assert not (await monthly(client))["can_rollover"]
        await db[PAGES].update_one({"field": "items"}, {"$set": {"rows.0.amount": "99999.00"}})
        response = await client.get(MONTHS, params={"month": "2026-11"})
        assert response.status_code == 503 and "archive_invalid" in response.text
    run(scenario)


def test_closed_archive_is_inspectable_during_a_later_source_failure_and_masks_revoked_counterparts():
    async def scenario(db, client):
        await setup(db)
        # Put an evidenced voucher in the prior month, with a separate bank grant.
        await db[STATES].update_one({"_id": "owner"}, {"$set": {"movements.0.business_date": "2026-11-25"}})
        access = {**resource("store_driver", "driver", movements="all", balance=True), "report": True, "print": True}
        bank = {**resource("bank", "bank", movements="none", balance=False), "report": False, "print": False}
        await grant(db, operations=["courier.review"], resources=[access, bank])
        preview = await monthly(client, "2026-11", {"x-test-user": "staff"})
        response = await client.post(MONTHS + "/2026-11/close", json=close_payload(preview), headers={"x-test-user": "staff"})
        assert response.status_code == 200, response.text
        await grant(db, operations=["courier.review"], resources=[access], version=2)
        await db[STATES].update_one({"_id": "owner"}, {"$set": {"engine.issues": [{"code": "operational_source_timeout"}]}})
        archived = await client.get(MONTHS + "/archive", headers={"x-test-user": "staff"})
        assert archived.status_code == 200 and archived.json()["items"][0]["month"] == "2026-11"
        closed = await monthly(client, "2026-11", {"x-test-user": "staff"})
        assert closed["status"] == "closed"
        rows = await client.get(MONTHS + "/entries", params={"month": "2026-11", "kind": "ledger",
            "snapshot_id": closed["snapshot_id"], "expected_revision": closed["revision"]}, headers={"x-test-user": "staff"})
        assert rows.status_code == 200, rows.text
        paid = next(row for row in rows.json()["items"] if row["id"] == "paid")
        assert "reference" not in paid and "_reference_resources" not in paid
    run(scenario)


def test_revocation_during_archive_staging_prevents_the_canonical_close(monkeypatch):
    import operational_driver_monthly_routes as routes
    original = routes.stage_archive
    async def scenario(db, client):
        before = await setup(db)
        access = {**resource("store_driver", "driver", movements="all", balance=True), "report": True, "print": True}
        await grant(db, operations=["courier.review"], resources=[access])
        preview = await monthly(client, "2026-11", {"x-test-user": "staff"})
        async def revoke(*args, **kwargs):
            reference = await original(*args, **kwargs)
            await grant(db, operations=[], resources=[access], version=2)
            return reference
        monkeypatch.setattr(routes, "stage_archive", revoke)
        response = await client.post(MONTHS + "/2026-11/close", json=close_payload(preview), headers={"x-test-user": "staff"})
        assert response.status_code in {403, 409}, response.text
        saved = await db[STATES].find_one({"_id": "owner"})
        assert saved == before and ROOT not in saved
        # Staged immutable pages are unreferenced and are not visible as an archive.
        listed = await client.get(MONTHS + "/archive", headers={"x-test-user": "staff"})
        assert listed.status_code == 200 and listed.json()["items"] == []
    run(scenario)


def test_archived_and_arbitrary_cross_month_statements_and_pdf_share_frozen_history(monkeypatch):
    import operational_driver_statement_pdf as pdf
    original_render = pdf.render_pdf
    captured = []
    def render(period, *args, **kwargs):
        captured.append(deepcopy(period))
        return original_render(period, *args, **kwargs)
    monkeypatch.setattr(pdf, "render_pdf", render)
    async def scenario(db, client):
        await setup(db)
        old = await monthly(client, "2026-11")
        closed = await client.post(MONTHS + "/2026-11/close", json=close_payload(old))
        assert closed.status_code == 200, closed.text
        await db[STATES].update_one({"_id": "owner"}, {"$set": {"engine.obligations.nov-fee.confirmed": "250.00"}, "$inc": {"revision": 1}})
        endpoint = BASE + "/statements/store_driver/driver"
        for first, last, opening, closing in [
                ("2026-11-15", "2026-11-30", "1000.00", "1100.00"),
                ("2026-11-15", "2026-12-10", "1000.00", "1010.00"),
                ("2026-11-15", "2026-12-31", "1000.00", "1060.00"),
                ("2026-12-15", "2026-12-19", "1010.00", "1010.00"),
                ("2026-12-20", "2026-12-31", "1010.00", "1060.00")]:
            response = await client.get(endpoint, params={"date_from": first, "date_to": last})
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["opening_balance"] == opening and result["closing_balance"] == closing
            assert result["historical_policy"] == "immutable_closed_months_explicit_current_period_corrections"
            if result["items"]:
                assert result["items"][-1]["balance_after"] == closing
        params = {"date_from": "2026-11-15", "date_to": "2026-11-30"}
        printed = await client.get(endpoint + "/pdf", params=params)
        assert printed.status_code == 200 and printed.content.startswith(b"%PDF-")
        assert captured[-1]["opening_balance"] == "1000.00" and captured[-1]["closing_balance"] == "1100.00"
        assert [row["amount"] for row in captured[-1]["items"] if row["id"] == "nov-fee"] == ["200.00"]
    run(scenario)


@pytest.mark.parametrize("stamp,current,future", [
    ("2026-11-30T20:59:59+00:00", "2026-11", "2026-12"),
    ("2026-11-30T21:00:00+00:00", "2026-12", "2027-01"),
    ("2026-12-31T20:59:59+00:00", "2026-12", "2027-01"),
    ("2026-12-31T21:00:00+00:00", "2027-01", "2027-02"),
])
def test_public_month_admission_uses_riyadh_month_and_year_boundary(
        stamp, current, future, monthly_http_clock):
    async def scenario(db, client):
        await setup(db)
        monthly_http_clock["now"] = stamp
        await db[STATES].update_one({"_id": "owner"}, {"$set": {"engine.as_of": stamp}})
        before = await db[STATES].find_one({"_id": "owner"})

        response = await client.get(MONTHS)
        assert response.status_code == 200, response.text
        assert response.json()["month"] == current
        denied = await client.get(MONTHS, params={"month": future})
        assert denied.status_code == 422, denied.text
        assert denied.json()["detail"]["code"] == "operational_driver_month_unavailable"

        assert await db[STATES].find_one({"_id": "owner"}) == before
        assert await db[ARCHIVES].count_documents({}) == 0
        assert await db.general_ledger.count_documents({}) == 0
    run(scenario)


@pytest.mark.parametrize("stamp,effective,december_closing", [
    ("2026-12-31T20:59:59+00:00", "2026-12", "1060.00"),
    ("2026-12-31T21:00:00+00:00", "2027-01", "1010.00"),
])
def test_late_correction_crosses_riyadh_year_boundary_without_rewriting_history(
        stamp, effective, december_closing, monthly_http_clock):
    async def scenario(db, client):
        await setup(db)
        november = await monthly(client, "2026-11")
        closed = await client.post(MONTHS + "/2026-11/close", json=close_payload(november))
        assert closed.status_code == 200, closed.text
        frozen = await monthly(client, "2026-11")
        archive_before = await db[ARCHIVES].find_one({})
        pages_before = await db[PAGES].find({}).sort("_id", 1).to_list(length=None)
        monthly_http_clock["now"] = stamp
        await db[STATES].update_one({"_id": "owner"}, {"$set": {
            "engine.obligations.nov-fee.confirmed": "250.00", "engine.as_of": stamp},
            "$inc": {"revision": 1}})
        before = await db[STATES].find_one({"_id": "owner"})

        december = await monthly(client, "2026-12")
        assert december["opening"]["net"] == "1100.00"
        assert december["closing"]["net"] == december_closing
        current = await monthly(client, effective)
        assert current["closing"]["net"] == "1060.00"
        page = await entries(client, current)
        assert page.status_code == 200, page.text
        adjustments = [row for row in page.json()["items"] if row["reason"] == "late_period_adjustment"]
        assert len(adjustments) == 1
        assert adjustments[0]["amount"] == "50.00"
        assert adjustments[0]["source_entry_id"] == "nov-fee"
        assert adjustments[0]["source_month"] == "2026-11"
        assert adjustments[0]["effective_month"] == effective
        assert adjustments[0]["business_date"] == ("2026-12-31" if effective == "2026-12" else "2027-01-01")

        statement = await client.get(BASE + "/statements/store_driver/driver", params={
            "date_from": "2026-12-01", "date_to": "2026-12-31"})
        assert statement.status_code == 200, statement.text
        assert statement.json()["opening_balance"] == "1100.00"
        assert statement.json()["closing_balance"] == december_closing
        if effective == "2027-01":
            assert current["opening"]["net"] == "1010.00"
            assert current["can_rollover"] is True
            assert current["rollover_months"] == ["2026-12"]
            assert december["can_rollover"] is False
            january_statement = await client.get(BASE + "/statements/store_driver/driver", params={
                "date_from": "2027-01-01", "date_to": "2027-01-31"})
            assert january_statement.status_code == 200, january_statement.text
            assert january_statement.json()["opening_balance"] == "1010.00"
            assert january_statement.json()["closing_balance"] == "1060.00"

        still_frozen = await monthly(client, "2026-11")
        assert still_frozen["snapshot_id"] == frozen["snapshot_id"]
        assert still_frozen["closing"] == frozen["closing"]
        assert await db[STATES].find_one({"_id": "owner"}) == before
        assert await db[ARCHIVES].find_one({}) == archive_before
        assert await db[PAGES].find({}).sort("_id", 1).to_list(length=None) == pages_before
        assert await db[ARCHIVES].count_documents({}) == 1
        assert await db.general_ledger.count_documents({}) == 0
        assert await db.store_delivery_settlements.count_documents({}) == 0
    run(scenario)
