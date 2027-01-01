"""Native preview -> exact matching/hold -> isolated proposal requests."""
from copy import deepcopy
import asyncio
import json
from pathlib import Path
import sys

import pytest

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from marketplace_hub.contract import CHANNELS, ContractError
from marketplace_hub.journey import prepare_journey
from marketplace_hub.lab_fixtures import build_lab_input, lab_balance_snapshot, read_synthetic_fixture
from marketplace_hub.proposals import POOLS, ProposalStore
from marketplace_hub.readonly import CONNECTIONS, ReadBroker
from mongomock_motor import AsyncMongoMockClient
from test_marketplace_hub_readonly_integration import Harness, SECRETS, TOKEN


def preview(channel="amazon_sa", *, order="SYN-JOURNEY-ORDER", status="confirmed", fulfillment="merchant"):
    return {"channel": channel, "source_version": "documented-native-test-shape", "country_evidence": "isolated-saudi-fixture",
            "observed_at": "2026-12-30T12:00:00Z", "complete": None, "gaps": ["native_options_unavailable"],
            "records": [{"external_order_id": order, "package_id": None, "status": status,
                         "currency": "SAR", "occurred_at": "2026-12-29T12:00:00Z", "fulfillment": fulfillment,
                         "lines": [{"external_line_id": "SYN-LINE", "seller_sku": "SYN-SKU", "quantity": 2,
                                    "shipped_quantity": 0, "cancelled_quantity": 0, "returned_quantity": 0,
                                    "unit_price": "12.00", "options": None}]}]}


def mapping(channel="amazon_sa", *, seller="synthetic-seller", color="blue", sku="SYN-SKU"):
    return {"channel": channel, "seller_id": seller, "seller_sku": sku,
            "variant_id": "SYN-VARIANT-" + color, "listing_id": "SYN-LISTING-" + color,
            "options": [{"name": "color", "value": color}, {"name": "size", "value": "large"}],
            "mezan_product_id": "SYN-PRODUCT", "mezan_variant_id": "SYN-INTERNAL-" + color,
            "components": [{"component_sku": "SYN-SHARED-" + color, "units": 1}]}


def enrich(data, *, event="synthetic-journey-event", revision=1, fields=None, line_fields=None, canonical_status=None):
    row = data["records"][0]
    values = {"variant_id": "SYN-VARIANT-blue", "listing_id": "SYN-LISTING-blue",
              "options": [{"name": "color", "value": "blue"}, {"name": "size", "value": "large"}]}
    values.update(line_fields or {})
    patch = {"external_order_id": row["external_order_id"], "package_id": row.get("package_id"),
             "event_id": event, "synthetic_revision": revision, "fields": fields or {},
             "lines": [{"external_line_id": row["lines"][0]["external_line_id"], "fields": values}]}
    if canonical_status is not None:
        patch["canonical_status"] = canonical_status
    return {"synthetic": True, "records": [patch]}


def context(channel="amazon_sa", seller="synthetic-seller"):
    return {"approved": True, "channel": channel, "seller_id": seller,
            "shipping_quote": {"amount": "2.00", "currency": "SAR"},
            "settlement_policy": {"commission": "1.00", "tax": "0.50", "other_fees": "0.25", "product_cost": "5.00", "currency": "SAR"}}


def test_native_only_unknown_options_are_visible_hold_without_invented_proposal_sequence():
    result = prepare_journey("amazon_sa", "synthetic-seller", preview(), [mapping()], approved_context=context())
    assert result["orders"][0]["match_status"] == "held"
    assert "mapping_identity_incomplete" in result["orders"][0]["hold_reasons"]
    assert result["allocator_requests"] == []
    assert result["orders"][0]["effective_order"]["lines"][0]["options"] is None
    assert result["native_gaps"] == ["native_options_unavailable"]
    assert result["operational_effect"] is False


