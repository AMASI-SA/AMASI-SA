"""Independent native pagination, actual ASGI auth and encrypted-token tests."""
import asyncio
from copy import deepcopy
from datetime import timedelta
import json
import time

from cryptography.fernet import Fernet
from fastapi import APIRouter, FastAPI
import httpx
import pytest

from erp_order_source import period_wire as wire
from erp_order_source import period_reader as reader_module
from erp_order_source import period_routes
from erp_order_source.metadata import MongoSourceMetadata, NONCES, RATES
from erp_order_source.period_reader import SallaPeriodReader, project_header
from erp_order_source.period_service import PeriodSourceService
from erp_order_source.period_routes import make_erp_order_period_router, mount_erp_order_period_if_enabled
from erp_order_source.vendor import order_source_request_auth as original_auth
from test_erp_order_source import CONFIG, NOW, OWNER, STORE_ID, TOKEN, PRIVATE, Database, environment


PERIOD = {"from": "2026-12-10", "to": "2026-12-10"}


def order(identity=60001):
    return {"id": identity, "reference_id": identity + 100000, "store_id": int(STORE_ID),
            "date": {"date": "2026-12-10 11:20:30.123456", "timezone": "Asia/Riyadh", "timezone_type": 3},
            "currency": "SAR", "total": {"amount": "115.01", "currency": "SAR"},
            "status": {"id": 123, "slug": "completed", "name": PRIVATE},
            "payment_method": "mada", "is_pending_payment": False,
            "payment_actions": {"remaining_action": {"has_remaining_amount": False,
                "paid_amount": {"amount": "115.01", "currency": "SAR"}, "phone": PRIVATE}},
            "customer": {"name": PRIVATE, "email": PRIVATE}, "notes": PRIVATE,
            "items": [{"name": PRIVATE, "price": 1.0}], "access_token": TOKEN}


class Stream(httpx.AsyncByteStream):
    def __init__(self, body, *, drip=0):
        self.body, self.drip = body, drip

    async def __aiter__(self):
        if self.drip:
            for offset in range(0, len(self.body), 20):
                await asyncio.sleep(self.drip)
                yield self.body[offset:offset + 20]
        else:
            yield self.body


class Provider:
    def __init__(self, rows=None):
        self.rows = [order()] if rows is None else rows
        self.requests = []
        self.change = None
        self.status = 200
        self.store = STORE_ID
        self.delay = self.drip = 0
        self.content_type = "application/json"
        self.encoding = "identity"
        self.raw = None
        self.after_page = None

    async def handle(self, request):
        assert request.method == "GET" and request.url.host == "api.salla.dev"
        assert request.headers["authorization"] == "Bearer " + TOKEN
        self.requests.append((request.url.path, dict(request.url.params)))
        if self.delay:
            await asyncio.sleep(self.delay)
        if request.url.path == "/admin/v2/store/info":
            result = {"status": 200, "success": True, "data": {"id": int(self.store)}}
        else:
            assert request.url.path == "/admin/v2/orders"
            params = dict(request.url.params)
            assert params["per_page"] == "30" and params["format"] == "light"
            assert params["from_date"] == PERIOD["from"] and params["to_date"] == PERIOD["to"]
            page = int(params["page"])
            rows = deepcopy(self.rows[(page - 1) * 30:page * 30])
            result = {"status": 200, "success": True, "data": rows,
                      "pagination": {"count": len(rows), "total": len(self.rows), "perPage": 30,
                                     "currentPage": page, "totalPages": (len(self.rows) + 29) // 30 or 1,
                                     "links": {"next": "https://untrusted.invalid/not-followed"}}}
            if self.change:
                self.change(result, page)
            if self.after_page:
                await self.after_page(page)
        raw = self.raw if self.raw is not None else json.dumps(result, ensure_ascii=False).encode()
        return httpx.Response(self.status, headers={"Content-Type": self.content_type,
            "Content-Encoding": self.encoding, "Content-Length": str(len(raw))},
            stream=Stream(raw, drip=self.drip))

    def factory(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle), trust_env=False)

    def reader(self, **kwargs):
        return SallaPeriodReader(client_factory=self.factory, **kwargs)


