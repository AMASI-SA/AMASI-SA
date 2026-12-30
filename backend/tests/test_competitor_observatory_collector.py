"""Synthetic merchant fixtures only; no tests contact real stores."""
import asyncio
import json
import socket
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from competitor_observatory.collector import (
    NetworkEvidence, _EXTRACT, _STATE, _LOAD_MORE, collect_loaded_page, collect_source,
    navigate_public_page, normalize_products, preview_source, sort_is_verified,
)
from competitor_observatory.private_config import load_private_config
from competitor_observatory.safety import (
    canonicalize_url, chromium_host_rules, permitted_resource, profile_for_url,
    public_addresses, resolve_public_hosts,
)


PROFILE = {"id": "synthetic", "host": "shop.example", "store_name": "متجر تجريبي",
           "allowed_hosts": ["shop.example", "images.example"],
           "list_paths": [r"/all", r"/category/[a-z]+"], "batch_timeout_seconds": 2}


def product(index, *, title=None, url=None):
    return {"product_id": str(index), "title": title or f"منتج تجريبي {index}",
            "url": url or f"https://shop.example/ar/item-{index}/p{index}",
            "image_url": f"https://images.example/{index}.jpg", "price": None,
            "rating": None, "rating_count": None, "availability": None}


def test_url_strips_tracking_only_and_preserves_sort_repeated_keys_and_locale():
    assert canonicalize_url("https://SHOP.example/ar/all?sort=bestSell&tag=a&tag=b&utm_source=x&fbclid=y&page=2#grid") == (
        "https://shop.example/ar/all?sort=bestSell&tag=a&tag=b&page=2")


@pytest.mark.parametrize("url", [
    "http://shop.example/all", "https://person:secret@shop.example/all", "https://127.0.0.1/all",
    "https://shop.example:8443/all", "https://shop.example./all", "https://shop.example\\@private/all",
    "https://shop.example/%0d%0a", "file:///etc/passwd", "https://shop.example/ all",
])
def test_unsafe_url_rejected(url):
    with pytest.raises(ValueError):
        canonicalize_url(url)


def test_source_and_resource_exact_allowlist_including_redirect_targets():
    assert profile_for_url("https://shop.example/category/jewelry", {"profiles": [PROFILE]}) == PROFILE
    for url in ["https://shop.example/checkout", "https://unconfigured.example/all", "https://shop.example.evil.test/all"]:
        assert profile_for_url(url, {"profiles": [PROFILE]}) is None
    assert permitted_resource("https://images.example/one.jpg", set(PROFILE["allowed_hosts"]))
    for url in ["https://images.example.evil.test/x", "http://images.example/x", "https://images.example:8080/x", "https://u:p@images.example/x"]:
        assert not permitted_resource(url, set(PROFILE["allowed_hosts"]))


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "172.16.0.1", "192.168.0.1", "::1", "fc00::1", "::ffff:127.0.0.1", "100.64.0.1"])
def test_private_and_mixed_dns_answers_rejected(address):
    with pytest.raises(ValueError):
        public_addresses(["8.8.8.8", address])


def test_dns_pin_prevents_browser_reresolution():
    async def resolver(host, port, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", port))]
    resolved = asyncio.run(resolve_public_hosts({"shop.example"}, resolver=resolver))
    assert chromium_host_rules(resolved) == "MAP shop.example 8.8.8.8,MAP * ~NOTFOUND"


def test_default_config_performs_no_implicit_collection(monkeypatch):
    monkeypatch.delenv("COMPETITOR_OBSERVATORY_CONFIG", raising=False)
    config = load_private_config()
    assert config["profiles"] == [] and config["schedule_times"] == []
    assert asyncio.run(collect_source({"url": "https://shop.example/all", "sort": "best_selling"}, config))["complete"] is False
    assert asyncio.run(preview_source("https://shop.example/all", config))["supported"] is False


def test_private_config_refuses_relative_and_checkout_paths():
    with pytest.raises(ValueError, match="external_absolute"):
        load_private_config("settings.json")
    with pytest.raises(ValueError, match="outside_repository"):
        load_private_config(Path(__file__).resolve().parents[1] / "private-test.json")


def test_private_config_validates_schedule_and_uniqueness(tmp_path):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"version": 1, "profiles": [PROFILE], "schedule_times": ["15:00", "23:00"]}), encoding="utf-8")
    assert load_private_config(target)["timezone"] == "Asia/Riyadh"
    target.write_text(json.dumps({"version": 1, "profiles": [PROFILE], "schedule_times": ["15:00", "15:00"]}), encoding="utf-8")
    with pytest.raises(ValueError, match="schedule_invalid"):
        load_private_config(target)


