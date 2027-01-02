"""Browser-free qualification of bounded observations from an approved worker.

This checks observation structure and list completion, not website attestation.
The observer's authenticity comes from its separately enrolled service identity.
Caller success flags never grant publication authority.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from urllib.parse import parse_qsl, urlsplit

from .comparison import validate_products
from .provider_limits import navigation_refusal
from .http_contract import (COLLECTION_MAX_BYTES as MAX_RESPONSE_BYTES, MAX_PAGES, MAX_PRODUCTS,
                            PREVIEW_MAX_BYTES as PREVIEW_RESPONSE_BYTES)
from .safety import canonicalize_url, permitted_resource, profile_for_url

_IDENTITY = re.compile(r"[A-Za-z0-9_-]{1,150}")
_DIGEST = re.compile(r"[a-f0-9]{64}")
_PRODUCT_FIELDS = ("product_id", "title", "url", "image_url", "rank", "price", "currency",
                   "availability", "rating", "rating_count")
_STATE_FIELDS = ("ordinal", "count", "exists", "loading", "more", "terminal", "has_more", "error",
                 "source", "source_values", "sort", "selected_sort")
_PAGE_FIELDS = ("http_status", "source", "sort", "scope_key", "request_page_key", "next_page_key",
                "next_known", "has_next", "cursor_protocol", "first_page", "page", "last_page",
                "total", "product_ids", "count")


class RemoteEvidenceError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _fail(code):
    raise RemoteEvidenceError(code)


def _integer(value, lower=0, upper=MAX_PRODUCTS):
    return type(value) is int and lower <= value <= upper


def _provider_rate_limited(kind, result, source, config, facts):
    """Classify a rejection only; it can never qualify or publish products."""
    if (kind != "collection" or facts.get("end_reason") != "batch_failed"
            or type(facts.get("pending_requests")) is not int or facts["pending_requests"] != 0
            or type(facts.get("malformed_cards")) is not int or facts["malformed_cards"] != 0):
        return False
    errors = facts.get("errors")
    if not isinstance(errors, list) or not 1 <= len(errors) <= 20:
        return False
    try:
        url, _ = _destination(source, result, config, kind)
        binding = _binding(facts.get("binding"))
    except (RemoteEvidenceError, ValueError, TypeError):
        return False
    native = binding["source"] == "product.index.sales"
    scope_kind = "global" if native else "category"
    if (source.get("scope_kind", scope_kind) != scope_kind
            or source.get("source_values", binding["source_values"]) != binding["source_values"]
            or native and (binding["source_values"] or urlsplit(url).path.startswith("/category/"))):
        return False
    allowed = {"sales", "product.index.sales"} if native else {"category", "categories"}
    return any(isinstance(error, dict) and error.get("kind") == "list_http_error"
        and type(error.get("status")) is int and error["status"] == 429
        and error.get("source") in allowed and error.get("scope_key") == _scope(binding["source_values"])
        and (native or error.get("sort") == "bestSell") for error in errors)


def _identities(value, *, unique=False, empty=False):
    if (not isinstance(value, list) or len(value) > MAX_PRODUCTS * 4 or not value and not empty
            or any(not isinstance(v, str) or not _IDENTITY.fullmatch(v) for v in value)
            or unique and len(set(value)) != len(value)):
        _fail("remote_identity_ledger_invalid")
    return list(value)


def _scope(values):
    return hashlib.sha256(json.dumps(sorted(set(values))).encode()).hexdigest()


def _binding(value):
    if not isinstance(value, dict):
        _fail("remote_scope_unverified")
    source = value.get("source")
    values = value.get("source_values")
    if (source not in {"product.index.sales", "product.index", "categories", "category"}
            or not isinstance(values, list) or len(values) > 20
            or any(not isinstance(v, str) or not _IDENTITY.fullmatch(v) for v in values)
            or any(not isinstance(value.get(k), str) or len(value[k]) > 100 for k in ("sort", "selected_sort"))):
        _fail("remote_scope_unverified")
    native = source == "product.index.sales"
    if not native and (not values or value["sort"] != "bestSell" or value["selected_sort"] != "bestSell"):
        _fail("remote_sort_unverified")
    return {"source": source, "source_values": sorted(set(values)),
            "sort": value["sort"], "selected_sort": value["selected_sort"]}


def _destination(source, result, config, kind):
    if not isinstance(source, dict) or not isinstance(config, dict):
        _fail("remote_source_invalid")
    requested = canonicalize_url(source.get("url"))
    profile = profile_for_url(requested, config)
    expected = requested
    if profile is None and kind == "preview":
        parts = urlsplit(requested)
        for candidate in config.get("profiles", []):
            if (candidate.get("host") == parts.hostname and parts.path in candidate.get("entry_paths", [])
                    and candidate.get("default_list_path")):
                mapped = parts._replace(path=candidate["default_list_path"]).geturl()
                if profile_for_url(mapped, {"profiles": [candidate]}) is not None:
                    expected, profile = canonicalize_url(mapped), candidate
                    break
    if profile is None:
        _fail("remote_source_invalid")
    if not isinstance(result.get("url"), str):
        _fail("remote_source_invalid")
    actual = canonicalize_url(result["url"])
    if actual != expected:
        _fail("remote_source_changed")
    supplied = [v for k, v in parse_qsl(urlsplit(actual).query, keep_blank_values=True)
                if k in {"sort", "sort_by", "sortBy"}]
    if len(supplied) > 1 or any(v != "bestSell" for v in supplied):
        _fail("remote_sort_unverified")
    if (source.get("profile_id", profile["id"]) != profile["id"]
            or result.get("profile_id", profile["id"]) != profile["id"]
            or source.get("sort", "best_selling") != "best_selling"):
        _fail("remote_source_changed")
    return actual, profile


def _products(value, profile, *, preview):
    if not isinstance(value, list) or not 1 <= len(value) <= (6 if preview else MAX_PRODUCTS):
        _fail("remote_products_invalid")
    products = []
    hosts = set(profile.get("allowed_hosts", []))
    for original in value:
        if not isinstance(original, dict):
            _fail("remote_products_invalid")
        product = {k: original.get(k) for k in _PRODUCT_FIELDS}
        if (not isinstance(product["product_id"], str) or not _IDENTITY.fullmatch(product["product_id"])
                or not isinstance(product["title"], str) or not product["title"].strip()
                or len(product["title"]) > 500):
            _fail("remote_products_invalid")
        product["url"] = canonicalize_url(product["url"])
        if urlsplit(product["url"]).hostname != profile["host"]:
            _fail("remote_product_destination_invalid")
        image = product["image_url"]
        if image is not None:
            if not isinstance(image, str) or not permitted_resource(image, hosts):
                _fail("remote_product_destination_invalid")
            product["image_url"] = canonicalize_url(image)
        if product["currency"] is not None and (not isinstance(product["currency"], str)
                or not re.fullmatch(r"[A-Z]{3}", product["currency"])):
            _fail("remote_products_invalid")
        if product["availability"] not in (None, "available", "unavailable"):
            _fail("remote_products_invalid")
        products.append(product)
    if validate_products(products) or [p["rank"] for p in products] != list(range(1, len(products) + 1)):
        _fail("remote_products_invalid")
    return products


def _page_chain(raw, binding, *, preview):
    # Identical transport/request retries are harmless; different observations
    # for the same request cannot be resolved by choosing whichever arrived last.
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_PAGES * 2:
        _fail("remote_page_chain_invalid")
    pages = {}
    native = binding["source"] == "product.index.sales"
    for original in raw:
        if not isinstance(original, dict):
            _fail("remote_page_chain_invalid")
        row = {k: original.get(k) for k in _PAGE_FIELDS}
        request = row["request_page_key"]
        if (row["http_status"] != 200 or not isinstance(request, str) or not _DIGEST.fullmatch(request)
                or not _integer(row["count"]) or not isinstance(row["scope_key"], str)
                or not _DIGEST.fullmatch(row["scope_key"])
                or any(type(row[k]) is not bool for k in ("next_known", "has_next", "cursor_protocol", "first_page"))):
            _fail("remote_page_chain_invalid")
        for name in ("page", "last_page", "total"):
            if row[name] is not None and not _integer(row[name], 1 if name != "total" else 0, 40_000):
                _fail("remote_page_chain_invalid")
        following = row["next_page_key"]
        if following is not None and (not isinstance(following, str) or not _DIGEST.fullmatch(following)):
            _fail("remote_page_chain_invalid")
        if (row["has_next"] != bool(following) or row["has_next"] and not row["next_known"]
                or row["cursor_protocol"] and not row["next_known"]):
            _fail("remote_page_chain_invalid")
        if native:
            if row["source"] not in {"sales", "product.index.sales"}:
                _fail("remote_scope_unverified")
        elif (row["source"] not in {"categories", "category"} or row["sort"] != "bestSell"
                or row["scope_key"] != _scope(binding["source_values"])):
            _fail("remote_scope_unverified")
        ids = _identities(row["product_ids"], empty=True)
        if len(ids) != row["count"]:
            _fail("remote_page_chain_invalid")
        row["product_ids"] = ids
        if request in pages and pages[request] != row:
            _fail("remote_page_conflict")
        pages[request] = row
    if len(pages) > MAX_PAGES:
        _fail("remote_page_chain_invalid")
    linked = any(p["next_known"] or p["cursor_protocol"] for p in pages.values())
    if linked:
        heads = [k for k, p in pages.items() if p["first_page"]]
        if len(heads) != 1:
            _fail("remote_page_chain_invalid")
        chain, seen, current = [], set(), heads[0]
        while current:
            if current in seen:
                _fail("remote_page_chain_invalid")
            if current not in pages:
                if preview and len(seen) == len(pages):
                    break
                _fail("remote_page_chain_incomplete")
            seen.add(current)
            row = pages[current]
            chain.append(row)
            current = row["next_page_key"]
        if len(seen) != len(pages):
            _fail("remote_page_chain_invalid")
    else:
        numbered = {p["page"]: p for p in pages.values()}
        if (None in numbered or len(numbered) != len(pages)
                or sorted(numbered) != list(range(1, max(numbered) + 1))):
            _fail("remote_page_chain_invalid")
        chain = [numbered[k] for k in sorted(numbered)]
    raw_ids = [pid for row in chain for pid in row["product_ids"]]
    numbered_pages = {row["page"] for row in chain if row["page"] is not None}
    if numbered_pages and numbered_pages != set(range(1, max(numbered_pages) + 1)):
        _fail("remote_page_count_invalid")
    if not raw_ids or len(raw_ids) > MAX_PRODUCTS * 4:
        _fail("remote_page_chain_invalid")
    ids = list(dict.fromkeys(raw_ids))
    totals = {row["total"] for row in chain if row["total"] is not None}
    lasts = {row["last_page"] for row in chain if row["last_page"] is not None}
    if len(totals) > 1 or len(lasts) > 1 or totals and (next(iter(totals)) < len(ids)
            or not preview and next(iter(totals)) != len(ids)):
        _fail("remote_page_count_invalid")
    last = chain[-1]
    terminal = bool((last["next_known"] and not last["has_next"])
                    or last["last_page"] is not None and last["page"] == last["last_page"])
    if not preview and (not terminal or last["has_next"]):
        _fail("remote_page_chain_incomplete")
    if not preview and lasts and [row["page"] for row in chain] != list(range(1, next(iter(lasts)) + 1)):
        _fail("remote_page_count_invalid")
    return chain, ids, len(raw_ids), terminal


def _observations(result, binding, dom_ids, *, preview, api_terminal):
    states = result.get("states")
    if not isinstance(states, list) or len(states) != 2:
        _fail("remote_terminal_unverified")
    normalized = []
    for original in states:
        if not isinstance(original, dict):
            _fail("remote_terminal_unverified")
        state = {k: original.get(k) for k in _STATE_FIELDS}
        if (not _integer(state["ordinal"], 0, 1_000_000) or state["count"] != len(dom_ids)
                or type(state["count"]) is not int or _binding(state) != binding
                or any(type(state[k]) is not bool for k in ("exists", "loading", "more", "terminal", "error"))
                or state["has_more"] is not None and type(state["has_more"]) is not bool
                or not state["exists"] or state["loading"] or state["error"]):
            _fail("remote_terminal_unverified")
        if not preview and (state["more"] or state["has_more"] is True
                or not (api_terminal or state["terminal"] or state["has_more"] is False)):
            _fail("remote_terminal_unverified")
        normalized.append(state)
    if normalized[1]["ordinal"] != normalized[0]["ordinal"] + 1:
        _fail("remote_terminal_unverified")
    return normalized


def validate_remote_result(kind, result, source, config):
    """Return only recomputed, publication-eligible metadata or a safe error.

