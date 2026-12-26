from copy import deepcopy
from operational_inventory_projection import _stock_display


def test_photos_and_separate_gift_do_not_rewrite_inventory():
    product = {"main_image": "https://example.org/base.jpg",
               "variants": [{"id": 4, "image": "https://example.org/variant.jpg"}],
               "mezan_preparation_routes_v1": {"default_route": "direct_assembly",
                    "options": [{"id": "gift", "physical": False, "route": "internal_preparation"}]}}
    item = {"preparation_state": "requires_preparation", "quantity": 41,
            "purchase_configuration": {"deferred_option_ids": ["gift"]}}
    before = deepcopy((product, item))
    assert _stock_display(product, item, "4", True) == {
        "display_preparation": "direct_assembly", "main_image": "https://example.org/variant.jpg"}
    assert _stock_display(product, item, None, True)["main_image"] == product["main_image"]
    assert before == (product, item)
    product["main_image"] = "javascript:void(0)"
    assert "main_image" not in _stock_display(product, item, None, True)
    rule = product["mezan_preparation_routes_v1"]["options"][0]
    rule["physical"] = True
    for route in ("internal_preparation", "supplier_file"):
        rule["route"] = route
        assert _stock_display(product, item, None, True) == {"display_preparation": route}
    rule["id"] = "unknown"
    assert _stock_display(product, item, None, True) == {}
