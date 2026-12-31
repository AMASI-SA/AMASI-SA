"""Authenticated API; catalogue jobs are consumed by the separate worker."""
from __future__ import annotations

import asyncio
import hashlib
from collections import OrderedDict
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from .exports import MAX_EXPORT_ROWS, make_pdf, make_xlsx
from .permissions import observation_scope
from .preview import PreviewWorkerError


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PreviewPayload(_Payload):
    url: str = Field(min_length=8, max_length=4096)


class SourcePayload(PreviewPayload):
    profile_id: str | None = Field(default=None, max_length=120)
    scope: str | None = Field(default=None, max_length=300)
    sort: Literal["best_selling"] = "best_selling"


class SourcePatch(_Payload):
    url: str | None = Field(default=None, min_length=8, max_length=4096)
    profile_id: str | None = Field(default=None, max_length=120)
    scope: str | None = Field(default=None, max_length=300)
    sort: Literal["best_selling"] | None = None
    enabled: StrictBool | None = None

    @model_validator(mode="after")
    def nonempty(self):
        if not self.model_fields_set or all(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("empty_source_patch")
        return self


class BatchPayload(_Payload):
    sources: list[SourcePayload] = Field(min_length=1, max_length=100)


class FlagsPayload(_Payload):
    favorite: StrictBool | None = None
    candidate: StrictBool | None = None

    @model_validator(mode="after")
    def nonempty(self):
        if self.favorite is None and self.candidate is None:
            raise ValueError("empty_flags_patch")
        return self


class ArchivePayload(_Payload):
    archive: dict


class ImportPayload(_Payload):
    preview_token: str = Field(min_length=10, max_length=200)


def _private(response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie, Authorization"


def _error(status, code):
    return HTTPException(status, detail={"code": code}, headers={
        "Cache-Control": "private, no-store", "Vary": "Cookie, Authorization",
    })


def make_observatory_router(db, current_user, *, service=None, config=None):
    from .service import ObservatoryService, ObservatoryError

    injected_service = service is not None or config is not None
    service = service or ObservatoryService(db, config=config if config is not None else {
        "version": 1, "profiles": [], "timezone": "Asia/Riyadh", "schedule_times": [],
    })
    scoped_services = OrderedDict()
    router = APIRouter(prefix="/competitor-observatory", tags=["competitor-observatory"], dependencies=[Depends(_private)])

    async def read_scope(user=Depends(current_user)):
        return await observation_scope(db, user)

    async def write_scope(user=Depends(current_user)):
        return await observation_scope(db, user, write=True)

    async def configured_service(owner):
        if injected_service:
            return service
        try:
            from .config_store import load_runtime_configuration

            configured = await load_runtime_configuration(db, owner)
            if configured is None:
                raise ValueError("observatory_configuration_unavailable")
            key = (owner, configured["_runtime_config_sha256"], configured.get("_remote_config_epoch", 0))
            selected = scoped_services.get(key)
            if selected is None:
                selected = ObservatoryService(db, config=configured)
                scoped_services[key] = selected
                while len(scoped_services) > 64:
                    scoped_services.popitem(last=False)
            else:
                scoped_services.move_to_end(key)
            return selected
        except Exception as exc:
            # Private settings must fail within this namespace. Never include
            # stored selectors, source URLs, connection details or identifiers.
            raise _error(503, "observatory_configuration_unavailable") from exc

    async def read_context(owner=Depends(read_scope)):
        return owner, await configured_service(owner)

    async def write_context(owner=Depends(write_scope)):
        return owner, await configured_service(owner)

    async def invoke(method, *args, **kwargs):
        try:
            return await method(*args, **kwargs)
        except ObservatoryError as exc:
            raise _error(exc.status_code, exc.code) from exc
        except PreviewWorkerError as exc:
            raise _error(exc.status_code, exc.code) from exc
        except ValueError as exc:
            # Error messages from adapters can contain private source data.
            raise _error(422, "observatory_invalid_request") from exc

    def report_options(source_id, comparison, baseline_at, current_at, filter, store, limit, offset):
        for value in (baseline_at, current_at):
            if value is not None and value.tzinfo is None:
                raise _error(422, "timezone_required")
        if comparison == "custom" and baseline_at is None:
            raise _error(422, "comparison_time_required")
        return {"source_id": source_id, "comparison": comparison,
                "baseline_at": baseline_at.isoformat() if baseline_at else None,
                "current_at": current_at.isoformat() if current_at else None,
                "filter": filter, "store": store, "limit": limit, "offset": offset}

    @router.get("/sources")
    async def sources(context=Depends(read_context)):
        owner, selected = context
        return await invoke(selected.list_sources, owner)

    @router.post("/sources/preview")
    async def preview(payload: PreviewPayload, idempotency_key: str | None = Header(default=None, max_length=160),
                      context=Depends(write_context)):
        owner, selected = context
        options = {"request_key": idempotency_key} if idempotency_key is not None else {}
        return await invoke(selected.preview, owner, payload.url, **options)

    @router.post("/sources", status_code=201)
    async def create_source(payload: SourcePayload, idempotency_key: str | None = Header(default=None, max_length=160),
                            context=Depends(write_context)):
        owner, selected = context
        options = {"preview_request_key": idempotency_key} if idempotency_key is not None else {}
        return await invoke(selected.save_source, owner, payload.model_dump(exclude_none=True), **options)

    @router.post("/sources/batch", status_code=201)
    async def create_batch(payload: BatchPayload, idempotency_key: str | None = Header(default=None, max_length=160),
                           context=Depends(write_context)):
        owner, selected = context
        saved = []
        errors = []
        for position, row in enumerate(payload.sources):
            try:
                options = {}
                if idempotency_key is not None:
                    key = hashlib.sha256(f"batch:{position}:{idempotency_key}".encode()).hexdigest()
                    options["preview_request_key"] = key
                saved.append(await selected.save_source(owner, row.model_dump(exclude_none=True), **options))
            except ObservatoryError as exc:
                errors.append({"index": position, "code": exc.code})
            except PreviewWorkerError as exc:
                errors.append({"index": position, "code": exc.code})
            except ValueError:
                errors.append({"index": position, "code": "observatory_invalid_request"})
        return {"sources": saved, "errors": errors}

    @router.patch("/sources/{source_id}")
    async def update_source(source_id: str, payload: SourcePatch,
                            idempotency_key: str | None = Header(default=None, max_length=160),
                            context=Depends(write_context)):
        owner, selected = context
        options = {"preview_request_key": idempotency_key} if idempotency_key is not None else {}
        return await invoke(selected.save_source, owner, payload.model_dump(exclude_none=True), source_id=source_id, **options)

    @router.post("/sources/{source_id}/runs", status_code=202)
    async def queue_run(source_id: str, idempotency_key: str | None = Header(default=None, max_length=160), context=Depends(write_context)):
        owner, selected = context
        return await invoke(selected.queue_run, owner, source_id, idempotency_key=idempotency_key)

    @router.get("/runs")
    async def runs(source_id: str | None = Query(default=None, max_length=120), context=Depends(read_context)):
        owner, selected = context
        return await invoke(selected.list_runs, owner, source_id=source_id)

    @router.get("/report")
    async def report(
        source_id: str | None = Query(default=None, max_length=120),
        comparison: Literal["previous", "yesterday_slot", "custom"] = "previous",
        baseline_at: datetime | None = None, current_at: datetime | None = None,
        filter: str = Query(default="all", max_length=40), store: str | None = Query(default=None, max_length=300),
        limit: int = Query(default=100, ge=1, le=500), offset: int = Query(default=0, ge=0, le=100000),
        context=Depends(read_context),
    ):
        owner, selected = context
        options = report_options(source_id, comparison, baseline_at, current_at, filter, store, limit, offset)
        return await invoke(selected.report, owner, **options)

    @router.get("/products/{source_id}/{product_id}/history")
    async def history(source_id: str, product_id: str, context=Depends(read_context)):
        owner, selected = context
        return await invoke(selected.product_history, owner, source_id, product_id)

    @router.patch("/products/{source_id}/{product_id}/flags")
    async def flags(source_id: str, product_id: str, payload: FlagsPayload, context=Depends(write_context)):
        owner, selected = context
        return await invoke(selected.set_flags, owner, source_id, product_id, payload.model_dump(exclude_none=True))

    @router.get("/alerts")
    async def alerts(context=Depends(read_context)):
        owner, selected = context
        return await invoke(selected.list_alerts, owner)

    @router.post("/alerts/{alert_id}/ack")
    async def acknowledge(alert_id: str, context=Depends(write_context)):
        owner, selected = context
        return await invoke(selected.acknowledge_alert, owner, alert_id)

    @router.post("/archive/preview")
    async def archive_preview(payload: ArchivePayload, context=Depends(write_context)):
        owner, selected = context
        return await invoke(selected.preview_archive, owner, payload.archive)

    @router.post("/archive/import")
    async def archive_import(payload: ImportPayload, context=Depends(write_context)):
        owner, selected = context
        return await invoke(selected.import_archive, owner, {"preview_token": payload.preview_token}, confirmed_preview_id=payload.preview_token)

    @router.get("/export.{file_format}")
    async def export(
        file_format: Literal["xlsx", "pdf"],
        source_id: str | None = Query(default=None, max_length=120),
        comparison: Literal["previous", "yesterday_slot", "custom"] = "previous",
        baseline_at: datetime | None = None, current_at: datetime | None = None,
        filter: str = Query(default="all", max_length=40), store: str | None = Query(default=None, max_length=300),
        context=Depends(read_context),
    ):
        owner, selected = context
        options = report_options(source_id, comparison, baseline_at, current_at, filter, store, MAX_EXPORT_ROWS, 0)
        result = await invoke(selected.report, owner, **options)
        try:
            data = await asyncio.to_thread(make_xlsx if file_format == "xlsx" else make_pdf, result)
        except ValueError as exc:
            raise _error(422, "export_limit_exceeded") from exc
        media = "application/pdf" if file_format == "pdf" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        return Response(data, media_type=media, headers={
            "Content-Disposition": f'attachment; filename="observatory.{file_format}"',
            "Cache-Control": "private, no-store", "Vary": "Cookie, Authorization",
            "X-Content-Type-Options": "nosniff",
        })

    return router
