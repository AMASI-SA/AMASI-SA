"""Collector-to-qualifier integration through the actual public-response parser."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from competitor_observatory.collector import NetworkEvidence, _EXTRACT, _LOAD_MORE, _RETIRE_CARDS, _STATE, collect_loaded_page
from competitor_observatory.result_validation import RemoteEvidenceError, validate_remote_result

PROFILE = {"id": "fixture", "host": "shop.example", "allowed_hosts": ["shop.example"],
           "list_paths": ["/all"], "batch_timeout_seconds": 2}
SOURCE = {"url": "https://shop.example/all", "profile_id": "fixture", "sort": "best_selling"}


class Response:
    status = 200
    request = SimpleNamespace(resource_type="fetch")
    def __init__(self, page):
        self.url = f"https://api.example/products?source=sales&page={page}"
        start, stop = (1, 21) if page == 1 else (21, 36)
        self.body = {"data": [{"id": n} for n in range(start, stop)],
                     "cursor": {"current": page, "next": None if page == 2 else
                                "https://api.example/products?source=sales&page=2"}}
    async def all_headers(self):
        return {"content-length": str(len(json.dumps(self.body)))}
    async def json(self):
        return self.body


class Locator:
    def __init__(self, page):
        self.page = page
    def locator(self, *args):
        return self
    def nth(self, index):
        return self
    async def count(self):
        return 1
    async def is_visible(self):
        return self.page.count < 35
    async def evaluate(self, *args):
        await self.page.advance()


class Page:
    def __init__(self, *, late_loading=False):
        self.network = NetworkEvidence()
        self.count, self.first, self.time, self.reads = 20, 1, 0., 0
        self.late_loading = late_loading
    async def advance(self):
        self.count = 35
        await self.network.observe(Response(2))
    def locator(self, *args):
        return Locator(self)
    async def wait_for_timeout(self, milliseconds):
        self.time += milliseconds / 1000
    async def evaluate(self, script, args=None):
        if script == _STATE:
            self.reads += 1
            return {"exists": True, "more": self.count < 35, "loading": self.late_loading and self.reads >= 6,
                    "error": False, "terminal": self.count == 35, "hasMore": self.count < 35,
                    "source": "product.index.sales", "sourceValue": None, "sort": "", "selectedSort": ""}
        if script == _EXTRACT:
            cards = [{"product_id": str(i), "title": f"Fixture {i}", "url": f"https://shop.example/item/p{i}",
                      "_observation_key": str(i)} for i in range(self.first, self.count + 1)]
            return {"cards": cards, "rawCount": len(cards), "malformed": 0}
        if script == _RETIRE_CARDS:
            first = max(self.first, self.count - args["retentionLimit"] + 1)
            removed, self.first = first - self.first, first
            return removed
        if script == _LOAD_MORE:
            await self.advance()
            return True
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize("retained", [False, True])
async def test_actual_collector_facts_requalify_with_and_without_dom_retirement(retained):
    page = Page()
    await page.network.observe(Response(1))
    profile = {**PROFILE, **({"max_retained_cards": 30} if retained else {})}
    result = await collect_loaded_page(page, profile, page.network, clock=lambda: page.time)
    result["url"] = SOURCE["url"]  # _browser_collect supplies the observed navigation URL.
    assert result["complete"] is True
    normalized = validate_remote_result("collection", result, SOURCE, {"profiles": [profile]})
    assert len(normalized["products"]) == 35 and normalized["evidence"]["exhausted"] is True
    facts = result["evidence"]["observation_facts"]
    assert facts["pages"][0]["http_status"] == 200
    assert facts["retired_ids"] == ([str(i) for i in range(1, 6)] if retained else [])
    assert facts["live_dom_ids"] == [str(i) for i in range(6 if retained else 1, 36)]


@pytest.mark.asyncio
async def test_final_observation_detects_loader_reappearing_after_legacy_completion():
    page = Page(late_loading=True)
    await page.network.observe(Response(1))
    result = await collect_loaded_page(page, PROFILE, page.network, clock=lambda: page.time)
    result["url"] = SOURCE["url"]
    # Additive facts may be stricter without changing the original local guard.
    assert result["complete"] is True
    with pytest.raises(RemoteEvidenceError, match="remote_terminal_unverified"):
        validate_remote_result("collection", result, SOURCE, {"profiles": [PROFILE]})
