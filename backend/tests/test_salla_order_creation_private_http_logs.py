"""Synthetic HTTPX transport: private destination never enters generic logs."""

import asyncio
import logging

import httpx
import pytest

from salla_order_creation.readers import read_shipping_rate_candidates

URL = "https://api.salla.dev/admin/v2/shipping/companies/estimate-rate"
PRIVATE = "PRIVATEPOSTAL123"


async def integration(db, owner):
    return {"status": "connected", "scope": "shipping.read_write"}


def response():
    return {"data": [{"id": 800, "company_id": 220, "title": "Synthetic courier",
                      "total": {"amount": 20, "currency": "SAR"}, "services": []}]}


async def shipping(client):
    async def request(db, owner, method, path, **kwargs):
        result = await client.request(method, URL, **kwargs)
        return result.json()
    return await read_shipping_rate_candidates(
        None, "owner", country_id=1, city_id=2, postal_code=PRIVATE,
        request=request, integration_reader=integration,
    )


def test_actual_httpx_shipping_query_is_private_while_normal_logs_remain(caplog):
    caplog.set_level(logging.INFO, logger="httpx")
    async def run():
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json=response()))
        async with httpx.AsyncClient(transport=transport) as client:
            rates = await shipping(client)
            assert rates[0]["rate_id"] == 800
            await client.get("https://example.test/ordinary?visible=normal")
    asyncio.run(run())
    assert PRIVATE not in caplog.text
    assert "postal_code" not in caplog.text
    assert "visible=normal" in caplog.text


def test_private_transport_exception_restores_unrelated_http_logging(caplog):
    caplog.set_level(logging.INFO, logger="httpx")
    async def request(*args, **kwargs):
        logging.getLogger("httpx").info("failed private request %s", kwargs["params"]["postal_code"])
        raise httpx.ReadTimeout("synthetic failed request")
    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(read_shipping_rate_candidates(
            None, "owner", country_id=1, city_id=2, postal_code=PRIVATE,
            request=request, integration_reader=integration,
        ))
    logging.getLogger("httpx").info("ordinary logging restored")
    assert PRIVATE not in caplog.text
    assert "ordinary logging restored" in caplog.text


def test_other_async_requests_keep_logging_during_private_shipping_call(caplog):
    caplog.set_level(logging.INFO, logger="httpx")
    async def run():
        started, release = asyncio.Event(), asyncio.Event()
        async def transport(req):
            if req.url.path.endswith("estimate-rate"):
                started.set()
                await release.wait()
                return httpx.Response(200, json=response())
            return httpx.Response(200, json={"okay": True})
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            async def ordinary():
                await started.wait()
                await client.get("https://example.test/concurrent?visible=ordinary")
                release.set()
            await asyncio.gather(shipping(client), ordinary())
    asyncio.run(run())
    assert PRIVATE not in caplog.text
    assert "visible=ordinary" in caplog.text


def test_repeated_private_calls_do_not_accumulate_log_filters(caplog):
    caplog.set_level(logging.INFO, logger="httpx")
    logger = logging.getLogger("httpx")
    async def run():
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json=response()))
        async with httpx.AsyncClient(transport=transport) as client:
            await shipping(client)
            initial = len(logger.filters)
            await shipping(client)
            assert len(logger.filters) == initial
    asyncio.run(run())
    assert PRIVATE not in caplog.text


def test_cancelled_private_request_restores_current_task_logging(caplog):
    caplog.set_level(logging.INFO, logger="httpx")

    async def request(*args, **kwargs):
        logging.getLogger("httpx").info("private request %s", kwargs["params"]["postal_code"])
        await asyncio.sleep(1)

    async def run():
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.01):
                await read_shipping_rate_candidates(
                    None, "owner", country_id=1, city_id=2, postal_code=PRIVATE,
                    request=request, integration_reader=integration,
                )
        logging.getLogger("httpx").info("cancelled request restored ordinary task logging")

    asyncio.run(run())
    assert PRIVATE not in caplog.text
    assert "restored ordinary task logging" in caplog.text
