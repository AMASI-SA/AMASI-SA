"""Actual replica-set evidence and a fake provider at the HTTP boundary only."""
import asyncio
from datetime import timedelta
import json

from cryptography.fernet import Fernet
import httpx
import pytest

import inventory_salla_observer as observer
from test_inventory_integrity_mongo import run, seed, originals, NOW


async def setup(db, monkeypatch):
    await seed(db)
    monkeypatch.setenv(observer.FLAG, "1")
    key = Fernet.generate_key()
    monkeypatch.setenv("SALLA_TOKEN_ENC_KEY", key.decode())
    await db.settings.insert_one({"user_id": "owner", "g47_inventory": {"inventory_reconciliation_enabled": True}})
    await db[observer.MAPPINGS].insert_one({"user_id": "owner", "revision": 2,
        "mappings": [{"salla_branch_id": "1", "mezan_warehouse_id": "wh"}]})
    await db.salla_integrations.insert_one({"user_id": "owner", "status": "connected", "scope": ["products.read"],
        "expires_at": NOW + timedelta(hours=1), "access_token_encrypted": Fernet(key).encrypt(b"synthetic-private-token")})
    await db.mezan_products_v2.update_one({"mezan_product_id": "product"}, {"$set": {"salla_product_id": "11"}})


def provider(rows=None, *, status=200, pages=1, calls=None):
    def handler(request):
        if calls is not None:
            calls.append(request)
        assert request.method == "GET" and request.url.host == "api.salla.dev"
        assert request.url.path == "/admin/v2/products/quantities" and request.url.params["branch"] == "1"
        assert request.url.params["per_page"] == "100"
        return httpx.Response(status, json={"data": rows if rows is not None else [{"id": "11", "quantity": 10, "unlimited_quantity": False}], "pagination": {"totalPages": pages}})
    return httpx.MockTransport(handler)


def test_default_off_performs_no_database_or_provider_work(monkeypatch):
    monkeypatch.delenv(observer.FLAG, raising=False)
    async def scenario():
        assert await observer.start_worker(None) is None
        assert await observer.run_once(None) == {"disabled": True, "claimed": 0, "saved": 0}
    asyncio.run(scenario())


def test_exact_available_product_comparison_uses_get_only_and_changes_no_source_or_credentials(monkeypatch):
    async def scenario(db, trace):
        await setup(db, monkeypatch)
        before = await originals(db)
        calls = []
        trace.names.clear()
        report = await observer.observe_owner(db, "owner", now=NOW, transport=provider(calls=calls))
        commands = set(trace.names)
        assert not commands.intersection({"insert", "update", "delete", "findAndModify", "createIndexes"})
        assert report["status"] == "differences" and report["source_current"] and report["scope_complete"]
        assert report["source_revision"] == 7 and report["mapping_revision"] == 2
        assert report["comparisons"] == [{"salla_branch_id": "1", "warehouse_id": "wh", "salla_product_id": "11",
            "variant_id": None, "native_available": 8, "salla_quantity": 10, "salla_unlimited": False,
            "difference": 2, "state": "difference"}]
        assert len(calls) == 1 and report["credential_refresh_performed"] is False
        assert report["stock_write_performed"] is False and report["provider_write_performed"] is False
        assert "private" not in json.dumps(report) and "operation" not in report and "payload" not in report
        assert await originals(db) == before
    run(scenario)


def test_exact_variant_quantity_is_separate_from_parent_and_unmapped_variant_is_never_zero(monkeypatch):
    async def scenario(db, trace):
        await setup(db, monkeypatch)
        await db.mezan_products_v2.update_one({"mezan_product_id": "product"}, {"$set": {
            "variants": [{"id": "55", "sku": "gold"}, {"id": "66", "sku": "silver"}], "variants_count": 2}})
        await db.warehouse_locations.update_one({"id": "loc"}, {"$set": {"occupancy.items.0.salla_variant_id": "55"}})
        await db.mezan_inventory_receipts_v2.update_one({"id": "lot"}, {"$set": {"salla_variant_id": "55"}})
        report = await observer.observe_owner(db, "owner", now=NOW, transport=provider([
            {"id": "11", "sku_id": "55", "quantity": 9, "unlimited_quantity": False},
            {"id": "11", "sku_id": "66", "quantity": 4, "unlimited_quantity": False}]))
        assert report["status"] == "partial"
        assert [(row["variant_id"], row["native_available"]) for row in report["comparisons"]] == [("55", 8)]
        assert any(row["code"] == "inventory_observation_target_without_native_evidence" for row in report["issues"])
    run(scenario)


