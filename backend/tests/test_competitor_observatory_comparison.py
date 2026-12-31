from copy import deepcopy

import pytest

from competitor_observatory.comparison import (
    compare_products, difference, filter_products, parse_time, validate_products,
)


def product(identity="one", rank=1, **extra):
    return {"product_id": identity, "title": "منتج اصطناعي", "url": "https://shop.test/product/" + identity,
            "image_url": None, "rank": rank, "price": None, "currency": None, "availability": None,
            "rating": None, "rating_count": None, **extra}


def snapshot(products, day=30):
    return {"products": products, "captured_at": f"2026-12-{day:02d}T12:00:00+00:00"}


def test_863_to_64_is_rise_of_799_not_sales():
    previous = snapshot([product("same", 863)], 29)
    current = snapshot([product("same", 64)])
    row = compare_products(current, previous, [previous])[0]
    assert row["previous_rank"] == 863 and row["rank"] == 64 and row["delta_rank"] == 799
    assert row["strong_riser"] is True
    assert not {"sales", "estimated_sales", "sales_count"} & row.keys()


def test_stable_identity_survives_url_change_and_unknown_values_stay_unknown():
    previous = snapshot([product("same", 20, price=None, rating_count=None)], 29)
    current = snapshot([product("same", 2, url="https://shop.test/renamed/product")])
    row = compare_products(current, previous, [previous])[0]
    assert row["status"] == "rising" and row["delta_rank"] == 18
    assert row["price_delta"] is None and row["rating_count_delta"] is None
    assert row["availability_changed"] is False
    assert row["new_to_market"] is None


def test_first_snapshot_is_baseline_even_if_product_rank_is_first():
    row = compare_products(snapshot([product()]))[0]
    assert row["status"] == "baseline" and row["delta_rank"] is None
    assert row["first_observed_in_list"] is False


def test_new_and_returning_are_distinct_and_absence_is_not_unavailable():
    older = snapshot([product("returning")], 28)
    baseline = snapshot([product("absent")], 29)
    rows = compare_products(snapshot([product("returning"), product("first", 2)]), baseline, [older, baseline])
    assert [row["status"] for row in rows] == ["returning", "new"]
    assert all(row["availability"] is None for row in rows)
    assert all(row["previous_availability"] is None for row in rows)
    assert "absent" not in {row["product_id"] for row in rows}


def test_price_rating_count_deltas_and_currency_boundary():
    old = snapshot([product(price=100, currency="SAR", rating=4.2, rating_count=10, availability="in_stock")], 29)
    new = snapshot([product(price=80, currency="SAR", rating=4.5, rating_count=13, availability="out_of_stock")])
    row = compare_products(new, old, [old])[0]
    assert row["price_delta"] == -20
    assert row["rating_delta"] == pytest.approx(.3)
    assert row["rating_count_delta"] == 3 and row["availability_changed"] is True
    new["products"][0]["currency"] = "USD"
    assert compare_products(new, old)[0]["price_delta"] is None


def test_list_scopes_do_not_share_ranks():
    item = product("shared", 64)
    list_one = compare_products(snapshot([item]), snapshot([product("shared", 863)], 29))[0]
    list_two = compare_products(snapshot([item]), snapshot([product("shared", 1)], 29))[0]
    assert list_one["delta_rank"] == 799 and list_two["delta_rank"] == -63


def test_consistent_filter_requires_three_consecutive_observations():
    older = snapshot([product(rank=100)], 28)
    baseline = snapshot([product(rank=80)], 29)
    current = snapshot([product(rank=60)])
    rows = compare_products(current, baseline, [older, baseline], {"one": {"favorite": True}})
    assert filter_products(rows, "consistent") == rows
    assert filter_products(rows, "favorites") == rows
    assert filter_products(rows, "candidates") == []
    assert filter_products(rows, "top100") == rows
    assert not compare_products(current, baseline, [baseline])[0]["consistent"]
    with pytest.raises(ValueError):
        filter_products(rows, "invented")


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True, "2", None])
def test_invalid_numbers_do_not_produce_comparison_claims(bad):
    assert difference(bad, 2) is None


@pytest.mark.parametrize("mutation,code", [
    (lambda p: p.append(deepcopy(p[0])), "duplicate_product_identity"),
    (lambda p: p[0].update(rank=0), "invalid_product_rank"),
    (lambda p: p[0].update(rank=2), "noncontiguous_product_ranks"),
    (lambda p: p[0].update(product_id=""), "missing_stable_identity"),
    (lambda p: p[0].update(rating=6), "invalid_product_rating"),
    (lambda p: p[0].update(rating_count=-1), "invalid_product_rating_count"),
    (lambda p: p[0].update(rating_count=1.5), "invalid_product_rating_count"),
    (lambda p: p[0].update(price=float("nan")), "invalid_product_price"),
    (lambda p: p[0].update(url="file:///etc/passwd"), "invalid_product_url"),
])
def test_suspicious_observations_are_rejected(mutation, code):
    products = [product()]
    mutation(products)
    assert validate_products(products) == code


def test_timezone_required_and_utc_normalization():
    assert parse_time("2026-12-30T15:00:00+03:00").isoformat() == "2026-12-30T12:00:00+00:00"
    with pytest.raises(ValueError, match="timezone_required"):
        parse_time("2026-12-30T15:00:00")
