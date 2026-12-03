"""Read-only My Products workspace projection for operations monitoring.

This route deliberately reuses the canonical employee supplier/preparation
workspace builder so the monitoring screen can render the same information
architecture as «إدارة منتجاتي» without exposing any workflow mutation route.
"""
from __future__ import annotations

from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Query

from employees_v2_routes import EMPLOYEES
from mobile_app_permissions import mobile_app_access_for_user
from preparation_supplier_dispatch import _employee_workspace

MONITORING_PERMISSION = "app.page.operations_monitoring"


def _text(value: Any) -> str:
    return str(value or "").strip()


def monitored_work_account_id(employee: dict[str, Any]) -> str:
    """Use the login identity that preparation assignment and My Products use."""
    return _text(employee.get("account_user_id")) or _text(employee.get("id"))


async def _monitoring_owner_scope(
    db: Any,
    user: dict[str, Any],
) -> str:
    access = await mobile_app_access_for_user(db, user)
    if MONITORING_PERMISSION not in set(access.get("permissions") or []):
        raise HTTPException(
            status_code=403,
            detail={"code": "mobile_operations_monitoring_permission_required"},
        )
    role = _text(user.get("role")).casefold()
    owner_id = (
        _text(user.get("id"))
        if role == "owner" or user.get("is_owner") is True
        else _text(user.get("created_by"))
    )
    if not owner_id:
        raise HTTPException(
            status_code=403,
            detail={"code": "mobile_owner_scope_required"},
        )
    return owner_id


async def _resolve_monitored_employee(
    db: Any,
    *,
    owner_id: str,
    employee_id: str,
) -> dict[str, Any] | None:
    """Resolve a real employee or the merchant owner synthetic monitoring row.

    The monitoring summary intentionally exposes the owner as a preparation
    card even when the owner does not have a duplicate Employees V2 record.
    Detail/workspace reads must resolve that same synthetic identity instead of
    returning employee_not_found.
    """
    employee = await db[EMPLOYEES].find_one(
        {"user_id": owner_id, "id": employee_id},
        {"_id": 0, "id": 1, "account_user_id": 1, "display_name": 1,
         "job_title": 1, "department": 1, "status": 1},
    )
    if employee:
        return employee
    if _text(employee_id) != _text(owner_id):
        return None
    owner = await db.users.find_one(
        {"id": owner_id},
        {"_id": 0, "id": 1, "name": 1, "display_name": 1, "email": 1},
    )
    if not owner:
        return None
    return {
        "id": owner_id,
        "display_name": (
            _text(owner.get("display_name"))
            or _text(owner.get("name"))
            or _text(owner.get("email"))
            or "مالك المتجر"
        ),
        "status": "active",
        "synthetic_owner": True,
    }


def make_mobile_employee_monitoring_workspace_router(
    db: Any,
    current_user: Callable[..., Any],
) -> APIRouter:
    router = APIRouter(
        prefix="/mobile/operations-monitoring",
        tags=["mobile-operations-monitoring"],
    )

    async def progress_target(employee_id: str, user: dict) -> tuple[str, str]:
        owner_id = await _monitoring_owner_scope(db, user)
        employee = await _resolve_monitored_employee(db, owner_id=owner_id, employee_id=employee_id)
        if not employee:
            raise HTTPException(status_code=404, detail={"code": "employee_not_found"})
        return owner_id, monitored_work_account_id(employee)

    @router.get("/preparation/{employee_id}/progress-count")
    async def employee_progress_count(employee_id: str, user: dict = Depends(current_user)) -> dict[str, Any]:
        owner_id, account_id = await progress_target(employee_id, user)
        from preparation_progress_counts import progress_count
        result = await progress_count(db, user_id=owner_id, employee_id=account_id)
        return {**result, "target_employee_id": employee_id}

    @router.get("/preparation/{employee_id}/progress-card-counts")
    async def employee_progress_card_counts(employee_id: str, user: dict = Depends(current_user)) -> dict[str, Any]:
        owner_id, account_id = await progress_target(employee_id, user)
        from preparation_stage_card_counts import progress_stage_card_counts
        result = await progress_stage_card_counts(db, user_id=owner_id, employee_id=account_id)
        return {**result, "target_employee_id": employee_id}

    @router.get("/preparation/{employee_id}/progress-day-counts")
    async def employee_progress_day_counts(
        employee_id: str,
        after: str = Query("", pattern=r"^$|^\d{4}-\d{2}-\d{2}$|^__unknown__$"),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        owner_id, account_id = await progress_target(employee_id, user)
        from preparation_progress_counts import progress_day_counts
        result = await progress_day_counts(db, user_id=owner_id, employee_id=account_id, after=after)
        return {**result, "target_employee_id": employee_id}

    @router.get("/preparation/{employee_id}/progress-days")
    async def employee_progress_days(employee_id: str, user: dict = Depends(current_user)) -> dict[str, Any]:
        owner_id, account_id = await progress_target(employee_id, user)
        from preparation_section_reads import progress_days
        return await progress_days(db, user_id=owner_id, employee_id=account_id,
                                   date_basis="employee_assigned_at")

    @router.get("/preparation/{employee_id}/progress-workspace")
    async def employee_progress_workspace(employee_id: str, day: str = Query(pattern=r"^\d{4}-\d{2}-\d{2}$|^__unknown__$"), after: str = Query("", max_length=512), supplier_dates: bool = False, confirmed_counts: bool = False, user: dict = Depends(current_user)) -> dict[str, Any]:
        owner_id, account_id = await progress_target(employee_id, user)
        if supplier_dates:
            from preparation_supplier_progress import supplier_progress_workspace
            return await supplier_progress_workspace(db, user_id=owner_id, employee_id=account_id, day=day, after=after, confirmed_counts=confirmed_counts)
        from preparation_section_reads import progress_workspace
        return await progress_workspace(db, user_id=owner_id, employee_id=account_id, day=day, after=after,
                                        date_basis="employee_assigned_at")

    @router.get("/preparation/{employee_id}/workspace")
    async def employee_workspace(
        employee_id: str,
        received_only: bool = False,
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        owner_id = await _monitoring_owner_scope(db, user)
        employee = await _resolve_monitored_employee(
            db,
            owner_id=owner_id,
            employee_id=employee_id,
        )
        if not employee:
            raise HTTPException(
                status_code=404,
                detail={"code": "employee_not_found"},
            )

        workspace = await _employee_workspace(
            db,
            user_id=owner_id,
            employee_id=monitored_work_account_id(employee),
            limit=100,
            piece_grain=True,
            received_only=received_only,
        )
        return {
            "ok": True,
            "read_only": True,
            "employee": {
                "employee_id": employee_id,
                "employee_name": _text(employee.get("display_name")) or "موظف",
                "status": _text(employee.get("status")) or None,
                "is_owner": bool(employee.get("synthetic_owner")),
            },
            "workspace": workspace,
            "allowed_monitoring_mutations": [],
        }

    return router


__all__ = [
    "_resolve_monitored_employee",
    "monitored_work_account_id",
    "make_mobile_employee_monitoring_workspace_router",
]
