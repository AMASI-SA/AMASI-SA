import pytest
from fastapi import HTTPException

from salla_inventory_sync_routes import (
    SALLA_BRANCH_SYNC_FEATURE_FLAG,
    _require_branch_sync_enabled,
    salla_branch_inventory_sync_enabled,
)
from salla_inventory_sync_rules import (
    build_branch_sync_plan,
    build_mezan_branch_targets,
    executable_payload_row,
    manual_policy_plan,
    product_scope_plan,
    plan_signature,
    validate_branch_mappings,
)


def _profile(product_id="p-1", *, stockout="close_when_out_of_stock"):
    return {
        "salla_product_id": product_id,
        "inventory_policy": "branch_stock_required",
        "stockout_policy": stockout,
        "low_stock_threshold": 3,
    }


def _product(**patch):
    return {
        "mezan_product_id": "mp-1",
        "salla_product_id": "p-1",
        "name": "سلسال",
        "sku": "NECKLACE",
        "variants": [],
        "variants_count": 0,
        **patch,
    }


def _stock(*, warehouse="wh-1", remaining=5, **patch):
    return {
        "key": f"row-{warehouse}-{patch.get('salla_variant_id') or 'base'}",
        "warehouse_id": warehouse,
        "identifiers": {"mp-1", "p-1", "NECKLACE"},
        "remaining": remaining,
        "salla_variant_id": None,
        **patch,
    }


def test_branch_mapping_is_one_to_one():
    assert validate_branch_mappings([
        {"salla_branch_id": "b-2", "mezan_warehouse_id": "w-2"},
        {"salla_branch_id": "b-1", "mezan_warehouse_id": "w-1"},
    ])[0] == {
        "salla_branch_id": "b-1",
        "mezan_warehouse_id": "w-1",
    }

    with pytest.raises(ValueError, match="inventory_salla_branch_mapped_twice"):
        validate_branch_mappings([
            {"salla_branch_id": "b-1", "mezan_warehouse_id": "w-1"},
            {"salla_branch_id": "b-1", "mezan_warehouse_id": "w-2"},
        ])

    with pytest.raises(ValueError, match="inventory_mezan_warehouse_mapped_twice"):
        validate_branch_mappings([
            {"salla_branch_id": "b-1", "mezan_warehouse_id": "w-1"},
            {"salla_branch_id": "b-2", "mezan_warehouse_id": "w-1"},
        ])


def test_salla_branch_sync_is_frozen_by_default(monkeypatch):
    monkeypatch.delenv(SALLA_BRANCH_SYNC_FEATURE_FLAG, raising=False)

    assert salla_branch_inventory_sync_enabled() is False
    with pytest.raises(HTTPException) as error:
        _require_branch_sync_enabled()

    assert error.value.status_code == 409
    assert error.value.detail["code"] == (
        "salla_branch_inventory_sync_frozen"
    )


def test_salla_branch_sync_can_be_activated_after_approval(monkeypatch):
    monkeypatch.setenv(SALLA_BRANCH_SYNC_FEATURE_FLAG, "true")

    assert salla_branch_inventory_sync_enabled() is True
    assert _require_branch_sync_enabled() is None


def test_product_is_global_but_target_quantity_is_warehouse_scoped():
    rows = [
        _stock(warehouse="wh-1", remaining=4),
        _stock(warehouse="wh-2", remaining=11),
    ]

    first = build_mezan_branch_targets(
        products=[_product()],
        profiles=[_profile()],
        stock_rows=rows,
        warehouse_id="wh-1",
    )
    second = build_mezan_branch_targets(
        products=[_product()],
        profiles=[_profile()],
        stock_rows=rows,
        warehouse_id="wh-2",
    )

    assert first["targets"][0]["desired_quantity"] == 4
    assert second["targets"][0]["desired_quantity"] == 11
    assert first["targets"][0]["salla_product_id"] == "p-1"