Caller flags and arbitrary extra fields are discarded. No network, filesystem,
browser, database, or credential access is performed by this function.
"""
    try:
        return _validate(kind, result, source, config)
    except RemoteEvidenceError:
        raise
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        raise RemoteEvidenceError("remote_evidence_invalid") from None


def _validate(kind, result, source, config):
    if kind not in {"preview", "collection"} or not isinstance(result, dict):
        _fail("remote_evidence_invalid")
    preview = kind == "preview"
    encoded = json.dumps(result, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode()
    if len(encoded) > (PREVIEW_RESPONSE_BYTES if preview else MAX_RESPONSE_BYTES):
        _fail("remote_result_too_large")
    evidence = result.get("evidence")
    refusal = navigation_refusal(evidence.get("provider_refusal")) if isinstance(evidence, dict) else None
    if kind == "collection" and refusal is not None:
        _destination(source, result, config, kind)
        _fail("remote_provider_rate_limited")
    facts = evidence.get("observation_facts") if isinstance(evidence, dict) else None
    if not isinstance(facts, dict) or type(facts.get("version")) is not int or facts["version"] != 1:
        _fail("remote_evidence_missing")
    if _provider_rate_limited(kind, result, source, config, facts):
        _fail("remote_provider_rate_limited")
    if (facts.get("errors") != [] or facts.get("malformed_cards") != 0
            or type(facts.get("malformed_cards")) is not int or facts.get("pending_requests") != 0
            or type(facts.get("pending_requests")) is not int
            or facts.get("end_reason") != ("preview_only" if preview else "terminal_confirmed")):
        _fail("remote_capture_incomplete")
    budgets = facts.get("budgets")
    if not isinstance(budgets, dict):
        _fail("remote_budget_invalid")
    duration = budgets.get("duration_seconds")
    if (isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration)
            or not 0 <= duration <= (210 if preview else 1200)
            or not _integer(budgets.get("batch_count"), 1, MAX_PAGES)
            or not _integer(budgets.get("request_count"), 0, 3000)):
        _fail("remote_budget_invalid")
    actual_url, profile = _destination(source, result, config, kind)
    binding = _binding(facts.get("binding"))
    derived_scope_kind = "global" if binding["source"] == "product.index.sales" else "category"
    expected_kind = source.get("scope_kind")
    if (expected_kind is not None and expected_kind != derived_scope_kind
            or re.search(r"(?:^|/)category/", urlsplit(actual_url).path) and derived_scope_kind != "category"
            or result.get("scope_kind") is not None and result["scope_kind"] != derived_scope_kind):
        _fail("remote_scope_unverified")
    expected_scope = source.get("source_values")
    if expected_scope is not None and sorted(set(expected_scope)) != binding["source_values"]:
        _fail("remote_scope_unverified")
    dom_ids = _identities(facts.get("dom_ids"), unique=True)
    if len(dom_ids) > MAX_PRODUCTS:
        _fail("remote_identity_ledger_invalid")
    retired = _identities(facts.get("retired_ids"), empty=True)
    live = _identities(facts.get("live_dom_ids"), empty=True)
    if list(dict.fromkeys(retired + live)) != dom_ids:
        _fail("remote_dom_order_invalid")
    pages, api_ids, api_raw_count, terminal = _page_chain(facts.get("pages"), binding, preview=preview)
    if budgets["request_count"] < len(pages):
        _fail("remote_budget_invalid")
    if dom_ids != api_ids:
        _fail("remote_dom_order_invalid")
    states = _observations(facts, binding, dom_ids, preview=preview, api_terminal=terminal)
    products = _products(result.get("sample") if preview else result.get("products"), profile, preview=preview)
    expected_ids = dom_ids[:len(products)] if preview else dom_ids
    if [p["product_id"] for p in products] != expected_ids:
        _fail("remote_dom_order_invalid")
    normalized_facts = {"version": 1, "binding": binding, "dom_ids": dom_ids, "retired_ids": retired,
        "live_dom_ids": live, "states": states, "pages": pages, "errors": [], "malformed_cards": 0,
        "pending_requests": 0, "budgets": {"duration_seconds": duration,
            "batch_count": budgets["batch_count"], "request_count": budgets["request_count"]},
        "end_reason": "preview_only" if preview else "terminal_confirmed"}
    normalized_evidence = {"observation_facts": normalized_facts, "exhausted": not preview,
        "terminal_confirmed": not preview, "api_order_matches": True, "unique_count": len(dom_ids),
        "api_raw_card_count": api_raw_count, "api_duplicate_count": api_raw_count - len(api_ids),
        "reason": "preview_only" if preview else "terminal_confirmed"}
    if not preview:
        return {"url": actual_url, "products": products, "complete": True, "sort_verified": True,
                "evidence": normalized_evidence}
    suggestions, seen = [], set()
    supplied = result.get("suggested_sources", [])
    if not isinstance(supplied, list) or len(supplied) > 300:
        _fail("remote_suggestions_invalid")
    for item in supplied:
        if not isinstance(item, dict):
            _fail("remote_suggestions_invalid")
        url = canonicalize_url(item.get("url"))
        candidate = profile_for_url(url, {"profiles": [profile]})
        values = [v for k, v in parse_qsl(urlsplit(url).query, keep_blank_values=True)
                  if k in {"sort", "sort_by", "sortBy"}]
        if candidate is None or len(values) > 1 or any(v != "bestSell" for v in values):
            _fail("remote_suggestions_invalid")
        if url in seen:
            continue
        seen.add(url)
        scope = item.get("scope", "")
        if not isinstance(scope, str) or len(scope) > 250:
            _fail("remote_suggestions_invalid")
        suggestions.append({"url": url, "scope": scope, "sort": "best_selling",
                            "profile_id": profile["id"], "store_name": profile.get("store_name", "")})
    scope = result.get("scope", "")
    if not isinstance(scope, str) or len(scope) > 250:
        _fail("remote_scope_unverified")
    return {"supported": True, "url": actual_url, "store_name": profile.get("store_name", ""),
            "profile_id": profile["id"], "scope": scope, "scope_kind": derived_scope_kind,
            "source_values": binding["source_values"],
            "sort": "best_selling", "sort_verified": True, "sample": products,
            "suggested_sources": suggestions, "evidence": normalized_evidence}
