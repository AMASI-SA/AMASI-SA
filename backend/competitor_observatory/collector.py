"""Bounded, isolated collection of explicitly configured public product lists.

Only the dedicated worker calls this module. Importing it neither starts a
browser nor contacts merchants. Live configuration and captured evidence belong
outside the public checkout.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urljoin, urlsplit

from .private_config import load_private_config
from .provider_limits import retry_after_seconds
from .safety import (canonicalize_url, chromium_host_rules, permitted_resource,
                     profile_for_url, resolve_public_hosts)

normalize_url = canonicalize_url

_EXTRACT = r"""({listSelector, cardSelector, titleSelector, trackNodes}) => {
  const list = document.querySelector(listSelector);
  if (!list) return {cards: [], rawCount: 0, malformed: 0};
  const tidy = x => typeof x === 'string' ? x.replace(/\s+/g,' ').trim().slice(0,500) : '';
  const num = x => typeof x === 'number' && Number.isFinite(x) && x >= 0 ? x : null;
  const amount = x => num(typeof x === 'object' && x !== null ? x.amount : x);
  const nodes = [...list.querySelectorAll(cardSelector)];
  const ledger = trackNodes ? (window.__mezanObservedNodes ||
    (window.__mezanObservedNodes = {nodes:new WeakMap(), next:0})) : null;
  let malformed = 0;
  const cards = nodes.map(el => {
    if (ledger && !ledger.nodes.has(el)) ledger.nodes.set(el, String(++ledger.next));
    const p = el.product && typeof el.product === 'object' ? el.product : {};
    const heading = el.querySelector(titleSelector);
    const a = heading?.querySelector('a[href]') || heading?.closest('a[href]') || el.querySelector('a[href*="/p"]');
    const url = typeof p.url === 'string' ? p.url : a?.href;
    const pathID = /\/p(\d+)(?:[/?#]|$)/.exec(url || '')?.[1];
    const id = p.id ?? el.getAttribute('product-id') ?? el.getAttribute('data-product-id') ?? pathID;
    const title = tidy(heading?.textContent) || tidy(p.name) || tidy(a?.getAttribute('title')) || tidy(a?.textContent);
    if (id === undefined || id === null || !url || !title) { malformed++; return null; }
    const image = el.querySelector('img');
    const rating = p.rating && typeof p.rating === 'object' ? p.rating : {};
    const sale = amount(p.sale_price);
    const regular = amount(p.price);
    const currency = typeof p.currency === 'string' ? p.currency :
      typeof p.price?.currency === 'string' ? p.price.currency : null;
    const available = typeof p.is_available === 'boolean' ? p.is_available :
      typeof p.is_out_of_stock === 'boolean' ? !p.is_out_of_stock : null;
    return {product_id:String(id), title, url,
      _observation_key:ledger ? ledger.nodes.get(el) : null, image_url:
      (typeof p.image?.url === 'string' && p.image.url) ||
      (typeof p.image === 'string' && p.image) || image?.currentSrc ||
      image?.getAttribute('data-src') || image?.src || null,
      price:sale !== null && sale > 0 ? sale : regular,
      currency, availability:available === null ? null : available ? 'available' : 'unavailable',
      rating:rating.count === 0 ? null : num(rating.stars ?? rating.average ?? p.rating_average),
      rating_count:num(rating.count ?? p.rating_count)};
  }).filter(Boolean);
  return {cards, rawCount:nodes.length, malformed};
}"""

_STATE = r"""({listSelector, moreSelector, errorSelector}) => {
  const list = document.querySelector(listSelector);
  const visible = el => !!el && el.getClientRects().length > 0 &&
    getComputedStyle(el).visibility !== 'hidden' && getComputedStyle(el).display !== 'none';
  const candidates = list ? [...list.querySelectorAll(moreSelector)] : [];
  const more = candidates.some(visible);
  const loading = !!list && [...list.querySelectorAll('.s-products-list-loading, .s-products-list-loading-wrapper, .s-infinite-scroll-loading, .s-infinite-scroll-btn-loader, [aria-busy="true"]')].some(visible);
  const error = !!list && [...list.querySelectorAll(errorSelector)].some(visible);
  const terminal = !!list && [...list.querySelectorAll('.s-infinite-scroll-last, .infinite-scroll-last, [data-list-complete="true"]')].some(visible);
  const select = document.querySelector('#product-filter');
  return {exists:!!list, more, loading, error, terminal,
    sortHandlerReady:typeof list?.reload === 'function' && window.app?.status === 'ready',
    source:list?.getAttribute('source') || '', sort:list?.sortBy || list?.getAttribute('sort-by') || '',
    sourceValue:list?.getAttribute('source-value') || list?.sourceValue || null,
    selectedSort:select?.value || '',
    hasMore:typeof list?.hasMore === 'boolean' ? list.hasMore : null,
    heading:document.querySelector('h1')?.textContent?.trim().slice(0,250) || ''};
}"""

_LOAD_MORE = """selector => {
  const list = document.querySelector(selector);
  if (typeof list?.loadMore !== 'function') return false;
  const pending = list.loadMore();
  if (pending && typeof pending.catch === 'function') pending.catch(() => {});
  return true;
}"""

_RETIRE_CARDS = """({listSelector,cardSelector,retentionLimit}) => {
  const list = document.querySelector(listSelector);
  if (!list) return 0;
  const nodes = [...list.querySelectorAll(cardSelector)];
  const retired = nodes.slice(0, Math.max(0, nodes.length - retentionLimit));
  retired.forEach(node => node.remove());
  return retired.length;
}"""


def _numeric(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
        return value
    return None


def _page_key(url: str) -> str:
    query = dict(parse_qsl(urlsplit(url).query))
    # Cursor tokens can be signed. Keep only a one-way digest in the evidence.
    identity = {"cursor": query.get("cursor"), "page": query.get("page", "1")}
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def _scope_key(values) -> str:
    return hashlib.sha256(json.dumps(sorted(set(map(str, values)))).encode()).hexdigest()


def _query_scope_values(pairs) -> list[str]:
    # The supported storefront emits indexed source_value[0]; older public
    # Salla clients also emit source_value[] or the scalar source_value.
    return [value for key, value in pairs if value and re.fullmatch(r"source_value(?:\[\d*\])?", key)]


def _component_scope_values(value) -> list[str] | None:
    if isinstance(value, str):
        if len(value) > 2000:
            return None
        try:
            values = json.loads(value) if value.strip().startswith("[") else [value.strip()]
        except ValueError:
            return None
    elif isinstance(value, list):
        values = value
    elif isinstance(value, int) and not isinstance(value, bool):
        values = [str(value)]
    else:
        return None
    if not isinstance(values, list) or not values or len(values) > 20:
        return None
    normalized = [str(item) for item in values]
    return normalized if all(re.fullmatch(r"[A-Za-z0-9_-]{1,150}", item) for item in normalized) else None


class NetworkEvidence:
    """Keep only list protocol facts, never tokens or raw provider responses."""

    def __init__(self):
        self.responses: list[dict] = []
        self.failed = False
        self.sort_request_seen = False
        self.native_sales_seen = False
        self.required_sort: str | None = None
        self.required_scope_key: str | None = None
        self.allowed_sources: set[str] | None = None
        self.failure_sources: set[str] = set()
        self.errors: list[dict] = []
        self.pending: set[asyncio.Task] = set()

    def matches_current(self, source, sort, scope_key) -> bool:
        return ((self.allowed_sources is None or source in self.allowed_sources)
                and (self.required_sort is None or sort == self.required_sort)
                and (self.required_scope_key is None or scope_key == self.required_scope_key))

    def active_responses(self) -> list[dict]:
        return [row for row in self.responses if self.matches_current(row.get("source"), row.get("sort"), row.get("scope_key"))]

    def bind_category(self, scope_values) -> None:
        self.allowed_sources = {"categories", "category"}
        self.required_sort = "bestSell"
        self.required_scope_key = _scope_key(scope_values)
        self.responses[:] = self.active_responses()
        self.sort_request_seen = bool(self.responses)
        self.failed = any(self.matches_current(row.get("source"), row.get("sort"), row.get("scope_key")) for row in self.errors)

    def record_failure(self, kind, source, sort, scope_key, **fields) -> None:
        if not self.matches_current(source, sort, scope_key):
            return
        self.failure_sources.add(source)
        self.failed = True
        if len(self.errors) < 20:
            self.errors.append({"kind": kind, "source": source, "sort": sort, "scope_key": scope_key, **fields})

    async def observe(self, response):
        parts = urlsplit(response.url)
        if not re.search(r"/(?:products|product)(?:/sales)?/?$", parts.path):
            return
        if response.request.resource_type not in {"fetch", "xhr"}:
            return
        pairs = parse_qsl(parts.query)
        query = dict(pairs)
        scope_key = _scope_key(_query_scope_values(pairs))
        sort = query.get("sort") or query.get("sort_by") or query.get("sortBy")
        source = query.get("source", "")
        if not self.matches_current(source, sort, scope_key):
            return
        if response.status != 200:
            fields = {"status": response.status}
            if response.status == 429:
                try:
                    headers = await response.all_headers()
                    delay = retry_after_seconds(headers.get("retry-after"))
                    if delay is not None:
                        fields["retry_after_seconds"] = delay
                except Exception:
                    # Header retrieval must not discard the original refusal.
                    pass
            self.record_failure("list_http_error", source, sort, scope_key, **fields)
            return
        try:
            headers = await response.all_headers()
            if int(headers.get("content-length", "0")) > 4_000_000:
                self.record_failure("list_body_too_large", source, sort, scope_key)
                return
            # Headers can arrive long before a slow public response body. Keep
            # this inside the 45s batch budget instead of rejecting at 10s.
            payload = await asyncio.wait_for(response.json(), 40)
            if len(json.dumps(payload, ensure_ascii=False)) > 4_000_000:
                self.record_failure("list_body_too_large", source, sort, scope_key)
                return
        except Exception as exc:
            self.record_failure("list_body_unavailable", source, sort, scope_key, type=type(exc).__name__)
            return
        # Binding can change while headers/body are awaited (for example the
        # default-sort response arriving after selection). Recheck at commit.
        if not self.matches_current(source, sort, scope_key):
            return
        if not isinstance(payload, dict):
            self.record_failure("list_protocol_invalid", source, sort, scope_key)
            return
        api_status = payload.get("status")
        if (payload.get("success") is False or api_status is False
                or isinstance(api_status, (int, float)) and not isinstance(api_status, bool) and api_status >= 400):
            self.record_failure("list_api_error", source, sort, scope_key)
            return
        metadata = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
        pagination = payload.get("pagination") or metadata.get("pagination") or {}
        data = payload.get("data")
        if isinstance(data, dict):
            pagination = data.get("pagination") or pagination
            data = data.get("data") or data.get("products")
        if not isinstance(data, list) or not isinstance(pagination, dict):
            self.record_failure("list_protocol_invalid", source, sort, scope_key)
            return
        cursor = payload.get("cursor") if isinstance(payload.get("cursor"), dict) else {}
        page = _numeric(pagination.get("currentPage", pagination.get("current_page", cursor.get("current"))))
        last = _numeric(pagination.get("totalPages", pagination.get("last_page")))
        total = _numeric(pagination.get("total"))
        links = pagination.get("links") if isinstance(pagination.get("links"), dict) else {}
        next_values = [mapping[key] for mapping, key in
                       ((cursor, "next"), (links, "next"), (pagination, "next_page_url")) if key in mapping]
        next_known, has_next = bool(next_values), any(bool(value) for value in next_values)
        next_keys = {_page_key(urljoin(response.url, value)) for value in next_values if isinstance(value, str) and value}
        if len(next_keys) > 1:
            self.record_failure("list_pagination_conflict", source, sort, scope_key)
            return
        if sort in {"bestSell", "best_selling", "sales"}:
            self.sort_request_seen = True
        if source in {"sales", "product.index.sales"} or "/products/sales" in parts.path:
            self.native_sales_seen = True
        self.responses.append({"http_status": response.status,
                               "page": page, "last_page": last, "total": total, "count": len(data),
                               "terminal": bool((page is not None and last is not None and page == last)
                                                or (next_known and not has_next)),
                               "sort": sort, "source": source, "scope_key": scope_key,
                               "request_page_key": _page_key(response.url),
                               "next_page_key": next(iter(next_keys), None),
                               "next_known": next_known, "has_next": has_next,
                               "first_page": not query.get("cursor") and query.get("page", "1") == "1",
                               "cursor_protocol": bool(cursor and "next" in cursor),
                               "product_ids": [str(row["id"]) if isinstance(row, dict) and row.get("id") is not None else None
                                               for row in data]})

    def schedule(self, response):
        task = asyncio.create_task(self.observe(response))
        self.pending.add(task)
        task.add_done_callback(self.pending.discard)

    async def drain(self):
        if self.pending:
            await asyncio.gather(*list(self.pending), return_exceptions=True)

    def consistent(self, count: int) -> bool:
        responses = self.active_responses()
        if self.failed or not responses:
            return False
        latest = responses[-1]
        total = latest.get("total")
        if total is not None and total != count:
            return False
        pages = {r["page"] for r in responses if r["page"] is not None}
        last = latest.get("last_page")
        if last is not None and (last < 1 or pages != set(range(1, int(last) + 1))):
            return False
        if last is None and latest.get("page") is not None and pages != set(range(1, int(latest["page"]) + 1)):
            return False
        if any(r.get("next_known") or r.get("cursor_protocol") or r.get("next_page_key") for r in responses):
            # An explicit next reference remains outstanding even if the DOM
            # temporarily reports terminal/hasMore=false. Validate the same
            # list's whole chain before allowing that DOM state to finish it.
            if any(not r.get("request_page_key") for r in responses):
                return False
            linked = {r["request_page_key"]: r for r in responses}
            first = next((r["request_page_key"] for r in responses if r.get("first_page")), None)
            visited = set()
            while first:
                if first in visited or first not in linked:
                    return False
                visited.add(first)
                row = linked[first]
                first = row.get("next_page_key")
                if row.get("has_next") and not first:
                    return False
            if not visited or len(visited) != len(linked):
                return False
            chain_rows = [linked[key] for key in visited]
            # A terminal response can precede the last DOM append. Account for
            # every received page after linking/deduplicating requests, including
            # native lists which do not opt into the stricter order ledger.
            if all(isinstance(row.get("product_ids"), list)
                   and len(row["product_ids"]) == row.get("count")
                   and all(isinstance(pid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,150}", pid)
                           for pid in row["product_ids"]) for row in chain_rows):
                expected_count = len({pid for row in chain_rows for pid in row["product_ids"]})
            elif all(type(row.get("count")) is int and row["count"] >= 0 for row in chain_rows):
                # Without API identities a deduplication cannot be proved. Raw
                # page counts are a conservative fallback, never invented IDs.
                expected_count = sum(row["count"] for row in chain_rows)
            else:
                expected_count = None
            if expected_count is not None and expected_count != count:
                return False
        return True

    def terminal(self, count: int) -> bool:
        responses = self.active_responses()
        return self.consistent(count) and bool(responses) and responses[-1]["terminal"]

    def ordered_response_ids(self, *, require_terminal=True) -> list[str] | None:
        """The exact accepted public page chain, including repeated product IDs."""
        responses = self.active_responses()
        if not responses:
            return None
        chain = []
        if responses[-1].get("cursor_protocol"):
            linked = {row["request_page_key"]: row for row in responses if row.get("cursor_protocol")}
            key = next((row["request_page_key"] for row in responses if row.get("first_page")), None)
            seen = set()
            while key:
                if key not in linked and not require_terminal and len(seen) == len(linked):
                    break
                if key in seen or key not in linked:
                    return None
                seen.add(key)
                row = linked[key]
                chain.append(row)
                key = row.get("next_page_key")
            if not chain or len(seen) != len(linked) or require_terminal and not chain[-1].get("terminal"):
                return None
        else:
            pages = {row["page"]: row for row in responses if row.get("page") is not None}
            if not pages or set(pages) != set(range(1, int(max(pages)) + 1)):
                return None
            chain = [pages[key] for key in sorted(pages)]
            if require_terminal and not chain[-1].get("terminal"):
                return None
        ids = []
        for row in chain:
            product_ids = row.get("product_ids")
            if not isinstance(product_ids, list) or len(product_ids) != row["count"]:
                return None
            if any(not isinstance(pid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,150}", pid) for pid in product_ids):
                return None
            ids.extend(product_ids)
        return ids


def _selectors(profile):
    configured = profile.get("selectors", {})
    return {
        "listSelector": configured.get("list", "salla-products-list"),
        "cardSelector": configured.get("card", "custom-salla-product-card, salla-product-card"),
        "titleSelector": configured.get("title", "h3, h2, .s-product-card-content-title, .product-card__title"),
        "trackNodes": bool(profile.get("max_retained_cards")),
        "moreSelector": configured.get("more", ".s-infinite-scroll-btn, .s-infinite-scroll-button, .s-products-list-load-more, button.load-more, button[data-load-more]"),
        "errorSelector": configured.get("error", ".s-products-list-error, .s-infinite-scroll-error, [data-products-error]"),
    }


def normalize_products(cards: list[dict], profile: dict) -> tuple[list[dict], int, int]:
    """Stable IDs determine identity, while the first unique DOM order determines rank."""
    products, seen, duplicates, invalid = [], set(), 0, 0
    for card in cards:
        pid = str(card.get("product_id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,150}", pid):
            invalid += 1
            continue
        try:
            url = canonicalize_url(card["url"])
            if urlsplit(url).hostname != profile["host"]:
                raise ValueError
        except (KeyError, ValueError):
            invalid += 1
            continue
        if pid in seen:
            duplicates += 1
            continue
        seen.add(pid)
        image = card.get("image_url")
        if not image or not permitted_resource(image, set(profile["allowed_hosts"])):
            image = None
        products.append({"product_id": pid, "rank": len(products) + 1,
                         "title": str(card.get("title") or "").strip()[:500], "url": url,
                         "image_url": image, "price": _numeric(card.get("price")),
                         "currency": card.get("currency") if re.fullmatch(r"[A-Z]{3}", str(card.get("currency") or "")) else None,
                         "availability": card.get("availability") if card.get("availability") in {"available", "unavailable"} else None,
                         "rating": _numeric(card.get("rating")) if _numeric(card.get("rating")) is not None and card["rating"] <= 5 else None,
                         "rating_count": int(card["rating_count"]) if _numeric(card.get("rating_count")) is not None and float(card["rating_count"]).is_integer() else None})
    return products, duplicates, invalid


def sort_is_verified(state: dict, network: NetworkEvidence) -> bool:
    # Both component intent and actual successful list request must agree.
    responses = network.active_responses()
    if state.get("source") == "product.index.sales":
        return bool(responses and not network.failed and network.native_sales_seen)
    return bool(state.get("selectedSort") == "bestSell" and state.get("sort") == "bestSell"
                and network.sort_request_seen and responses and not network.failed)


def _observation_state(state, count, ordinal):
    """Typed observations only: remote qualification never consumes private selectors."""
    return {"ordinal": ordinal, "count": count,
            "exists": state.get("exists"), "loading": state.get("loading"),
            "more": state.get("more"), "terminal": state.get("terminal"),
            "has_more": state.get("hasMore"), "error": state.get("error"),
            "source": state.get("source"),
            "source_values": _component_scope_values(state.get("sourceValue")) or [],
            "sort": state.get("sort"), "selected_sort": state.get("selectedSort")}


async def collect_loaded_page(page, profile: dict, network: NetworkEvidence, *, preview=False, clock=None) -> dict:
    """Collect one loaded page through explicit terminal evidence, with no sleeps-only success."""
    selectors = _selectors(profile)
    now = clock or time.monotonic
    observed_started = now()
    deadline = observed_started + min(max(int(profile.get("max_seconds", 600)), 30), 900)
    batch_timeout = min(max(int(profile.get("batch_timeout_seconds", 45)), 2), 90)
    max_batches = min(max(int(profile.get("max_batches", 400)), 1), 750)
    max_products = min(max(int(profile.get("max_products", 5000)), 1), 10000)
    retention_limit = min(max(int(profile["max_retained_cards"]), 30), 500) if profile.get("max_retained_cards") else None
    captured_products, captured_node_keys, captured_ids = {}, set(), set()
    raw_card_count, duplicate_card_count, retired_card_count, max_live_cards = 0, 0, 0, 0
    observation_index, final_observations, retired_ids = 0, [], []
    state = await page.evaluate(_STATE, selectors)
    verify_order = bool(retention_limit or state.get("source") != "product.index.sales")
    network.allowed_sources = ({"sales", "product.index.sales"} if state.get("source") == "product.index.sales"
                               else {"categories", "category"})
    network.responses[:] = [r for r in network.responses if r.get("source") in network.allowed_sources]
    network.failed = bool(network.failure_sources.intersection(network.allowed_sources))
    if state.get("source") != "product.index.sales":
        scope_values = _component_scope_values(state.get("sourceValue"))
        if not scope_values:
            return {"products": [], "complete": False, "sort_verified": False,
                    "evidence": {"reason": "source_scope_unverified"}, "error_code": "source_scope_unverified"}
        # Always bind, including a preselected bestSell control. Otherwise an
        # old default-sort or another category response can poison page proof.
        network.bind_category(scope_values)
        # A server-rendered select can appear before its theme change handler.
        # Changing it then only changes the label and leaves default ranking.
        ready_deadline = min(deadline, now() + batch_timeout)
        while not state.get("sortHandlerReady") and now() < ready_deadline:
            await page.wait_for_timeout(350)
            state = await page.evaluate(_STATE, selectors)
        if not state.get("sortHandlerReady"):
            return {"products": [], "complete": False, "sort_verified": False,
                    "evidence": {"reason": "sort_handler_unavailable"}, "error_code": "sort_handler_unavailable"}
        select = page.locator(profile.get("selectors", {}).get("sort", "#product-filter"))
        if not await select.count() or not await select.locator('option[value="bestSell"]').count():
            return {"products": [], "complete": False, "sort_verified": False,
                    "evidence": {"reason": "best_selling_not_supported"}, "error_code": "best_selling_not_supported"}
        if state.get("selectedSort") != "bestSell" or state.get("sort") != "bestSell" or not network.sort_request_seen:
            # Default responses must never count as best-selling pagination proof.
            await network.drain()
            network.responses.clear()
            network.failed = False
            network.failure_sources.clear()
            await select.select_option("bestSell")
    observed_more = False
    batches = []
    latest = {"cards": [], "rawCount": 0, "malformed": 0}
    products, duplicates, invalid = [], 0, 0
    complete, reason = False, "deadline_exceeded"
    order_pending, action_timeout_stage = False, None
    for iteration in range(max_batches + 1):
        batch_deadline = min(deadline, now() + batch_timeout)
        previous_count = len(products)
        stable = 0
        while now() < batch_deadline:
            await network.drain()
            latest = await page.evaluate(_EXTRACT, selectors)
            observed_products, duplicates, invalid = normalize_products(latest.get("cards", []), profile)
            state = await page.evaluate(_STATE, selectors)
            prefix_ids = network.ordered_response_ids(require_terminal=False) if verify_order else None
            prefix_order = list(dict.fromkeys(prefix_ids)) if prefix_ids is not None else None
            max_live_cards = max(max_live_cards, latest.get("rawCount", 0))
            if retention_limit:
                # Ignore a pre-hydration/default-sort frame. Only observations
                # backed by the requested successful public source enter the ledger.
                eligible_start = (sort_is_verified(state, network) and prefix_order is not None
                                  and [product["product_id"] for product in observed_products] == prefix_order[:len(observed_products)])
                if captured_products or eligible_start:
                    for card in latest.get("cards", []):
                        key = card.get("_observation_key")
                        if not key:
                            invalid += 1
                            continue
                        if key not in captured_node_keys:
                            captured_node_keys.add(key)
                            raw_card_count += 1
                            pid = str(card.get("product_id") or "")
                            duplicate_card_count += int(pid in captured_ids)
                            captured_ids.add(pid)
                    for product in observed_products:
                        pid = product["product_id"]
                        product["rank"] = captured_products[pid]["rank"] if pid in captured_products else len(captured_products) + 1
                        captured_products[pid] = product
                products, duplicates = list(captured_products.values()), duplicate_card_count
            else:
                products = observed_products
            order_pending = verify_order and (prefix_order is None or [product["product_id"] for product in products] != prefix_order)
            observation_index += 1
            final_observations.append(_observation_state(state, len(products), observation_index))
            final_observations[:] = final_observations[-2:]
            if state.get("error") or network.failed:
                reason = "batch_failed"
                break
            if len(products) >= max_products:
                reason = "product_budget_exhausted"
                break
            observed_more = observed_more or bool(state.get("more"))
            has_evidence = network.terminal(len(products)) or (network.consistent(len(products)) and
                (state.get("terminal") or state.get("hasMore") is False))
            if products and not state.get("loading") and not order_pending and (iteration == 0 or len(products) > previous_count or has_evidence):
                stable += 1
                if stable >= 2:
                    break
            else:
                stable = 0
            await page.wait_for_timeout(350)
        await network.drain()
        batches.append({"iteration": iteration, "count": len(products), "raw_count": latest.get("rawCount", 0),
                        "more_visible": bool(state.get("more")), "network_responses": len(network.responses)})
        if profile.get("_private_probe_dir"):
            progress = Path(profile["_private_probe_dir"]).resolve()
            checkout = Path(__file__).resolve().parents[2]
            if not Path(profile["_private_probe_dir"]).is_absolute() or progress == checkout or checkout in progress.parents:
                raise ValueError("sample_evidence_requires_external_path")
            progress.mkdir(parents=True, exist_ok=True)
            (progress / "progress.json").write_text(json.dumps({**batches[-1], "at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")
        if reason in {"batch_failed", "product_budget_exhausted"}:
            break
        if latest.get("malformed") or invalid:
            reason = "unidentified_product_cards"
            break
        if order_pending:
            # A successful API response/terminal marker can precede the store's
            # asynchronous beforeAppendItems hook and final DOM cards. Wait in
            # the same batch; never advance the loader while observed rows lag.
            reason = "display_order_unverified"
            break
        if retention_limit and not preview and latest.get("rawCount", 0) > retention_limit:
            try:
                removed = await asyncio.wait_for(page.evaluate(_RETIRE_CARDS, {**selectors, "retentionLimit": retention_limit}), batch_timeout)
            except asyncio.TimeoutError:
                action_timeout_stage, reason = "retire_cards", "browser_action_timeout"
                break
            retired_card_count += int(removed)
            # This is the exact displayed prefix removed by the existing DOM
            # retirement operation. Keep duplicates to prove first-seen order.
            retired_ids.extend(str(card.get("product_id")) for card in latest.get("cards", [])[:int(removed)])
        if preview and products:
            reason = "preview_only"
            break
        terminal_proven = network.terminal(len(products)) or (network.consistent(len(products)) and
            (state.get("terminal") or state.get("hasMore") is False))
        if products and not state.get("loading") and not state.get("more") and terminal_proven:
            complete, reason = True, "terminal_confirmed"
            break
        if now() >= deadline:
            break
        if iteration >= max_batches:
            reason = "batch_budget_exhausted"
            break
        if iteration and len(products) <= previous_count:
            reason = "loading_stalled"
            break
        if state.get("more"):
            locator = page.locator(selectors["listSelector"]).locator(selectors["moreSelector"])
            visible = None
            for index in range(await locator.count()):
                candidate = locator.nth(index)
                if await candidate.is_visible():
                    visible = candidate
                    break
            if visible is None:
                reason = "load_more_disappeared_without_terminal"
                break
            # The public loader has one read-only handler. The list can keep
            # growing while Playwright waits for actionability, so invoke that
            # handler without a layout-stability prerequisite.
            await visible.evaluate("button => button.click()")
        else:
            # A growing infinite-scroll container is intentionally unstable.
            # Use its own public loader method when available. Re-scrolling to
            # an unchanged bottom position need not emit a browser scroll event.
            try:
                triggered = await asyncio.wait_for(page.evaluate(_LOAD_MORE, selectors["listSelector"]), timeout=batch_timeout)
            except asyncio.TimeoutError:
                action_timeout_stage, reason = "load_more_dispatch", "browser_action_timeout"
                break
            if not triggered:
                await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    verified = sort_is_verified(state, network)
    response_ids = network.ordered_response_ids() if verify_order else None
    api_unique_order = list(dict.fromkeys(response_ids)) if response_ids is not None else None
    api_order_matches = api_unique_order == [product["product_id"] for product in products] if api_unique_order is not None else None
    if verify_order and complete and api_order_matches is not True:
        complete, reason = False, "display_order_unverified"
    if not verified and not preview:
        complete = False
        if reason in {"terminal_confirmed", "preview_only"}:
            reason = "sort_not_verified"
    fingerprint = hashlib.sha256(json.dumps([(p["product_id"], p["rank"]) for p in products]).encode()).hexdigest()
    final_cards = await page.evaluate(_EXTRACT, selectors)
    _, _, final_invalid = normalize_products(final_cards.get("cards", []), profile)
    observed_state = await page.evaluate(_STATE, selectors)
    observation_index += 1
    binding = _observation_state(observed_state, len(products), observation_index)
    final_observations.append(binding)
    final_observations[:] = final_observations[-2:]
    facts = {"version": 1,
             "binding": {k: binding[k] for k in ("source", "source_values", "sort", "selected_sort")},
             "dom_ids": [p["product_id"] for p in products], "retired_ids": retired_ids,
             "live_dom_ids": [str(card.get("product_id")) for card in final_cards.get("cards", [])],
             "states": final_observations, "pages": list(network.active_responses()),
             "errors": list(network.errors), "pending_requests": len(network.pending),
             "malformed_cards": final_cards.get("malformed", 0) + final_invalid,
             "budgets": {"duration_seconds": max(0, now() - observed_started),
                         "batch_count": len(batches), "request_count": len(network.responses)},
             "end_reason": reason}
    return {"products": products, "complete": complete and verified, "sort_verified": verified,
            "evidence": {"reason": reason, "observed_at": datetime.now(timezone.utc).isoformat(),
                         "terminal_confirmed": complete,
                         "exhausted": complete and not state.get("more") and not network.failed,
                         "load_more_observed": observed_more,
                         "load_more_visible_at_end": bool(state.get("more")), "duplicates": duplicates,
                         "malformed_cards": latest.get("malformed", 0) + invalid,
                         **({"dom_retention_limit": retention_limit, "retired_card_count": retired_card_count,
                             "raw_card_count": raw_card_count, "max_live_dom_cards": max_live_cards}
                            if retention_limit else {}),
                         **({"api_order_matches": api_order_matches,
                             "api_raw_card_count": len(response_ids) if response_ids is not None else None,
                             "api_duplicate_count": len(response_ids) - len(api_unique_order) if response_ids is not None else None}
                            if verify_order else {}),
                         "unique_count": len(products), "batches": batches, "list_responses": network.responses,
                         "errors": network.errors,
                         **({"action_timeout_stage": action_timeout_stage} if action_timeout_stage else {}),
                         "rank_fingerprint": fingerprint,
                         "observation_facts": facts,
                         "sort_request_seen": network.sort_request_seen, "native_sales_request_seen": network.native_sales_seen},
            **({"error_code": reason} if not complete and not preview else {})}


async def navigate_public_page(page, url: str):
    """At most two attempts; never retry 429 or shorten a merchant retry directive."""
    for attempt in range(2):
        try:
            response = await page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except asyncio.CancelledError:
            raise
        except Exception:
            if attempt:
                raise
            await page.wait_for_timeout(1000)
            continue
        if response and response.status in {500, 502, 503, 504} and attempt == 0:
            headers = await response.all_headers()
            directive = headers.get("retry-after", "2").strip(" \t")
            if not re.fullmatch(r"[0-9]{1,10}", directive) or int(directive) > 10:
                return response, attempt + 1
            delay = max(int(directive), 1)
            await page.wait_for_timeout(delay * 1000)
            continue
        return response, attempt + 1
    raise RuntimeError("navigation_attempts_exhausted")


async def _browser_collect(url: str, profile: dict, *, preview=False) -> dict:
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return {"products": [], "complete": False, "sort_verified": False,
                "evidence": {"reason": "worker_browser_unavailable"}, "error_code": "worker_browser_unavailable"}
    hosts = set(profile["allowed_hosts"])
    if profile["host"] not in hosts:
        raise ValueError("observatory_host_policy_invalid")
    resolved = await resolve_public_hosts(hosts)
    network = NetworkEvidence()
    request_count = 0
    intercepted_count = 0
    blocked_count = 0
    fetch_images = profile.get("load_images") is True
    max_requests = min(max(int(profile.get("max_requests", 1500)), 50), 3000)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True,
            **({"channel": profile["browser_channel"]} if profile.get("browser_channel") in {"msedge", "chrome"} else {}),
            args=["--no-proxy-server", "--disable-quic", "--disable-background-networking", "--disable-features=DnsOverHttps,UseDnsHttpsSvcb",
                  "--host-resolver-rules=" + chromium_host_rules(resolved)])
        try:
            context = await browser.new_context(service_workers="block", accept_downloads=False, locale="ar-SA")
            await context.route_web_socket("**/*", lambda ws: ws.close())
            async def route_request(route):
                nonlocal request_count, blocked_count, intercepted_count
                intercepted_count += 1
                request = route.request
                permitted = (request_count < max_requests and intercepted_count <= 15000
                             and request.method in {"GET", "HEAD"} and permitted_resource(request.url, hosts)
                             and request.resource_type not in {"media", "font"}
                             and (request.resource_type != "image" or fetch_images))
                if request.is_navigation_request():
                    permitted = permitted and request.frame == page.main_frame and bool(profile_for_url(request.url, {"profiles": [profile]}))
                if not permitted:
                    blocked_count += 1
                    await route.abort()
                else:
                    request_count += 1
                    await route.continue_()
            await context.route("**/*", route_request)
            page = await context.new_page()
            page.on("response", network.schedule)
            def request_failed(request):
                if request.resource_type in {"xhr", "fetch"} and re.search(r"/(?:products|product)(?:/sales)?/?$", urlsplit(request.url).path):
                    pairs = parse_qsl(urlsplit(request.url).query)
                    query = dict(pairs)
                    failure = request.failure or "unknown"
                    network.record_failure("list_request_failed", query.get("source", ""), query.get("sort"),
                                           _scope_key(_query_scope_values(pairs)),
                                           code=failure if re.fullmatch(r"[A-Za-z0-9_: -]{1,80}", failure) else "network_error")
            page.on("requestfailed", request_failed)
            response, navigation_attempts = await navigate_public_page(page, url)
            if response and response.status == 429 and urlsplit(page.url).hostname == profile["host"]:
                refusal = {"kind": "navigation_http_error", "status": 429}
                try:
                    headers = await response.all_headers()
                    delay = retry_after_seconds(headers.get("retry-after"))
                    if delay is not None:
                        refusal["retry_after_seconds"] = delay
                except Exception:
                    pass
                return {"url": canonicalize_url(page.url), "products": [], "complete": False,
                        "sort_verified": False, "error_code": "provider_rate_limited",
                        "evidence": {"reason": "provider_rate_limited", "provider_refusal": refusal}}
            if not response or response.status != 200 or urlsplit(page.url).hostname != profile["host"]:
                return {"products": [], "complete": False, "sort_verified": False,
                        "evidence": {"reason": "public_page_unavailable"}, "error_code": "public_page_unavailable"}
            await page.locator(_selectors(profile)["listSelector"]).wait_for(state="attached", timeout=20000)
            result = await collect_loaded_page(page, profile, network, preview=preview)
            result["url"] = canonicalize_url(page.url)
            result["evidence"].update({"request_count": request_count, "intercepted_requests": intercepted_count,
                                         "blocked_requests": blocked_count,
                                         "dns_pinned": True, "http_status": response.status,
                                         "navigation_attempts": navigation_attempts})
            if isinstance(result["evidence"].get("observation_facts"), dict):
                result["evidence"]["observation_facts"]["budgets"]["request_count"] = request_count
            if preview:
                # Main-content category tabs describe children. Whole-page
                # navigation would incorrectly propose unrelated departments.
                category_selector = profile.get("selectors", {}).get("categories", 'main a[href*="/category/"]')
                categories = await page.locator(category_selector).evaluate_all(
                    "els => els.map(a => ({url:a.href,scope:(a.textContent || '').trim().slice(0,250)}))")
                suggestions, seen = [], set()
                for category in categories[:300]:
                    try:
                        candidate = canonicalize_url(category["url"])
                        if candidate not in seen and profile_for_url(candidate, {"profiles": [profile]}):
                            seen.add(candidate)
                            suggestions.append({"url": candidate, "scope": category["scope"],
                                                "store_name": profile.get("store_name", ""),
                                                "sort": "best_selling", "profile_id": profile["id"]})
                    except ValueError:
                        continue
                result["suggested_sources"] = suggestions
                final_state = await page.evaluate(_STATE, _selectors(profile))
                result["scope_kind"] = "global" if final_state.get("source") == "product.index.sales" else "category"
                result["scope"] = (("جميع الأقسام — " if result["scope_kind"] == "global" else "")
                                   + final_state.get("heading", ""))
            if not preview and result.get("complete") and profile.get("_private_probe_dir"):
                fetch_images = True
                try:
                    await _capture_private_samples(page, profile, result)
                except Exception as exc:
                    # A failed optional screenshot must not discard a complete
                    # collected catalogue or turn the private proof gate green.
                    result["evidence"]["private_sample_match"] = False
                    result["evidence"]["private_sample_error"] = type(exc).__name__
            await network.drain()
            return result
        finally:
            await browser.close()


async def _capture_private_samples(page, profile: dict, result: dict) -> None:
    """Probe-only acceptance proof. Real sample records never enter source control."""
    destination = Path(profile["_private_probe_dir"]).resolve()
    checkout = Path(__file__).resolve().parents[2]
    if not Path(profile["_private_probe_dir"]).is_absolute() or destination == checkout or checkout in destination.parents:
        raise ValueError("sample_evidence_requires_external_path")
    destination.mkdir(parents=True, exist_ok=True)
    selectors = _selectors(profile)
    # An independent visible-DOM pass uses anchors and images, rather than the
    # product object's fields used by the main extractor.
    observed = await page.evaluate(r"""({listSelector, cardSelector, titleSelector}) => {
      const nodes = [...document.querySelector(listSelector).querySelectorAll(cardSelector)];
      const seen = new Set();
      return nodes.map((el, position) => {
        const p = el.product || {};
        const id = String(p.id ?? el.getAttribute('product-id') ?? el.getAttribute('data-product-id') ?? '');
        if (!id || seen.has(id)) return null;
        seen.add(id);
        const heading = el.querySelector(titleSelector);
        const a = heading?.querySelector('a[href]') || heading?.closest('a[href]') || el.querySelector('a[href]');
        const img = el.querySelector('img');
        const clean = x => (x || '').replace(/\s+/g,' ').trim();
        return {product_id:id, rank:seen.size, raw_position:position, title:clean(heading?.textContent || a?.getAttribute('title') || a?.textContent),
                url:a?.href || null, image_url:img?.currentSrc || img?.getAttribute('data-src') || img?.src || null};
      }).filter(Boolean);
    }""", selectors)
    expected = result["products"]
    positions = sorted({0, (len(expected) - 1) // 2, len(expected) - 1})
    observed_by_id = {sample["product_id"]: sample for sample in observed}
    proof = []
    for position in positions:
        saved = expected[position]
        sample = observed_by_id.get(saved["product_id"], {})
        url_match = False
        try:
            url_match = canonicalize_url(sample.get("url", "")) == saved["url"]
        except ValueError:
            pass
        screenshot = destination / f"rank-{saved['rank']}.png"
        image_loaded = False
        image_matches = saved.get("image_url") is None
        screenshot_captured = False
        if sample.get("raw_position") is not None:
            card = page.locator(selectors["listSelector"]).locator(selectors["cardSelector"]).nth(sample["raw_position"])
            await card.evaluate("el => el.scrollIntoView({block:'center', inline:'nearest', behavior:'instant'})")
            image = card.locator("img").first
            if await image.count() and saved.get("image_url"):
                # Restore precisely the original observed CDN URL. Collection
                # blocked bulk image downloads; an onerror placeholder is not
                # evidence of the product photograph.
                try:
                    image_loaded = bool(await asyncio.wait_for(image.evaluate(r"""(img, original) => new Promise(resolve => {
                      let settled = false;
                      const done = ok => {if (!settled) {settled = true; resolve(ok);}};
                      img.onerror = null;
                      img.removeAttribute('srcset');
                      img.loading = 'eager';
                      img.addEventListener('load', () => {
                        const decoded = typeof img.decode === 'function' ? img.decode() : Promise.resolve();
                        decoded.then(() => done(img.naturalWidth > 0)).catch(() => done(false));
                      }, {once:true});
                      img.addEventListener('error', () => done(false), {once:true});
                      img.src = original;
                      if (img.complete && img.naturalWidth > 0) done(true);
                      setTimeout(() => done(false), 12000);
                    })""", saved["image_url"]), timeout=13))
                    actual_image = await image.evaluate("img => img.currentSrc || img.src")
                    image_matches = image_loaded and actual_image == saved["image_url"]
                except Exception:
                    pass
            box = await card.bounding_box()
            viewport = page.viewport_size
            if box and viewport:
                left, top = max(0, box["x"]), max(0, box["y"])
                width = min(box["width"], viewport["width"] - left)
                height = min(box["height"], viewport["height"] - top)
                if width > 0 and height > 0:
                    await page.screenshot(path=str(screenshot), clip={"x": left, "y": top, "width": width, "height": height},
                                          animations="disabled", timeout=10000)
                    screenshot_captured = True
        proof.append({"rank": saved["rank"], "expected": saved, "observed": sample,
                      "rank_matches": saved["rank"] == sample.get("rank"),
                      "identity_matches": saved["product_id"] == sample.get("product_id"),
                      "title_matches": saved["title"] == sample.get("title"), "url_matches": url_match,
                      "image_loaded": image_loaded, "image_matches": image_matches,
                      "screenshot_captured": screenshot_captured,
                      "screenshot": screenshot.name})
    accepted = len(proof) == len(positions) and all(
        sample["rank_matches"] and sample["identity_matches"] and sample["title_matches"] and sample["url_matches"] and sample["screenshot_captured"]
        and (sample["expected"].get("image_url") is None or sample["image_loaded"] and sample["image_matches"])
        for sample in proof)
    (destination / "sample-match.json").write_text(json.dumps({"matched": accepted, "count": len(expected), "samples": proof},
                                                              ensure_ascii=False, indent=2), encoding="utf-8")
    result["evidence"]["private_sample_match"] = accepted
    result["evidence"]["private_sample_ranks"] = [sample["rank"] for sample in proof]


def _supported_sort_url(url: str) -> bool:
    supplied = [value for key, value in parse_qsl(urlsplit(url).query, keep_blank_values=True)
                if key in {"sort", "sort_by", "sortBy"}]
    return len(supplied) <= 1 and all(value == "bestSell" for value in supplied)


async def collect_source(source: dict, config: dict | None = None) -> dict:
    """Collect an explicitly supported list; unverified/partial results stay quarantined."""
    try:
        selected = config if config is not None else load_private_config()
        url = canonicalize_url(source.get("url", ""))
        if not _supported_sort_url(url):
            raise ValueError("unsupported_sort")
        profile = profile_for_url(url, selected)
        if not profile or source.get("profile_id", profile["id"]) != profile["id"] or source.get("sort") != "best_selling":
            raise ValueError("unsupported_source")
        return await asyncio.wait_for(_browser_collect(url, profile), timeout=1000)
    except asyncio.TimeoutError:
        code = "collection_timeout"
    except ValueError as exc:
        code = str(exc) if re.fullmatch(r"[a-z_]{1,100}", str(exc)) else "source_invalid"
    except Exception:
        # Provider exceptions can include signed URLs, cookies and page content.
        code = "collection_unavailable"
    return {"products": [], "complete": False, "sort_verified": False,
            "evidence": {"reason": code}, "error_code": code}


async def preview_source(url: str, config: dict | None = None) -> dict:
    selected = config if config is not None else load_private_config()
    try:
        canonical = canonicalize_url(url)
        if not _supported_sort_url(canonical):
            raise ValueError("unsupported_sort")
        profile = profile_for_url(canonical, selected)
        if not profile:
            parts = urlsplit(canonical)
            for candidate_profile in selected.get("profiles", []):
                if (candidate_profile.get("host") == parts.hostname and parts.path in candidate_profile.get("entry_paths", [])
                        and candidate_profile.get("default_list_path")):
                    candidate = parts._replace(path=candidate_profile["default_list_path"]).geturl()
                    matched = profile_for_url(candidate, {"profiles": [candidate_profile]})
                    if matched:
                        canonical, profile = candidate, matched
                        break
        if not profile:
            raise ValueError("unsupported_source")
        result = await asyncio.wait_for(_browser_collect(canonical, profile, preview=True), timeout=180)
        return {"supported": bool(result.get("products") and result.get("sort_verified")),
                "url": result.get("url", canonical), "store_name": profile.get("store_name", ""),
                "scope": result.get("scope", ""), "scope_kind": result.get("scope_kind"),
                "sort": "best_selling", "profile_id": profile["id"],
                "sort_verified": result.get("sort_verified", False), "sample": result.get("products", [])[:6],
                "suggested_sources": result.get("suggested_sources", []), "evidence": result.get("evidence", {}),
                **({"error_code": result["error_code"]} if result.get("error_code") else {})}
    except asyncio.TimeoutError:
        code = "preview_timeout"
    except ValueError:
        code = "unsupported_source"
    except Exception:
        code = "preview_unavailable"
    return {"supported": False, "sort_verified": False, "sample": [], "suggested_sources": [],
            "error_code": code, "evidence": {"reason": code}}
