"""Authorized month reads, stable ten-row pages and explicit report closing."""
from copy import deepcopy
from typing import Literal

from fastapi import Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from operational_balance_store import AUTHORIZATION_GUARD, STATES, audit, digest, fail, mutate, now, remember, replay
from operational_driver_monthly import (
    build_month, day_at, driver_monthly_rows, month_days, page_entries, public_month,
)
from operational_driver_monthly_archive import ROOT, load_archive, month_sequence, references, stage_archive
from operational_financial_activity_runtime import prepare_in_thread
from operational_financial_position_state import require_current_snapshot
from operational_visible_report_read import run_visible_report_read


class CloseMonth(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: str = Field(min_length=8, max_length=160)
    expected_revision: int = Field(ge=0, strict=True)
    snapshot_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_session_scope: str = Field(pattern=r"^[a-f0-9]{64}$")


def _selected(resources, driver):
    resource = next((row for row in resources if (row["kind"], row["id"]) == ("store_driver", driver)), None)
    if not resource:
        fail("operational_workspace_not_found", "حساب الموصل غير متاح", 404)
    access = resource["access"]
    if not access.get("report") or not access.get("balance") or access.get("movements") != "all":
        fail("operational_report_forbidden", "يتطلب الحساب الشهري صلاحية الرصيد وجميع الحركات والكشف", 403)
    return resource


def _require_complete(state, computed, resource):
    from operational_balance_completeness import apply_table_coverage
    table = {"id": "drivers", "rows": [{"id": "store_driver:" + resource["id"] + ":SAR",
        "name": resource["name"], "receivable": "0.00", "payable": "0.00"}],
        "columns": [], "totals": {}, "notes": []}
    apply_table_coverage([table], computed.get("parties", []),
        list(state.get("engine", {}).get("obligations", {}).values()),
        [*state.get("engine", {}).get("issues", []), *computed.get("issues", [])],
        state.get("engine", {}).get("facts", {}), currency="SAR",
        as_of=state.get("engine", {}).get("as_of"),
        delivery_register=state.get("engine", {}).get("delivery_register"))
    row = next(row for row in table["rows"] if row["id"] == "store_driver:" + resource["id"] + ":SAR")
    if (state.get("status") not in {"active", "frozen"} or not state.get("started_at")
            or not row["complete"] or table.get("unassigned_order_details")):
        fail("operational_driver_month_source_incomplete", "توجد بيانات مالية غير مكتملة؛ طابق المصدر قبل الحساب أو الإقفال", 409)


def _archive_list(refs, models):
    return [{"month": month, "status": "closed", "snapshot_id": refs[month]["snapshot_id"],
        "closing_net": models[month]["closing"]["net"], "closed_at": refs[month]["closed_at"]}
        for month in sorted(refs, reverse=True)]


def _visible_rows(model, policy):
    result = deepcopy(model)
    private = {"note", "source_label", "from_name", "to_name", "reference", "customer_name", "counterparty_name",
               "order_number", "order_id"}
    for row in result["items"]:
        related = row.pop("_reference_resources", [])
        if any(not policy.can_reference(item["kind"], item["id"]) for item in related):
            for key in private:
                row.pop(key, None)
    result.pop("source_rows", None)
    return result


def install_driver_monthly_routes(router, db, current_user, checked_read, load):
    """The existing workspace adapter supplies all fresh scope/access checks."""
    async def read_model(user, driver, requested_month=None, *, internal=False, archive_only=False):
        current_month = day_at(now())[:7]
        selected_month = requested_month or current_month
        month_days(selected_month)

        def project(actor, owner, policy, state, resources, computed):
            resource = _selected(resources, driver)
            refs = references(state, driver)
            if selected_month not in refs and not archive_only:
                _require_complete(state, computed, resource)
                rows = driver_monthly_rows(state, computed, resource, policy, require_complete=True)
            else:
                rows = None
            return {"actor": actor, "owner": owner, "policy": policy, "state": state,
                    "resource": resource, "rows": rows, "refs": refs}

        data = await checked_read(user, project, selected_resource=("store_driver", driver))
        owner, actor, state, policy = (data[key] for key in ("owner", "actor", "state", "policy"))
        archives = {}
        for month, ref in sorted(data["refs"].items()):
            month_days(month)
            archives[month] = await load_archive(db, owner, driver, month, ref, include_rows=False)
        if archive_only:
            model = {"driver_id": driver, "revision": state["revision"], "session_scope": digest([owner, actor["id"]])}
        elif selected_month in archives:
            archives[selected_month] = await load_archive(db, owner, driver, selected_month, data["refs"][selected_month])
            model = deepcopy(archives[selected_month])
            model.update(session_scope=digest([owner, actor["id"]]), can_print=data["resource"]["access"].get("print", False))
        else:
            previous = [month for month in archives if month < selected_month]
            predecessor = await load_archive(db, owner, driver, max(previous), data["refs"][max(previous)]) if previous else None
            if previous:
                archives[max(previous)] = predecessor
            model = await prepare_in_thread(build_month, data["rows"], driver_id=driver,
                name=data["resource"]["name"], month=selected_month, revision=state["revision"],
                as_of=state.get("engine", {}).get("as_of"), started_at=state.get("started_at"),
                session_scope=digest([owner, actor["id"]]), current_month=current_month,
                predecessor=predecessor, can_print=data["resource"]["access"].get("print", False))
            model["can_close"] = model["can_close"] and policy.can_operation("courier.review")
            await require_current_snapshot(db, owner, state)
        model["archive"] = _archive_list(data["refs"], archives)
        eligible, archive_blocker = [], None
        if not archive_only and selected_month == current_month and state.get("started_at"):
            for month in month_sequence(day_at(state["started_at"])[:7], current_month):
                if month == current_month:
                    break
                if month in data["refs"]:
                    continue
                if month_days(month)[1] >= day_at(state["engine"]["as_of"]):
                    archive_blocker = {"month": month, "code": "operational_driver_month_cutoff_not_covered"}
                    break
                eligible.append(month)
        model["can_rollover"] = bool(eligible and policy.can_operation("courier.review"))
        model["rollover_months"] = eligible
        model["archive_blocker"] = archive_blocker
        final_actor, final_owner, _, final_policy = await load(user)
        _selected([{**data["resource"], "access": final_policy.resource("store_driver", driver)}], driver)
        if (actor["id"], owner, policy.version, policy.owner_override) != (
                final_actor["id"], final_owner, final_policy.version, final_policy.owner_override):
            fail("operational_access_changed", "تغيرت الصلاحيات؛ أعد فتح الحساب", 409)
        data.update(model=model, archives=archives, current_month=current_month)
        return data if internal else _visible_rows(model, final_policy)

    @router.get("/workspace/courier-months/{driver_id}")
    async def account(request: Request, driver_id: str,
                      month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"), user=Depends(current_user)):
        model = await run_visible_report_read(request, lambda: read_model(user, driver_id, month))
        return public_month(model)

    @router.get("/workspace/courier-months/{driver_id}/entries")
    async def entries(request: Request, driver_id: str, month: str = Query(pattern=r"^\d{4}-\d{2}$"),
                      kind: Literal["ledger", "entitlement", "cash"] = "ledger",
                      snapshot_id: str = Query(pattern=r"^[a-f0-9]{64}$"),
                      expected_revision: int = Query(ge=0), cursor: str | None = Query(default=None, max_length=2048),
                      user=Depends(current_user)):
        async def read_page():
            data = await read_model(user, driver_id, month, internal=True)
            model = data["model"]
            if model["snapshot_id"] != snapshot_id or model["revision"] != expected_revision:
                fail("operational_driver_month_snapshot_changed", "تغير الحساب؛ أعد قراءة الملخص قبل التفاصيل", 409)
            visible = _visible_rows(model, data["policy"])
            return await prepare_in_thread(page_entries, visible, kind, cursor,
                digest([data["owner"], data["actor"]["id"], data["policy"].version, data["policy"].owner_override]))
        return await run_visible_report_read(request, read_page)

    @router.get("/workspace/courier-months/{driver_id}/archive")
    async def archive(request: Request, driver_id: str, user=Depends(current_user)):
        data = await run_visible_report_read(request, lambda: read_model(user, driver_id, internal=True, archive_only=True))
        return {"driver_id": driver_id, "session_scope": data["model"]["session_scope"], "items": data["model"]["archive"]}

    async def save_closings(user, driver, payload, data, models, *, action, blocker=None):
        actor, owner, policy = (data[key] for key in ("actor", "owner", "policy"))
        if payload.expected_session_scope != digest([owner, actor["id"]]):
            fail("operational_actor_scope_changed", "تغير ارتباط الحساب؛ أعد فتح الحساب", 409)
        policy.require_operation("courier.review")
        command = {**payload.model_dump(), "driver_id": driver}
        staged = {}
        previous_guard = AUTHORIZATION_GUARD.get()

        async def guard():
            if previous_guard is not None:
                await previous_guard()
            current_actor, current_owner, _, current = await load(user)
            if (current_actor["id"], current_owner) != (actor["id"], owner):
                fail("operational_actor_scope_changed", "تغير ارتباط الحساب؛ أعد فتح الحساب", 409)
            current.require_operation("courier.review")
            access = current.resource("store_driver", driver)
            if (current.version, current.owner_override) != (policy.version, policy.owner_override):
                fail("operational_access_changed", "تغيرت الصلاحيات؛ أعد فتح الحساب", 409)
            if not access.get("report") or not access.get("balance") or access["movements"] != "all":
                fail("operational_report_forbidden", "لم تعد صلاحية إقفال هذا الحساب متاحة", 403)

        async def operation(state):
            replayed = replay(state, action, command)
            if replayed:
                return replayed
            if data["model"]["snapshot_id"] != payload.snapshot_id:
                fail("operational_driver_month_snapshot_changed", "تغير الحساب؛ أعد قراءة الملخص قبل الإقفال", 409)
            current_refs = references(state, driver)
            # A retry after a lost response is reconciled from the immutable close.
            if models and all(model["month"] in current_refs and
                    current_refs[model["month"]]["snapshot_id"] == model["snapshot_id"] for model in models):
                return {"status": "closed", "driver_id": driver, "revision": state["revision"],
                    "closed": [{"month": model["month"], "snapshot_id": model["snapshot_id"]} for model in models],
                    "already_closed": True, "archive_blocker": blocker}
            if (state.get("revision") != payload.expected_revision or state.get("revision") != data["state"]["revision"]
                    or references(state, driver) != data["refs"]):
                fail("operational_driver_month_snapshot_changed", "تغيرت الأرصدة؛ أعد قراءة الحساب قبل الإقفال", 409)
            if not models:
                return {"status": "unchanged", "driver_id": driver, "revision": state["revision"],
                        "closed": [], "already_closed": True, "archive_blocker": blocker}
            at = now()
            for model in models:
                if not model.get("complete") or not model.get("can_close") or model["month"] in current_refs:
                    fail("operational_driver_month_close_unavailable", "لا يمكن إقفال شهر غير مكتمل أو سبق إقفاله", 409)
                staged[model["month"]] = await stage_archive(db, owner, driver, model, actor, at)
            state.setdefault(ROOT, {}).setdefault(driver, {}).update(staged)
            audit(state, actor["id"], "driver_monthly_close", {}, {"driver_id": driver,
                "months": {month: ref["snapshot_id"] for month, ref in staged.items()}},
                "إقفال نسخة كشف شهرية دون حركة مالية", "employee_app", at=at)
            result = {"status": "closed", "driver_id": driver, "revision": state["revision"] + 1,
                "closed": [{"month": month, "snapshot_id": ref["snapshot_id"]} for month, ref in staged.items()],
                "already_closed": False, "archive_blocker": blocker}
            remember(state, action, command, result)
            return result

        token = AUTHORIZATION_GUARD.set(guard)
        try:
            return await mutate(db, owner, operation, threaded_preparation=True)
        finally:
            AUTHORIZATION_GUARD.reset(token)

    @router.post("/workspace/courier-months/{driver_id}/rollover")
    async def rollover(driver_id: str, payload: CloseMonth, user=Depends(current_user)):
        data = await read_model(user, driver_id, internal=True)
        current = data["current_month"]
        models, archives, blocker = [], dict(data["archives"]), None
        for month in month_sequence(day_at(data["state"]["started_at"])[:7], current):
            if month == current:
                break
            if month in archives:
                continue
            previous = [value for value in archives if value < month]
            predecessor = archives[max(previous)] if previous else None
            if predecessor is not None and "source_rows" not in predecessor:
                predecessor = await load_archive(db, data["owner"], driver_id, max(previous), data["refs"][max(previous)])
                archives[max(previous)] = predecessor
            candidate = await prepare_in_thread(build_month, data["rows"], driver_id=driver_id,
                name=data["resource"]["name"], month=month, revision=data["state"]["revision"],
                as_of=data["state"]["engine"]["as_of"], started_at=data["state"]["started_at"],
                session_scope=data["model"]["session_scope"], current_month=current, predecessor=predecessor,
                can_print=data["resource"]["access"].get("print", False))
            if not candidate["can_close"]:
                blocker = {"month": month, "code": "operational_driver_month_cutoff_not_covered"}
                break
            models.append(candidate)
            archives[month] = candidate
        return await save_closings(user, driver_id, payload, data, models,
            action="driver_monthly_rollover:" + driver_id, blocker=blocker)

    @router.post("/workspace/courier-months/{driver_id}/{month}/close")
    async def close_month(driver_id: str, month: str, payload: CloseMonth, user=Depends(current_user)):
        data = await read_model(user, driver_id, month, internal=True)
        # Prevent a gap in the carry chain. Rollover closes all ended months in order.
        earlier = [value for value in month_sequence(day_at(data["state"]["started_at"])[:7], month)
                   if value < month and value not in data["refs"]]
        if earlier:
            fail("operational_driver_month_predecessor_required", "أقفل الأشهر السابقة أولًا أو استخدم الترحيل الشهري", 409)
        return await save_closings(user, driver_id, payload, data, [data["model"]],
            action="driver_monthly_close:" + driver_id + ":" + month)
