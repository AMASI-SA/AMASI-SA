"""Owner-only summaries of the existing native order-review verification.

Economic rules stay in operational_workspace_order_issues.review_groups.
This adapter counts its identified orders, keeps unknown references separate,
and links back to the unchanged native resource drill-down. No posting calls.
"""
import asyncio
from collections import OrderedDict
from time import monotonic

NATIVE_CATEGORIES = {"orders": None, "providers": "provider", "shipping": "courier",
                     "drivers": "store_driver", "bank_transfers": "bank"}


class SummaryCache:
    def __init__(self):
        self.preparation = asyncio.Lock()
        self.entries = OrderedDict()

    def get(self, key):
        entry = self.entries.get(key)
        if entry and monotonic() - entry[0] < 45:
            self.entries.move_to_end(key)
            return entry[1]
        self.entries.pop(key, None)
        return None

    def save(self, key, value):
        self.entries[key] = monotonic(), value
        while len(self.entries) > 4:
            self.entries.popitem(last=False)


def summarize_packets(packets):
    parties, all_orders, by_kind = [], set(), {}
    for party in packets["parties"]:
        orders = {item["order_id"] for item in party["pending_order_details"]}
        all_orders.update(orders)
        by_kind.setdefault(party["kind"], set()).update(orders)
        parties.append({key: party[key] for key in ("kind", "id", "name")} | {
            "identified_count": len(orders), "unidentified_count": party["unidentified"]})
    return {"parties": parties, "available": len(all_orders),
            "available_by_kind": {kind: len(ids) for kind, ids in by_kind.items()},
            "as_of": packets["as_of"], "started_at": packets["started_at"]}


async def native_order_parties(db, principal, scope, cache, category):
    from operational_balance_access import load_access
    from operational_balance_store import digest, fail
    from operational_financial_activity_runtime import prepare_in_thread
    from operational_financial_position_state import read_financial_position_state
    from operational_state_pages import read_view
    from operational_workspace_order_issues import authorized_names, review_groups, source_key
    if category not in NATIVE_CATEGORIES:
        raise ValueError("invalid native order review category")

    async def load():
        actor, owner, source = await scope(db, principal, "workspace")
        if source != "mezan2" or actor.get("role") != "owner" or actor.get("id") != owner:
            fail("operational_monitor_owner_required", "إدارة المراقبة متاحة للمالك فقط", 403)
        policy = await load_access(db, actor, owner)
        return actor, owner, policy

    actor, owner, policy = await load()
    identity = actor["id"], owner, policy.version, policy.owner_override
    names = await authorized_names(db, owner, policy, None, None)
    marker = await read_view(db, {"_id": owner, "owner_id": owner},
                             {"revision": 1, "engine.as_of": 1, "started_at": 1})
    def key(state):
        return identity, source_key(state), tuple(sorted(names.items()))
    result = cache.get(key(marker or {}))
    if result is None:
        async with cache.preparation:
            result = cache.get(key(marker or {}))
            if result is None:
                state = await read_financial_position_state(db, owner)
                packets = await prepare_in_thread(review_groups, state, names, policy.owner_override)
                result = await prepare_in_thread(summarize_packets, packets)
                cache.save(key(state), result)
    current_actor, current_owner, current_policy = await load()
    if identity != (current_actor["id"], current_owner, current_policy.version, current_policy.owner_override):
        fail("operational_access_changed", "تغيرت صلاحياتك؛ أعد فتح الصفحة", 409)
    if not result.get("as_of"):
        fail("operational_monitor_native_snapshot_unavailable", "لا توجد لقطة تحقق محفوظة متاحة بعد", 503)
    kind = NATIVE_CATEGORIES[category]
    return {"category": category, "parties": [p for p in result["parties"] if not kind or p["kind"] == kind],
            "available": result["available"] if not kind else result["available_by_kind"].get(kind, 0),
            "as_of": result["as_of"], "started_at": result["started_at"],
            "session_scope": digest([owner, actor["id"]]), "actor_id": actor["id"], "permission_version": policy.version,
            "financial_posting_performed": False}
