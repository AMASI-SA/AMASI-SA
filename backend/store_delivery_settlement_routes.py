"""Operational settlements for store-delivery drivers.

When operational balances are active, new settlements retain an exact,
authorized operational bank/cash identity for the canonical account importer.
This route creates a pending confirmation, never a GL journal or a cash effect.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import DuplicateKeyError

from store_delivery_domain import money, normalize_text
from store_delivery_driver_app_routes import DRIVER_COLLECTIONS, DRIVER_EARNINGS
from store_delivery_driver_routes import STORE_DRIVERS
from store_delivery_handover_routes import EVENTS

SETTLEMENTS = "store_delivery_driver_settlements"
SettlementType = Literal["cod_remittance", "earning_payment", "net_settlement"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _merchant_user_id(user: dict[str, Any]) -> str:
    if normalize_text(user.get("role")).casefold() == "owner" or user.get("is_owner") is True:
        return normalize_text(user.get("id"))
    owner_id = normalize_text(user.get("created_by"))
    if not owner_id:
        raise HTTPException(status_code=409, detail={"code": "employee_store_not_linked"})
    return owner_id


def _require_accountant(user: Any) -> dict[str, Any]:
    if not isinstance(user, dict):
        raise HTTPException(status_code=403, detail={"code": "store_delivery_settlement_permission_required"})
    role = normalize_text(user.get("role")).casefold()
    permission = "store_delivery.settlements.manage"
    allowed = (
        role in {"owner", "admin", "accountant"}
        or user.get("is_owner") is True
        or permission in set(user.get("extra_permissions") or [])
    ) and permission not in set(user.get("denied_permissions") or [])
    if not allowed:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail={"code": "store_delivery_settlement_permission_required"})
    return user


class SettlementCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: float = Field(ge=0, le=10_000_000)
    earning_offset: float = Field(default=0, ge=0, le=10_000_000)
    account_id: str | None = Field(default=None, max_length=200)
    reference: str = Field(default="", max_length=240)
    note: str = Field(default="", max_length=1000)
    request_id: uuid.UUID | None = None


async def ensure_store_delivery_settlement_indexes(db: Any) -> None:
    await db[SETTLEMENTS].create_index([("user_id", 1), ("id", 1)], unique=True)
    await db[SETTLEMENTS].create_index([("user_id", 1), ("driver_id", 1), ("settlement_type", 1), ("created_at", -1)])


async def _driver_or_404(db: Any, user_id: str, driver_id: str) -> dict[str, Any]:
    row = await db[STORE_DRIVERS].find_one({"user_id": user_id, "id": driver_id}, {"_id": 0})
    if not row:
        raise HTTPException(status_code=404, detail={"code": "store_driver_not_found"})
    return row


async def _operational_context(db, owner):
    from operational_balance_store import fail
    from operational_state_pages import read_view
    state = await read_view(db, {"_id": owner, "owner_id": owner},
        {"owner_id": 1, "status": 1, "revision": 1, "started_at": 1, "courier_tariffs": 1})
    if not state or not state.get("started_at"):
        return None
    if state.get("status") not in {"active", "frozen"}:
        fail("operational_driver_account_unavailable", "تعذر التحقق من الحساب التشغيلي", 503)
    return state


def _settlement_operations(kind):
    return (("courier.receive", "courier.pay") if kind == "net_settlement" else
            ("courier.pay",) if kind == "earning_payment" else ("courier.receive",))


async def _totals(db: Any, user_id: str, driver_id: str, *, account_snapshot=None) -> dict[str, float]:
    from operational_shipping_fee_review import FIELDS
    earnings = await db[DRIVER_EARNINGS].find(
        {"user_id": user_id, "driver_id": driver_id}, {"_id": 0, "amount": 1, "earned_at": 1}
    ).to_list(length=100000)
    collections = await db[DRIVER_COLLECTIONS].find(
        {"user_id": user_id, "driver_id": driver_id}, {"_id": 0, "cod_custody_amount": 1, "collected_at": 1}
    ).to_list(length=100000)
    settlements = await db[SETTLEMENTS].find(
        {"user_id": user_id, "driver_id": driver_id},
        {"_id": 0, **dict.fromkeys(FIELDS[SETTLEMENTS], 1)},
    ).to_list(length=100000)
    posted_settlements = [
        row for row in settlements if row.get("status") == "posted"
    ]
    pending_settlements = [
        row for row in settlements
        if row.get("status") == "pending_driver_confirmation"
    ]

    earned = round(sum(float(row.get("amount") or 0) for row in earnings), 2)
    cash_collected = round(sum(float(row.get("cod_custody_amount") or 0) for row in collections), 2)
    cod_remitted = round(sum(
        float(row.get("cod_settled_amount") if row.get("cod_settled_amount") is not None
              else row.get("amount") or 0)
        for row in posted_settlements
        if row.get("settlement_type") in {"cod_remittance", "net_settlement"}
    ), 2)
    earnings_paid = round(sum(
        float(row.get("delivery_fee_settled_amount") if row.get("delivery_fee_settled_amount") is not None
              else row.get("amount") or 0)
        for row in posted_settlements
        if row.get("settlement_type") in {"earning_payment", "net_settlement"}
    ), 2)
    operational_cod = round(max(cash_collected - cod_remitted, 0), 2)
    operational_fee = round(max(earned - earnings_paid, 0), 2)
    pending_cod = round(sum(
        float(row.get("cod_settled_amount") if row.get("cod_settled_amount") is not None
              else row.get("amount") or 0)
        for row in pending_settlements
        if row.get("settlement_type") in {"cod_remittance", "net_settlement"}
    ), 2)
    pending_fee = round(sum(
        float(row.get("delivery_fee_settled_amount") if row.get("delivery_fee_settled_amount") is not None
              else row.get("amount") or 0)
        for row in pending_settlements
        if row.get("settlement_type") in {"earning_payment", "net_settlement"}
    ), 2)
    result = {
        "delivery_earnings_total": earned,
        "delivery_earnings_paid": earnings_paid,
        "delivery_earnings_due": operational_fee,
        "cod_cash_collected": cash_collected,
        "cod_cash_remitted": cod_remitted,
        "cod_cash_custody": operational_cod,
        "net_due_from_driver": round(max(operational_cod - operational_fee, 0), 2),
        "net_due_to_driver": round(max(operational_fee - operational_cod, 0), 2),
        "pending_driver_confirmation_count": len(pending_settlements),
        "pending_cod_remittance": pending_cod,
        "pending_earning_payment": pending_fee,
        "posted_settlement_count": len(posted_settlements),
        "balance_source": "store_delivery_operational",
        "accounting_link_status": "pending_mz2_driver_balance_link",
        "ledger_cod_receivable": None,
        "ledger_delivery_fee_payable": None,
        "ledger_net_balance": None,
    }
    from operational_driver_account_read import read_accounts
    snapshot = account_snapshot if account_snapshot is not None else await read_accounts(db, user_id)
    if snapshot["active"]:
        from operational_driver_settlement_bridge import normalize, before_start
        for posted in posted_settlements:
            if before_start(posted, user_id, snapshot["started_at"], snapshot["as_of"]):
                continue
            proof = normalize(posted, user_id, snapshot["started_at"], snapshot["as_of"])
            if proof is None or snapshot["settlement_links"].get(posted.get("id")) != proof:
                raise HTTPException(409, detail={"code": "operational_driver_settlement_pending",
                    "message": "تسوية الموصل المعتمدة تنتظر المطابقة مع الحساب التشغيلي"})
        account = snapshot["drivers"].get(driver_id)
        if account is None and (earnings or collections or settlements):
            from operational_delivery_evidence import _instant
            try:
                start = _instant(snapshot["started_at"])
                prior_only = (all(_instant(row["earned_at"]) < start for row in earnings)
                    and all(_instant(row["collected_at"]) < start for row in collections)
                    and all(before_start(row, user_id, snapshot["started_at"], snapshot["as_of"])
                            for row in settlements))
            except (ValueError, TypeError, KeyError):
                prior_only = False
            if not prior_only:
                raise HTTPException(503, detail={"code": "operational_driver_account_pending",
                    "message": "توصيلات الموصل تنتظر الاحتساب في الحساب التشغيلي"})
        if account is not None:
            result.update(account)
        else:
            # The approved opening, not a sum of pre-opening native history,
            # defines the current book. A historical-only courier must not
            # make every other courier in the directory unavailable.
            result.update({key: 0.0 for key in ("delivery_earnings_total", "delivery_earnings_paid",
                "delivery_earnings_due", "cod_cash_collected", "cod_cash_remitted", "cod_cash_custody",
                "net_due_from_driver", "net_due_to_driver", "account_receivable", "account_payable",
                "pending_noncash_responsibility")})
            result.update(balance_source="operational_balances_canonical", operational_revision=snapshot["revision"],
                          operational_as_of=snapshot["as_of"], operational_started_at=snapshot["started_at"],
                          operational_delivered_count=snapshot.get("delivery_counts", {}).get(driver_id, 0))
    return result


def make_store_delivery_settlement_router(db: Any, current_user: Callable[..., Any]) -> APIRouter:
    router = APIRouter(prefix="/store-delivery/settlements", tags=["Store Delivery Settlements"])

    def request_identity(owner, actor, driver, request_id):
        from operational_balance_store import digest
        return str(uuid.uuid5(uuid.NAMESPACE_URL, digest([owner, actor, driver, str(request_id)])))

    async def saved_request(owner, actor, driver, request_id, *, fingerprint=None):
        actor_id = normalize_text(actor.get('_mobile_actor_id') or actor.get('id'))
        row = await db[SETTLEMENTS].find_one({'user_id': owner, 'driver_id': driver,
            'id': request_identity(owner, actor_id, driver, request_id),
            'created_by': actor_id, 'request_id': str(request_id)}, {'_id': 0, 'user_id': 0})
        if not row:
            return None
        if fingerprint is not None and row.get('request_fingerprint') != fingerprint:
            raise HTTPException(409, detail={'code': 'store_delivery_settlement_request_conflict'})
        # Reading an earlier receipt never grants a revoked financial action.
        context = await _operational_context(db, owner)
        if context is not None:
            from operational_balance_access import guard_access
            resources = [('store_driver', driver)]
            account = row.get('operational_account_snapshot')
            if account:
                resources.append((account['kind'], account['id']))
            async with guard_access(db, actor, owner, _settlement_operations(row['settlement_type']), resources):
                pass
        return {'settlement': row, 'summary': await _totals(db, owner, driver)}

    @router.get('/driver/{driver_id}/operation-status')
    async def operation_status(driver_id: str, request_id: uuid.UUID, user: dict = Depends(current_user)):
        actor = _require_accountant(user)
        owner = _merchant_user_id(actor)
        await _driver_or_404(db, owner, driver_id)
        result = await saved_request(owner, actor, driver_id, request_id)
        return {'status': 'completed' if result else 'not_found', 'operation': 'settlement',
                'request_id': str(request_id), 'driver_id': driver_id, 'result': result}

    @router.get("/accounts")
    async def settlement_accounts(user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_accountant(user)
        user_id = _merchant_user_id(actor)
        state = await _operational_context(db, user_id)
        if state is not None:
            from operational_balance_access import load_access
            from operational_balance_sources import entities
            from operational_balance_service import prepaid_shipping_cash
            policy = await load_access(db, actor, user_id)
            policy.require_enabled()
            if not any(policy.can_operation(op) for op in ("courier.pay", "courier.receive")):
                policy.require_operation("courier.pay")
            assigned = None
            if actor.get("_session_client") == "amasi_mobile":
                from operational_app_banks import assigned_banks
                assigned = await assigned_banks(db, user_id, policy.actor)
            items = []
            for kind in ("bank", "cash"):
                for account in await entities(db, user_id, kind):
                    if (account.get("currency") != "SAR" or account.get("ready") is False
                            or not policy.resource(kind, account["id"])["use"]
                            or kind == "cash" and prepaid_shipping_cash(state, account["id"])
                            or assigned is not None and account["id"] not in assigned[kind + "_ids"]):
                        continue
                    items.append({"id": account["id"], "name": account["name"], "account_type": kind,
                                  "currency": "SAR", "status": "active"})
            return {"items": items, "total": len(items), "source": "operational_balances_canonical"}
        items = await db.accounts.find(
            {
                "user_id": user_id,
                "account_type": {"$in": ["bank", "cash"]},
                "status": "active",
            },
            {
                "_id": 0,
                "id": 1,
                "name": 1,
                "provider": 1,
                "account_type": 1,
                "account_number": 1,
                "status": 1,
            },
        ).sort([("account_type", 1), ("name", 1)]).to_list(length=500)
        return {
            "items": items,
            "total": len(items),
            "source": "financial_center_accounts",
        }

    @router.get("/drivers")
    async def settlement_drivers(user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_accountant(user)
        user_id = _merchant_user_id(actor)
        drivers = await db[STORE_DRIVERS].find(
            {"user_id": user_id},
            {"_id": 0, "user_id": 0, "city_key": 0, "notes": 0},
        ).sort([("status", 1), ("name", 1)]).to_list(length=1000)
        from operational_driver_account_read import read_accounts
        account_snapshot = await read_accounts(db, user_id) if drivers else {"active": False}
        items = []
        for driver in drivers:
            items.append({
                "id": driver.get("id"),
                "name": driver.get("name"),
                "phone": driver.get("phone"),
                "city": driver.get("city"),
                "status": driver.get("status"),
                **await _totals(db, user_id, driver.get("id"), account_snapshot=account_snapshot),
            })
        return {"items": items, "total": len(items)}

    @router.get("/driver/{driver_id}/summary")
    async def driver_summary(driver_id: str, user: dict = Depends(current_user)) -> dict[str, Any]:
        actor = _require_accountant(user)
        user_id = _merchant_user_id(actor)
        driver = await _driver_or_404(db, user_id, driver_id)
        return {"driver": {"id": driver["id"], "name": driver.get("name")}, **await _totals(db, user_id, driver_id)}

    @router.get("/driver/{driver_id}")
    async def list_settlements(
        driver_id: str,
        limit: int = Query(default=250, ge=1, le=1000),
        user: dict = Depends(current_user),
    ) -> dict[str, Any]:
        actor = _require_accountant(user)
        user_id = _merchant_user_id(actor)
        await _driver_or_404(db, user_id, driver_id)
        items = await db[SETTLEMENTS].find(
            {"user_id": user_id, "driver_id": driver_id}, {"_id": 0, "user_id": 0}
        ).sort("created_at", -1).to_list(length=limit)
        return {"items": items, "total": len(items), "summary": await _totals(db, user_id, driver_id)}

    async def _post(driver_id: str, settlement_type: SettlementType, payload: SettlementCreate, actor: dict[str, Any]) -> dict[str, Any]:
        user_id = _merchant_user_id(actor)
        driver = await _driver_or_404(db, user_id, driver_id)
        await ensure_store_delivery_settlement_indexes(db)
        from operational_balance_store import digest
        fingerprint = digest([settlement_type, payload.model_dump(mode='json')])
        if payload.request_id:
            prior = await saved_request(user_id, actor, driver_id, payload.request_id, fingerprint=fingerprint)
            if prior is not None:
                return prior
        totals = await _totals(db, user_id, driver_id)
        amount = float(money(payload.amount))
        earning_offset = float(money(payload.earning_offset))
        if settlement_type in {"cod_remittance", "earning_payment"} and amount <= 0:
            raise HTTPException(status_code=422, detail={"code": "store_delivery_settlement_amount_required"})
        cod_settled = amount + earning_offset if settlement_type == "net_settlement" else amount if settlement_type == "cod_remittance" else 0.0
        fee_settled = earning_offset if settlement_type == "net_settlement" else amount if settlement_type == "earning_payment" else 0.0
        if settlement_type == "net_settlement" and earning_offset <= 0:
            raise HTTPException(status_code=422, detail={"code": "store_driver_net_offset_required"})
        available_cod = round(max(
            totals["cod_cash_custody"] - totals.get("pending_cod_remittance", 0),
            0,
        ), 2)
        available_fee = round(max(
            totals["delivery_earnings_due"] - totals.get("pending_earning_payment", 0),
            0,
        ), 2)
        if cod_settled > available_cod + 0.0001:
            raise HTTPException(status_code=409, detail={"code": "store_delivery_settlement_exceeds_balance", "available": available_cod})
        if fee_settled > available_fee + 0.0001:
            raise HTTPException(status_code=409, detail={"code": "store_delivery_settlement_exceeds_balance", "available": available_fee})
        account = None
        operational = await _operational_context(db, user_id)
        resources = [("store_driver", driver_id)]
        if amount > 0 and not payload.account_id:
            raise HTTPException(status_code=422, detail={"code": "settlement_account_required"})
        if operational is not None:
            from operational_balance_service import active_gate, movement_source, prepaid_shipping_cash
            from operational_balance_access import guard_access
            from operational_balance_store import fail
            await active_gate(db, user_id, operational)
            if totals.get("operational_revision") != operational.get("revision"):
                fail("operational_concurrent_change", "تغيرت الأرصدة؛ أعد قراءة الحساب", 409)
            if amount > 0:
                account = await movement_source(db, user_id, {"bank_id": normalize_text(payload.account_id)}, "SAR")
                if account is None or account["kind"] == "cash" and prepaid_shipping_cash(operational, account["id"]):
                    fail("settlement_account_invalid", "اختر بنكًا أو صندوقًا تشغيليًا متاحًا", 422)
                resources.append((account["kind"], account["id"]))
                if actor.get("_session_client") == "amasi_mobile":
                    from operational_app_banks import require_assigned_bank
                    await require_assigned_bank(db, user_id, actor,
                        {"bank_id": account["id"], "source_account_type": account["kind"]})
        elif payload.account_id:
            account = await db.accounts.find_one(
                {"user_id": user_id, "id": normalize_text(payload.account_id), "status": "active"},
                {"_id": 0, "id": 1, "name": 1, "provider": 1, "account_type": 1},
            )
            if not account:
                raise HTTPException(status_code=422, detail={"code": "settlement_account_invalid"})
            if account.get("account_type") not in {"bank", "cash"}:
                raise HTTPException(status_code=422, detail={"code": "settlement_account_must_be_bank_or_cash"})
        now = _now()
        settlement_id = (request_identity(user_id, normalize_text(actor.get('_mobile_actor_id') or actor.get('id')), driver_id, payload.request_id)
                         if payload.request_id else str(uuid.uuid4()))
        row = {
            "id": settlement_id, "user_id": user_id, "driver_id": driver_id,
            "driver_name_snapshot": driver.get("name"), "settlement_type": settlement_type,
            "amount": amount, "account_id": normalize_text(payload.account_id),
            "account_name_snapshot": (account or {}).get("name") or (account or {}).get("provider"),
            "cod_settled_amount": round(cod_settled, 2),
            "delivery_fee_settled_amount": round(fee_settled, 2),
            "earning_offset": earning_offset,
            "reference": normalize_text(payload.reference), "note": normalize_text(payload.note),
            "status": "pending_driver_confirmation",
            "posting_scope": "operational_balance",
            "driver_confirmation_required": True,
            "driver_decision_at": None,
            "driver_decision_by": None,
            "driver_rejection_reason": None,
            "posted_at": None,
            "rejected_at": None,
            "accounting_status": "operational_only",
            "financial_handoff_status": "pending_mz2_driver_balance_link",
            "financial_source": "store_delivery_operational",
            "ledger_txn_group_id": None,
            "accounting_operation_id": None,
            "created_at": now,
            "created_by": normalize_text(actor.get("id")),
            "created_by_name": normalize_text(actor.get("name") or actor.get("email")),
        }
        if payload.request_id:
            row.update(request_id=str(payload.request_id), request_fingerprint=fingerprint)

        async def insert_request():
            try:
                await db[SETTLEMENTS].insert_one(row)
            except DuplicateKeyError:
                if not payload.request_id:
                    raise
                prior = await saved_request(user_id, actor, driver_id, payload.request_id, fingerprint=fingerprint)
                if prior is None:
                    raise
                return prior
            return None
        if operational is not None:
            # Existing resource/operation grants are checked at the mutation
            # boundary. Receipt review alone cannot authorize either cash leg.
            async with guard_access(db, actor, user_id, _settlement_operations(settlement_type), resources) as policy:
                _require_accountant(policy.actor)
                current = await _operational_context(db, user_id)
                if current is None or current.get("revision") != operational.get("revision"):
                    fail("operational_concurrent_change", "تغيرت الأرصدة؛ أعد قراءة الحساب", 409)
                await active_gate(db, user_id, current)
                row["created_by"] = policy.actor["id"]
                if amount > 0:
                    from operational_driver_settlement_bridge import CASH_SCHEMA
                    row["operational_account_snapshot"] = {
                        "schema": CASH_SCHEMA, "owner_id": user_id, "id": account["id"], "kind": account["kind"],
                        "currency": "SAR", "name": account["name"], "actor_id": policy.actor["id"],
                        "validated_at": now, "revision": operational["revision"]}
                existing = await insert_request()
        else:
            existing = await insert_request()
        if existing is not None:
            return existing
        await db[EVENTS].insert_one({
            "id": str(uuid.uuid4()),
            "user_id": user_id,
            "event_type": "store_delivery_settlement_requested",
            "driver_id": driver_id,
            "driver_name_snapshot": driver.get("name"),
            "settlement_id": settlement_id,
            "settlement_type": settlement_type,
            "amount": amount,
            "cod_settled_amount": round(cod_settled, 2),
            "delivery_fee_settled_amount": round(fee_settled, 2),
            "account_id": normalize_text(payload.account_id),
            "account_name_snapshot": (account or {}).get("name") or (account or {}).get("provider"),
            "reference": normalize_text(payload.reference),
            "note": normalize_text(payload.note),
            "status": "pending_driver_confirmation",
            "actor_id": normalize_text(actor.get("id")),
            "actor_name": normalize_text(actor.get("name") or actor.get("email")),
            "occurred_at": now,
            "accounting_status": "operational_only",
            "ledger_txn_group_id": None,
        })
        row.pop("_id", None); row.pop("user_id", None)
        return {"settlement": row, "summary": await _totals(db, user_id, driver_id)}

    @router.post("/driver/{driver_id}/cod-remittance", status_code=201)
    async def cod_remittance(driver_id: str, payload: SettlementCreate, user: dict = Depends(current_user)) -> dict[str, Any]:
        return await _post(driver_id, "cod_remittance", payload, _require_accountant(user))

    @router.post("/driver/{driver_id}/earning-payment", status_code=201)
    async def earning_payment(driver_id: str, payload: SettlementCreate, user: dict = Depends(current_user)) -> dict[str, Any]:
        return await _post(driver_id, "earning_payment", payload, _require_accountant(user))

    @router.post("/driver/{driver_id}/net-settlement", status_code=201)
    async def net_settlement(driver_id: str, payload: SettlementCreate, user: dict = Depends(current_user)) -> dict[str, Any]:
        return await _post(driver_id, "net_settlement", payload, _require_accountant(user))

    return router


__all__ = ["SETTLEMENTS", "make_store_delivery_settlement_router"]
