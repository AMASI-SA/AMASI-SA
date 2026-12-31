"""Deterministic offline journeys. API clients never submit provider payloads."""
from copy import deepcopy
from datetime import datetime, timedelta

from .adapters import ADAPTERS
from .contract import ContractError, validate_event

SCENARIOS = ("baseline", "cancelled", "stale_after_cancel", "split_shipment", "partial_return", "state_conflict",
             "unmatched_variant", "shared_component", "unknown_status")


def scenario_events(channel, seller_id, scenario):
    if channel not in ADAPTERS or scenario not in SCENARIOS:
        raise ContractError("unsupported_scenario")
    adapter = ADAPTERS[channel]
    base = validate_event(adapter.normalize(adapter.synthetic_payload(), seller_id=seller_id, event_id="synthetic-created"))
    # Each journey is independently replayable and cannot mutate another journey.
    journey = "cancelled" if scenario == "stale_after_cancel" else scenario
    base["external_order_id"] += "-" + journey
    base["event_id"] += "-" + journey
    first = base["lines"][0]
    first["quantity"] = 2
    first.update(shipped_quantity=0, cancelled_quantity=0, returned_quantity=0)
    base["status"] = "confirmed"
    when = datetime.fromisoformat(base["occurred_at"])
    events = [deepcopy(base)]
    if scenario in {"cancelled", "stale_after_cancel"}:
        cancelled = deepcopy(base)
        cancelled.update(event_id="synthetic-cancelled", status="cancelled", occurred_at=(when + timedelta(minutes=1)).isoformat())
        for line in cancelled["lines"]:
            line["cancelled_quantity"] = line["quantity"]
        events.append(cancelled)
        if scenario == "stale_after_cancel":
            events.append({**deepcopy(base), "event_id": "synthetic-stale-delivery"})
    elif scenario == "state_conflict":
        candidate = deepcopy(base)
        candidate.update(event_id="synthetic-unproved-state-regression", status="pending",
                         occurred_at=(when + timedelta(seconds=1)).isoformat())
        events.append(candidate)
    elif scenario in {"split_shipment", "partial_return"}:
        shipped = deepcopy(base)
        shipped.update(event_id="synthetic-part-shipped", status="partially_shipped", occurred_at=(when + timedelta(minutes=1)).isoformat())
        shipped["lines"][0]["shipped_quantity"] = 1
        events.append(shipped)
        if scenario == "partial_return":
            returned = deepcopy(shipped)
            returned.update(event_id="synthetic-part-returned", status="partially_returned", occurred_at=(when + timedelta(minutes=2)).isoformat())
            returned["lines"][0]["returned_quantity"] = 1
            events.append(returned)
    elif scenario == "unmatched_variant":
        events[0]["lines"][0]["variant_id"] = "SYNTHETIC-UNMATCHED-VARIANT"
    elif scenario == "shared_component":
        bundle = events[0]["lines"][0]
        bundle.update(seller_sku="SYNTHETIC-BUNDLE", variant_id=None, listing_id=None)
        single = deepcopy(bundle)
        single.update(external_line_id="SYNTHETIC-SINGLE-LINE", seller_sku="SYNTHETIC-SINGLE", quantity=1)
        events[0]["lines"].append(single)
    elif scenario == "unknown_status":
        events[0]["status"] = "unknown"
    return [validate_event(event) for event in events]


async def run_demo(store, owner_id, channel, seller_id, scenario):
    events = scenario_events(channel, seller_id, scenario)
    await store.require_account(owner_id, channel, seller_id)
    if scenario == "shared_component":
        for sku, units in (("SYNTHETIC-BUNDLE", 2), ("SYNTHETIC-SINGLE", 1)):
            await store.put_mapping(owner_id, {"channel": channel, "seller_id": seller_id, "seller_sku": sku,
                                    "mezan_product_id": sku, "variant_id": None, "listing_id": None,
                                    "components": [{"component_sku": "SYNTHETIC-SHARED", "units": units}]})
    outcomes = []
    for event in events:
        result = await store.ingest(owner_id, event)
        outcomes.append(result["outcome"])
    overview = await store.overview(owner_id)
    return {**overview, "outcomes": outcomes, "scenario": scenario,
            "simulation_scope": "provider_fixture_and_core_journey; no_live_provider_evidence"}