def test_labelled_missing_field_enrichment_matches_exact_variant_and_proposes_only():
    data = preview()
    before = deepcopy(data)
    result = prepare_journey("amazon_sa", "synthetic-seller", data, [mapping(), mapping(color="red")],
                             synthetic_enrichment=enrich(data), approved_context=context())
    row = result["orders"][0]
    assert row["match_status"] == "matched" and row["hold_reasons"] == []
    assert row["native_order"]["lines"][0]["options"] is None
    assert row["effective_order"]["lines"][0]["options"] is not None
    assert row["matching"][0]["mezan_variant_id"] == "SYN-INTERNAL-blue"
    assert row["impact"]["inventory"]["requirements"] == [{"component_sku": "SYN-SHARED-blue", "required_units": 2}]
    assert row["impact"]["shipping"]["known"] is True
    assert row["impact"]["settlement"]["net_payout_estimate"] == "20.25"
    request = result["allocator_requests"][0]
    assert request["synthetic"] is True and request["synthetic_revision"] == 1
    assert request["demands"] == [{"component_sku": "SYN-SHARED-blue", "required_units": 2}]
    assert data == before


@pytest.mark.parametrize("field,value", [("quantity", 999), ("unit_price", "99.00"), ("seller_sku", "SYN-OTHER-SKU")])
def test_enrichment_cannot_overwrite_proved_native_line_values(field, value):
    data = preview()
    result = prepare_journey("amazon_sa", "synthetic-seller", data, [mapping()],
                             synthetic_enrichment=enrich(data, line_fields={field: value}), approved_context=context())
    assert result["orders"][0]["match_status"] == "held"
    assert "enrichment_conflict" in result["orders"][0]["hold_reasons"]
    assert result["orders"][0]["effective_order"]["lines"][0][field] == data["records"][0]["lines"][0][field]
    assert all(request["demands"] == [] for request in result["allocator_requests"])


@pytest.mark.parametrize("defect", ["unlabelled", "wrong-order", "wrong-line", "bad-revision", "ambiguous-record"])
def test_unscoped_or_ambiguous_enrichment_never_creates_a_claim(defect):
    data = preview()
    patch = enrich(data)
    if defect == "unlabelled":
        patch["synthetic"] = False
    elif defect == "wrong-order":
        patch["records"][0]["external_order_id"] = "SYN-OTHER-ORDER"
    elif defect == "wrong-line":
        patch["records"][0]["lines"][0]["external_line_id"] = "SYN-OTHER-LINE"
    elif defect == "bad-revision":
        patch["records"][0]["synthetic_revision"] = True
    else:
        patch["records"].append(deepcopy(patch["records"][0]))
    result = prepare_journey("amazon_sa", "synthetic-seller", data, [mapping()], synthetic_enrichment=patch, approved_context=context())
    assert result["orders"][0]["match_status"] == "held"
    assert not any(request["match_status"] == "matched" for request in result["allocator_requests"])


def test_mapping_and_policy_scope_cannot_cross_channel_or_seller():
    data = preview()
    rows = [mapping(channel="noon_ksa"), mapping(seller="synthetic-other")]
    result = prepare_journey("amazon_sa", "synthetic-seller", data, rows, synthetic_enrichment=enrich(data), approved_context=context("noon_ksa"))
    row = result["orders"][0]
    assert row["match_status"] == "held" and row["impact"]["inventory"]["known"] is False
    assert "context_scope_unproven" in row["hold_reasons"]
    assert not any(request["demands"] for request in result["allocator_requests"])


def test_wrong_variant_is_held_even_with_one_sku_mapping():
    data = preview()
    result = prepare_journey("amazon_sa", "synthetic-seller", data, [mapping(color="red")], synthetic_enrichment=enrich(data), approved_context=context())
    assert result["orders"][0]["match_status"] == "held"
    assert "mapping_not_found" in result["orders"][0]["hold_reasons"]
    assert result["allocator_requests"][0]["demands"] == []


def test_retries_ignore_read_observation_time_for_stable_source_and_request_identity():
    data = preview()
    second = deepcopy(data)
    second["observed_at"] = "2026-12-31T12:00:00Z"
    first = prepare_journey("amazon_sa", "synthetic-seller", data, [mapping()], synthetic_enrichment=enrich(data), approved_context=context())
    replay = prepare_journey("amazon_sa", "synthetic-seller", second, [mapping()], synthetic_enrichment=enrich(second), approved_context=context())
    assert first["allocator_requests"] == replay["allocator_requests"]
    assert first["orders"][0]["source_key"] == replay["orders"][0]["source_key"]