def scan(provider, **kwargs):
    return asyncio.run(provider.reader(store_id=STORE_ID, credential=TOKEN, clock=lambda: NOW)
                       .read(PERIOD, **kwargs))


def request_bytes(nonce="a" * 64, now=NOW):
    request = wire.make_period_request(**CONFIG.expected_scope(), period=PERIOD,
                                      request_id=nonce, requested_at=now.isoformat())
    raw = wire.canonical(request)
    headers = wire.make_request_headers(raw, key_id=CONFIG.key_id, secret=CONFIG.secret, now=now)
    return request, raw, {**headers, "Content-Type": "application/json"}


def make_app(db, provider, fernet, *, clock=None):
    app, api = FastAPI(), APIRouter(prefix="/api")
    service = PeriodSourceService(db, CONFIG, decrypt=lambda raw: fernet.decrypt(raw).decode(),
        reader_factory=provider.reader, clock=clock or (lambda: NOW))
    api.include_router(make_erp_order_period_router(service, MongoSourceMetadata(db)))
    app.include_router(api)
    return app


async def send(app, body, headers, path=wire.SOURCE_PATH):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://fixture.invalid") as client:
        return await client.post(path, content=body, headers=headers)


def setup(rows=None):
    key = Fernet(Fernet.generate_key())
    db = Database(key.encrypt(TOKEN.encode()))
    provider = Provider(rows)
    return db, provider, make_app(db, provider, key)


