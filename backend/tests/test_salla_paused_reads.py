"""The two unapproved collection reads must never reach Salla."""
import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
import respx

from salla_integration import service as svc


@pytest.mark.parametrize("path", [
    "/transactions", "/transactions/", "/transactions?order_id=123&per_page=100",
    "/shipments", "/shipments/", "/shipments?order_id=123",
])
def test_repeated_and_concurrent_paused_reads_never_refresh_or_send(monkeypatch, path):
    ensure = AsyncMock(return_value="valid-access")
    mark = AsyncMock()
    monkeypatch.setattr(svc, "ensure_fresh_access_token", ensure)
    monkeypatch.setattr(svc, "mark_needs_reauth", mark)
    client = Mock(side_effect=AssertionError("Paused reads must stop before HTTP"))
    monkeypatch.setattr(svc.httpx, "AsyncClient", client)

    async def attempt(owner):
        with pytest.raises(svc.SallaError) as caught:
            await svc.call_salla(object(), owner, "get", path, params={"order_id": "123"})
        assert caught.value.status_code == 403
        assert caught.value.needs_reauth is False

    async def run():
        for _ in range(3):
            await asyncio.gather(*(attempt(owner) for owner in ("owner-1", "owner-1", "owner-2")))

    asyncio.run(run())
    client.assert_not_called()
    ensure.assert_not_awaited()
    mark.assert_not_awaited()


@pytest.mark.parametrize("path", [
    "/orders", "/orders/123", "/orders/123/histories", "/store/info",
    "/shipments/123", "/orders/123/shipments", "/products",
])
@respx.mock
def test_other_reads_keep_using_the_authenticated_transport(monkeypatch, path):
    ensure = AsyncMock(return_value="valid-access")
    monkeypatch.setattr(svc, "ensure_fresh_access_token", ensure)
    route = respx.get(f"{svc.SALLA_API_BASE}{path}").mock(
        return_value=httpx.Response(200, json={"success": True, "data": [{"id": 123}]}),
    )
    result = asyncio.run(svc.call_salla(object(), "owner-1", "GET", path))
    assert result == {"success": True, "data": [{"id": 123}]}
    assert route.call_count == 1
    ensure.assert_awaited_once()


@respx.mock
def test_other_endpoint_expired_token_still_refreshes_once(monkeypatch):
    ensure = AsyncMock(side_effect=["expired-access", "fresh-access"])
    monkeypatch.setattr(svc, "ensure_fresh_access_token", ensure)
    route = respx.get(f"{svc.SALLA_API_BASE}/orders").mock(side_effect=[
        httpx.Response(401, json={"message": "Unauthorized"}),
        httpx.Response(200, json={"data": []}),
    ])
    respx.get(f"{svc.SALLA_API_BASE}/store/info").mock(
        return_value=httpx.Response(401, json={"message": "Unauthorized"}),
    )
    assert asyncio.run(svc.call_salla(object(), "owner-1", "GET", "/orders")) == {"data": []}
    assert route.call_count == 2
    assert ensure.await_count == 2
    assert ensure.await_args.kwargs["force_refresh"] is True