def test_preorder_at_zero_is_sellable_without_inventing_mezan_stock():
    result = build_mezan_branch_targets(
        products=[_product()],
        profiles=[_profile(stockout="allow_preorder")],
        stock_rows=[],
        warehouse_id="wh-1",
    )

    assert result["targets"][0]["desired_quantity"] == 0
    assert result["targets"][0]["desired_unlimited"] is True


def test_variant_stock_never_falls_into_parent_or_other_variant():
    product = _product(
        variants_count=2,
        variants=[
            {"id": "v-gold", "sku": "GOLD", "display_name": "ذهبي"},
            {"id": "v-silver", "sku": "SILVER", "display_name": "فضي"},
        ],
    )
    stock = [
        _stock(
            remaining=30,
            salla_variant_id="v-gold",
            identifiers={"mp-1", "p-1", "GOLD"},
        ),
        _stock(
            remaining=7,
            salla_variant_id="v-silver",
            identifiers={"mp-1", "p-1", "SILVER"},
        ),
    ]

    result = build_mezan_branch_targets(
        products=[product],
        profiles=[_profile()],
        stock_rows=stock,
        warehouse_id="wh-1",
    )
    quantities = {
        row["salla_variant_id"]: row["desired_quantity"]
        for row in result["targets"]
    }

    assert quantities == {"v-gold": 30, "v-silver": 7}
    assert result["issues"] == []


def test_unlinked_variant_stock_is_blocked_from_publication():
    product = _product(
        variants_count=1,
        variants=[{"id": "v-gold", "sku": "GOLD"}],
    )
    result = build_mezan_branch_targets(
        products=[product],
        profiles=[_profile()],
        stock_rows=[_stock(remaining=9)],
        warehouse_id="wh-1",
    )

    assert result["targets"][0]["desired_quantity"] == 0
    assert result["issues"][0]["code"] == "variant_stock_not_linked"
    assert result["issues"][0]["quantity"] == 9


def test_plan_uses_atomic_delta_and_preserves_unlimited_sales():
    targets = build_mezan_branch_targets(
        products=[_product()],
        profiles=[_profile()],
        stock_rows=[_stock(remaining=8)],
        warehouse_id="wh-1",
    )["targets"]
    plan = build_branch_sync_plan(
        salla_branch_id="branch-1",
        warehouse_id="wh-1",
        targets=targets,
        remote_quantities=[{
            "id": "p-1",
            "quantity": 3,
            "unlimited_quantity": False,
        }],
    )
    row = plan["rows"][0]

    assert row["operation"] == "increment"
    assert row["operation_quantity"] == 5
    assert executable_payload_row(row, reason_id="123") == {
        "identifer_type": "id",
        "identifer": "p-1",
        "quantity": 5,
        "mode": "increment",
        "branch": "branch-1",
        "reason_id": 123,
        "unlimited_quantity": False,
    }

    policy_change = build_branch_sync_plan(
        salla_branch_id="branch-1",
        warehouse_id="wh-1",
        targets=targets,
        remote_quantities=[{
            "id": "p-1",
            "quantity": 99,
            "unlimited_quantity": True,
        }],
    )["rows"][0]
    assert policy_change["operation"] == "noop"
    assert policy_change["operation_quantity"] == 0
    assert policy_change["desired_unlimited"] is True
    assert executable_payload_row(policy_change, reason_id="1") is None


def test_plan_signature_changes_when_either_side_changes():
    row = {
        "target_key": "product:p-1",
        "salla_branch_id": "b-1",
        "warehouse_id": "w-1",
        "desired_quantity": 5,
        "desired_unlimited": False,
        "remote_quantity": 3,
        "remote_unlimited": False,
        "operation": "increment",
        "operation_quantity": 2,
    }
    assert plan_signature([row]) == plan_signature([dict(row)])
    assert plan_signature([row]) != plan_signature([
        {**row, "remote_quantity": 4, "operation_quantity": 1}
    ])