def test_one_bad_order_does_not_erase_an_independent_matched_order():
    data = preview()
    bad = deepcopy(data["records"][0])
    bad["external_order_id"] = "SYN-INCONSISTENT-ORDER"
    bad["status"] = "shipped"
    data["records"].append(bad)
    patch = enrich(data)
    extra = deepcopy(patch["records"][0])
    extra["external_order_id"] = bad["external_order_id"]
    patch["records"].append(extra)
    result = prepare_journey("amazon_sa", "synthetic-seller", data, [mapping()], synthetic_enrichment=patch, approved_context=context())
    assert [row["match_status"] for row in result["orders"]] == ["matched", "held"]
    assert len(result["allocator_requests"]) == 1
    assert result["allocator_requests"][0]["external_order_id"] == "SYN-JOURNEY-ORDER"


def test_platform_inventory_is_excluded_and_cannot_be_relabelled_merchant():
    data = preview(fulfillment="platform")
    result = prepare_journey("amazon_sa", "synthetic-seller", data, [mapping()], synthetic_enrichment=enrich(data), approved_context=context())
    assert result["orders"][0]["match_status"] == "excluded_platform"
    assert result["allocator_requests"][0]["match_status"] == "excluded_platform"
    assert result["allocator_requests"][0]["demands"] == []
    conflict = prepare_journey("amazon_sa", "synthetic-seller", data, [mapping()], synthetic_enrichment=enrich(data, fields={"fulfillment": "merchant"}), approved_context=context())
    assert "enrichment_conflict" in conflict["orders"][0]["hold_reasons"]


def test_raw_trendyol_status_needs_explicit_consistent_canonical_transform():
    data = preview("trendyol_ksa", status="Created")
    args = ("trendyol_ksa", "synthetic-seller", data, [mapping("trendyol_ksa")])
    missing = prepare_journey(*args, synthetic_enrichment=enrich(data), approved_context=context("trendyol_ksa"))
    assert "canonical_status_required" in missing["orders"][0]["hold_reasons"]
    result = prepare_journey(*args, synthetic_enrichment=enrich(data, canonical_status="confirmed"), approved_context=context("trendyol_ksa"))
    assert result["orders"][0]["native_status"] == "Created"
    assert result["orders"][0]["effective_order"]["status"] == "confirmed"
    assert result["orders"][0]["match_status"] == "matched"
    wrong = prepare_journey(*args, synthetic_enrichment=enrich(data, canonical_status="shipped"), approved_context=context("trendyol_ksa"))
    assert "canonical_status_conflict" in wrong["orders"][0]["hold_reasons"]


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
async def test_actual_provider_mock_read_reaches_explicit_hold_then_labelled_proposed_journey(channel):
    harness = Harness()
    await harness.setup()
    native = await harness.preview(channel)
    first_line = native["records"][0]["lines"][0]
    seller = "99999999"
    binding = mapping(channel, seller=seller, sku=first_line["seller_sku"])
    held = prepare_journey(channel, seller, native, [binding], approved_context=context(channel, seller))
    assert held["orders"][0]["match_status"] == "held"
    assert held["allocator_requests"] == []
    fields, line_fields, canonical = {}, {}, None
    for field in ("quantity", "shipped_quantity", "cancelled_quantity", "returned_quantity"):
        if first_line.get(field) is None:
            line_fields[field] = 1 if field == "quantity" else 0
    if first_line.get("unit_price") is None:
        line_fields["unit_price"] = "12.00"
    if native["records"][0]["fulfillment"] == "unknown":
        fields["fulfillment"] = "merchant"
    if channel == "amazon_sa":
        # Published derivative is already shipped with known fulfilled quantity.
        canonical = None
    elif channel == "trendyol_ksa":
        canonical = "shipped"  # native Delivered -> explicit synthetic canonical state
        line_fields["shipped_quantity"] = first_line["quantity"]
    else:
        canonical = "confirmed"  # native order status absent, kept visible as null
    patch = enrich(native, fields=fields, line_fields=line_fields, canonical_status=canonical)
    result = prepare_journey(channel, seller, native, [binding], synthetic_enrichment=patch, approved_context=context(channel, seller))
    assert result["orders"][0]["match_status"] == "matched"
    assert len(result["allocator_requests"]) == 1
    assert result["orders"][0]["impact"]["operational_effect"] is False
    assert result["native_gaps"] == native["gaps"]
    assert result["orders"][0]["native_order"]["lines"][0]["options"] is None
    assert "synthetic_enrichment" in result["orders"][0]["provenance"]["field_sources"].values()
    for secret in (*SECRETS[channel].values(), TOKEN["access_token"]):
        assert secret not in str(result)


