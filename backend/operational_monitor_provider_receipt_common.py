"""Owner and uniqueness checks shared by the two disabled provider readers."""
from zoneinfo import ZoneInfo

from accounting_module_contract import accounting_owner_id, is_owner, require_accounting_permission

RIYADH = ZoneInfo("Asia/Riyadh")


class _Review(ValueError):
    pass


def _require(condition, code="statement_conflict"):
    if not condition:
        raise _Review(code)


async def _one(collection, query, *, optional=False, projection=None):
    rows = await collection.find(query, projection, max_time_ms=1500).limit(2).to_list(2)
    if not rows and optional:
        return None
    _require(len(rows) == 1, "statement_ambiguous" if rows else "statement_evidence_missing")
    return rows[0]


async def _authorized(db, owner, *, journal=False):
    user = await _one(db.users, {"id": owner}, optional=True,
                      projection={"id": 1, "role": 1, "is_active": 1, "accounting_permissions": 1})
    if (not user or user.get("is_active") is not True or not is_owner(user)
            or accounting_owner_id(user) != owner):
        raise PermissionError
    require_accounting_permission(user, "accounting.movements.view")
    require_accounting_permission(user, "accounting.settlements.view")
    if journal:
        require_accounting_permission(user, "accounting.journals_reports.view")
