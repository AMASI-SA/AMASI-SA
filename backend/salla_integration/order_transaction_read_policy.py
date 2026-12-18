"""Default-paused transactions; a verified operator epoch permits one binding.

Configuration is set only after a real current-owner/store order_id GET succeeds.
It is not an OAuth scope, a token or permission to post a financial entry.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import hmac
import json
import os
import re

GRANT_ENV = "MEZAN_SALLA_ORDER_TRANSACTIONS_READ_GRANT"
BLOCK_FIELD = "order_transactions_read_block_v1"
GRANT_RE = re.compile(r"v1:([0-9a-f]{64}):([0-9a-f]{32})")
ID_RE = re.compile(r"[1-9][0-9]{0,19}")
FIELDS = {name: 1 for name in (
    "_id", "user_id", "store_id", "merchant_binding_key", "status", "scope",
    "token_revision", BLOCK_FIELD,
)}


class ReadPolicyUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class OrderTransactionReadGrant:
    owner: str
    binding_sha256: str
    grant_sha256: str
    selector: dict


def binding_fingerprint(owner, binding):
    if (not isinstance(owner, str) or not owner or owner != owner.strip()
            or len(owner) > 200 or not isinstance(binding, dict)
            or binding.get("user_id") != owner or binding.get("status") != "connected"
            or type(binding.get("store_id")) not in (str, int)
            or not isinstance(binding.get("scope"), str)
            or len(binding["scope"]) > 8192):
        return None
    merchant = str(binding["store_id"])
    scopes = sorted(set(binding["scope"].split()))
    if (not ID_RE.fullmatch(merchant) or binding.get("merchant_binding_key") != merchant
            or "transactions.read" not in scopes or len(scopes) > 128):
        return None
    value = {"schema": 1, "owner": owner, "merchant": merchant, "scopes": scopes}
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _configured_grant():
    value = os.environ.get(GRANT_ENV, "")
    match = GRANT_RE.fullmatch(value)
    return (match[1], sha256(value.encode()).hexdigest()) if match else None


def _bounded_order_query(path, params):
    if (path != "/transactions" or not isinstance(params, dict)
            or set(params) - {"order_id", "page", "per_page"}
            or type(params.get("order_id")) not in (str, int)
            or not ID_RE.fullmatch(str(params["order_id"]))):
        return False
    return all(type(params.get(key, default)) is int
               and 1 <= params.get(key, default) <= maximum
               for key, default, maximum in (("page", 1, 3), ("per_page", 15, 100)))


async def authorize_order_transaction_read(db, owner, path, params):
    configured = _configured_grant()
    if configured is None or not _bounded_order_query(path, params):
        return None  # Preserve the incident stop before Mongo, OAuth or HTTP.
    try:
        actor = await db.users.find_one({"id": owner}, {
            "_id": 0, "id": 1, "role": 1, "disabled": 1,
            "is_active": 1, "deleted_at": 1,
        })
        if (not actor or actor.get("id") != owner or actor.get("role") != "owner"
                or actor.get("disabled") or actor.get("is_active") is False
                or actor.get("deleted_at")):
            return None
        rows = await db.salla_integrations.find({"user_id": owner}, FIELDS).limit(2).to_list(2)
        if len(rows) != 1:
            return None
        binding = rows[0]
        fingerprint = binding_fingerprint(owner, binding)
        if fingerprint is None or not hmac.compare_digest(fingerprint, configured[0]):
            return None
        marker = binding.get(BLOCK_FIELD)
        if marker is not None:
            if (not isinstance(marker, dict) or set(marker) != {"schema", "grant_sha256", "status_code"}
                    or type(marker.get("schema")) is not int or marker["schema"] != 1
                    or marker.get("status_code") != 403
                    or not isinstance(marker.get("grant_sha256"), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", marker["grant_sha256"])
                    or hmac.compare_digest(marker["grant_sha256"], configured[1])):
                return None
        if "_id" not in binding:
            return None
        selector = {name: binding[name] for name in (
            "_id", "user_id", "store_id", "merchant_binding_key", "scope", "status",
        )}
        # Credential rotation does not prove a permission change. A denial
        # must close this same binding/epoch even if tokens rotate in flight.
        selector[BLOCK_FIELD] = binding[BLOCK_FIELD] if BLOCK_FIELD in binding else {"$exists": False}
        return OrderTransactionReadGrant(owner, fingerprint, configured[1], selector)
    except Exception:
        raise ReadPolicyUnavailable("Salla transaction read authorization unavailable") from None


def same_grant(first, second):
    return (isinstance(first, OrderTransactionReadGrant)
            and isinstance(second, OrderTransactionReadGrant)
            and first.owner == second.owner
            and hmac.compare_digest(first.binding_sha256, second.binding_sha256)
            and hmac.compare_digest(first.grant_sha256, second.grant_sha256))


async def deny_order_transaction_grant(db, context):
    """A real endpoint denial closes this epoch across replicas, without OAuth.

    No upsert. Exact binding/previous-marker CAS prevents a late
    response from overwriting a newer binding or another denial observation.
    Token rotation alone cannot reopen a successfully persisted denial.
    """
    configured = _configured_grant()
    if not isinstance(context, OrderTransactionReadGrant) or configured is None:
        return False
    if not hmac.compare_digest(configured[1], context.grant_sha256):
        return False
    try:
        result = await db.salla_integrations.update_one(context.selector, {"$set": {
            BLOCK_FIELD: {"schema": 1, "grant_sha256": context.grant_sha256, "status_code": 403},
        }})
        return result.matched_count == 1
    except Exception:
        raise ReadPolicyUnavailable("Salla transaction read denial could not be retained") from None
