"""Resumable fixed synthetic journey. Every provider client uses MockTransport.

Only proposal pools and lab-run records are writable. Official connection
evidence is observed for comparison, never created or upgraded by simulation.
"""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from .contract import CHANNELS, ContractError, ReviewConflict, identity, text
from .journey import prepare_journey
from .lab_fixtures import build_lab_input, lab_balance_snapshot, read_synthetic_fixture
from .proposals import ProposalStore, ZERO_EFFECTS
from .readonly import CONNECTIONS

LAB_RUNS = "marketplace_hub_proposal_lab_runs_v1"
LAB_ID = "synthetic_shared_last_piece_v1"
SHARED = "SYNTHETIC-SHARED"


def _public_journey(journey):
    result = {key: deepcopy(journey.get(key)) for key in (
        "mode", "channel", "native_source_version", "native_read_complete", "native_gaps", "native_country_evidence", "summary")}
    result.update(operational_effect=False, authorization_proven=False, orders=[])
    for order in journey["orders"]:
        result["orders"].append({key: deepcopy(order.get(key)) for key in (
            "source_key", "external_order_id", "package_id", "match_status", "hold_reasons", "lifecycle", "matching", "impact", "provenance", "totals", "native_evidence")})
    return result


class ProposalLab:
    def __init__(self, db):
        self.db, self.store = db, ProposalStore(db)

    async def latest(self, owner_id):
        owner_id = text(owner_id)
        row = await self.db[LAB_RUNS].find_one({"_id": identity(owner_id, LAB_ID), "owner_id": owner_id})
        return deepcopy(row.get("result")) if row and row.get("status") == "completed" else None

    async def run(self, owner_id):
        owner_id = text(owner_id)
        collection = self.db[LAB_RUNS]
        key = identity(owner_id, LAB_ID)
        current = await collection.find_one({"_id": key, "owner_id": owner_id})
        if current and current.get("status") == "completed":
            return {**deepcopy(current["result"]), "replayed": True}
        if current is None:
            try:
                await collection.insert_one({"_id": key, "owner_id": owner_id, "status": "running", "steps": {}})
            except DuplicateKeyError:
                pass
        token, now = uuid4().hex, datetime.now(timezone.utc)
        selector = {"_id": key, "owner_id": owner_id, "status": "running"}
        acquired = await collection.find_one_and_update({**selector, "$or": [
            {"run_token": {"$exists": False}}, {"run_until": {"$lte": now}}]},
            {"$set": {"run_token": token, "run_until": now + timedelta(seconds=60)}}, return_document=ReturnDocument.AFTER)
        if not acquired:
            finished = await self.latest(owner_id)
            if finished:
                return {**finished, "replayed": True}
            raise ReviewConflict("proposal_lab_in_progress")
        selector["run_token"] = token
        steps = deepcopy(acquired.get("steps", {}))

        async def guard():
            if not await collection.find_one({**selector, "run_until": {"$gt": datetime.now(timezone.utc)}}):
                raise ReviewConflict("proposal_lab_generation_changed")

        async def checkpoint(name, value):
            await guard()
            changed = await collection.update_one(selector, {"$set": {f"steps.{name}": value}})
            if changed.matched_count != 1:
                raise ReviewConflict("proposal_lab_generation_changed")
            steps[name] = deepcopy(value)

        try:
            official_before = await self.db[CONNECTIONS].find({"owner_id": owner_id}).sort("_id", 1).to_list(length=4)
            native = {channel: await read_synthetic_fixture(channel) for channel in CHANNELS}
            inputs = {channel: build_lab_input(channel, native[channel]) for channel in CHANNELS}
            journeys = {channel: prepare_journey(channel, native_preview=native[channel], **inputs[channel]) for channel in CHANNELS}
            if any(len(journeys[channel]["allocator_requests"]) != 1 or journeys[channel]["orders"][0]["match_status"] != "matched" for channel in CHANNELS):
                raise ContractError("proposal_lab_matching_unproven")
            requests = {channel: journeys[channel]["allocator_requests"][0] for channel in CHANNELS}
            await guard()
            await self.store.seed_pool(owner_id, LAB_ID, lab_balance_snapshot())
            if "initial" not in steps:
                await guard()
                await asyncio.gather(*(self.store.propose(owner_id, LAB_ID, requests[channel]) for channel in CHANNELS))
                await checkpoint("initial", await self.store.overview(owner_id, LAB_ID))
            initial = steps["initial"]
            winners = [order for order in initial["orders"] if order["proposal_status"] == "allocated"
                       and any(part["component_sku"] == SHARED and part["required_units"] == 1 for part in order["claim_demands"])]
            if len(winners) != 1:
                raise ContractError("proposal_lab_capacity_invariant")
            winner = winners[0]["channel"]
            if "after_duplicate" not in steps:
                await guard()
                outcomes = await asyncio.gather(*(self.store.propose(owner_id, LAB_ID, requests[channel]) for channel in CHANNELS))
                if any(row["outcome"] != "duplicate" for row in outcomes):
                    raise ContractError("proposal_lab_replay_invariant")
                await checkpoint("after_duplicate", await self.store.overview(owner_id, LAB_ID))
            cancellation = prepare_journey(winner, native_preview=native[winner],
                **build_lab_input(winner, native[winner], revision=2, cancel_shared=True))
            if len(cancellation["allocator_requests"]) != 1 or cancellation["orders"][0]["match_status"] != "matched":
                raise ContractError("proposal_lab_cancellation_unproven")
            if "after_partial_cancel" not in steps:
                await guard()
                request = cancellation["allocator_requests"][0]
                await self.store.propose(owner_id, LAB_ID, request)
                await self.store.propose(owner_id, LAB_ID, request)
                await checkpoint("after_partial_cancel", await self.store.overview(owner_id, LAB_ID))
            retry_channel = next(channel for channel in CHANNELS if channel != winner)
            retried = prepare_journey(retry_channel, native_preview=native[retry_channel],
                **build_lab_input(retry_channel, native[retry_channel], revision=2))
            if "after_retry" not in steps:
                await guard()
                request = retried["allocator_requests"][0]
                await self.store.propose(owner_id, LAB_ID, request)
                await self.store.propose(owner_id, LAB_ID, request)
                await checkpoint("after_retry", await self.store.overview(owner_id, LAB_ID))
            native_only = [prepare_journey(channel, inputs[channel]["seller_id"], native[channel], inputs[channel]["mappings"],
                approved_context=inputs[channel]["approved_context"]) for channel in CHANNELS]
            official_after = await self.db[CONNECTIONS].find({"owner_id": owner_id}).sort("_id", 1).to_list(length=4)
            result = {"mode": "synthetic_proposal_lab", "synthetic": True, "operational_effect": False,
                      "authorization_proven": False, "effects": dict(ZERO_EFFECTS), "replayed": False,
                      "winner_channel": winner, "retry_channel": retry_channel,
                      "readonly_evidence_unchanged": official_before == official_after,
                      **steps, "journeys": [_public_journey(journeys[channel]) for channel in CHANNELS],
                      "native_only": [_public_journey(value) for value in native_only],
                      "partial_cancellation": _public_journey(cancellation)}
            await guard()
            changed = await collection.update_one(selector, {"$set": {"status": "completed", "result": result},
                                                             "$unset": {"run_token": "", "run_until": ""}})
            if changed.modified_count != 1:
                raise ReviewConflict("proposal_lab_generation_changed")
            return result
        finally:
            await collection.update_one({"_id": key, "owner_id": owner_id, "run_token": token},
                                        {"$unset": {"run_token": "", "run_until": ""}})