def run_lab_journey(channel, native, *, revision=1, cancel_shared=False):
    return prepare_journey(channel, native_preview=native, **build_lab_input(channel, native, revision=revision, cancel_shared=cancel_shared))


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
async def test_runtime_lab_uses_real_provider_with_only_mock_http_and_never_official_broker(channel, monkeypatch):
    import httpx

    def forbidden(*args, **kwargs):
        raise AssertionError("runtime lab must not create live transport or official connection state")

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", forbidden)
    monkeypatch.setattr(ReadBroker, "__init__", forbidden)
    native = await read_synthetic_fixture(channel)
    assert native["synthetic"] is True and native["authorization_proven"] is False
    assert native["mode"] == "synthetic_native_read" and native["transport"] == "httpx.MockTransport"
    assert native["source_version"] and len(native["records"]) == 1
    assert len(native["records"][0]["lines"]) == 2
    result = run_lab_journey(channel, native)
    assert result["orders"][0]["match_status"] == "matched"
    assert result["orders"][0]["effective_order"]["status"] == "confirmed"
    assert result["orders"][0]["impact"]["settlement"]["net_payout_estimate"] == "11.25"
    assert result["orders"][0]["impact"]["settlement"]["net_profit_estimate"] == "6.25"
    assert len(result["allocator_requests"]) == 1
    demands = {row["component_sku"]: row["required_units"] for row in result["allocator_requests"][0]["demands"]}
    assert demands["SYNTHETIC-SHARED"] == 1 and demands["SYNTHETIC-ACCESSORY"] == 1
    assert ("SYNTHETIC-EXTRA-RED" in demands) is (channel == "noon_ksa")
    assert ("SYNTHETIC-EXTRA-BLUE" in demands) is (channel == "trendyol_ksa")


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", CHANNELS)
async def test_true_partial_cancel_keeps_accessory_and_does_not_rewrite_native_snapshot(channel):
    native = await read_synthetic_fixture(channel)
    before = deepcopy(native)
    initial = run_lab_journey(channel, native)
    cancel = run_lab_journey(channel, native, revision=2, cancel_shared=True)
    row = cancel["orders"][0]
    assert row["match_status"] == "matched" and row["lifecycle"]["known"] is True
    assert sum(line["quantity"] for line in row["effective_order"]["lines"]) == 2
    assert sum(line["cancelled_quantity"] for line in row["effective_order"]["lines"]) == 1
    assert cancel["allocator_requests"][0]["demands"] == [{"component_sku": "SYNTHETIC-ACCESSORY", "required_units": 1}]
    assert row["impact"]["settlement"]["known"] is False
    assert native == before
    assert initial["allocator_requests"][0]["external_order_id"] == cancel["allocator_requests"][0]["external_order_id"]
    assert initial["allocator_requests"][0]["event_id"] != cancel["allocator_requests"][0]["event_id"]


@pytest.mark.asyncio
async def test_lab_input_cannot_reclassify_official_read_as_simulation_or_overwrite_native_cancel():
    native = await read_synthetic_fixture("amazon_sa")
    unlabelled = deepcopy(native)
    del unlabelled["synthetic"]
    with pytest.raises(ContractError, match="synthetic_lab_read_required"):
        build_lab_input("amazon_sa", unlabelled)
    known_counter = deepcopy(native)
    known_counter["records"][0]["lines"][0]["cancelled_quantity"] = 0
    with pytest.raises(ContractError, match="native_lifecycle_conflict"):
        build_lab_input("amazon_sa", known_counter, revision=2, cancel_shared=True)


