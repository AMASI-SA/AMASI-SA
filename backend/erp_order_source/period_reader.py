"""Bounded direct Salla creation-period enumeration with no business writes.

Only /store/info and sequential /orders pages are requested. A native list row
is an observation of order existence, never a complete financial order. No
cached queue, detail fan-out, token refresh, arbitrary URL or retry is used.
"""
import asyncio
from datetime import datetime, timezone
import hashlib
import math
import re
import time
from zoneinfo import ZoneInfo

import httpx

from . import period_wire as wire


API_BASE = "https://api.salla.dev/admin/v2"
MAX_PAGE_BYTES = 1024 * 1024
MAX_TRANSFER_BYTES = 8 * 1024 * 1024
MAX_RETAINED_BYTES = 6 * 1024 * 1024
MAX_HEADER_BYTES = 65536
RIYADH = ZoneInfo("Asia/Riyadh")
_METHOD = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}\Z")
_CURRENCY = re.compile(r"[A-Z]{3}\Z")
_DATE = re.compile(r"[0-9:.TZ+ -]{10,40}\Z")
_ZONE = re.compile(r"[A-Za-z0-9_+/-]{1,64}\Z")
SAFE_HEADER_FIELDS = wire.HEADER_FIELDS


class PeriodReadError(ValueError):
    def __init__(self, code="source_unavailable"):
        self.code = code if code in wire.INCOMPLETE_REASONS else "source_unavailable"
        super().__init__(self.code)


def _need(condition, code="source_page_invalid"):
    if not condition:
        raise PeriodReadError(code)


def _identifier(value):
    if type(value) is int:
        value = str(value)
    _need(type(value) is str and wire.IDENTIFIER.fullmatch(value))
    return value


def _scalar(value, pattern):
    _need(type(value) is str and pattern.fullmatch(value))
    return value


def _amount(value, depth=0):
    _need(depth <= 4)
    if type(value) is int:
        value = str(value)
    if type(value) is str:
        return _scalar(value, wire.MONEY)
    _need(type(value) is dict and bool(set(value) & {"amount", "percent"}))
    result = {}
    for key in ("amount", "percent"):
        if key in value:
            result[key] = _amount(value[key], depth + 1)
    if "currency" in value:
        result["currency"] = _scalar(value["currency"], _CURRENCY)
    return result


def _date(value):
    if type(value) is str:
        return _scalar(value, _DATE)
    _need(type(value) is dict and "date" in value)
    result = {"date": _scalar(value["date"], _DATE)}
    if "timezone" in value:
        result["timezone"] = _scalar(value["timezone"], _ZONE)
    if "timezone_type" in value:
        _need(type(value["timezone_type"]) is int and 0 <= value["timezone_type"] <= 3)
        result["timezone_type"] = value["timezone_type"]
    return result


def project_header(raw):
    """Retain native financial field paths only, without calculated defaults.

    Malformed financial fields are omitted and explicitly flagged; they never
    turn an otherwise observed identity into a paid or eligible order.
    """
    _need(type(raw) is dict)
    result, valid = {"id": _identifier(raw.get("id"))}, True
    for key in SAFE_HEADER_FIELDS - {"id"}:
        if key not in raw or raw[key] is None:
            continue
        value = raw[key]
        try:
            if key == "reference_id":
                projected = _identifier(value)
            elif key == "currency":
                projected = _scalar(value, _CURRENCY)
            elif key == "payment_method":
                projected = _scalar(value, _METHOD)
            elif key in {"date", "created_at"}:
                projected = _date(value)
            elif key in {"draft", "is_pending_payment"}:
                _need(type(value) is bool)
                projected = value
            elif key == "status":
                if type(value) is str:
                    projected = _scalar(value, _METHOD)
                else:
                    _need(type(value) is dict and bool(set(value) & {"id", "slug"}))
                    projected = {}
                    if "id" in value:
                        projected["id"] = _identifier(value["id"])
                    if "slug" in value:
                        projected["slug"] = _scalar(value["slug"], _METHOD)
            elif key == "total":
                projected = _amount(value)
            elif key == "amounts":
                _need(type(value) is dict)
                projected = {}
                for name in ("total", "sub_total", "shipping_cost", "cash_on_delivery", "tax", "discounts"):
                    if name in value and value[name] is not None:
                        if name == "discounts" and type(value[name]) is list:
                            _need(len(value[name]) <= 20)
                            projected[name] = [_amount(v) for v in value[name]]
                        else:
                            projected[name] = _amount(value[name])
            elif key in {"exchange_rate", "scope_exchange_rate"}:
                _need(type(value) is dict)
                projected = {}
                for name in ("base_currency", "exchange_currency"):
                    if name in value:
                        projected[name] = _scalar(value[name], _CURRENCY)
                if "rate" in value:
                    projected["rate"] = _amount(value["rate"])
            elif key == "payment_methods":
                _need(type(value) is list and len(value) <= 20)
                projected = []
                for part in value:
                    _need(type(part) is dict)
                    item = {}
                    if "payment_method" in part:
                        item["payment_method"] = _scalar(part["payment_method"], _METHOD)
                    if "amount" in part:
                        item["amount"] = _amount(part["amount"])
                    projected.append(item)
            else:  # payment_actions: preserve known numeric observations only.
                _need(type(value) is dict)
                projected = {}
                action = value.get("remaining_action")
                if action is not None:
                    _need(type(action) is dict)
                    safe = {}
                    for name in ("paid_amount", "remaining_amount"):
                        if name in action:
                            safe[name] = _amount(action[name])
                    if "has_remaining_amount" in action:
                        _need(type(action["has_remaining_amount"]) is bool)
                        safe["has_remaining_amount"] = action["has_remaining_amount"]
                    projected["remaining_action"] = safe
            result[key] = projected
        except (PeriodReadError, ValueError, TypeError, OverflowError):
            valid = False
    _need(len(wire.canonical(result, MAX_HEADER_BYTES)) <= MAX_HEADER_BYTES, "source_bytes_limit")
    return result, valid


