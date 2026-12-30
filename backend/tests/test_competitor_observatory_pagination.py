"""A store's early terminal UI cannot override an outstanding public page."""
import asyncio

import pytest

from competitor_observatory.collector import NetworkEvidence, _EXTRACT, _STATE, collect_loaded_page


PROFILE = {"host": "shop.example", "allowed_hosts": ["shop.example"], "batch_timeout_seconds": 2}
FIRST = "https://api.example/products?source=sales"
SECOND = "https://api.example/products?source=sales&page=2&cursor=synthetic-next"


class Response:
    status = 200
    request = type("Request", (), {"resource_type": "xhr"})()

    def __init__(self, url, ids, protocol, next_url):
        self.url = url
        self.payload = {"data": [{"id": value} for value in ids]}
        if protocol == "cursor":
            self.payload["cursor"] = {"next": next_url}
        elif protocol == "links":
            self.payload["pagination"] = {"links": {"next": next_url}}
        elif protocol == "next_page_url":
            self.payload["pagination"] = {"next_page_url": next_url}

    async def all_headers(self):
        return {}

    async def json(self):
        return self.payload


class EarlyTerminalPage:
    def __init__(self, network, protocol, delayed):
        self.network, self.protocol, self.delayed = network, protocol, delayed
        self.count, self.polls, self.elapsed = 20, 0, 0.0

    def clock(self):
        return self.elapsed

    async def evaluate(self, script, args=None):
        if script == _STATE:
            return {"exists": True, "source": "product.index.sales", "more": False,
                    "loading": False, "error": False, "terminal": True, "hasMore": False}
        if script == _EXTRACT:
            rows = [{"product_id": str(i), "title": f"Synthetic {i}",
                     "url": f"https://shop.example/p{i}"} for i in range(1, self.count + 1)]
            return {"cards": rows, "rawCount": len(rows), "malformed": 0}
        return False

    async def wait_for_timeout(self, ms):
        self.elapsed += ms / 1000
        self.polls += 1
        if self.delayed and self.polls == 4:
            await self.network.observe(Response(SECOND, range(21, 36), self.protocol, None))
            self.count = 35


@pytest.mark.parametrize("protocol", ["cursor", "links", "next_page_url"])
@pytest.mark.parametrize("delayed", [True, False])
def test_known_next_prevents_early_terminal_until_the_page_arrives(protocol, delayed):
    async def scenario():
        network = NetworkEvidence()
        await network.observe(Response(FIRST, range(1, 21), protocol, SECOND))
        assert not network.consistent(20)
        page = EarlyTerminalPage(network, protocol, delayed)
        result = await collect_loaded_page(page, PROFILE, network, clock=page.clock)
        if delayed:
            assert result["complete"] and result["evidence"]["exhausted"]
            assert page.polls >= 4
            assert [row["product_id"] for row in result["products"]] == [str(i) for i in range(1, 36)]
        else:
            assert not result["complete"] and not result["evidence"]["exhausted"]
            assert len(result["products"]) == 20
        assert result["sort_verified"]
    asyncio.run(scenario())


def test_absent_pagination_metadata_remains_distinct_from_known_pending_next():
    async def scenario():
        network = NetworkEvidence()
        await network.observe(Response(FIRST, range(1, 21), "absent", None))
        assert network.responses[0]["next_known"] is False
        assert network.consistent(20)
        page = EarlyTerminalPage(network, "absent", False)
        result = await collect_loaded_page(page, PROFILE, network, clock=page.clock)
        assert result["complete"] and len(result["products"]) == 20
    asyncio.run(scenario())


def test_empty_cursor_cannot_hide_a_known_next_link():
    async def scenario():
        network = NetworkEvidence()
        response = Response(FIRST, range(1, 21), "cursor", None)
        response.payload["pagination"] = {"links": {"next": SECOND}}
        await network.observe(response)
        assert network.responses[0]["has_next"] is True
        assert not network.consistent(20) and not network.terminal(20)
        page = EarlyTerminalPage(network, "cursor", True)
        result = await collect_loaded_page(page, PROFILE, network, clock=page.clock)
        assert result["complete"] and len(result["products"]) == 35
    asyncio.run(scenario())


@pytest.mark.parametrize("protocol", ["cursor", "links"])
@pytest.mark.parametrize("api_ids_available", [True, False])
@pytest.mark.parametrize("delayed_dom", [True, False])
def test_terminal_api_cannot_finish_before_its_last_dom_cards(protocol, api_ids_available, delayed_dom):
    async def scenario():
        network = NetworkEvidence()
        first = Response(FIRST, range(1, 21), protocol, SECOND)
        last = Response(SECOND, range(21, 36), protocol, None)
        if not api_ids_available:
            first.payload["data"] = [{} for _ in range(20)]
            last.payload["data"] = [{} for _ in range(15)]
        await network.observe(first)
        await network.observe(last)
        assert not network.consistent(20)
        page = EarlyTerminalPage(network, protocol, delayed_dom)
        result = await collect_loaded_page(page, PROFILE, network, clock=page.clock)
        assert result["sort_verified"]
        if delayed_dom:
            assert result["complete"] and result["evidence"]["exhausted"] and page.polls >= 4
            assert [p["product_id"] for p in result["products"]] == [str(i) for i in range(1, 36)]
        else:
            assert not result["complete"] and not result["evidence"]["exhausted"]
            assert len(result["products"]) == 20
    asyncio.run(scenario())