@pytest.mark.parametrize("quantity", [None, -1, True, "unknown", "1.5"])
def test_unknown_or_invalid_provider_quantity_is_not_inferred_as_zero(monkeypatch, quantity):
    async def scenario(db, trace):
        await setup(db, monkeypatch)
        report = await observer.observe_owner(db, "owner", now=NOW,
            transport=provider([{"id": "11", "quantity": quantity, "unlimited_quantity": False}]))
        assert report["comparisons"] == [] and report["status"] == "partial"
        assert report["issues"][0]["code"] == "inventory_observation_remote_quantity_unverified"
    run(scenario)


@pytest.mark.parametrize("change", ["revision", "mapping", "token"])
def test_source_mapping_or_credential_change_during_provider_read_invalidates_all_comparisons(monkeypatch, change):
    async def scenario(db, trace):
        await setup(db, monkeypatch)
        async def handler(request):
            if change == "revision":
                await db.mz2_atomic_owners.update_one({"_id": "owner"}, {"$inc": {"revision": 1}})
            elif change == "mapping":
                await db[observer.MAPPINGS].update_one({"user_id": "owner"}, {"$inc": {"revision": 1}})
            else:
                await db.salla_integrations.update_one({"user_id": "owner"}, {"$set": {"access_token_encrypted": b"changed"}})
            return httpx.Response(200, json={"data": [{"id": "11", "quantity": 10, "unlimited_quantity": False}], "pagination": {"totalPages": 1}})
        report = await observer.observe_owner(db, "owner", now=NOW, transport=httpx.MockTransport(handler))
        assert not report["source_current"] and report["comparisons"] == [] and report["status"] == "unverified"
        assert report["issues"] == [{"code": "inventory_observation_source_changed"}]
    run(scenario)


@pytest.mark.parametrize("status,code", [(401, "inventory_observation_read_token_rejected"), (429, "inventory_observation_provider_rate_limited"), (503, "inventory_observation_provider_read_failed")])
def test_provider_denials_have_no_retry_refresh_or_saved_credentials(monkeypatch, status, code):
    async def scenario(db, trace):
        await setup(db, monkeypatch)
        before = await originals(db)
        calls = []
        report = await observer.observe_owner(db, "owner", now=NOW, transport=provider(status=status, calls=calls))
        assert report["issues"] == [{"code": code}] and report["comparisons"] == []
        assert len(calls) == 1 and await originals(db) == before
    run(scenario)


def test_redirect_is_not_followed_and_expired_token_does_not_make_a_request(monkeypatch):
    async def scenario(db, trace):
        await setup(db, monkeypatch)
        calls = []
        def handler(request):
            calls.append(request)
            return httpx.Response(302, headers={"Location": "https://other.example/read"})
        report = await observer.observe_owner(db, "owner", now=NOW, transport=httpx.MockTransport(handler))
        assert len(calls) == 1 and report["comparisons"] == []
        await db.salla_integrations.update_one({"user_id": "owner"}, {"$set": {"expires_at": NOW - timedelta(seconds=1)}})
        report = await observer.observe_owner(db, "owner", now=NOW, transport=httpx.MockTransport(handler))
        assert len(calls) == 1 and report["issues"] == [{"code": "inventory_observation_read_token_expired"}]
    run(scenario)


def test_pagination_is_bounded_and_source_scope_requires_explicit_owner_optin(monkeypatch):
    async def scenario(db, trace):
        await setup(db, monkeypatch)
        calls = []
        report = await observer.observe_owner(db, "owner", now=NOW, transport=provider(pages=observer.MAX_PAGES + 1, calls=calls))
        assert len(calls) == 1 and report["issues"] == [{"code": "inventory_observation_provider_page_limit"}]
        await db.settings.update_one({"user_id": "owner"}, {"$set": {"g47_inventory.inventory_reconciliation_enabled": False}})
        report = await observer.observe_owner(db, "owner", now=NOW, transport=provider(calls=calls))
        assert len(calls) == 1 and report["issues"] == [{"code": "inventory_observation_owner_not_enabled"}]
    run(scenario)