def creation_time(raw):
    """Require a provider creation clock, never ingestion/updated timestamps."""
    value = raw.get("date")
    if value is None:
        value = raw.get("created_at")
    zone = None
    if type(value) is dict:
        zone, value = value.get("timezone"), value.get("date")
    try:
        _need(type(value) is str and _DATE.fullmatch(value), "source_order_clock_invalid")
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() is None:
            _need(type(zone) is str and _ZONE.fullmatch(zone), "source_order_clock_invalid")
            parsed = parsed.replace(tzinfo=ZoneInfo(zone))
        return parsed.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError, KeyError):
        raise PeriodReadError("source_order_clock_invalid") from None


def _record(raw, period):
    header, valid = project_header(raw)
    created = creation_time(raw)
    day = created.astimezone(RIYADH).date().isoformat()
    _need(period["from"] <= day <= period["to"], "source_order_outside_period")
    digest = wire.header_digest(header)
    return dict(order_id=header["id"], reference_id=header.get("reference_id"),
                created_at=created.isoformat(timespec="microseconds"), original_header=header,
                header_sha256=digest, source_revision="salla-period-header-sha256:" + digest,
                financial_fields_valid=valid, details_complete=False, eligibility="unknown")


def _page(raw, number):
    _need(type(raw) is dict and raw.get("success") is True and type(raw.get("status")) is int
          and raw["status"] == 200 and type(raw.get("data")) is list)
    rows, pagination = raw["data"], raw.get("pagination")
    _need(type(pagination) is dict and len(rows) <= wire.PAGE_SIZE)
    names = ("count", "total", "perPage", "currentPage", "totalPages")
    _need(all(type(pagination.get(k)) is int for k in names), "source_pagination_inconsistent")
    count, total, per_page, current, pages = (pagination[k] for k in names)
    _need(0 <= total <= 1000000000 and 1 <= per_page <= wire.PAGE_SIZE
          and current == number and count == len(rows) and count <= per_page
          and pages >= 0, "source_pagination_inconsistent")
    if total == 0:
        _need(number == 1 and not rows and pages in (0, 1), "source_pagination_inconsistent")
    else:
        _need(pages == math.ceil(total / per_page) and 1 <= number <= pages,
              "source_pagination_inconsistent")
        _need(bool(rows), "source_page_missing")
        _need(count == (per_page if number < pages else total - per_page * (pages - 1)),
              "source_page_missing")
    return rows, (total, per_page, pages)


async def _fetch(client, path, params, token, remaining):
    _need(path in ("/store/info", "/orders"))
    try:
        async with asyncio.timeout(remaining):
            async with client.stream("GET", API_BASE + path, params=params,
                    headers={"Authorization": "Bearer " + token, "Accept": "application/json",
                             "Accept-Encoding": "identity", "Cache-Control": "no-store"},
                    follow_redirects=False) as response:
                _need(response.status_code == 200, "source_unavailable")
                headers = {}
                for name, value in response.headers.multi_items():
                    name = name.lower()
                    if name in {"content-type", "content-length", "content-encoding"}:
                        _need(name not in headers)
                        headers[name] = value
                _need(headers.get("content-type", "").split(";")[0].strip().lower() == "application/json"
                      and headers.get("content-encoding", "identity").lower() == "identity")
                length = headers.get("content-length")
                if length is not None:
                    _need(re.fullmatch(r"[0-9]{1,10}", length) and int(length) <= MAX_PAGE_BYTES,
                          "source_bytes_limit")
                body = bytearray()
                async for chunk in response.aiter_raw():
                    body.extend(chunk)
                    _need(len(body) <= MAX_PAGE_BYTES, "source_bytes_limit")
                _need(length is None or int(length) == len(body))
                return wire.decode(bytes(body), MAX_PAGE_BYTES, native=True), len(body)
    except (asyncio.TimeoutError, httpx.TimeoutException):
        raise PeriodReadError("source_timeout") from None
    except asyncio.CancelledError:
        raise
    except PeriodReadError:
        raise
    except Exception:
        raise PeriodReadError("source_unavailable") from None


