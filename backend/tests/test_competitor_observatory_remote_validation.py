"""Independent, synthetic observation facts; never contacts a merchant."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from competitor_observatory.result_validation import RemoteEvidenceError, validate_remote_result


CONFIG = {"version": 1, "profiles": [{"id": "fixture", "host": "shop.example",
    "store_name": "Synthetic shop", "allowed_hosts": ["shop.example", "images.example"],
    "list_paths": ["/all", "/category/[a-z]+"], "entry_paths": ["/"], "default_list_path": "/all"}],
    "timezone": "Asia/Riyadh", "schedule_times": []}
SOURCE = {"id": "source-one", "url": "https://shop.example/all", "profile_id": "fixture",
          "sort": "best_selling", "scope": "All products"}


def key(value):
    return hashlib.sha256(value.encode()).hexdigest()


def capture(*, category=False, retained=False, count=35):
    products = [{"product_id": str(i), "title": f"Fixture {i}", "url": f"https://shop.example/item/p{i}",
                 "image_url": f"https://images.example/{i}.jpg", "rank": i, "price": None,
                 "currency": None, "availability": None, "rating": None, "rating_count": None}
                for i in range(1, count + 1)]
    source_values = ["101"] if category else []
    scope_key = hashlib.sha256(json.dumps(source_values).encode()).hexdigest()
    component = "product.index" if category else "product.index.sales"
    binding = {"source": component, "source_values": source_values,
               "sort": "bestSell" if category else "", "selected_sort": "bestSell" if category else ""}
    pages = []
    for index, start in enumerate(range(1, count + 1, 20), 1):
        ids = [str(i) for i in range(start, min(start + 20, count + 1))]
        final = start + 20 > count
        pages.append({"http_status": 200, "source": "categories" if category else "sales",
                      "sort": "bestSell" if category else None, "scope_key": scope_key,
                      "request_page_key": key(f"page-{index}"),
                      "next_page_key": None if final else key(f"page-{index + 1}"),
                      "next_known": True, "has_next": not final, "cursor_protocol": True,
                      "first_page": index == 1, "page": index, "last_page": None, "total": None,
                      "product_ids": ids, "count": len(ids), "terminal": final})
    ids = [p["product_id"] for p in products]
    state = {**binding, "count": count, "exists": True, "loading": False, "more": False,
             "terminal": True, "has_more": False, "error": False}
    facts = {"version": 1, "binding": binding, "dom_ids": ids,
             "retired_ids": ids[:-10] if retained else [], "live_dom_ids": ids[-10:] if retained else ids,
             "states": [{**state, "ordinal": 7}, {**state, "ordinal": 8}], "pages": pages,
             "errors": [], "malformed_cards": 0, "pending_requests": 0,
             "budgets": {"duration_seconds": 4.0, "batch_count": len(pages), "request_count": len(pages)},
             "end_reason": "terminal_confirmed"}
    return {"url": SOURCE["url"], "products": products, "complete": False, "sort_verified": False,
            "evidence": {"exhausted": False, "observation_facts": facts}}


def rejected(result, expected=None, *, kind="collection", source=SOURCE):
    with pytest.raises(RemoteEvidenceError) as raised:
        validate_remote_result(kind, result, source, CONFIG)
    assert raised.value.code.isascii() and "https" not in str(raised.value)
    if expected:
        assert raised.value.code == expected


@pytest.mark.parametrize("category", [False, True])
@pytest.mark.parametrize("retained", [False, True])
def test_server_derives_flags_from_full_page_chain_and_dom_order(category, retained):
    observed = capture(category=category, retained=retained)
    result = validate_remote_result("collection", observed, SOURCE, CONFIG)
    assert result["complete"] is True and result["sort_verified"] is True
    assert result["evidence"]["exhausted"] is True
    assert result["evidence"]["api_order_matches"] is True
    assert [p["rank"] for p in result["products"]] == list(range(1, 36))
    assert observed["complete"] is False  # Validation must not mutate the supplied facts.


def test_caller_success_flags_are_insufficient():
    observed = {"products": capture()["products"], "complete": True, "sort_verified": True,
                "evidence": {"exhausted": True, "qualified": True}}
    rejected(observed, "remote_evidence_missing")


def test_full_received_api_tail_cannot_be_promoted_when_dom_is_shorter():
    observed = capture()
    observed["products"] = observed["products"][:20]
    facts = observed["evidence"]["observation_facts"]
    facts["dom_ids"] = facts["live_dom_ids"] = [str(i) for i in range(1, 21)]
    for state in facts["states"]:
        state["count"] = 20
    observed.update(complete=True, sort_verified=True)
    rejected(observed, "remote_dom_order_invalid")


def test_numeric_page_gap_is_not_hidden_by_a_connected_cursor_chain():
    observed = capture()
    observed["evidence"]["observation_facts"]["pages"][-1]["page"] = 3
    rejected(observed, "remote_page_count_invalid")


def test_category_destination_cannot_claim_the_native_global_sales_scope():
    observed = capture()
    observed["url"] = "https://shop.example/category/jewelry"
    rejected(observed, "remote_scope_unverified", source={**SOURCE, "url": observed["url"]})


def test_capture_must_observe_and_return_its_actual_destination():
    observed = capture()
    del observed["url"]
    rejected(observed, "remote_source_invalid")


def test_approved_scope_pin_and_declared_scope_kind_cannot_be_replaced():
    observed = capture(category=True)
    rejected(observed, "remote_scope_unverified", source={**SOURCE, "source_values": ["202"]})
    observed.update(scope_kind="global")
    rejected(observed, "remote_scope_unverified")


@pytest.mark.parametrize("field,value", [("more", True), ("loading", True), ("error", True),
                                         ("exists", False), ("has_more", True)])
def test_terminal_flags_cannot_override_visible_loading_or_errors(field, value):
    observed = capture()
    observed["evidence"]["observation_facts"]["states"][-1][field] = value
    observed.update(complete=True, sort_verified=True)
    rejected(observed)


@pytest.mark.parametrize("mutation", ["missing_next", "cycle", "total", "missing_id", "different_order",
                                     "failed_page", "wrong_scope", "wrong_sort", "conflicting_retry"])
def test_corrupt_page_proof_is_rejected_even_with_success_flags(mutation):
    observed = capture(category=True)
    facts = observed["evidence"]["observation_facts"]
    if mutation == "missing_next":
        facts["pages"].pop()
    elif mutation == "cycle":
        facts["pages"][-1].update(next_page_key=facts["pages"][0]["request_page_key"], has_next=True)
    elif mutation == "total":
        facts["pages"][-1]["total"] = 36
    elif mutation == "missing_id":
        facts["pages"][-1]["product_ids"].pop()
    elif mutation == "different_order":
        facts["pages"][-1]["product_ids"].reverse()
    elif mutation == "failed_page":
        facts["pages"][-1]["http_status"] = 503
    elif mutation == "wrong_scope":
        facts["pages"][-1]["scope_key"] = key("other category")
    elif mutation == "wrong_sort":
        facts["pages"][-1]["sort"] = "ourSuggest"
    else:
        other = deepcopy(facts["pages"][0])
        other["product_ids"].reverse()
        facts["pages"].append(other)
    observed.update(complete=True, sort_verified=True)
    rejected(observed)


def test_identical_network_retry_and_real_duplicate_cards_preserve_first_seen_order():
    observed = capture(retained=True)
    facts = observed["evidence"]["observation_facts"]
    facts["pages"].insert(1, deepcopy(facts["pages"][0]))
    facts["pages"][-1]["product_ids"].insert(0, "20")
    facts["pages"][-1]["count"] += 1
    facts["retired_ids"].append("20")
    result = validate_remote_result("collection", observed, SOURCE, CONFIG)
    assert len(result["products"]) == 35 and result["evidence"]["api_duplicate_count"] == 1


def test_retired_prefix_must_account_for_every_product_in_exact_order():
    observed = capture(retained=True)
    observed["evidence"]["observation_facts"]["retired_ids"].pop(8)
    rejected(observed, "remote_dom_order_invalid")


def test_two_terminal_observations_must_be_consecutive_and_agree():
    observed = capture()
    observed["evidence"]["observation_facts"]["states"][0]["ordinal"] = 5
    rejected(observed, "remote_terminal_unverified")


@pytest.mark.parametrize("mutation", ["url", "image", "rank", "identity", "number"])
def test_product_boundaries_are_validated_without_repairing_corruption(mutation):
    observed = capture()
    product = observed["products"][1]
    if mutation == "url":
        product["url"] = "https://other.example/p2"
    elif mutation == "image":
        product["image_url"] = "https://127.0.0.1/image"
    elif mutation == "rank":
        product["rank"] = 20
    elif mutation == "identity":
        product["product_id"] = "1"
    else:
        product["price"] = float("nan")
    rejected(observed)


def test_preview_proves_sample_prefix_and_sort_without_claiming_exhaustion():
    observed = capture(category=True)
    facts = observed["evidence"]["observation_facts"]
    facts["pages"] = facts["pages"][:1]
    facts["dom_ids"] = facts["live_dom_ids"] = [str(i) for i in range(1, 21)]
    for state in facts["states"]:
        state.update(count=20, more=True, terminal=False, has_more=True)
    facts["end_reason"] = "preview_only"
    observed["sample"] = observed.pop("products")[:6]
    observed.update(supported=False, profile_id="fixture", scope="All", sort="best_selling", suggested_sources=[])
    result = validate_remote_result("preview", observed, SOURCE, CONFIG)
    assert result["supported"] is True and result["sort_verified"] is True
    assert result["evidence"]["exhausted"] is False and len(result["sample"]) == 6
    observed["sample"].reverse()
    rejected(observed, kind="preview")


@pytest.mark.parametrize("field,value", [("pending_requests", 1), ("malformed_cards", 1),
                                        ("errors", [{"kind": "list_http_error"}])])
def test_unfinished_or_broken_capture_cannot_be_promoted(field, value):
    observed = capture()
    observed["evidence"]["observation_facts"][field] = value
    rejected(observed)


def test_budget_exhaustion_and_unbounded_fact_arrays_fail_closed():
    observed = capture()
    observed["evidence"]["observation_facts"]["end_reason"] = "product_budget_exhausted"
    rejected(observed)
    observed = capture()
    observed["evidence"]["observation_facts"]["pages"] *= 751
    rejected(observed)


def test_execution_only_and_caller_qualified_fields_are_not_returned():
    observed = capture()
    observed.update(qualified=True, credentials="private", selectors={"card": "private"})
    observed["evidence"].update(browser_channel="private", _private_probe_dir="private")
    result = validate_remote_result("collection", observed, SOURCE, CONFIG)
    encoded = json.dumps(result)
    assert all(value not in encoded for value in ("credentials", "selectors", "browser_channel", "_private_probe_dir", "qualified"))
