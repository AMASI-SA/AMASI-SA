"""Independent browser grants for catalogue observations only."""
from __future__ import annotations

import re

from fastapi import HTTPException

PAGE_ID = "intelligence.competitor_observatory"
WEB_PAGE = {
    "id": PAGE_ID,
    "section": "intelligence",
    "label": "مرصد المنافسين والمنتجات الرابحة",
    "to": "/competitor-observatory",
    "write_label": "إدارة مصادر المرصد وجولاته ومفضلاته",
}
_ROOT = "/api/competitor-observatory"
_RESOURCE = r"[^/]+"
_READ = re.compile(
    rf"{_ROOT}/(?:sources|report|runs|alerts|export[.](?:xlsx|pdf)|"
    rf"products/{_RESOURCE}/{_RESOURCE}/history)"
)
_WRITES = {
    "POST": re.compile(
        rf"{_ROOT}/(?:sources(?:/(?:preview|batch))?|sources/{_RESOURCE}/runs|"
        rf"alerts/{_RESOURCE}/ack|archive/(?:preview|import))"
    ),
    "PATCH": re.compile(
        rf"{_ROOT}/(?:sources/{_RESOURCE}|products/{_RESOURCE}/{_RESOURCE}/flags)"
    ),
}


def enforce_observatory_web_access(modes, path: str, method: str) -> bool:
    """A grant opens only this namespace; unknown operations stay denied."""
    normalized = path.rstrip("/")
    if normalized != _ROOT and not normalized.startswith(_ROOT + "/"):
        return False
    method = method.upper()
    read = method == "GET" and _READ.fullmatch(normalized)
    write = method in _WRITES and _WRITES[method].fullmatch(normalized)
    if not (read or write):
        raise HTTPException(403, detail={"code": "observatory_operation_not_available"})
    mode = modes.get(PAGE_ID)
    if mode not in {"read", "write"} or (write and mode != "write"):
        raise HTTPException(403, detail={"code": "observatory_permission_required"})
    return True


async def observation_scope(db, user: dict, *, write: bool = False) -> str:
    """Bind staff to their server-stored owner, never a request parameter."""
    actor = str(user.get("id") or "").strip()
    role = str(user.get("role") or "").strip().casefold()
    if not actor or user.get("disabled") is True or user.get("is_active") is False or user.get("deleted_at"):
        raise HTTPException(403, detail={"code": "observatory_permission_required"})
    # Native app/reviewer delegations must not become browser owner authority.
    if user.get("_mobile_actor_id") or role in {"meta_reviewer", "store_driver"}:
        raise HTTPException(403, detail={"code": "observatory_permission_required"})
    if role == "owner":
        return actor
    grant = user.get("web_page_access")
    owner_id = str(user.get("created_by") or "").strip()
    if user.get("_session_client") == "amasi_mobile" or not isinstance(grant, dict) or grant.get("owner_id") != owner_id:
        raise HTTPException(403, detail={"code": "observatory_permission_required"})
    rows = grant.get("grants")
    allowed = {"write"} if write else {"read", "write"}
    if not isinstance(rows, list) or not any(
        isinstance(row, dict) and row.get("id") == PAGE_ID and row.get("mode") in allowed
        for row in rows
    ):
        raise HTTPException(403, detail={"code": "observatory_permission_required"})
    owner = await db.users.find_one({"id": owner_id, "role": "owner"}, {
        "_id": 0, "id": 1, "disabled": 1, "is_active": 1, "deleted_at": 1,
    })
    if not owner or owner.get("disabled") is True or owner.get("is_active") is False or owner.get("deleted_at"):
        raise HTTPException(403, detail={"code": "observatory_owner_unavailable"})
    return owner_id