@pytest.mark.asyncio
async def test_full_three_channel_journey_has_one_shared_piece_replays_and_partial_cancel_release_once():
    db = AsyncMongoMockClient()["synthetic_full_three_channel_journey"]
    protected = ("orders", "orders_v2", "mezan_inventory_reservations_v2", "mezan_component_consumption_units_v1",
                 "warehouse_locations", "journal_entries", "salla_tokens", "erp_outbox", "qoyod_invoices")
    for name in protected:
        await db[name].insert_one({"_id": "synthetic-safe-sentinel", "version": 1})
    before = {name: await db[name].find({}).to_list(length=10) for name in protected}
    owner, pool = "synthetic-journey-owner", "synthetic-common-pool"
    await ProposalStore(db).seed_pool(owner, pool, lab_balance_snapshot())
    native = dict(zip(CHANNELS, await asyncio.gather(*(read_synthetic_fixture(channel) for channel in CHANNELS))))
    requests = {channel: run_lab_journey(channel, native[channel])["allocator_requests"][0] for channel in CHANNELS}
    results = await asyncio.gather(*(ProposalStore(db).propose(owner, pool, requests[channel]) for channel in CHANNELS))
    assert sum(result["outcome"] == "allocated" for result in results) == 1
    assert sum(result["outcome"] == "held" for result in results) == 2
    store = ProposalStore(db)
    snapshot = await store.overview(owner, pool)
    shared = next(row for row in snapshot["resources"] if row["component_sku"] == "SYNTHETIC-SHARED")
    assert shared["proposed_units"] == 1 and shared["remaining_units"] == 0
    replays = await asyncio.gather(*(ProposalStore(db).propose(owner, pool, requests[channel]) for channel in CHANNELS))
    assert all(result["outcome"] == "duplicate" for result in replays)
    assert (await store.overview(owner, pool))["revision"] == snapshot["revision"]
    winner = next(row["channel"] for row in snapshot["orders"] if row["proposal_status"] == "allocated")
    partial = run_lab_journey(winner, native[winner], revision=2, cancel_shared=True)["allocator_requests"][0]
    updated = await store.propose(owner, pool, partial)
    resources = {row["component_sku"]: row for row in updated["resources"]}
    assert resources["SYNTHETIC-SHARED"]["remaining_units"] == 1
    assert resources["SYNTHETIC-SHARED"]["proposed_units"] == 0
    assert resources["SYNTHETIC-ACCESSORY"]["proposed_units"] == 1
    assert updated["order"]["claim_demands"] == [{"component_sku": "SYNTHETIC-ACCESSORY", "required_units": 1}]
    duplicate_cancel = await store.propose(owner, pool, partial)
    assert duplicate_cancel["outcome"] == "duplicate" and duplicate_cancel["revision"] == updated["revision"]
    next_channel = next(channel for channel in CHANNELS if channel != winner)
    fresh = run_lab_journey(next_channel, native[next_channel], revision=2)["allocator_requests"][0]
    accepted = await store.propose(owner, pool, fresh)
    assert accepted["outcome"] == "allocated"
    assert next(row for row in accepted["resources"] if row["component_sku"] == "SYNTHETIC-SHARED")["proposed_units"] == 1
    assert accepted["effects"] == {"salla": 0, "erp": 0, "qoyod": 0, "inventory": 0, "financial": 0}
    for name in protected:
        assert await db[name].find({}).to_list(length=10) == before[name]
    assert CONNECTIONS not in await db.list_collection_names()
    assert set(await db.list_collection_names()) == {*protected, POOLS}
    assert "synthetic-lab-secret" not in json.dumps(await db[POOLS].find_one({}), default=str)


@pytest.mark.asyncio
async def test_new_variant_hold_keeps_earlier_claim_quarantined_instead_of_freeing_the_last_piece():
    db = AsyncMongoMockClient()["synthetic_journey_held_capacity"]
    owner, pool = "synthetic-owner", "synthetic-pool"
    store = ProposalStore(db)
    await store.seed_pool(owner, pool, lab_balance_snapshot())
    native = await read_synthetic_fixture("amazon_sa")
    first = run_lab_journey("amazon_sa", native)["allocator_requests"][0]
    accepted = await store.propose(owner, pool, first)
    assert accepted["outcome"] == "allocated"
    inputs = build_lab_input("amazon_sa", native, revision=2)
    inputs["mappings"] = [row for row in inputs["mappings"] if row["variant_id"] != "SYNTHETIC-SINGLE-BLUE"]
    held = prepare_journey("amazon_sa", native_preview=native, **inputs)["allocator_requests"][0]
    assert held["match_status"] == "held" and held["demands"] == []
    result = await store.propose(owner, pool, held)
    assert result["order"]["capacity_held"] is True
    assert result["order"]["claim_demands"] == accepted["order"]["claim_demands"]
    assert next(row for row in result["resources"] if row["component_sku"] == "SYNTHETIC-SHARED")["remaining_units"] == 0
