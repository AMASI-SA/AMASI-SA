from supplier_invoice_display import project_supplier_invoice_display


def test_invoice_choices_split_without_repricing_services():
    pieces = [
        {"piece_id": str(i), "product_id": "hoodie", "sku": "AMS11509",
         "invoice_choice_labels": ["المقاس: " + size, "اللون: أسود"]}
        for i, size in enumerate(["كبار", "كبار", "صغار", "كبار"])
    ]
    lines = [
        {"piece_ids": ["0", "1", "2"], "product_unit_price_halalas": 6000,
         "services": [{"service_id": "print", "unit_price_halalas": 101, "quantity_per_piece": 0.5}]},
        {"piece_ids": ["3"], "product_unit_price_halalas": 6500},
    ]
    result = project_supplier_invoice_display(lines, pieces, expected_total_halalas=24652)
    assert sorted(card["piece_ids"] for card in result["cards"]) == [["0", "1"], ["2"], ["3"]]
    assert sum(card["total_halalas"] for card in result["cards"]) == 24652
    assert result["source_lines"] == lines
