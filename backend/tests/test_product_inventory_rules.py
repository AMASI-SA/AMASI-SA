from types import SimpleNamespace as Obj

from product_inventory_rules import (
    build_inventory_configuration_key,
    canonical_specifications,
    choose_inventory_rows,
    order_item_specifications,
)


def _row(
    *,
    state,
    specs,
    quantity=3,
    warehouse="wh-1",
    key="config-1",
):
    return {
        "warehouse_id": warehouse,
        "identifiers": {"AMS-FLOWER"},
        "remaining": float(quantity),
        "preparation_state": state,
        "specifications": specs,
        "configuration_key": key,
    }


def test_configuration_key_is_stable_across_spacing_and_pair_order():
    first = build_inventory_configuration_key(
        sku="ams-flower",
        preparation_state="ready_complete",
        specifications={"الاسم": " عبير ", "اللون": "ذهبي"},
    )
    second = build_inventory_configuration_key(
        sku="AMS-FLOWER",
        preparation_state="ready_complete",
        specifications=[
            {"name": " اللون ", "value": " ذهبي "},
            {"name": "الاسم", "value": "عبير"},
        ],
    )

    assert first == second
    assert canonical_specifications({
        "الاسم": " عبير ",
        "اللون": "ذهبي",
    }) == {"الاسم": "عبير", "اللون": "ذهبي"}


def test_order_item_signature_includes_options_and_custom_name():
    item = Obj(
        options_normalized={"اللون": "ذهبي"},
        custom_fields=[{"name": "الاسم", "value": " عبير "}],
        color="ذهبي",
        size=None,
        material=None,
    )

    assert order_item_specifications(item) == {
        "الاسم": "عبير",
        "اللون": "ذهبي",
    }


def test_semantic_specification_names_and_nested_option_values_are_normalized():
    item = Obj(
        options_normalized={
            "لون السلسال": {"value": "ذهبي"},
            "إضافة الاسم": "نعم",
        },
        custom_fields=[
            {"name": "الاسم المراد كتابته", "value": "عبير"},
        ],
        color="ذهبي",
        size=None,
        material=None,
    )

    assert order_item_specifications(item) == {
        "الاسم": "عبير",
        "اللون": "ذهبي",
    }


def test_exact_ready_stock_skips_preparation_for_matching_name_and_color():
    rows = [
        _row(
            state="ready_complete",
            specs={"الاسم": "عبير", "اللون": "ذهبي"},
            quantity=100,
            key="abeer-gold",
        ),
        _row(
            state="requires_preparation",
            specs={"اللون": "ذهبي"},
            quantity=50,
            key="base-gold",
        ),
    ]

    result = choose_inventory_rows(
        rows=rows,
        identifiers={"AMS-FLOWER"},
        quantity=1,
        order_specifications={"الاسم": "عبير", "اللون": "ذهبي"},
        preparation_required=True,
    )

    assert result["available"] is True
    assert result["match_type"] == "ready_complete"
    assert result["preparation_satisfied_by_ready_stock"] is True
    assert result["configuration_keys"] == ["abeer-gold"]
    assert result["allocations"][0]["quantity"] == 1
    assert rows[0]["remaining"] == 99
    assert rows[1]["remaining"] == 50


def test_nonmatching_name_uses_base_stock_and_keeps_preparation():
    rows = [
        _row(
            state="ready_complete",
            specs={"الاسم": "عبير", "اللون": "ذهبي"},
            quantity=100,
            key="abeer-gold",
        ),
        _row(
            state="requires_preparation",
            specs={"اللون": "ذهبي"},
            quantity=50,
            key="base-gold",
        ),
    ]

    result = choose_inventory_rows(
        rows=rows,
        identifiers={"AMS-FLOWER"},
        quantity=1,
        order_specifications={"الاسم": "نورة", "اللون": "ذهبي"},
        preparation_required=True,
    )

    assert result["match_type"] == "requires_preparation"
    assert result["preparation_satisfied_by_ready_stock"] is False
    assert rows[0]["remaining"] == 100
    assert rows[1]["remaining"] == 49