@pytest.mark.parametrize("option, warn", [
    ({"name": "اللون", "type": "radio"}, True),
    ({"name": "المقاس"}, True),
    ({"name": "ملاحظات", "type": "text"}, False),
    ({"name": "كرت الإهداء"}, False),
])
def test_shared_stock_advisory_preserves_total(option, warn):
    result = build_mezan_branch_targets(
        products=[_product(raw_salla={"options": [option]})],
        profiles=[_profile()],
        stock_rows=[_stock(key="gold", remaining=17), _stock(key="silver", remaining=20)],
        warehouse_id="wh-1",
    )
    assert not result["issues"]
    target, = result["targets"]
    assert target["shared_stock_warning"] is warn
    assert target["desired_quantity"] == 37


def test_duplicate_sku_blocks_both_targets_but_not_unrelated_stock():
    result = build_mezan_branch_targets(
        products=[_product(), _product(salla_product_id="p-2", mezan_product_id="mp-2"),
                  _product(salla_product_id="p-3", mezan_product_id="mp-3", sku="OTHER")],
        profiles=[_profile(), _profile("p-2"), _profile("p-3")],
        stock_rows=[_stock(remaining=10), _stock(identifiers={"mp-3"}, remaining=4)],
        warehouse_id="wh-1",
    )
    assert [(r["target_key"], r["desired_quantity"]) for r in result["targets"]] == [
        ("product:p-3", 4)
    ]
    assert len(result["issues"]) == 2
    assert all(r["blocking"] and r["code"] == "ambiguous_stock_product"
               for r in result["issues"])


def test_duplicate_legacy_variant_sku_requires_explicit_variant_id():
    product = _product(variants_count=2, variants=[
        {"id": "a", "sku": "Same"}, {"id": "b", "sku": "SAME"},
    ])
    row = _stock(identifiers={"mp-1", "same"}, remaining=3)
    args = dict(products=[product], profiles=[_profile()], warehouse_id="wh-1")
    blocked = build_mezan_branch_targets(stock_rows=[row], **args)
    assert not blocked["targets"]
    assert blocked["issues"][0]["code"] == "ambiguous_stock_variant"
    exact = build_mezan_branch_targets(stock_rows=[{**row, "salla_variant_id": "a"}], **args)
    assert {r["identifier"]: r["desired_quantity"] for r in exact["targets"]} == {"a": 3, "b": 0}


def test_unlimited_variant_stays_unlimited_with_ready_inventory_and_stale_payload():
    target = build_mezan_branch_targets(
        products=[_product(variants_count=1, variants=[{"id": "v"}])],
        profiles=[_profile(stockout="allow_preorder")],
        stock_rows=[_stock(salla_variant_id="v", remaining=3)], warehouse_id="wh-1",
    )["targets"][0]
    plan = build_branch_sync_plan(
        salla_branch_id="b", warehouse_id="wh-1", targets=[target],
        remote_quantities=[{"sku_id": "v", "unlimited_quantity": True}],
    )
    row, = plan["rows"]
    assert row["desired_quantity"] == 3
    assert row["desired_unlimited"] and row["operation"] == "noop"
    stale = {**row, "operation": "overwrite", "operation_quantity": 3, "desired_unlimited": False}
    assert executable_payload_row(stale, reason_id="1") is None


def test_legacy_configuration_hold_does_not_publish_zero_or_partial_balance():
    held = _stock(remaining=0, eligibility_reason="receipt_identity_or_configuration_reconciliation_required")
    for rows in ([held], [held, _stock(key="other", remaining=4)]):
        result = build_mezan_branch_targets(
            products=[_product()], profiles=[_profile()],
            stock_rows=rows, warehouse_id="wh-1",
        )
        assert result["targets"] == []
        assert result["issues"][0]["code"] == "stock_configuration_requires_reconciliation"