def test_durable_claim_serializes_replicas_and_waits_five_minutes_between_observations(monkeypatch):
    async def scenario(db, trace):
        await setup(db, monkeypatch)
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def handler(request):
            calls.append(request)
            entered.set()
            await release.wait()
            return httpx.Response(200, json={"data": [{"id": "11", "quantity": 10, "unlimited_quantity": False}], "pagination": {"totalPages": 1}})
        first = asyncio.create_task(observer.run_once(db, now=NOW, transport=httpx.MockTransport(handler)))
        await asyncio.wait_for(entered.wait(), 10)
        second = await observer.run_once(db, now=NOW, transport=httpx.MockTransport(handler))
        release.set()
        assert (await first)["saved"] == 1 and second["claimed"] == 0 and len(calls) == 1
        assert (await observer.run_once(db, now=NOW + timedelta(seconds=299), transport=provider(calls=calls)))["claimed"] == 0
        assert (await observer.run_once(db, now=NOW + timedelta(seconds=300), transport=provider(calls=calls)))["saved"] == 1
        row = await db[observer.RUNS].find_one({"_id": observer.document_id("owner")})
        assert row["kind"] == observer.CONTROL and row["status"] != "previewed" and not row["executable"]
        assert row["last_report"]["kind"] == observer.KIND and not row["last_report"]["executable"]
        assert "claim_token" not in row and await db[observer.RUNS].count_documents({}) == 1
        assert await db.warehouse_locations.count_documents({}) == 1
        assert (await db.warehouse_locations.find_one({"id": "loc"}))["occupancy"]["total_quantity"] == 10
    run(scenario)


def test_partial_component_and_kit_coverage_is_explicit_without_an_invented_provider_pool():
    snapshot = {"products": [], "profiles": [], "bundles": [{"id": "kit"}],
        "stock": {"items": [{"kind": "component", "resource_id": "necklace", "physical": 2, "available": 2}]}}
    result = observer.comparison(snapshot, [])
    assert result["comparisons"] == [] and not result["scope_complete"]
    assert result["component_rows_unmapped"] == 1 and result["kit_definitions_unmapped"] == 1
    assert {row["code"] for row in result["issues"]} == {"inventory_observation_component_provider_mapping_unverified", "inventory_observation_kit_parent_coverage_unverified", "inventory_observation_warehouse_mapping_incomplete"}


def test_projection_warning_and_unmapped_warehouse_prevent_a_complete_claim():
    snapshot = {"products": [], "profiles": [], "bundles": [], "stock": {
        "warnings": ["source identity unavailable"], "items": [{"kind": "product", "warehouse_id": "other"}]}}
    result = observer.comparison(snapshot, [])
    assert not result["scope_complete"] and result["comparisons"] == []
    assert result["warehouse_scopes_unmapped"] == 1
    assert {row["code"] for row in result["issues"]} >= {"inventory_observation_native_coverage_unverified", "inventory_observation_warehouse_mapping_incomplete"}


def test_unlimited_provider_policy_never_claims_quantitative_matching():
    snapshot = {"products": [{"mezan_product_id": "p", "salla_product_id": "11"}], "profiles": [], "bundles": [],
        "stock": {"items": [{"kind": "product", "product_id": "p", "warehouse_id": "wh", "unit": "piece",
            "physical": 100, "reserved": 2, "held": 0, "available": 98}]}}
    result = observer.comparison(snapshot, [({"salla_branch_id": "1", "mezan_warehouse_id": "wh"},
        [{"id": "11", "quantity": 100, "unlimited_quantity": True}])])
    assert not result["scope_complete"] and result["unlimited_rows"] == 1
    assert result["comparisons"][0]["difference"] is None
    assert result["issues"] == [{"code": "inventory_observation_unlimited_policy_not_quantity_comparable",
        "salla_product_id": "11", "salla_branch_id": "1"}]