def test_stable_id_survives_changed_product_url_and_unknowns_remain_unknown():
    before = normalize_products([product(11, url="https://shop.example/old/p11")], PROFILE)[0][0]
    after = normalize_products([product(11, url="https://shop.example/new-name/p11")], PROFILE)[0][0]
    assert before["product_id"] == after["product_id"] == "11"
    assert before["url"] != after["url"]
    assert all(after[field] is None for field in ["price", "currency", "availability", "rating", "rating_count"])


def test_dedup_preserves_first_display_order_and_independent_lists():
    one, duplicates, invalid = normalize_products([product(3), product(8), product(3), product(1)], PROFILE)
    two = normalize_products([product(1), product(3)], PROFILE)[0]
    assert [(p["product_id"], p["rank"]) for p in one] == [("3", 1), ("8", 2), ("1", 3)]
    assert [(p["product_id"], p["rank"]) for p in two] == [("1", 1), ("3", 2)]
    assert duplicates == 1 and invalid == 0


def test_product_and_image_destinations_cannot_expand_allowlist():
    bad = product(4, url="https://unconfigured.example/p4")
    safe = product(5)
    safe["image_url"] = "http://127.0.0.1/private"
    result, _, invalid = normalize_products([bad, safe], PROFILE)
    assert invalid == 1 and len(result) == 1 and result[0]["image_url"] is None


def test_sort_requires_actual_request_not_ui_label_or_query_alone():
    network = NetworkEvidence()
    state = {"selectedSort": "bestSell", "sort": "bestSell", "source": "product.index"}
    assert not sort_is_verified(state, network)
    network.responses = [{"terminal": True}]
    assert not sort_is_verified(state, network)
    network.sort_request_seen = True
    assert sort_is_verified(state, network)
    assert not sort_is_verified({**state, "selectedSort": "ourSuggest"}, network)


def test_explicit_different_or_ambiguous_sort_is_not_silently_replaced():
    config = {"profiles": [PROFILE]}
    for suffix in ["?sort=topRated", "?sort=bestSell&sort=bestSell", "?sort=", "?sort_by=priceFromTopToLow"]:
        result = asyncio.run(collect_source({"url": "https://shop.example/all" + suffix,
                                            "profile_id": "synthetic", "sort": "best_selling"}, config))
        assert not result["complete"] and result["error_code"] == "unsupported_sort"


class FakeLocator:
    def __init__(self, page):
        self.page = page
    def locator(self, selector):
        return self
    def nth(self, index):
        return self
    async def count(self):
        return 1
    async def is_visible(self):
        return self.page.more
    async def click(self, **kwargs):
        self.page.loading = True
        self.page.ticks = 0
        self.page.clicks += 1
    async def evaluate(self, script):
        await self.click()
    async def scroll_into_view_if_needed(self, **kwargs):
        raise AssertionError("Growing product lists must not wait for layout stability")


class FakePage:
    def __init__(self, total=487, failure_batch=None, wrong_sort=False, duplicate=False):
        self.total = total
        self.count = min(20, total)
        self.clicks = 0
        self.ticks = 0
        self.virtual_time = 0.0
        self.loading = False
        self.failure_batch = failure_batch
        self.wrong_sort = wrong_sort
        self.duplicate = duplicate
        self.network = NetworkEvidence()
        self.network.native_sales_seen = not wrong_sort
        self.add_response()
    @property
    def more(self):
        return self.count < self.total
    def add_response(self):
        self.network.responses.append({"page": self.clicks + 1, "last_page": (self.total + 19) // 20,
                                       "total": self.total, "count": min(20, self.total - self.count + 20),
                                       "terminal": self.count == self.total,
                                       "source": "product.index.sales", "sort": None})
    def locator(self, selector):
        return FakeLocator(self)
    async def evaluate(self, script, args=None):
        if script == _STATE:
            return {"exists": True, "more": self.more, "loading": self.loading, "error": False,
                    "source": "product.index.sales", "selectedSort": "", "sort": "", "hasMore": None,
                    "terminal": False}
        if script == _EXTRACT:
            rows = [product(i + 1) for i in range(self.count)]
            if self.duplicate:
                rows.insert(10, product(1))
            return {"cards": rows, "rawCount": len(rows), "malformed": 0}
    async def wait_for_timeout(self, ms):
        # Three virtual polling ticks after each click model slow batches; the
        # collector must not declare completion from an unchanged first page.
        self.virtual_time += ms / 1000
        if self.loading:
            self.ticks += 1
            if self.ticks >= 3:
                if self.failure_batch == self.clicks:
                    self.network.failed = True
                else:
                    self.count = min(self.total, self.count + 20)
                    self.loading = False
                    self.add_response()
        await asyncio.sleep(0)

    def clock(self):
        return self.virtual_time


