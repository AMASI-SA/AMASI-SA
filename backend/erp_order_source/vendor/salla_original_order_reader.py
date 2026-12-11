"""Read one complete, store-bound Salla observation using GET requests only.

Primary contracts reviewed for this reader:
https://docs.salla.dev/5394147e0 (light order details; items are separate)
https://docs.salla.dev/order-items/list (native items and their amounts)
https://docs.salla.dev/5394261e0 (the token's store identity)
https://docs.salla.dev/pagination (sequential pages and pagination counts)

The credential and its permitted purpose are supplied by trusted local policy.
The purpose declaration does not prove OAuth scopes or Mezan owner authority.
No credential is discovered, refreshed, written, printed or put in a URL. The
production transport connects only to api.salla.dev with certificate validation;
the injected HTTP seam is for trusted tests/adapters, never request input.

Two complete item reads are bracketed by three identical native headers. This
detects changes observed during collection; it is not a server-side transaction
or a proof against an unobservable change-and-revert. Absent pagination is
accepted under the documented unpaginated order-items response contract. When
pagination is present every page/count/total must agree. No server URL is used
to select an endpoint. Prices, VAT, FX, payment facts and buyer data are retained
without normalization or financial interpretation.

The returned object contains PII. Its repr is redacted, but callers must not log
its payload properties. Its content revision is a local digest of the observed
complete payload, not an upstream revision number. A separately authenticated
producer must bind the real owner/request scope before signing or delivery.
This module has no CLI, scheduler, posting operation or automatic retry.
"""
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import http.client
import json
import math
import re
import ssl
import time


SCHEMA = "salla-complete-original-observation-v1"
PURPOSE = "erp_original_order_read"
API_HOST = "api.salla.dev"
API_PREFIX = "/admin/v2"
PAGE_SIZE = 60
MAX_PAGES = 10
MAX_ITEMS = 500
MAX_RESPONSE_BYTES = 2_000_000
MAX_TOTAL_BYTES = 8_000_000
MAX_DEPTH = 32
REQUEST_TIMEOUT = 5.0
MAX_ELAPSED = 30.0


class SallaReadError(ValueError):
    """Fixed, payload-free failure code; no upstream error text is exposed."""


def _require(ok, code):
    if not ok:
        raise SallaReadError(code)


def _identifier(value):
    if type(value) is int:
        value = str(value)
    _require(type(value) is str and re.fullmatch(r"[1-9][0-9]{0,19}", value),
             "salla_reader_identity_invalid")
    return value


def _canonical(value):
    pending = [(value, 0)]
    while pending:
        item, depth = pending.pop()
        _require(depth <= MAX_DEPTH, "salla_reader_json_invalid")
        if type(item) is dict:
            _require(all(type(key) is str for key in item), "salla_reader_json_invalid")
            pending.extend((child, depth + 1) for child in item.values())
        elif type(item) is list:
            pending.extend((child, depth + 1) for child in item)
        else:
            _require(item is None or type(item) in (str, bool, int, float), "salla_reader_json_invalid")
    try:
        result = json.dumps(value, ensure_ascii=True, sort_keys=True,
                            separators=(",", ":"), allow_nan=False).encode("ascii")
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise SallaReadError("salla_reader_json_invalid") from None
    _require(len(result) <= MAX_RESPONSE_BYTES, "salla_reader_response_too_large")
    return result


def _pairs(values):
    result = {}
    for key, value in values:
        _require(key not in result, "salla_reader_json_invalid")
        result[key] = value
    return result


def _reject_constant(_value):
    raise SallaReadError("salla_reader_json_invalid")


def _decode(raw):
    try:
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_reject_constant)
        _canonical(result)
        return result
    except SallaReadError:
        raise
    except (ValueError, TypeError, UnicodeError, OverflowError, RecursionError):
        raise SallaReadError("salla_reader_json_invalid") from None


@dataclass(frozen=True, repr=False)
class SallaHTTPResponse:
    """Bounded HTTP seam result. Its body and headers must not be logged."""

    status: int
    headers: dict
    body: bytes


