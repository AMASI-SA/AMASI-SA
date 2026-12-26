from salla_opening_amount import saved_opening


def test_saved_opening_uses_original_approved_amount():
    line = dict(quantity=41, unit_cost="6.00", total_cost="246.00")
    entry = dict(status="approved", currency="SAR", financial_effect="none",
                 lines=[line], total_quantity=41, total_cost="246.00")
    expected = dict(approved_quantity=41, approved_cost="6.00", approved_total="246.00")
    assert saved_opening(entry) == expected
    assert saved_opening(entry) == expected
    for change in (dict(total_quantity=42), dict(total_cost="533"), dict(currency="USD"),
                   dict(lines=[]), dict(lines=[line, line]), dict(status="draft"),
                   dict(lines=[dict(line, unit_cost="13")]), dict(lines=[dict(line, unit_cost="NaN")])):
        assert saved_opening({**entry, **change}) == {}
