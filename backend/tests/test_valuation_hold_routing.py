from option_preparation_plan import plan_options, READY, INTERNAL, SUPPLIER


def test_hold_is_not_a_supplier_shortage():
    line = dict(quantity=1, mezan_product_id="p", default_route=SUPPLIER,
                physical_specifications={}, selected_options=[dict(id="card", name="card", value="gift")],
                rules={"card": dict(route=INTERNAL, physical=False)})
    held = dict(key="a", preparation_state="ready_complete", warehouse_id="w",
                partial_product_ids={"p"}, specifications={}, remaining=0, on_hand=41,
                eligibility_reason="inventory_valuation_reconciliation_required")
    ready = dict(held, key="b", remaining=1, on_hand=1, eligibility_reason=None)
    first, second = plan_options([dict(line, quantity=2), line], [ready, held])
    assert first["review_required"] and not first["parts"]
    assert first["reason"] == held["eligibility_reason"]
    assert second["parts"][0]["route"] == INTERNAL
    assert plan_options([line], [dict(held, specifications={"color": "red"})])[0]["parts"][0]["route"] == SUPPLIER
    assert plan_options([dict(line, selected_options=[])], [ready])[0]["parts"][0]["route"] == READY