def test_independent_sequential_inventory_finds_unseen_orders_and_never_claims_paid_eligibility():
    db, provider, app = setup([order(n) for n in range(60001, 60066)])
    before = deepcopy(db.salla_integrations.rows)
    request, raw, headers = request_bytes()
    response = asyncio.run(send(app, raw, headers))
    assert response.status_code == 200, response.text
    actual = wire.verify_period_response(response.content, expected_request=request,
                                         key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    assert actual["complete"] is True and actual["reported_total"] == 65
    assert len(actual["records"]) == 65 and len(actual["pages"]) == 3
    assert [params.get("page") for path, params in provider.requests if path.endswith("/orders")] == ["1", "2", "3"]
    assert all(r["eligibility"] == "unknown" and r["details_complete"] is False for r in actual["records"])
    assert actual["details_complete"] is False
    assert actual["records"][0]["created_at"] == "2026-12-10T08:20:30.123456+00:00"
    assert "unified_orders" not in db.reads and "integration_inbox" not in db.reads
    assert db.salla_integrations.rows == before and set(db.writes) == {NONCES, RATES}
    assert len(db[NONCES].rows) == 1 and db[RATES].rows[0]["count"] == 1
    assert PRIVATE not in response.text and TOKEN not in response.text
    assert "no-store" in response.headers["cache-control"]


def test_empty_explicit_period_can_prove_zero_identities_only():
    actual = scan(Provider([]))
    assert actual["complete"] is True and actual["reported_total"] == 0
    assert actual["records"] == [] and len(actual["pages"]) == 1


@pytest.mark.parametrize("mode,reason", [
    ("total_changed", "source_pagination_inconsistent"),
    ("missing_page", "source_page_missing"),
    ("repeated_page", "source_page_repeated"),
    ("duplicate_id", "source_duplicate_identity"),
    ("wrong_page", "source_pagination_inconsistent"),
    ("wrong_count", "source_pagination_inconsistent"),
    ("missing_metadata", "source_pagination_inconsistent"),
])
def test_partial_provider_pages_never_become_complete(mode, reason):
    provider = Provider([order(n) for n in range(60001, 60061)])
    def change(body, page):
        if page != 2:
            return
        pagination = body["pagination"]
        if mode == "total_changed":
            pagination.update(total=90, totalPages=3)
        elif mode == "missing_page":
            body["data"] = []
            pagination["count"] = 0
        elif mode == "repeated_page":
            body["data"] = deepcopy(provider.rows[:30])
        elif mode == "duplicate_id":
            body["data"][0] = deepcopy(provider.rows[0])
        elif mode == "wrong_page":
            pagination["currentPage"] = 3
        elif mode == "wrong_count":
            pagination["count"] = 29
        else:
            pagination.pop("total")
    provider.change = change
    result = scan(provider)
    assert result["complete"] is False and result["reason"] == reason
    assert len(result["records"]) == 30 and len(result["pages"]) == 1


@pytest.mark.parametrize("field,value,reason", [
    ("date", None, "source_order_clock_invalid"),
    ("date", "2026-12-10 11:20:30", "source_order_clock_invalid"),
    ("date", {"date": "2026-12-09 23:59:59", "timezone": "Asia/Riyadh"}, "source_order_outside_period"),
    ("store_id", 999, "source_unavailable"),
])
def test_native_creation_scope_is_required_and_updated_at_cannot_replace_it(field, value, reason):
    item = order()
    item[field] = value
    item["updated_at"] = "2026-12-10T12:00:00+03:00"
    result = scan(Provider([item]))
    assert result["complete"] is False and result["reason"] == reason
    assert result["records"] == []


def test_utc_creation_clock_is_filtered_in_riyadh_calendar_days():
    item = order()
    item["date"] = "2026-12-09T22:15:00Z"
    result = scan(Provider([item]))
    assert result["complete"] is True
    assert result["records"][0]["created_at"] == "2026-12-09T22:15:00.000000+00:00"


def test_native_decimal_lexeme_is_retained_without_binary_float_rounding_or_pii():
    item = order()
    item["total"]["amount"] = 1.01
    item["total"]["customer"] = PRIVATE
    item["payment_methods"] = [{"amount": "1.01", "payment_method": "bank", "transaction_reference": PRIVATE}]
    result = scan(Provider([item]))
    header = result["records"][0]["original_header"]
    assert header["total"] == {"amount": "1.01", "currency": "SAR"}
    assert header["payment_methods"] == [{"amount": "1.01", "payment_method": "bank"}]
    assert PRIVATE not in json.dumps(result)


def test_malformed_financial_field_stays_explicitly_unknown_without_default_amount():
    item = order()
    item["total"] = {"amount": {"customer": PRIVATE}}
    result = scan(Provider([item]))
    record = result["records"][0]
    assert result["complete"] is True  # identity enumeration only
    assert record["financial_fields_valid"] is False and record["eligibility"] == "unknown"
    assert "total" not in record["original_header"]
    assert PRIVATE not in json.dumps(result)


def test_provider_limit_5000_has_no_silent_overflow_or_unbounded_details():
    provider = Provider([order(n) for n in range(60001, 65002)])
    result = scan(provider)
    assert result["complete"] is False and result["reason"] == "source_record_limit"
    assert len(result["records"]) == 4980 and len(result["pages"]) == 166
    assert len(provider.requests) == 168
    assert {path for path, _ in provider.requests} == {"/admin/v2/orders", "/admin/v2/store/info"}


def test_exact_5000_limit_can_be_verified_without_truncating_the_last_page():
    provider = Provider([order(n) for n in range(60001, 65001)])
    result = scan(provider)
    assert result["complete"] is True and len(result["records"]) == 5000
    assert len(result["pages"]) == 167 and result["pages"][-1]["count"] == 20
    request, _, _ = request_bytes()
    body = wire.seal_period_response(request, result, key_id=CONFIG.key_id, secret=CONFIG.secret,
                                    exported_at=NOW.isoformat())
    verified = wire.verify_period_response(body, expected_request=request,
                                          key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    assert verified["complete"] is True and len(body) < wire.MAX_BYTES


@pytest.mark.parametrize("bound", ["MAX_TRANSFER_BYTES", "MAX_RETAINED_BYTES"])
def test_aggregate_byte_bounds_return_partial_not_a_small_complete_inventory(bound, monkeypatch):
    monkeypatch.setattr(reader_module, bound, 100)
    result = scan(Provider())
    assert result["complete"] is False and result["reason"] == "source_bytes_limit"


def test_whole_scan_admission_limit_is_not_recharged_for_each_provider_page():
    async def run():
        db, provider, app = setup([order(n) for n in range(60001, 60032)])
        responses = []
        for number in range(1, 8):
            _, raw, headers = request_bytes(nonce=f"{number:064x}")
            responses.append(await send(app, raw, headers))
        assert [r.status_code for r in responses] == [200] * 6 + [429]
        assert len(provider.requests) == 18 and db[RATES].rows[0]["count"] == 7
    asyncio.run(run())


@pytest.mark.parametrize("mode", ["delay", "drip"])
def test_wall_deadline_interrupts_slow_headers_and_bodies(mode):
    provider = Provider()
    setattr(provider, mode, 0.08)
    started = time.monotonic()
    result = scan(provider, deadline=started + 0.03)
    assert time.monotonic() - started < 0.25
    assert result["complete"] is False and result["reason"] == "source_timeout"


@pytest.mark.parametrize("mode", ["redirect", "encoding", "content_type", "too_big", "duplicate_json", "wrong_store"])
def test_transport_refuses_untrusted_or_incomplete_source_before_enumeration(mode, monkeypatch):
    provider = Provider()
    if mode == "redirect":
        provider.status = 302
    elif mode == "encoding":
        provider.encoding = "gzip"
    elif mode == "content_type":
        provider.content_type = "text/html"
    elif mode == "too_big":
        monkeypatch.setattr(reader_module, "MAX_PAGE_BYTES", 10)
    elif mode == "duplicate_json":
        provider.raw = b'{"success":true,"success":false}'
    else:
        provider.store = "999"
    result = scan(provider)
    assert result["complete"] is False and result["records"] == []
    assert len(provider.requests) == 1


def test_existing_grant_does_not_enable_period_endpoint_without_its_own_flag():
    class NoDatabase:
        def __getattr__(self, _):
            raise AssertionError("default-off database access")
    router = APIRouter()
    assert mount_erp_order_period_if_enabled(router, NoDatabase(), environment()) is False
    assert router.routes == []
    with pytest.raises(ValueError, match="erp_period_configuration_invalid"):
        mount_erp_order_period_if_enabled(router, NoDatabase(), {"MEZAN_ERP_PERIOD_SOURCE_ENABLED": "1"})


@pytest.mark.parametrize("change", ["cookie", "bearer", "duplicate_header", "query", "wrong_key", "old_domain", "expired", "owner"])
def test_authentication_refusals_have_no_business_or_provider_reads(change):
    db, provider, app = setup()
    request, raw, headers = request_bytes()
    path = wire.SOURCE_PATH
    if change == "cookie":
        headers["Cookie"] = "mezan-session=ignored"
    elif change == "bearer":
        headers["Authorization"] = "Bearer " + TOKEN
    elif change == "duplicate_header":
        headers = list(headers.items()) + [("x-mezan-erp-key-id", CONFIG.key_id)]
    elif change == "query":
        path += "?page=2"
    elif change == "wrong_key":
        headers["X-Mezan-ERP-Key-Id"] = "not-this-grant"
    elif change == "old_domain":
        headers["X-Mezan-ERP-Signature"] = original_auth._mac(raw, CONFIG.key_id, int(NOW.timestamp()), request["request_id"], CONFIG.secret)
    elif change == "expired":
        request, raw, headers = request_bytes(now=NOW - timedelta(seconds=301))
    else:
        request["mezan_owner_id"] = "other-owner"
        raw = wire.canonical(request)
        headers = {**wire.make_request_headers(raw, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW), "Content-Type": "application/json"}
    response = asyncio.run(send(app, raw, headers, path))
    assert response.status_code == 401 and response.json() == {"detail": "erp_period_unauthorized"}
    assert provider.requests == [] and db.reads == [] and db.writes == []
    assert TOKEN not in response.text and PRIVATE not in response.text


def test_replayed_request_cannot_issue_a_second_independent_scan():
    async def run():
        db, provider, app = setup()
        _, raw, headers = request_bytes()
        responses = await asyncio.gather(*(send(app, raw, headers) for _ in range(8)))
        assert sorted(r.status_code for r in responses) == [200] + [401] * 7
        assert len(provider.requests) == 2 and db[RATES].rows[0]["count"] == 1
    asyncio.run(run())


def test_rotated_binding_retains_only_previously_confirmed_partial_pages():
    db, provider, app = setup([order(n) for n in range(60001, 60061)])
    async def rotate(page):
        if page == 2:
            db.salla_integrations.rows[0]["token_revision"] = "rotated-during-page-2"
    provider.after_page = rotate
    request, raw, headers = request_bytes()
    response = asyncio.run(send(app, raw, headers))
    assert response.status_code == 200, response.text
    result = wire.verify_period_response(response.content, expected_request=request,
                                        key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    assert result["complete"] is False and result["reason"] == "source_binding_changed"
    assert len(result["records"]) == 30


def test_revoked_owner_denies_even_previously_observed_partial_data():
    db, provider, app = setup()
    async def revoke(_page):
        db.users.rows[0]["is_active"] = False
    provider.after_page = revoke
    _, raw, headers = request_bytes()
    response = asyncio.run(send(app, raw, headers))
    assert response.status_code == 503 and response.json() == {"detail": "erp_period_unavailable"}
    assert "signature" not in response.text


@pytest.mark.parametrize("target", ["read_error", "write_error"])
def test_database_errors_are_fixed_and_never_disclose_private_exception_content(target):
    db, provider, app = setup()
    setattr(db, target, True)
    _, raw, headers = request_bytes()
    response = asyncio.run(send(app, raw, headers))
    assert response.status_code == 503 and response.json() == {"detail": "erp_period_unavailable"}
    assert provider.requests == [] and TOKEN not in response.text and PRIVATE not in response.text


def signed_result():
    request, _, _ = request_bytes()
    inventory = scan(Provider())
    raw = wire.seal_period_response(request, inventory, key_id=CONFIG.key_id, secret=CONFIG.secret,
                                    exported_at=NOW.isoformat())
    return request, wire.decode(raw)


@pytest.mark.parametrize("change", ["digest", "eligibility", "details", "wrong_order", "count", "page_hash", "stale", "other_period", "extra_private_field"])
def test_even_signed_inconsistent_or_overclaiming_inventory_is_rejected(change):
    request, value = signed_result()
    row = value["records"][0]
    if change == "digest":
        row["original_header"]["total"]["amount"] = "999.00"
    elif change == "eligibility":
        row["eligibility"] = "eligible"
    elif change == "details":
        row["details_complete"] = True
    elif change == "wrong_order":
        row["order_id"] = "999"
    elif change == "count":
        value["reported_total"] = 2
    elif change == "page_hash":
        value["pages"][0]["sha256"] = "f" * 64
    elif change == "stale":
        value["observed_at"] = (NOW - timedelta(seconds=301)).isoformat()
    elif change == "other_period":
        value["request"]["period"] = {"from": "2026-12-09", "to": "2026-12-09"}
    else:
        row["original_header"]["customer"] = PRIVATE
    unsigned = {k: v for k, v in value.items() if k != "signature"}
    value["signature"] = wire._response_signature(unsigned, CONFIG.secret)
    with pytest.raises(wire.PeriodProtocolError):
        wire.verify_period_response(wire.canonical(value), expected_request=request,
                                    key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)


@pytest.mark.parametrize("period", [
    {"from": "2026-11-01", "to": "2026-12-10"},
    {"from": "2026-12-11", "to": "2026-12-10"},
    {"from": "2026-12-01"}, {"from": "2026-12-01", "to": "2026-12-10", "url": "https://x.invalid"},
])
def test_explicit_bounded_date_contract_rejects_alternate_filters(period):
    with pytest.raises(wire.PeriodProtocolError):
        wire.make_period_request(**CONFIG.expected_scope(), period=period, request_id="a" * 64,
                                 requested_at=NOW.isoformat())
