"""Synthetic merchant fixtures only; no tests contact real stores."""
import asyncio
import json
import socket
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from competitor_observatory.collector import (
    NetworkEvidence, _EXTRACT, _STATE, _LOAD_MORE, _RETIRE_CARDS, _scope_key, collect_loaded_page, collect_source,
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


@pytest.mark.parametrize("retained", [-1, 29, 501, True, "150"])
def test_private_retention_requires_explicit_bounded_integer(tmp_path, retained):
    target = tmp_path / "config.json"
    target.write_text(json.dumps({"version": 1, "profiles": [{**PROFILE, "max_retained_cards": retained}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="retention_limit_invalid"):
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
        page_ids = [str(i) for i in range(self.clicks * 20 + 1, self.count + 1)]
        self.network.responses.append({"page": self.clicks + 1, "last_page": (self.total + 19) // 20,
                                       "total": self.total, "count": len(page_ids), "product_ids": page_ids,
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


class RetiringPage(FakePage):
    def __init__(self, total=487, failure_batch=None, duplicate=False, alter_api_order=False):
        super().__init__(total, failure_batch=failure_batch)
        self.nodes = [{**product(i), "_observation_key": f"node-{i}"} for i in range(1, self.count + 1)]
        self.max_nodes = len(self.nodes)
        self.with_duplicate = duplicate
        self.duplicate_added = False
        self.alter_api_order = alter_api_order
    @property
    def more(self):
        return False
    async def evaluate(self, script, args=None):
        if script == _EXTRACT:
            return {"cards": list(self.nodes), "rawCount": len(self.nodes), "malformed": 0}
        if script == _RETIRE_CARDS:
            removed = max(0, len(self.nodes) - args["retentionLimit"])
            self.nodes = self.nodes[removed:]
            return removed
        if script == _LOAD_MORE:
            self.loading, self.ticks = True, 0
            self.clicks += 1
            return True
        return await super().evaluate(script, args)
    async def wait_for_timeout(self, ms):
        before = self.count
        await super().wait_for_timeout(ms)
        if self.count > before:
            self.nodes.extend({**product(i), "_observation_key": f"node-{i}"} for i in range(before + 1, self.count + 1))
            if self.with_duplicate and self.count >= 260 and not self.duplicate_added:
                self.nodes.append({**product(1), "_observation_key": "repeated-product-new-node"})
                self.duplicate_added = True
            if self.alter_api_order and self.count == self.total:
                ids = self.network.responses[-1]["product_ids"]
                ids[2], ids[3] = ids[3], ids[2]
            self.max_nodes = max(self.max_nodes, len(self.nodes))


def test_retirement_keeps_all_487_original_ranks_and_counts_duplicate_nodes_once():
    page = RetiringPage(487, duplicate=True)
    result = asyncio.run(collect_loaded_page(page, {**PROFILE, "max_retained_cards": 45}, page.network, clock=page.clock))
    assert result["complete"] and result["sort_verified"] and result["evidence"]["api_order_matches"]
    assert [(p["product_id"], p["rank"]) for p in result["products"]] == [(str(i), i) for i in range(1, 488)]
    assert result["evidence"]["raw_card_count"] == 488
    assert result["evidence"]["duplicates"] == 1
    assert result["evidence"]["retired_card_count"] == 443
    assert len(page.nodes) == 45 and page.max_nodes <= 66
    assert result["evidence"]["api_raw_card_count"] == 487


def test_retirement_still_quarantines_a_failed_batch_and_preserves_prior_observations():
    page = RetiringPage(487, failure_batch=8)
    result = asyncio.run(collect_loaded_page(page, {**PROFILE, "max_retained_cards": 45}, page.network, clock=page.clock))
    assert not result["complete"] and not result["evidence"]["exhausted"]
    assert result["evidence"]["reason"] == "batch_failed"
    assert [p["product_id"] for p in result["products"]] == [str(i) for i in range(1, 161)]


def test_retirement_requires_exact_entire_api_order_not_just_sample_or_count():
    page = RetiringPage(487, alter_api_order=True)
    result = asyncio.run(collect_loaded_page(page, {**PROFILE, "max_retained_cards": 45}, page.network, clock=page.clock))
    assert len(result["products"]) == 487
    assert not result["complete"] and result["error_code"] == "display_order_unverified"
    assert result["evidence"]["api_order_matches"] is False


def test_terminal_api_page_waits_for_slow_final_dom_cards_before_completion():
    class LateDOMPage(FakePage):
        def __init__(self):
            super().__init__(487)
            self.dom_count = self.count
            self.late_ticks = 0
        def add_response(self):
            super().add_response()
            self.network.responses[-1]["total"] = None
        async def evaluate(self, script, args=None):
            if script == _EXTRACT:
                return {"cards": [product(i) for i in range(1, self.dom_count + 1)], "rawCount": self.dom_count, "malformed": 0}
            return await super().evaluate(script, args)
        async def wait_for_timeout(self, ms):
            before = self.count
            await super().wait_for_timeout(ms)
            if self.count < self.total:
                self.dom_count = self.count
            elif self.count > before:
                self.late_ticks = 0
            else:
                self.late_ticks += 1
                if self.late_ticks >= 4:
                    self.dom_count = self.count
    page = LateDOMPage()
    # Category verification uses the same complete-API/DOM barrier; retention
    # requests it here without needing a real category control in this fixture.
    for row in page.network.responses:
        row["total"] = None
    original_evaluate = page.evaluate
    async def nodes(script, args=None):
        result = await original_evaluate(script, args)
        if script == _EXTRACT:
            for card in result["cards"]:
                card["_observation_key"] = "node-" + card["product_id"]
        if script == _RETIRE_CARDS:
            return 0
        return result
    page.evaluate = nodes
    result = asyncio.run(collect_loaded_page(page, {**PROFILE, "max_retained_cards": 500, "batch_timeout_seconds": 5}, page.network, clock=page.clock))
    assert result["complete"] and len(result["products"]) == 487
    assert page.late_ticks >= 4 and result["evidence"]["api_order_matches"] is True


@pytest.mark.parametrize("stage", ["retire_cards", "load_more_dispatch"])
def test_browser_action_timeout_preserves_observed_partial_catalogue(stage):
    class SlowActionPage(RetiringPage):
        async def evaluate(self, script, args=None):
            if script == (_RETIRE_CARDS if stage == "retire_cards" else _LOAD_MORE):
                raise asyncio.TimeoutError
            return await super().evaluate(script, args)
    page = SlowActionPage(487)
    result = asyncio.run(collect_loaded_page(page, {**PROFILE, "max_retained_cards": 45}, page.network, clock=page.clock))
    assert not result["complete"] and not result["evidence"]["exhausted"]
    assert result["error_code"] == "browser_action_timeout"
    assert result["evidence"]["action_timeout_stage"] == stage
    assert len(result["products"]) == (60 if stage == "retire_cards" else 20)


def test_default_collection_does_not_retire_cards_or_require_an_api_id_ledger():
    page = FakePage(487)
    for response in page.network.responses:
        response.pop("product_ids", None)
    result = asyncio.run(collect_loaded_page(page, PROFILE, page.network, clock=page.clock))
    assert result["complete"] and len(result["products"]) == 487
    assert "dom_retention_limit" not in result["evidence"]


def test_retirement_deduplicates_repeated_api_and_dom_products_in_first_seen_order():
    class RepeatedAPIPage(RetiringPage):
        def add_response(self):
            super().add_response()
            row = self.network.responses[-1]
            row["total"] = None
            if self.clicks == 12:
                row["product_ids"].append("1")
                row["count"] += 1
    page = RepeatedAPIPage(487, duplicate=True)
    result = asyncio.run(collect_loaded_page(page, {**PROFILE, "max_retained_cards": 45}, page.network, clock=page.clock))
    assert result["complete"] and len(result["products"]) == 487
    assert result["evidence"]["api_raw_card_count"] == 488
    assert result["evidence"]["api_duplicate_count"] == result["evidence"]["duplicates"] == 1
    assert result["products"][0]["product_id"] == "1" and result["products"][0]["rank"] == 1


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
            self.network.responses[-1].update(source="categories", sort=self.selected, scope_key=_scope_key(["101"]))
        async def evaluate(self, script, args=None):
            result = await super().evaluate(script, args)
            if script == _STATE:
                result.update(source="product.index", sortHandlerReady=self.ready,
                              selectedSort=self.selected, sort=self.selected, sourceValue="101")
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
                                                "count": 15, "terminal": True, "source": "categories", "sort": "bestSell",
                                                "scope_key": _scope_key(["101"]), "product_ids": [str(i) for i in range(1, 16)]})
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
                             sort="bestSell" if self.applied else "", sourceValue="101")
            return state
    page = Page()
    result = asyncio.run(collect_loaded_page(page, PROFILE, page.network, clock=page.clock))
    assert page.applied and result["complete"] and result["sort_verified"]


@pytest.mark.parametrize("wrong_sort,wrong_scope", [("ourSuggest", "101"), ("bestSell", "202")])
def test_preselected_category_cannot_accept_a_default_sort_or_other_category_response(wrong_sort, wrong_scope):
    class Page(RetiringPage):
        def __init__(self):
            super().__init__(15)
            base = {"page": 1, "last_page": 1, "total": 15, "count": 15, "terminal": True, "source": "categories"}
            self.network.responses = [
                {**base, "sort": "bestSell", "scope_key": _scope_key(["101"]), "product_ids": [str(i) for i in range(15, 0, -1)]},
                {**base, "sort": wrong_sort, "scope_key": _scope_key([wrong_scope]), "product_ids": [str(i) for i in range(1, 16)]},
            ]
            self.network.sort_request_seen = True
        async def evaluate(self, script, args=None):
            state = await super().evaluate(script, args)
            if script == _STATE:
                state.update(source="product.index", sourceValue="101", sortHandlerReady=True,
                             selectedSort="bestSell", sort="bestSell")
            return state
    page = Page()
    result = asyncio.run(collect_loaded_page(page, {**PROFILE, "max_retained_cards": 45}, page.network, clock=page.clock))
    assert page.network.required_sort == "bestSell"
    assert not result["complete"] and result["error_code"] == "display_order_unverified"
    assert result["evidence"]["api_order_matches"] is False
    assert all(row["sort"] == "bestSell" and row["scope_key"] == _scope_key(["101"]) for row in page.network.active_responses())


@pytest.mark.parametrize("wrong_sort,wrong_scope,bad_body", [("ourSuggest", "101", False), ("bestSell", "202", False), ("ourSuggest", "101", True)])
def test_inflight_response_rechecks_exact_binding_after_await(wrong_sort, wrong_scope, bad_body):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        class Request:
            resource_type = "xhr"
        class Response:
            request = Request()
            status = 200
            def __init__(self, sort, scope, delayed=False):
                self.url = f"https://api.example/products?source=categories&sort={sort}&source_value%5B0%5D={scope}"
                self.delayed = delayed
            async def all_headers(self):
                return {}
            async def json(self):
                if self.delayed:
                    entered.set()
                    await release.wait()
                    if bad_body:
                        raise ValueError("old default response")
                return {"data": [{"id": i} for i in range(15, 0, -1)], "cursor": {"current": 1, "next": None}}
        net = NetworkEvidence()
        old = asyncio.create_task(net.observe(Response(wrong_sort, wrong_scope, True)))
        await entered.wait()
        net.bind_category(["101"])
        await net.observe(Response("bestSell", "101"))
        release.set()
        await old
        assert len(net.responses) == 1 and not net.failed and not net.errors
        assert net.ordered_response_ids() == [str(i) for i in range(15, 0, -1)]
        # A legacy/stale append cannot poison read-time proof either.
        net.responses.append({**net.responses[0], "sort": wrong_sort, "scope_key": _scope_key([wrong_scope]),
                              "product_ids": [str(i) for i in range(1, 16)]})
        assert net.terminal(15) and net.ordered_response_ids() == [str(i) for i in range(15, 0, -1)]
    asyncio.run(scenario())


def test_category_without_observable_scope_is_explicitly_unverified():
    class Page(FakePage):
        async def evaluate(self, script, args=None):
            state = await super().evaluate(script, args)
            if script == _STATE:
                state.update(source="product.index", sourceValue=None)
            return state
    page = Page(15)
    result = asyncio.run(collect_loaded_page(page, PROFILE, page.network, clock=page.clock))
    assert not result["complete"] and result["error_code"] == "source_scope_unverified"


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
            return {"data": [{**product(1), "id": 1}], "cursor": {"current": 1, "next": None}}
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
            return {"data": [{**product(1), "id": 1}], "cursor": {"current": "opaque", "next": self.next_url}}
    one = "https://api.example/products?source=sales"
    two = "https://api.example/products?source=sales&page=2&cursor=secret-one"
    three = "https://api.example/products?source=sales&page=3&cursor=secret-two"
    net = NetworkEvidence()
    async def collect():
        await net.observe(Response(one, two))
        await net.observe(Response(three, None))
        assert not net.terminal(3)
        assert net.ordered_response_ids() is None
        await net.observe(Response(two, three))
        # The last response must itself be terminal, so observe the duplicate
        # final response as a real retry would do.
        await net.observe(Response(three, None))
    asyncio.run(collect())
    # The fixture repeats one product on all pages; normalized DOM has one ID.
    assert net.terminal(1)
    assert net.ordered_response_ids() == ["1", "1", "1"]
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


@pytest.mark.parametrize("error_fields", [{"success": False}, {"status": 503}])
def test_http_200_api_error_cannot_supply_false_empty_terminal(error_fields):
    class Request:
        resource_type = "xhr"
    class Response:
        request = Request()
        status = 200
        url = "https://api.example/products?source=sales"
        async def all_headers(self):
            return {}
        async def json(self):
            return {**error_fields, "data": [], "cursor": {"current": 1, "next": None}}
    net = NetworkEvidence()
    asyncio.run(net.observe(Response()))
    assert net.failed and net.responses == [] and not net.terminal(0)
    assert net.errors[0]["kind"] == "list_api_error"