def _exchange(connection, path, headers, *, timeout, max_bytes):
    """Shared wire reader; the production caller always constructs pinned HTTPS.

    Per-operation socket timeouts and an elapsed read budget reject late results.
    The outer reader also enforces its whole-observation admission deadline.
    """
    deadline = time.monotonic() + timeout
    response = None
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        received_headers = {}
        for key, value in response.getheaders():
            key = key.lower()
            received_headers[key] = received_headers[key] + "," + value if key in received_headers else value
        chunks, length = [], 0
        while True:
            remaining = deadline - time.monotonic()
            _require(remaining > 0, "salla_reader_http_failed")
            if connection.sock is not None:
                connection.sock.settimeout(remaining)
            chunk = response.read1(min(65_536, max_bytes + 1 - length))
            if not chunk:
                break
            chunks.append(chunk)
            length += len(chunk)
            if length > max_bytes:
                break
        _require(time.monotonic() <= deadline, "salla_reader_http_failed")
        return SallaHTTPResponse(response.status, received_headers, b"".join(chunks))
    except Exception:
        raise SallaReadError("salla_reader_http_failed") from None
    finally:
        # Cleanup cannot leak an exception containing a URL, body or credential.
        try:
            if response is not None:
                response.close()
        except Exception:
            pass
        try:
            connection.close()
        except Exception:
            pass


def _https_get(path, *, headers, timeout, max_bytes):
    try:
        connection = http.client.HTTPSConnection(API_HOST, timeout=timeout, context=ssl.create_default_context())
    except Exception:
        raise SallaReadError("salla_reader_http_failed") from None
    return _exchange(connection, path, headers, timeout=timeout, max_bytes=max_bytes)


class SallaOrderObservation:
    """Detached source evidence; this object is not an authentication token."""

    __slots__ = ("_header", "_items", "_order", "_metadata")

    def __init__(self, header, items, original_order, metadata):
        self._header, self._items = _canonical(header), _canonical(items)
        self._order, self._metadata = _canonical(original_order), _canonical(metadata)

    def __repr__(self):
        return "<SallaOrderObservation: sensitive payload omitted>"

    @property
    def native_header(self):
        return json.loads(self._header)

    @property
    def native_items(self):
        return json.loads(self._items)

    @property
    def original_order(self):
        return json.loads(self._order)

    @property
    def metadata(self):
        return json.loads(self._metadata)