def test_slow_more_than_450_cards_loads_to_terminal_without_more_button():
    page = FakePage(487, duplicate=True)
    result = asyncio.run(collect_loaded_page(page, PROFILE, page.network, clock=page.clock))
    assert result["complete"] and result["sort_verified"]
    assert len(result["products"]) == 487 and page.clicks == 24
    assert result["evidence"]["load_more_observed"]
    assert result["evidence"]["load_more_visible_at_end"] is False
    assert result["evidence"]["duplicates"] == 1
    assert result["products"][-1]["rank"] == 487


def test_failed_batch_never_promoted_as_complete():
    page = FakePage(487, failure_batch=3)
    result = asyncio.run(collect_loaded_page(page, PROFILE, page.network, clock=page.clock))
    assert not result["complete"] and not result["sort_verified"]
    assert result["evidence"]["reason"] in {"sort_not_verified", "batch_failed"}
    assert len(result["products"]) == 60


def test_wrong_sort_never_promoted_despite_complete_pagination():
    page = FakePage(35, wrong_sort=True)
    result = asyncio.run(collect_loaded_page(page, PROFILE, page.network, clock=page.clock))
    assert not result["complete"] and not result["sort_verified"]
    assert len(result["products"]) == 35 and result["error_code"] == "sort_not_verified"


def test_autoload_scrolls_slow_batches_without_assuming_absent_button_is_terminal():
    class AutoPage(FakePage):
        @property
        def more(self):
            return False
        async def evaluate(self, script, args=None):
            if script == "window.scrollTo(0, document.body.scrollHeight)":
                self.loading = True
                self.ticks = 0
                self.clicks += 1
                return
            return await super().evaluate(script, args)
    page = AutoPage(487)
    result = asyncio.run(collect_loaded_page(page, PROFILE, page.network, clock=page.clock))
    assert result["complete"] and len(result["products"]) == 487 and page.clicks == 24
    assert result["evidence"]["load_more_observed"] is False
    assert result["evidence"]["exhausted"] is True


def test_autoload_public_loader_advances_when_already_at_scroll_bottom():
    class AutoPage(FakePage):
        @property
        def more(self):
            return False
        async def evaluate(self, script, args=None):
            if script == _LOAD_MORE:
                self.loading = True
                self.ticks = 0
                self.clicks += 1
                return True
            if script == "window.scrollTo(0, document.body.scrollHeight)":
                raise AssertionError("Use the available public loader instead of relying on a new scroll event")
            return await super().evaluate(script, args)
    page = AutoPage(487)
    result = asyncio.run(collect_loaded_page(page, PROFILE, page.network, clock=page.clock))
    assert result["complete"] and result["evidence"]["exhausted"] and page.clicks == 24


def test_category_selection_waits_for_theme_handler_hydration():
    class Select(FakeLocator):
        def locator(self, selector):
            return self
        async def select_option(self, value):
            assert self.page.ready
            self.page.selected = value
            self.page.network.sort_request_seen = True
            self.page.add_response()
    class CategoryPage(FakePage):
        def __init__(self):
            self.ready = False
            self.readiness_ticks = 0
            self.selected = "ourSuggest"
            super().__init__(15)
        def locator(self, selector):
            return Select(self)
        def add_response(self):
            super().add_response()
            self.network.responses[-1]["source"] = "categories"
        async def evaluate(self, script, args=None):
            result = await super().evaluate(script, args)
            if script == _STATE:
                result.update(source="product.index", sortHandlerReady=self.ready,
                              selectedSort=self.selected, sort=self.selected)
            return result
        async def wait_for_timeout(self, ms):
            self.readiness_ticks += 1
            if self.readiness_ticks >= 3:
                self.ready = True
            await super().wait_for_timeout(ms)
    page = CategoryPage()
    result = asyncio.run(collect_loaded_page(page, PROFILE, page.network, clock=page.clock))
    assert result["complete"] and result["sort_verified"] and page.readiness_ticks >= 3


def test_preselected_sort_label_cannot_skip_actual_component_sort_application():
    class Select(FakeLocator):
        async def select_option(self, value):
            self.page.applied = True
            self.page.network.sort_request_seen = True
            self.page.network.responses.append({"page": 1, "last_page": 1, "total": 15,
                                                "count": 15, "terminal": True, "source": "categories", "sort": "bestSell"})
    class Page(FakePage):
        def __init__(self):
            self.applied = False
            super().__init__(15)
        def locator(self, selector):
            return Select(self)
        async def evaluate(self, script, args=None):
            state = await super().evaluate(script, args)
            if script == _STATE:
                state.update(source="product.index", sortHandlerReady=True, selectedSort="bestSell",
                             sort="bestSell" if self.applied else "")
            return state
    page = Page()
    result = asyncio.run(collect_loaded_page(page, PROFILE, page.network, clock=page.clock))
    assert page.applied and result["complete"] and result["sort_verified"]


