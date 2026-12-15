"""Authenticated approval projection, separate from the monetary posting worker."""
import asyncio
from datetime import timedelta

from . import financial_wire as wire
from .financial_binding import FinancialBindingService
from .financial_projection import project_manual_receipt
from .financial_reader import MongoFinancialEventReader
from .service import SourceUnavailable


class FinancialSourceService:
    def __init__(self, db, config, *, clock=None, reader=None, window_index_ready=False):
        self.config = config
        self._binding = FinancialBindingService(db, config, clock=clock)
        self._reader = reader or MongoFinancialEventReader(db)
        self._window_enabled = window_index_ready is True

    def now(self):
        return self._binding.now()

    def _project(self, row, request):
        identity = row.get("_id")
        if row.get("source") is None:
            return {"status": "diagnostic", "source_record_id": identity, "code": "record_too_large"}
        result = project_manual_receipt(row["source"], owner_id=self.config.owner_id)
        if result["status"] == "ready":
            approved = wire.instant(result["event"]["approved_at"])
            if approved > self.now() + timedelta(seconds=wire.MAX_SKEW_SECONDS):
                return {"status": "diagnostic", "source_record_id": identity, "code": "approval_evidence_missing"}
            selection = request["selection"]
            if selection["mode"] == "window_replay":
                window = selection["window"]
                if not wire.instant(window["from"]) <= approved <= wire.instant(window["to"]):
                    return {"status": "diagnostic", "source_record_id": identity, "code": "event_outside_window"}
        return result

    async def _page(self, request):
        selection = request["selection"]
        mode = selection["mode"]
        coverage = {"mode": mode, "reason": "selected_ids" if mode == "by_id" else "page_end",
                    "next_cursor": None, "replay_required": True, "discovery_complete": False}
        if request["kind"] != "collection":
            coverage["reason"] = "kind_unsupported"
            identities = selection["event_ids"] if mode == "by_id" else []
            return {"results": [{"status": "diagnostic", "source_record_id": identity, "code": "kind_unsupported"}
                                for identity in identities], "coverage": coverage}
        if mode == "by_id":
            rows = await self._reader.by_ids(self.config.owner_id, selection["event_ids"])
            indexed = {row["_id"]: row for row in rows}
            results = [self._project(indexed[identity], request) if identity in indexed else
                       {"status": "diagnostic", "source_record_id": identity, "code": "event_not_found"}
                       for identity in selection["event_ids"]]
        else:
            after = None
            if selection["cursor"] is not None:
                after = wire.verify_cursor(selection["cursor"], request, key_id=self.config.key_id,
                                           secret=self.config.secret, now=self.now())
            if not self._window_enabled or not await self._reader.discovery_index_ready():
                coverage["reason"] = "index_not_ready"
                return {"results": [], "coverage": coverage}
            rows = await self._reader.window(self.config.owner_id, selection, after)
            page_rows = rows[:selection["limit"]]
            results = [self._project(row, request) for row in page_rows]
            if len(rows) > selection["limit"]:
                last = page_rows[-1]
                coverage.update(reason="more", next_cursor=wire.seal_cursor(request,
                    {"at": last["at"], "id": last["_id"]}, key_id=self.config.key_id,
                    secret=self.config.secret, now=self.now()))
        return {"results": results, "coverage": coverage}

    async def read(self, request):
        try:
            wire._request(request)
            if any(request[key] != value for key, value in self.config.expected_scope().items()):
                raise SourceUnavailable("erp_financial_binding_unavailable")
            async with asyncio.timeout(12):
                before = await self._binding.read()
                observed = self.now()
                page = await self._page(request)
                if await self._binding.read() != before:
                    raise SourceUnavailable("erp_financial_binding_unavailable")
                exported = self.now()
                raw = wire.seal_response(request, page, key_id=self.config.key_id, secret=self.config.secret,
                    observed_at=wire.utc_text(observed), exported_at=wire.utc_text(exported))
                wire.verify_response(raw, expected_request=request, key_id=self.config.key_id,
                                     secret=self.config.secret, now=exported)
                return raw
        except asyncio.CancelledError:
            raise
        except SourceUnavailable:
            raise
        except Exception:
            raise SourceUnavailable("erp_financial_unavailable") from None