class SallaOriginalOrderReader:
    """Explicit one-order reads with a fixed origin and a configured store ID.

    ``http_get(path, headers=..., timeout=..., max_bytes=...)`` is a trusted
    injection seam returning SallaHTTPResponse. Clock injections are test seams;
    production defaults obtain current UTC and monotonic time themselves.
    No Mezan owner, signing secret or source authorization is inferred here.
    """

    def __init__(self, *, store_id, credential, credential_purpose, http_get=None,
                 clock=None, monotonic=None, request_timeout=REQUEST_TIMEOUT,
                 max_elapsed=MAX_ELAPSED):
        self._store_id = _identifier(store_id)
        _require(credential_purpose == PURPOSE, "salla_reader_credential_purpose_required")
        _require(type(credential) is str
                 and re.fullmatch(r"[A-Za-z0-9._~+/=-]{16,8192}", credential),
                 "salla_reader_credential_invalid")
        for value, maximum in ((request_timeout, REQUEST_TIMEOUT), (max_elapsed, MAX_ELAPSED)):
            _require(type(value) in (int, float) and math.isfinite(value) and 0 < value <= maximum,
                     "salla_reader_limits_invalid")
        self._credential = credential
        self._get = _https_get if http_get is None else http_get
        self._clock = (lambda: datetime.now(timezone.utc)) if clock is None else clock
        self._monotonic = time.monotonic if monotonic is None else monotonic
        self._request_timeout, self._max_elapsed = request_timeout, max_elapsed
        _require(all(callable(value) for value in (self._get, self._clock, self._monotonic)),
                 "salla_reader_configuration_invalid")

    def _wall(self):
        try:
            value = self._clock()
            _require(isinstance(value, datetime) and value.utcoffset() is not None,
                     "salla_reader_clock_invalid")
            return value.astimezone(timezone.utc)
        except Exception:
            raise SallaReadError("salla_reader_clock_invalid") from None

    def _tick(self):
        try:
            value = self._monotonic()
            _require(type(value) in (int, float) and math.isfinite(value), "salla_reader_clock_invalid")
            return value
        except Exception:
            raise SallaReadError("salla_reader_clock_invalid") from None

    def _fetch(self, path, session):
        tick = self._tick()
        remaining = self._max_elapsed - (tick - session["started_tick"])
        _require(tick >= session["last_tick"] and remaining > 0, "salla_reader_observation_expired")
        session["last_tick"] = tick
        headers = {"Authorization": "Bearer " + self._credential, "Accept": "application/json",
                   "Accept-Encoding": "identity", "Cache-Control": "no-cache", "Pragma": "no-cache"}
        try:
            response = self._get(path, headers=headers, timeout=min(self._request_timeout, remaining),
                                 max_bytes=MAX_RESPONSE_BYTES)
        except Exception:
            raise SallaReadError("salla_reader_http_failed") from None
        completed = self._tick()
        _require(completed >= tick and completed - session["started_tick"] <= self._max_elapsed,
                 "salla_reader_observation_expired")
        session["last_tick"] = completed
        session["requests"] += 1
        _require(isinstance(response, SallaHTTPResponse) and type(response.status) is int
                 and type(response.headers) is dict and type(response.body) is bytes,
                 "salla_reader_http_response_invalid")
        _require(not 300 <= response.status < 400, "salla_reader_redirect_rejected")
        if response.status in (401, 403):
            raise SallaReadError("salla_reader_access_denied")
        _require(response.status == 200, "salla_reader_http_status_rejected")
        _require(all(type(k) is str and type(v) is str for k, v in response.headers.items()),
                 "salla_reader_http_response_invalid")
        received = {key.lower(): value for key, value in response.headers.items()}
        _require(received.get("content-type", "").split(";", 1)[0].strip().lower() == "application/json"
                 and received.get("content-encoding", "identity").lower() == "identity",
                 "salla_reader_content_type_rejected")
        if "content-length" in received:
            value = received["content-length"]
            _require(re.fullmatch(r"[0-9]{1,10}", value)
                     and int(value) == len(response.body), "salla_reader_response_truncated")
        if "age" in received:
            _require(re.fullmatch(r"[0-9]+", received["age"]) and int(received["age"]) == 0,
                     "salla_reader_cached_response_rejected")
        session["bytes"] += len(response.body)
        _require(0 < len(response.body) <= MAX_RESPONSE_BYTES and session["bytes"] <= MAX_TOTAL_BYTES,
                 "salla_reader_response_too_large")
        result = _decode(response.body)
        _require(type(result) is dict and type(result.get("status")) is int and result["status"] == 200
                 and result.get("success") is True and "data" in result,
                 "salla_reader_envelope_invalid")
        _require(not ({"_partial", "partial", "has_more", "next_page", "cursor", "meta", "links"} & set(result)),
                 "salla_reader_pagination_unsupported")
        return result

    def _scope(self, value, *, order_id=None):
        _require(type(value) is dict, "salla_reader_native_shape_invalid")
        if order_id is not None:
            _require(_identifier(value.get("id")) == order_id, "salla_reader_order_scope_mismatch")
        for field in ("store_id", "merchant_id"):
            if field in value:
                _require(_identifier(value[field]) == self._store_id, "salla_reader_store_scope_mismatch")
        for field in ("store", "merchant"):
            if field in value:
                identity = value[field]
                if type(identity) is dict:
                    identity = identity.get("id")
                _require(_identifier(identity) == self._store_id, "salla_reader_store_scope_mismatch")

    def _items(self, order_id, session):
        items, ids, pages, expected = [], set(), [], None
        for page in range(1, MAX_PAGES + 1):
            envelope = self._fetch(API_PREFIX + "/orders/items?order_id=" + order_id
                                   + "&page=" + str(page) + "&per_page=" + str(PAGE_SIZE), session)
            rows = envelope["data"]
            _require(type(rows) is list, "salla_reader_items_invalid")
            pagination = envelope.get("pagination")
            if "pagination" in envelope:
                keys = ("count", "total", "perPage", "currentPage", "totalPages")
                _require(type(pagination) is dict and all(type(pagination.get(k)) is int for k in keys),
                         "salla_reader_pagination_invalid")
                count, total, size, current, last = (pagination[k] for k in keys)
                _require(0 <= total <= MAX_ITEMS and 0 < size <= PAGE_SIZE and current == page
                         and count == len(rows) and 0 <= last <= MAX_PAGES
                         and (last == (total + size - 1) // size if total else last in (0, 1))
                         and len(rows) == min(size, max(0, total - (page - 1) * size)),
                         "salla_reader_pagination_invalid")
                signature = (total, size, last)
                _require(expected is None or expected == signature, "salla_reader_pagination_changed")
                expected = signature
                links = pagination.get("links", {})
                # Native Salla uses [] for an empty links collection as well
                # as {}. Counts still drive every page in both complete passes.
                if type(links) is list and not links:
                    links = {}
                _require(type(links) is dict
                         and not (page >= last and any(links.get(k) for k in ("next", "next_page", "next_page_url"))),
                         "salla_reader_pagination_invalid")
                # Link URLs are never followed, even when they point off-origin.
                complete = page >= last
                pages.append({key: pagination[key] for key in keys})
            else:
                _require(page == 1 and expected is None, "salla_reader_pagination_missing")
                complete = True
                pages.append(None)
            for row in rows:
                _require(type(row) is dict and "quantity" in row and type(row.get("amounts")) is dict
                         and {"price_without_tax", "total"} <= set(row["amounts"]),
                         "salla_reader_native_item_incomplete")
                identity = _identifier(row.get("id"))
                _require(identity not in ids, "salla_reader_duplicate_item")
                ids.add(identity)
                if "order_id" in row:
                    _require(_identifier(row["order_id"]) == order_id, "salla_reader_item_scope_mismatch")
                self._scope(row)
                items.append(row)
                _require(len(items) <= MAX_ITEMS, "salla_reader_item_limit_exceeded")
            if complete:
                _require(expected is None or len(items) == expected[0], "salla_reader_items_truncated")
                return items, pages
        raise SallaReadError("salla_reader_page_limit_exceeded")

    def read(self, order_id):
        order_id = _identifier(order_id)
        started = self._wall()
        tick = self._tick()
        session = {"started_tick": tick, "last_tick": tick, "requests": 0, "bytes": 0}
        store = self._fetch(API_PREFIX + "/store/info", session)["data"]
        _require(type(store) is dict and _identifier(store.get("id")) == self._store_id,
                 "salla_reader_store_scope_mismatch")
        path = API_PREFIX + "/orders/" + order_id + "?format=light"

        def header():
            result = self._fetch(path, session)["data"]
            self._scope(result, order_id=order_id)
            return result

        first = header()
        first_bytes = _canonical(first)
        items, pages = self._items(order_id, session)
        _require(_canonical(header()) == first_bytes, "salla_reader_order_changed")
        repeated_items, repeated_pages = self._items(order_id, session)
        _require(_canonical(items) == _canonical(repeated_items) and pages == repeated_pages,
                 "salla_reader_items_changed")
        _require(_canonical(header()) == first_bytes, "salla_reader_order_changed")
        if "items" in first:
            _require(_canonical(first["items"]) == _canonical(items), "salla_reader_header_items_conflict")
        original = deepcopy(first)
        original["items"] = deepcopy(items)
        complete_bytes = _canonical(original)
        completed = self._wall()
        _require(0 <= (completed - started).total_seconds() <= self._max_elapsed,
                 "salla_reader_clock_invalid")
        digest = hashlib.sha256(complete_bytes).hexdigest()
        metadata = dict(schema=SCHEMA, source="salla", store_id=self._store_id, order_id=order_id,
            observed_at=completed.isoformat(timespec="microseconds"),
            observation_started_at=started.isoformat(timespec="microseconds"),
            source_revision="salla-complete-sha256:" + digest, order_sha256=digest,
            header_sha256=hashlib.sha256(first_bytes).hexdigest(),
            items_sha256=hashlib.sha256(_canonical(items)).hexdigest(),
            item_count=len(items), pages_per_pass=len(pages), request_count=session["requests"],
            coherence="repeated_header_and_items_agreement",
            items_completeness_basis="pagination_totals" if pages[0] is not None else "unpaginated_endpoint_contract",
            store_identity_verified=True, credential_purpose_declared=PURPOSE,
            producer_scope_authenticated=False, network_performed=True, posting_performed=False)
        return SallaOrderObservation(first, items, original, metadata)
