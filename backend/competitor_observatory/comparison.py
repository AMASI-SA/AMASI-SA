"""List-scoped observations. Rank movement is never an estimate of sales."""
from __future__ import annotations

import math
from datetime import datetime, timezone


def parse_time(value):
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise ValueError("timestamp_required")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timezone_required")
    return parsed.astimezone(timezone.utc)


def time_text(value):
    return parse_time(value).isoformat()


def known_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


def difference(current, previous):
    current, previous = known_number(current), known_number(previous)
    return current - previous if current is not None and previous is not None else None


def validate_products(products, *, maximum=10000):
    """Reject ambiguous identities/ranks rather than repairing a corrupt ordering."""
    if not isinstance(products, list) or not products or len(products) > maximum:
        return "invalid_product_count"
    ids, ranks = set(), set()
    for product in products:
        if not isinstance(product, dict):
            return "invalid_product"
        identity = product.get("product_id")
        rank = product.get("rank")
        if not isinstance(identity, (str, int)) or isinstance(identity, bool) or not str(identity).strip():
            return "missing_stable_identity"
        if str(identity) in ids:
            return "duplicate_product_identity"
        if isinstance(rank, bool) or not isinstance(rank, int) or rank < 1 or rank in ranks:
            return "invalid_product_rank"
        if not isinstance(product.get("title"), str) or not product["title"].strip():
            return "missing_product_title"
        if not isinstance(product.get("url"), str) or not product["url"].startswith("https://"):
            return "invalid_product_url"
        for field in ("price", "rating", "rating_count"):
            value = product.get(field)
            if value is not None and (known_number(value) is None or value < 0):
                return "invalid_product_" + field
        if product.get("rating") is not None and product["rating"] > 5:
            return "invalid_product_rating"
        if product.get("rating_count") is not None and int(product["rating_count"]) != product["rating_count"]:
            return "invalid_product_rating_count"
        ids.add(str(identity))
        ranks.add(rank)
    # A complete displayed ordering has no missing position. Collector duplicate
    # handling must preserve raw-position evidence, never invent compressed ranks.
    if sorted(ranks) != list(range(1, len(products) + 1)):
        return "noncontiguous_product_ranks"
    return None


def compare_products(current, baseline=None, history=(), flags=None, *, strong_rise=20):
    """Compare one list/definition only, preserving unknown values and absence."""
    flags = flags or {}
    current_products = current.get("products", [])
    prior = {str(p["product_id"]): p for p in (baseline or {}).get("products", [])}
    chronological = sorted(history, key=lambda s: parse_time(s["captured_at"]))
    recent_rank_maps = [{str(product["product_id"]): product["rank"] for product in snapshot.get("products", [])}
                        for snapshot in chronological[-2:]]
    first_seen = {}
    historical_ids = set()
    for snapshot in chronological:
        for product in snapshot.get("products", []):
            identity = str(product["product_id"])
            first_seen.setdefault(identity, snapshot["captured_at"])
            historical_ids.add(identity)
    rows = []
    for product in current_products:
        identity = str(product["product_id"])
        previous = prior.get(identity)
        delta = previous["rank"] - product["rank"] if previous is not None else None
        if baseline is None:
            status = "baseline"
        elif previous is None:
            status = "returning" if identity in historical_ids else "new"
        elif delta > 0:
            status = "rising"
        elif delta < 0:
            status = "falling"
        else:
            status = "steady"
        recent = [ranks.get(identity) for ranks in recent_rank_maps]
        recent.append(product["rank"])
        consistent = (len(recent) == 3 and all(x is not None for x in recent)
                      and recent[0] >= recent[1] >= recent[2] and recent[0] > recent[2])
        price_delta = difference(product.get("price"), (previous or {}).get("price"))
        currency_comparable = previous is not None and product.get("currency") is not None and product.get("currency") == previous.get("currency")
        if not currency_comparable:
            price_delta = None
        availability = product.get("availability")
        previous_availability = (previous or {}).get("availability")
        availability_changed = (availability is not None and previous_availability is not None
                                and availability != previous_availability)
        item_flags = flags.get(identity, {})
        rows.append({
            **product, "product_id": identity,
            "previous_rank": (previous or {}).get("rank"), "delta_rank": delta,
            "price_delta": price_delta,
            "previous_price": (previous or {}).get("price"),
            "rating_delta": difference(product.get("rating"), (previous or {}).get("rating")),
            "rating_count_delta": difference(product.get("rating_count"), (previous or {}).get("rating_count")),
            "previous_rating": (previous or {}).get("rating"),
            "previous_rating_count": (previous or {}).get("rating_count"),
            "previous_availability": previous_availability,
            "availability_changed": availability_changed,
            "first_seen_at": first_seen.get(identity, current["captured_at"]),
            "first_observed_in_list": status == "new",
            "new_to_market": None,
            "status": status, "strong_riser": delta is not None and delta >= strong_rise,
            "consistent": consistent,
            "favorite": bool(item_flags.get("favorite")), "candidate": bool(item_flags.get("candidate")),
        })
    return rows


FILTERS = {
    "all", "rising", "strong_risers", "strong_rising", "consistent", "steady", "falling", "top100",
    "new", "returning", "price_changed", "availability_changed", "favorites", "candidates",
}


def filter_products(rows, category="all"):
    if category not in FILTERS:
        raise ValueError("unsupported_report_filter")
    predicates = {
        "all": lambda p: True,
        "rising": lambda p: p.get("status") == "rising",
        "strong_risers": lambda p: p.get("strong_riser") is True,
        "strong_rising": lambda p: p.get("strong_riser") is True,
        "consistent": lambda p: p.get("consistent") is True,
        "steady": lambda p: p.get("status") == "steady",
        "falling": lambda p: p.get("status") == "falling",
        "top100": lambda p: p["rank"] <= 100,
        "new": lambda p: p.get("status") == "new",
        "returning": lambda p: p.get("status") == "returning",
        "price_changed": lambda p: p.get("price_delta") is not None and p["price_delta"] != 0,
        "availability_changed": lambda p: p.get("availability_changed") is True,
        "favorites": lambda p: p.get("favorite") is True,
        "candidates": lambda p: p.get("candidate") is True,
    }
    return [row for row in rows if predicates[category](row)]
