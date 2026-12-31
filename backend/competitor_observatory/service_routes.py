"""Dedicated service authority for bounded, server-selected observatory jobs.

This surface accepts no owner selector, database operation, URL to fetch, query
or execution program. The authenticated service identity selects its owner and
the server selects each job from that owner's approved durable queues.
"""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from .api_payload import PRIVATE_HEADERS, api_error, read_payload
from .http_contract import CLAIM_FIELDS, COLLECTION_MAX_BYTES
from .remote_jobs import RemoteJobs
from .service import ObservatoryError
from .service_auth import IdentityService, ServiceIdentityError

_OPAQUE = re.compile(r"[A-Za-z0-9_-]{1,200}\Z", re.ASCII)


def create_worker_router(db, *, load_owner_policy, owner_is_active):
    identities = IdentityService(db, load_owner_policy=load_owner_policy, owner_is_active=owner_is_active)
    jobs = RemoteJobs(db)

    async def private(response: Response):
        response.headers.update(PRIVATE_HEADERS)

    router = APIRouter(prefix="/competitor-observatory/worker", tags=["competitor-observatory"],
                       dependencies=[Depends(private)])

    async def worker(request: Request):
        forwarded = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
        if request.url.scheme != "https" and forwarded != "https":
            raise api_error(400, "observatory_service_https_required")
        if request.query_params or request.headers.get("cookie"):
            raise api_error(403, "observatory_service_authority_required")
        values = request.headers.getlist("authorization")
        try:
            return await identities.authenticate(values[0] if len(values) == 1 else None,
                                                 capability="observatory.probe")
        except ServiceIdentityError as exc:
            raise api_error(exc.status_code, exc.code) from None

    async def invoke(method, *args):
        try:
            return await method(*args)
        except ObservatoryError as exc:
            raise api_error(exc.status_code, exc.code) from None
        except HTTPException:
            raise
        except Exception:
            # Network and driver errors can contain private addresses/queries.
            # A retry reconciles the durable task/receipt rather than redoing it.
            raise api_error(503, "observatory_worker_unavailable") from None

    def proof(value):
        if (not isinstance(value, dict) or set(value) != CLAIM_FIELDS
                or type(value.get("attempt")) is not int or value["attempt"] <= 0
                or type(value.get("config_epoch")) is not int or value["config_epoch"] <= 0
                or any(not isinstance(value.get(key), str) or not _OPAQUE.fullmatch(value[key])
                       for key in ("nonce", "lease_token"))
                or any(not isinstance(value.get(key), str) or re.fullmatch(r"[a-f0-9]{64}", value[key]) is None
                       for key in ("configuration_sha256", "definition_key"))):
            raise api_error(422, "observatory_worker_proof_invalid")
        return value

    @router.post("/claims")
    async def claim(request: Request, principal=Depends(worker)):
        value = await read_payload(request, max_bytes=4096)
        keys = request.headers.getlist("idempotency-key")
        if (set(value) != {"kind", "configuration_sha256"} or not isinstance(value.get("kind"), str)
                or value["kind"] not in {"preview", "collection"}
                or value.get("configuration_sha256") != principal.configuration_sha256
                or len(keys) != 1 or not _OPAQUE.fullmatch(keys[0])):
            raise api_error(422, "observatory_worker_claim_invalid")
        task = await invoke(jobs.claim, principal, value["kind"], keys[0])
        return {"task": task} if task else Response(status_code=204, headers=PRIVATE_HEADERS)

    @router.post("/tasks/{task_id}/heartbeat")
    async def heartbeat(task_id: str, request: Request, principal=Depends(worker)):
        if not _OPAQUE.fullmatch(task_id):
            raise api_error(404, "observatory_worker_task_not_found")
        value = proof(await read_payload(request, max_bytes=4096))
        return await invoke(jobs.heartbeat, principal, task_id, value)

    @router.put("/tasks/{task_id}/result")
    async def result(task_id: str, request: Request, principal=Depends(worker)):
        if not _OPAQUE.fullmatch(task_id):
            raise api_error(404, "observatory_worker_task_not_found")
        value = await read_payload(request, max_bytes=COLLECTION_MAX_BYTES + 8192)
        if set(value) not in ({"claim", "result"}, {"claim", "error_code"}):
            raise api_error(422, "observatory_worker_result_invalid")
        claim_proof = proof(value["claim"])
        return await invoke(jobs.complete, principal, task_id, claim_proof,
                            {key: value[key] for key in value if key != "claim"})

    return router