def _policy_fixture(ready=3):
    targets = build_mezan_branch_targets(
        products=[_product()], profiles=[_profile(stockout="allow_preorder")],
        stock_rows=[_stock(remaining=ready)], warehouse_id="wh-1",
    )["targets"]
    plans = [
        build_branch_sync_plan(
            salla_branch_id=branch, warehouse_id="wh-1", targets=targets,
            remote_quantities=[{"id": "p-1", "quantity": 7, "unlimited_quantity": unlimited}],
        )
        for branch, unlimited in [("A", True), ("B", False)]
    ]
    return {"rows": [p["rows"][0] for p in plans], "issues": []}, {
        "target_key": "product:p-1", "warehouse_id": "wh-1",
        "salla_branch_id": "A", "unlimited": False,
    }


def test_only_confirmed_policy_target_is_overwritten_with_available_quantity():
    plan, pick = _policy_fixture()
    assert plan["rows"][1]["operation"] == "decrement"
    result = manual_policy_plan(plan, [pick])
    row, = result["rows"]
    assert row["remote_unlimited"] and not row["desired_unlimited"]
    assert plan["rows"][0]["operation"] == "noop"
    assert executable_payload_row(row, reason_id="1") == {
        "identifer_type": "id", "identifer": "p-1", "quantity": 3,
        "mode": "overwrite", "branch": "A", "reason_id": 1, "unlimited_quantity": False,
    }
    assert manual_policy_plan(_policy_fixture(2)[0], [pick])["plan_signature"] != result["plan_signature"]


def test_normal_sync_at_zero_does_not_reopen_limited_preorder():
    plan, pick = _policy_fixture(0)
    a, b = plan["rows"]
    assert a["operation"] == "noop"
    assert b["operation"] == "decrement" and b["desired_unlimited"] is False
    reverse = {**pick, "salla_branch_id": "B", "unlimited": True}
    rows = manual_policy_plan(plan, [pick, reverse])["rows"]
    assert [r["desired_unlimited"] for r in rows] == [False, True]
    assert all(r["operation_quantity"] == 0 for r in rows)


def test_policy_input_fails_closed_on_repeats_changed_mode_unknown_stock_and_conflicts():
    plan, pick = _policy_fixture()
    bad = [
        (plan, [pick, pick]), (plan, [{**pick, "warehouse_id": "wrong"}]),
        (plan, [{**pick, "unlimited": True}]), (plan, [{**pick, "unlimited": "false"}]),
        ({**plan, "issues": [{"salla_branch_id": "A", "salla_product_id": "p-1"}]}, [pick]),
        ({**plan, "rows": [{**plan["rows"][0], "has_stock_evidence": False}]}, [pick]),
    ]
    for candidate, selected in bad:
        try:
            manual_policy_plan(candidate, selected)
        except ValueError as exc:
            assert str(exc).startswith("inventory_")
        else:
            raise AssertionError("Unsafe policy preview was accepted")


def test_manual_variant_policy_uses_variant_id_and_rejects_duplicate_provider_rows():
    variants = [{"id": "v1"}, {"id": "v2"}]
    targets = build_mezan_branch_targets(
        products=[_product(variants_count=2, variants=variants)], profiles=[_profile()],
        stock_rows=[_stock(salla_variant_id="v1", remaining=2)], warehouse_id="wh-1",
    )["targets"]
    remote = [{"sku_id": v["id"], "unlimited_quantity": True} for v in variants]
    args = dict(salla_branch_id="A", warehouse_id="wh-1", targets=targets)
    plan = build_branch_sync_plan(**args, remote_quantities=remote)
    pick = {"target_key": "variant:v1", "salla_branch_id": "A", "warehouse_id": "wh-1", "unlimited": False}
    row, = manual_policy_plan(plan, [pick])["rows"]
    assert row["identifier"] == "v1" and row["operation_quantity"] == 2
    blocked = build_branch_sync_plan(**args, remote_quantities=remote + remote)
    assert not blocked["rows"] and len(blocked["issues"]) == 2