def test_missing_page_or_total_mismatch_invalidates_terminal_proof():
    net = NetworkEvidence()
    net.responses = [{"page": 1, "last_page": 3, "total": 55, "terminal": False},
                     {"page": 3, "last_page": 3, "total": 55, "terminal": True}]
    assert not net.terminal(55)
    net.responses.insert(1, {"page": 2, "last_page": 3, "total": 55, "terminal": False})
    assert not net.terminal(54)
    assert net.terminal(55)


def test_cursor_pagination_and_native_sales_protocol_facts():
    class Request:
        resource_type = "xhr"
    class Response:
        request = Request()
        status = 200
        url = "https://api.example/products?source=sales&page=1"
        async def all_headers(self):
            return {"content-type": "application/json"}
        async def json(self):
            return {"data": [product(1)], "cursor": {"current": 1, "next": None}}
    net = NetworkEvidence()
    asyncio.run(net.observe(Response()))
    assert net.native_sales_seen and net.terminal(1)
    assert sort_is_verified({"source": "product.index.sales"}, net)


def test_opaque_cursor_chain_rejects_a_missing_batch_without_leaking_tokens():
    class Request:
        resource_type = "xhr"
    class Response:
        request = Request()
        status = 200
        def __init__(self, url, next_url):
            self.url, self.next_url = url, next_url
        async def all_headers(self):
            return {}
        async def json(self):
            return {"data": [product(1)], "cursor": {"current": "opaque", "next": self.next_url}}
    one = "https://api.example/products?source=sales"
    two = "https://api.example/products?source=sales&page=2&cursor=secret-one"
    three = "https://api.example/products?source=sales&page=3&cursor=secret-two"
    net = NetworkEvidence()
    async def collect():
        await net.observe(Response(one, two))
        await net.observe(Response(three, None))
        assert not net.terminal(3)
        await net.observe(Response(two, three))
        # The last response must itself be terminal, so observe the duplicate
        # final response as a real retry would do.
        await net.observe(Response(three, None))
    asyncio.run(collect())
    assert net.terminal(3)
    assert "secret-one" not in json.dumps(net.responses)
    assert "secret-two" not in json.dumps(net.responses)


def test_merchant_root_resolves_only_operator_configured_public_default(monkeypatch):
    import competitor_observatory.collector as collector
    called = []
    async def browser(url, profile, **kwargs):
        called.append(url)
        return {"url": url, "products": [product(1)], "sort_verified": True, "evidence": {}}
    monkeypatch.setattr(collector, "_browser_collect", browser)
    profile = {**PROFILE, "entry_paths": ["/"], "default_list_path": "/all"}
    result = asyncio.run(preview_source("https://shop.example/?utm_source=example", {"profiles": [profile]}))
    assert result["supported"] and called == ["https://shop.example/all"]


def test_navigation_retries_are_bounded_and_respect_capped_retry_after():
    class Response:
        status = 503
        async def all_headers(self):
            return {"retry-after": "9999"}
    class Page:
        def __init__(self):
            self.calls, self.delays = 0, []
        async def goto(self, url, **kwargs):
            self.calls += 1
            return Response()
        async def wait_for_timeout(self, ms):
            self.delays.append(ms)
    page = Page()
    response, attempts = asyncio.run(navigate_public_page(page, "https://shop.example/all"))
    assert response.status == 503 and attempts == page.calls == 2 and page.delays == [10000]


def test_unrelated_product_carousel_cannot_supply_list_terminal_evidence():
    class Request:
        resource_type = "xhr"
    class Response:
        request = Request()
        status = 200
        url = "https://api.example/products?source=related"
        async def all_headers(self):
            return {}
        async def json(self):
            return {"data": [product(1)], "cursor": {"current": 1, "next": None}}
    net = NetworkEvidence()
    net.allowed_sources = {"sales"}
    asyncio.run(net.observe(Response()))
    assert net.responses == [] and not net.terminal(1)


@pytest.mark.parametrize("malformed", [False, True])
def test_unreadable_or_invalid_list_body_has_bounded_nonsecret_failure_evidence(malformed):
    class Request:
        resource_type = "xhr"
    class Response:
        request = Request()
        status = 200
        url = "https://api.example/products?source=sales&cursor=do-not-log"
        async def all_headers(self):
            return {}
        async def json(self):
            if malformed:
                return {"meta": "invalid-shape", "data": {"error": "unavailable"}}
            raise ValueError("Provider text must not enter public diagnostics")
    net = NetworkEvidence()
    asyncio.run(net.observe(Response()))
    assert net.failed and not net.terminal(1)
    assert net.errors[0]["kind"] == ("list_protocol_invalid" if malformed else "list_body_unavailable")
    assert "do-not-log" not in json.dumps(net.errors) and "Provider text" not in json.dumps(net.errors)
