"""Authority for a configured Easy Mode owner's older expired duplicate."""
from __future__ import annotations

from datetime import datetime, timezone
import os
import re
from typing import Optional

BINDING_FIELDS = {
    "_id": 1, "user_id": 1, "store_id": 1, "status": 1, "install_mode": 1,
    "created_at": 1, "updated_at": 1, "expires_at": 1, "merchant_binding_key": 1,
}


async def resolve_owner_user_id(db, *, session=None) -> tuple[Optional[str], Optional[str]]:
    """Resolve only the explicitly configured, unique Easy Mode owner."""
    target_email = (os.environ.get("SALLA_OWNER_EMAIL") or "").strip()
    if not target_email:
        return None, None
    kwargs = {"session": session} if session is not None else {}
    owners = await db.users.find(
        {"email": {"$regex": f"^{re.escape(target_email)}$", "$options": "i"}},
        {"id": 1, "email": 1, "role": 1, "is_owner": 1},
        **kwargs,
    ).limit(2).to_list(length=2)
    if len(owners) != 1:
        return None, None
    owner = owners[0]
    if not (owner.get("role") == "owner" or owner.get("is_owner") is True):
        return None, None
    user_id = owner.get("id")
    if not isinstance(user_id, str) or not user_id.strip():
        return None, None
    return user_id, owner["email"]


def _utc(value):
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


async def select_merchant_binding(db, rows, owner, *, session=None, for_write=False):
    """Return a unique binding, or the configured owner over a proven predecessor.

    Webhook callers have only the merchant identity and pass owner=None.
    Calls with a pinned owner can never select a different account.
    """
    if len(rows) == 1:
        row_owner = rows[0].get("user_id")
        return rows[0] if row_owner and (owner is None or row_owner == owner) else None
    if len(rows) != 2:
        return None
    if owner is None:
        active = [row for row in rows if row.get("status") == "connected"]
        if len(active) != 1 or not active[0].get("user_id"):
            return None
        owner = active[0]["user_id"]
    current = next((row for row in rows if row.get("user_id") == owner), None)
    if current is None:
        return None
    former = rows[1] if current is rows[0] else rows[0]
    if (former.get("user_id") in (None, "", owner)
            or former.get("status") != "needs_reauth"
            or former.get("merchant_binding_key") is not None
            or current.get("install_mode") != "easy_mode"
            or former.get("install_mode") != "easy_mode"
            or current.get("status") not in (
                ("connected", "needs_reauth") if for_write else ("connected",)
            )):
        return None
    activated = _utc(current.get("created_at"))
    last_changed = _utc(former.get("updated_at"))
    expired = _utc(former.get("expires_at"))
    if (None in (activated, last_changed, expired)
            or max(last_changed, expired) >= activated
            or activated > datetime.now(timezone.utc)):
        return None
    configured_owner, _ = await resolve_owner_user_id(db, session=session)
    return current if configured_owner == owner else None


async def verified_merchant_owner(db, merchant_values):
    """Use the same bounded merchant authority at webhook receipt and payment replay."""
    if not merchant_values:
        return None
    rows = await db.salla_integrations.find(
        {"store_id": {"$in": merchant_values}}, BINDING_FIELDS, max_time_ms=1500,
    ).limit(3).to_list(3)
    binding = await select_merchant_binding(db, rows, owner=None)
    return binding["user_id"] if binding else None
