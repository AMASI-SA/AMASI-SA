"""Monitoring uses the same distinct-order verification as resource reviews."""
from copy import deepcopy

from operational_monitor_order_parties import summarize_packets
from operational_workspace_order_issues import indexed, page_of
from tests.test_operational_balance_workspace import BASE, STATES, grant, resource, run


def packet(kind, identity, count, *, unknown=0):
    return {
        "kind": kind, "id": identity, "name": identity, "unidentified": unknown,
        "pending_order_details": [
            {"order_id": str(i), "order_number": str(10000 + i), "known": None,
             "reasons": [{"code": "amount", "message": "مطابقة التحصيل"},
                         {"code": "fee", "message": "مطابقة العمولة"}]}
            for i in range(count)
        ],
    }


def test_party_counts_are_distinct_orders_and_unknown_references_stay_separate():
    packets = {
        "parties": [packet("provider", "salla", 78, unknown=2),
                    packet("provider", "paypal", 1)],
        "as_of": "2026-12-19T00:00:00Z", "started_at": "2026-11-01T00:00:00Z",
    }
    snapshot, native_counts = indexed(packets)
    summary = summarize_packets(packets)
    summaries = {(p["kind"], p["id"]): p for p in summary["parties"]}
    assert summaries["provider", "salla"]["identified_count"] == 78
    assert summaries["provider", "salla"]["unidentified_count"] == 2
    assert summaries["provider", "paypal"]["identified_count"] == 1
    # A second reason never becomes a second order; preserve existing native counters.
    assert native_counts == {("provider", "salla"): 80, ("provider", "paypal"): 1}
    assert len(snapshot["orders"][0]["groups"][0]["reasons"]) == 2
    first = page_of(snapshot, "", 1)
    searched = page_of(snapshot, "10000", 1)
    assert summary["available"] == 78
    assert first["total"] == 78 and searched["total"] == 1


def test_native_http_groups_keep_owner_scope_and_do_not_change_financial_state():
    async def scenario(db, client):
        issues, orders = [], []
        for provider, count, start in (("salla", 78, 1000), ("paypal", 1, 2000)):
            for i in range(start, start + count):
                issues.append({"scope": "provider_payment", "provider": provider,
                    "currency": "SAR", "code": "provider_payment_amount_conflict",
                    "source_id": str(i), "order_number": "untrusted"})
                orders.append({"user_id": "owner", "raw_by_source": {"salla_direct": {
                    "id": str(i), "reference_id": str(900000 + i)}}})
        await db[STATES].update_one({"_id": "owner"}, {"$set": {
            "engine.issues": issues, "engine.as_of": "2026-12-19T00:00:00Z"}})
        await db.unified_orders.insert_many(orders)
        before = deepcopy(await db[STATES].find_one({"_id": "owner"}))
        result = await client.get(BASE + "/monitoring/orders/parties")
        assert result.status_code == 200, result.text
        parties = {p["id"]: p for p in result.json()["parties"] if p["kind"] == "provider"}
        assert parties["salla"]["identified_count"] == 78
        assert parties["paypal"]["identified_count"] == 1
        assert len(result.json()["session_scope"]) == 64
        native_salla = await client.get(BASE + "/order-issues", params={"kind": "provider", "id": "salla"})
        native_paypal = await client.get(BASE + "/order-issues", params={"kind": "provider", "id": "paypal"})
        assert native_salla.json()["total"] == parties["salla"]["identified_count"]
        assert native_paypal.json()["total"] == parties["paypal"]["identified_count"]
        narrowed = await client.get(BASE + "/monitoring/providers/parties")
        assert narrowed.status_code == 200 and narrowed.json()["available"] == 79
        assert all(p["kind"] == "provider" for p in narrowed.json()["parties"])
        empty = await client.get(BASE + "/monitoring/shipping/parties")
        assert empty.status_code == 200 and empty.json()["available"] == 0
        invalid = await client.get(BASE + "/monitoring/orders/parties", params={"party_key": "a" * 64})
        assert invalid.status_code == 422
        assert await db[STATES].find_one({"_id": "owner"}) == before
        assert await db.general_ledger.count_documents({}) == 0
        await grant(db, operations=[], resources=[resource("provider", "salla", movements="all")])
        staff = await client.get(BASE + "/monitoring/orders/parties", headers={"X-Test-User": "staff"})
        assert staff.status_code == 403, staff.text
        assert "paypal" not in staff.text and "untrusted" not in staff.text
    run(scenario)


def test_grouped_monitor_http_checks_current_owner_after_saved_inventory_read(monkeypatch):
    from operational_monitor_snapshot_publisher import HEADERS, ITEMS, normalize
    import operational_monitor_party_groups as groups
    original = groups.saved_party_groups
    async def scenario(db, client):
        prepared = normalize({"owner_id": "owner", "category": "refund_sources",
            "observed_at": "2026-12-19T00:00:00Z", "source_complete": False,
            "effects_complete": False, "source_available": True,
            "source_digest": "a" * 64, "effects_digest": "b" * 64},
            [{"reference": "receipt-1", "source_id": "receipt-1", "reason_code": "missing_source",
              "reason_label": "مراجعة المصدر", "status": "needs_review", "amount": "80.00"}])
        await db[HEADERS].insert_one(prepared["header"])
        await db[ITEMS].insert_many(prepared["rows"])
        base = BASE + "/monitoring/refund_sources/parties"
        result = await client.get(base)
        assert result.status_code == 200 and result.json()["unattributed_note_count"] == 1
        detail = await client.get(base, params={"party_key": "unattributed", "generation": result.json()["generation"]})
        assert detail.json()["documents"][0]["notes"][0]["amount"] == "80.00"
        assert result.headers["cache-control"] == "no-store"
        assert (await client.get(base, params={"party_key": "invalid"})).status_code == 422
        assert (await client.post(base)).status_code == 405
        async def revoked(*args, **kwargs):
            value = await original(*args, **kwargs)
            await db.users.update_one({"id": "owner"}, {"$set": {"disabled": True}})
            return value
        monkeypatch.setattr(groups, "saved_party_groups", revoked)
        denied = await client.get(base)
        assert denied.status_code == 403 and "80.00" not in denied.text
    run(scenario)


def test_native_summary_never_discloses_a_snapshot_after_owner_revocation(monkeypatch):
    import operational_financial_position_state as financial
    original = financial.read_financial_position_state
    async def scenario(db, client):
        async def revoked(*args, **kwargs):
            value = await original(*args, **kwargs)
            await db.users.update_one({"id": "owner"}, {"$set": {"disabled": True}})
            return value
        monkeypatch.setattr(financial, "read_financial_position_state", revoked)
        denied = await client.get(BASE + "/monitoring/orders/parties")
        assert denied.status_code == 403 and "parties" not in denied.json()
    run(scenario)