class SallaPeriodReader:
    def __init__(self, *, store_id, credential, clock=None, monotonic=None,
                 client_factory=None, fetch=None):
        self._store = _identifier(store_id)
        _need(type(credential) is str and 0 < len(credential) <= 16384)
        self._token = credential
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._tick = monotonic or time.monotonic
        self._client_factory = client_factory or (lambda: httpx.AsyncClient(
            timeout=httpx.Timeout(10.0), trust_env=False, follow_redirects=False))
        self._fetch = _fetch if fetch is None else fetch

    def __repr__(self):
        return "SallaPeriodReader(<redacted>)"

    async def read(self, selected_period, *, still_bound=None, deadline=None):
        selected_period = wire.period(selected_period)
        started = self._tick()
        deadline = min(started + wire.MAX_SCAN_SECONDS, deadline) if deadline is not None else started + wire.MAX_SCAN_SECONDS
        result = dict(records=[], pages=[], reported_total=None,
                      observed_at=wire.wall(self._clock()).isoformat(timespec="microseconds"),
                      complete=False, reason="source_unavailable")
        seen, page_fingerprints = set(), set()
        transferred, retained, first = 0, 0, None

        def remaining():
            left = deadline - self._tick()
            _need(left > 0, "source_timeout")
            return left

        async def binding():
            if still_bound is not None:
                async with asyncio.timeout(remaining()):
                    _need(await still_bound(), "source_binding_changed")

        try:
            async with asyncio.timeout(remaining()):
                async with self._client_factory() as client:
                    info, size = await self._fetch(client, "/store/info", {}, self._token, remaining())
                    transferred += size
                    _need(type(info) is dict and info.get("success") is True and info.get("status") == 200
                          and type(info.get("data")) is dict
                          and _identifier(info["data"].get("id")) == self._store, "source_unavailable")
                    await binding()
                    for number in range(1, wire.MAX_PAGES + 1):
                        raw, size = await self._fetch(client, "/orders", {
                            "page": number, "per_page": wire.PAGE_SIZE, "format": "light",
                            "from_date": selected_period["from"], "to_date": selected_period["to"],
                        }, self._token, remaining())
                        transferred += size
                        _need(transferred <= MAX_TRANSFER_BYTES, "source_bytes_limit")
                        rows, pagination = _page(raw, number)
                        for native_row in rows:
                            _need(type(native_row) is dict)
                            for scope_key in ("store_id", "merchant_id"):
                                if scope_key in native_row:
                                    _need(_identifier(native_row[scope_key]) == self._store, "source_unavailable")
                        if first is None:
                            first = pagination
                            result["reported_total"] = first[0]
                            result["observed_at"] = wire.wall(self._clock()).isoformat(timespec="microseconds")
                        _need(first == pagination, "source_pagination_inconsistent")
                        ids = [_identifier(row.get("id")) if type(row) is dict else _identifier(None)
                               for row in rows]
                        fingerprint = hashlib.sha256(wire.canonical(ids)).hexdigest()
                        _need(fingerprint not in page_fingerprints, "source_page_repeated")
                        page_fingerprints.add(fingerprint)
                        _need(len(ids) == len(set(ids)) and not seen.intersection(ids), "source_duplicate_identity")
                        _need(len(result["records"]) + len(rows) <= wire.MAX_RECORDS, "source_record_limit")
                        projected = [_record(row, selected_period) for row in rows]
                        retained += len(wire.canonical(projected))
                        _need(retained <= MAX_RETAINED_BYTES, "source_bytes_limit")
                        await binding()
                        result["records"].extend(projected)
                        seen.update(ids)
                        total, per_page, pages = pagination
                        result["pages"].append(dict(page=number, count=len(rows), total=total,
                            total_pages=pages, per_page=per_page,
                            sha256=wire.page_digest(projected)))
                        if total == 0 or number == pages:
                            _need(len(seen) == total, "source_pagination_inconsistent")
                            remaining()
                            result.update(complete=True, reason="complete")
                            break
                    else:
                        result["reason"] = "source_record_limit"
        except (asyncio.TimeoutError, httpx.TimeoutException):
            result.update(complete=False, reason="source_timeout")
        except asyncio.CancelledError:
            raise
        except PeriodReadError as error:
            result.update(complete=False, reason=error.code)
        except Exception:
            result.update(complete=False, reason="source_unavailable")
        return result
