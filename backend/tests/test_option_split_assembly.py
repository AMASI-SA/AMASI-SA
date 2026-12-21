"""Integration contract for supplier and direct pieces sharing one source line."""
from option_preparation_policy import resolve, apply_route
from option_preparation_plan import SUPPLIER
from preparation_piece_operations import _workflow_assembly_pieces, _local_assembly_coverage_complete
from reviewed_products_catalog import apply_preparation_allocations


def test_supplier_only_receives_uncovered_unit(monkeypatch):
    import preparation_piece_operations as assembly
    monkeypatch.setattr(assembly, "_piece_has_completed_preparation_receipt",
                        lambda piece: piece.get("received") is True)
    policy = dict(revision=1, options=[], default_route=SUPPLIER)
    row = dict(key="r", warehouse_id="w", partial_product_ids={"p"}, remaining=2,
               specifications={}, preparation_state="ready_complete")
    plan = resolve(policy, {}, dict(salla_product_id="p"), 3, [row])
    state = dict(order_item_id="l", quantity=3)
    apply_route(state, plan, "o", "l", 3)
    pieces = _workflow_assembly_pieces({"items": [state]}, order_number="o")
    assert [piece["unit_index"] for piece in pieces] == [1, 2]
    line = dict(order_item_id="l", order_number="o", quantity=3,
                started_unit_indices=list(range(1, plan["direct_prefix"] + 1)))
    catalog = {"products": [{"source_lines": [line]}]}
    remaining = apply_preparation_allocations(catalog, [])["products"][0]["source_lines"][0]
    assert remaining["available_unit_indices"] == [3]
    assert remaining["remaining_quantity"] == 1
    decision = dict(lines=[dict(order_item_id="l", requires_preparation=True,
                                direct_prefix=plan["direct_prefix"], quantity=3)])
    for piece in pieces:
        piece["assembly_status"] = "ready"
    assert not _local_assembly_coverage_complete(decision, pieces)
    pieces.append(dict(order_item_id="l", unit_index=3, received=True, assembly_status="ready"))
    assert _local_assembly_coverage_complete(decision, pieces)
    assert not _local_assembly_coverage_complete(decision, pieces[1:])
    assert not apply_preparation_allocations(catalog, [
        dict(order_item_id="l", order_number="o", unit_index=3, status="committed")
    ])["products"]