def test_ready_stock_never_matches_different_color():
    rows = [_row(
        state="ready_complete",
        specs={"الاسم": "عبير", "اللون": "ذهبي"},
        quantity=100,
    )]

    result = choose_inventory_rows(
        rows=rows,
        identifiers={"AMS-FLOWER"},
        quantity=1,
        order_specifications={"الاسم": "عبير", "اللون": "فضي"},
        preparation_required=True,
    )

    assert result["available"] is False
    assert result["available_quantity"] == 0
    assert result["total_product_quantity"] == 100
    assert rows[0]["remaining"] == 100


def test_ready_and_base_stock_can_cover_one_multi_unit_order_together():
    rows = [
        _row(
            state="ready_complete",
            specs={"الاسم": "عبير", "اللون": "ذهبي"},
            quantity=1,
            key="abeer-gold",
        ),
        _row(
            state="requires_preparation",
            specs={"اللون": "ذهبي"},
            quantity=1,
            key="base-gold",
        ),
    ]

    result = choose_inventory_rows(
        rows=rows,
        identifiers={"AMS-FLOWER"},
        quantity=2,
        order_specifications={"الاسم": "عبير", "اللون": "ذهبي"},
        preparation_required=True,
    )

    assert result["available"] is True
    assert result["match_type"] == "mixed"
    assert result["preparation_satisfied_by_ready_stock"] is False
    assert result["configuration_keys"] == ["abeer-gold", "base-gold"]
    assert [row["quantity"] for row in result["allocations"]] == [1, 1]
    assert rows[0]["remaining"] == 0
    assert rows[1]["remaining"] == 0


def test_qualified_dimensions_do_not_collapse_or_match_different_ready_stock():
    blue = {"لون القماش": "أزرق", "لون الطباعة": "أبيض"}
    red = {**blue, "لون القماش": "أحمر"}
    assert canonical_specifications(blue) == blue
    assert canonical_specifications(red) != canonical_specifications(blue)
    row = dict(identifiers={"p"}, warehouse_id="w", remaining=1,
               specifications=blue, preparation_state="ready_complete")
    result = choose_inventory_rows(
        rows=[row], identifiers={"p"}, quantity=1,
        order_specifications=red, preparation_required=True,
    )
    assert not result["available"]
    assert row["remaining"] == 1


def test_separate_name_and_size_dimensions_survive_order_normalization():
    fields = {"الاسم الأول": "عبير", "الاسم الثاني": "نورة",
              "مقاس الخاتم": "7", "مقاس السوار": "16"}
    assert order_item_specifications(Obj(options_normalized=fields)) == fields


def test_partial_preview_does_not_double_count_or_reserve_ready_units():
    from product_inventory_rules import plan_partial_ready_stock

    line = dict(salla_product_id="p", quantity=2, inventory_available=False,
                requires_branch_inventory=True, inventory_allocations=[],
                order_specifications={"الاسم": "عبير"})
    ready = dict(partial_product_ids={"p"}, warehouse_id="w", remaining=1,
                 preparation_state="ready_complete", specifications={"الاسم": "عبير"})
    rows = [ready, {**ready, "specifications": {"الاسم": "نورة"}},
            {**ready, "preparation_state": "requires_preparation"}]
    lines = [{**line, "bundle": True}, dict(line), dict(line)]
    plan_partial_ready_stock(lines, rows)
    assert lines[1]["partial_ready_preview"] == {
        "ready_quantity": 1, "uncovered_quantity": 1, "reserved": False,
    }
    assert "partial_ready_preview" not in lines[0]
    assert "partial_ready_preview" not in lines[2]
    assert not lines[1]["inventory_available"] and not lines[1]["inventory_allocations"]
    assert ready["remaining"] == 1
