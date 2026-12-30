"""Synthetic merchant fixtures only; no tests contact real stores."""
import asyncio
import json
import socket
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from competitor_observatory.collector import (
    NetworkEvidence, _EXTRACT, _STATE, collect_loaded_page, collect_source,
    normalize_products, preview_source, sort_is_verified,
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
    async def scroll_into_view_if_needed(self, **kwargs):
        pass


class FakePage:
    def __init__(self, total=487, failure_batch=None, wrong_sort=False, duplicate=False):
        self.total = total
        self.count = min(20, total)
        self.clicks = 0
        self.ticks = 0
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


def test_slow_more_than_450_cards_loads_to_terminal_without_more_button():
    page = FakePage(487, duplicate=True)
    result = asyncio.run(collect_loaded_page(page, PROFILE, page.network))
    assert result["complete"] and result["sort_verified"]
    assert len(result["products"]) == 487 and page.clicks == 24
    assert result["evidence"]["load_more_observed"]
    assert result["evidence"]["load_more_visible_at_end"] is False
    assert result["evidence"]["duplicates"] == 1
    assert result["products"][-1]["rank"] == 487


def test_failed_batch_never_promoted_as_complete():
    page = FakePage(487, failure_batch=3)
    result = asyncio.run(collect_loaded_page(page, PROFILE, page.network))
    assert not result["complete"] and not result["sort_verified"]
    assert result["evidence"]["reason"] in {"sort_not_verified", "batch_failed"}
    assert len(result["products"]) == 60


def test_wrong_sort_never_promoted_despite_complete_pagination():
    page = FakePage(35, wrong_sort=True)
    result = asyncio.run(collect_loaded_page(page, PROFILE, page.network))
    assert not result["complete"] and not result["sort_verified"]
    assert len(result["products"]) == 35 and result["error_code"] == "sort_not_verified"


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
