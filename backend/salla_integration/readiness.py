"""Bounded owner-requested list reads using the existing Mezan OAuth client.

Stored claims and actual provider access are separate observations. No scope
is requested or granted here. Only three fixed GET paths are probed; neither
their data nor raw provider failures are returned or logged. The normal OAuth
client retains its existing token-refresh behavior.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response

from auth import account_is_disabled
from salla_order_creation.capabilities import scope_claims


READ_TIMEOUT_SECONDS = 8
_READS = (
    ("payment_methods", "payments.read", "/payment/methods"),
    ("shipping_companies", "shipping.read", "/shipping/companies/"),
    ("countries", "metadata.read", "/countries"),
)
_PRIVATE_HEADERS = {"Cache-Control": "private, no-store", "Vary": "Authorization, Cookie"}


def _check(operation, scope, claims, state="not_checked", **observed):
    return {
        "operation": operation,
        "required_read_scope": scope,
        "scope_claimed": (None if claims is None else
                          bool({scope, scope.removesuffix(".read") + ".read_write"} & claims)),
        "state": state,
        "http_status": None,
        "item_count": None,
        # A first-page diagnostic is not a complete selectable catalog and
        # does not certify a method, destination or carrier's eligibility.
        "complete_catalog": False,
        **observed,
    }


async def read_salla_option_readiness(db, owner_id: str) -> dict:
    from . import service

    result = {
        "read_only": True,
        "order_creation_authorized": False,
        "connected": None,
        "orders_create_scope_claimed": None,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "checks": [],
    }
    try:
        async with asyncio.timeout(READ_TIMEOUT_SECONDS):
            integration = await service.get_integration(db, owner_id)
    except TimeoutError:
        result["checks"] = [_check(name, scope, None, "timeout")
                            for name, scope, _ in _READS]
        return result
    except Exception:
        result["checks"] = [_check(name, scope, None, "unavailable")
                            for name, scope, _ in _READS]
        return result
    connected = isinstance(integration, dict) and integration.get("status") == "connected"
    claims = scope_claims(integration.get("scope")) if connected else frozenset()
    result["connected"] = connected
    result["orders_create_scope_claimed"] = "orders.read_write" in claims
    stop = False
    for name, scope, path in _READS:
        if not connected or stop:
            result["checks"].append(_check(
                name, scope, claims, "not_connected" if not connected else "not_checked",
            ))
            continue
        try:
            # Ask Salla itself even if a stored claim is missing. This is a
            # diagnostic of the owner's existing token, not a scope bypass:
            # provider authorization is still enforced by call_salla/Salla.
            async with asyncio.timeout(READ_TIMEOUT_SECONDS):
                payload = await service.call_salla(db, owner_id, "GET", path)
            rows = payload.get("data") if isinstance(payload, dict) else None
            valid = (isinstance(payload, dict) and payload.get("success") is True
                     and isinstance(rows, list) and len(rows) <= 100
                     and all(isinstance(row, dict) for row in rows))
            check = _check(name, scope, claims,
                           "available" if valid else "invalid_response",
                           http_status=200, item_count=len(rows) if valid else None)
        except TimeoutError:
            check = _check(name, scope, claims, "timeout")
        except service.SallaError as error:
            status = error.status_code if type(error.status_code) is int else None
            if error.needs_reauth or status == 401:
                state, stop = "reauthorization_required", True
            elif status == 403:
                state = "permission_denied"
            else:
                state = "unavailable"
            check = _check(name, scope, claims, state, http_status=status)
        except Exception:
            check = _check(name, scope, claims, "unavailable")
        result["checks"].append(check)
    return result


def make_salla_option_readiness_router(db, current_user) -> APIRouter:
    router = APIRouter()

    @router.get("/options-readiness")
    async def options_readiness(response: Response, user: dict = Depends(current_user)):
        owner_id = user.get("id")
        if (user.get("role") != "owner" or type(owner_id) is not str
                or not owner_id.strip() or account_is_disabled(user)):
            raise HTTPException(
                status_code=403, detail={"code": "salla_options_owner_required"},
                headers=_PRIVATE_HEADERS,
            )
        response.headers.update(_PRIVATE_HEADERS)
        return await read_salla_option_readiness(db, owner_id)

    return router