def _direct_detail(split=False):
    return {
        "id": 123, "managed_by_branches": False, "customized_sku_quantity": split,
        "quantity": 3, "unlimited_quantity": False,
        "skus": [
            {"id": 91, "product_id": 123, "stock_quantity": 2,
             "unlimited_quantity": False, "related_option_values": [71]},
            {"id": 92, "product_id": 123, "stock_quantity": 1,
             "unlimited_quantity": False, "related_option_values": [72]},
        ] if split else [],
        "options": [{"values": [{"id": 71, "name": "وردي"}, {"id": 72, "name": "أبيض"}]}],
    }


def _direct_plan_test(detail, stock, tracked=True):
    return product_scope_plan(
        [_product(salla_product_id="123")], [_profile("123")] if tracked else [],
        stock, [detail],
    )


def test_direct_product_sums_remaining_across_warehouses_without_branch():
    plan = _direct_plan_test(_direct_detail(), [_stock(remaining=2), _stock(warehouse="w2", remaining=4)])
    row, = plan["rows"]
    assert row["desired_quantity"] == 6
    payload = executable_payload_row(row, reason_id="9")
    assert payload == {"identifer_type": "id", "identifer": "123", "quantity": 3,
                       "mode": "increment", "unlimited_quantity": False, "reason_id": 9}


def test_direct_split_only_exact_ids_no_parent_or_invented_zero():
    plan = _direct_plan_test(_direct_detail(True), [_stock(salla_variant_id="91", remaining=4)])
    rows = {r["target_key"]: r for r in plan["rows"]}
    assert set(rows) == {"variant:91", "variant:92"}
    assert rows["variant:91"]["variant_name"] == "وردي"
    payload = executable_payload_row(rows["variant:91"], reason_id="9")
    assert payload["identifer_type"] == "variant_id" and payload["identifer"] == "91"
    assert "branch" not in payload and payload["quantity"] == 2
    assert rows["variant:92"]["comparison_only"]
    assert executable_payload_row(rows["variant:92"], reason_id="9") is None


def test_direct_untracked_or_missing_stock_is_comparison_only():
    for stock, tracked in [([], True), ([_stock()], False)]:
        plan = _direct_plan_test(_direct_detail(), stock, tracked)
        row, = plan["rows"]
        assert row["comparison_only"] and row["operation"] == "noop"


def test_direct_policy_changes_only_selected_option_with_live_available():
    detail = _direct_detail(True)
    detail["skus"][0].update(unlimited_quantity=True, stock_quantity=None)
    plan = _direct_plan_test(detail, [_stock(salla_variant_id="91", remaining=7)])
    first = next(r for r in plan["rows"] if r["identifier"] == "91")
    assert executable_payload_row(first, reason_id="2") is None
    pick = {k: first[k] for k in ("salla_branch_id", "warehouse_id", "target_key")}
    scoped = manual_policy_plan(plan, [{**pick, "unlimited": False}])
    selected, = scoped["rows"]
    payload = executable_payload_row(selected, reason_id="2")
    assert payload["mode"] == "overwrite" and payload["quantity"] == 7
    assert "branch" not in payload and not payload["unlimited_quantity"]


def test_direct_rejects_ambiguous_quantities_branch_management_and_unknown_options():
    for detail in [
        {**_direct_detail(), "managed_by_branches": True},
        {**_direct_detail(), "managed_by_branches": None},
        {**_direct_detail(), "quantity": None},
        {**_direct_detail(True), "skus": []},
        {**_direct_detail(True), "skus": _direct_detail(True)["skus"] * 2},
        _direct_detail(True),
    ]:
        try:
            _direct_plan_test(detail, [_stock(remaining=1)])
        except ValueError as exc:
            assert str(exc).startswith("inventory_direct_")
        else:
            raise AssertionError("Expected a blocked direct plan")


def test_direct_return_does_not_convert_unlimited_product_to_one():
    detail = dict(_direct_detail(), unlimited_quantity=True, quantity=None)
    plan = _direct_plan_test(detail, [_stock(remaining=1)])
    row, = plan["rows"]
    assert row["remote_unlimited"] and row["operation"] == "noop"
    assert executable_payload_row(row, reason_id="2") is None
