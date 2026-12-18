"""Group identities are private, stable, scoped, and sourced from native IDs."""
import asyncio
from copy import deepcopy

import pytest

from operational_monitor_party_identity import identity_fields, label_parties
from tests.test_operational_monitor_segmented_projection import Collection


def test_opaque_document_keys_share_reasons_but_never_cross_owner_or_document_kind():
    a = identity_fields("owner", "invoice", "private-invoice", "supplier", "private-supplier")
    assert a == identity_fields("owner", "invoice", "private-invoice", "supplier", "private-supplier")
    assert "private" not in repr(a)
    assert a["monitor_document_key"] != identity_fields("other", "invoice", "private-invoice")["monitor_document_key"]
    assert a["monitor_document_key"] != identity_fields("owner", "order", "private-invoice")["monitor_document_key"]


def test_worker_labels_only_exact_owned_namespace_and_leaves_missing_party_unattributed():
    class Directory(Collection):
        def find(self, query, projection):
            assert query == {"user_id": "owner"}
            assert set(projection) == {"_id", "user_id", "id", "name"}
            from tests.test_operational_monitor_segmented_projection import Cursor
            return Cursor([r for r in self.rows.values() if r["user_id"] == query["user_id"]])
    native = identity_fields("owner", "salary", "salary-1", "employee_salary", "employee-1")
    other = identity_fields("owner", "salary", "salary-2", "employee_salary", "missing")
    candidate = {"findings": [native, other]}
    directory = Directory()
    directory.rows = {"1": {"user_id": "owner", "id": "employee-1", "name": "موظف الرواتب"},
                      "2": {"user_id": "foreign", "id": "missing", "name": "DO NOT DISCLOSE"}}
    before = deepcopy(candidate)
    result = asyncio.run(label_parties({"operating_salaries": directory}, "owner", candidate))
    assert result["findings"][0]["monitor_party_name"] == "موظف الرواتب"
    assert "monitor_party_name" not in result["findings"][1]
    assert "DO NOT DISCLOSE" not in repr(result) and candidate == before


def test_native_supplier_invoice_components_retain_one_document_and_one_party():
    from tests.test_operational_monitor_saved_supplier_receiving import preview
    from operational_monitor_saved_supplier_receiving import prepared_receiving_candidates
    source = preview()
    row = source["rows"][0]
    row["differences"] += [{**row["differences"][0], "component": "additional-service"}]
    candidate = prepared_receiving_candidates(source, owner_id="owner")
    rows = candidate["findings"]
    assert len(rows) >= 2
    assert len({r["monitor_document_key"] for r in rows}) == 1
    assert len({r["monitor_party_key"] for r in rows}) == 1


def test_stock_operator_uses_user_namespace_and_each_order_keeps_its_own_assignee():
    from operational_monitor_saved_stock_receiving import prepared_saved_stock_receiving_candidates
    from tests.test_operational_monitor_saved_stock_receiving import OWNER, order
    sources = [order(id="stock-a", assigned_employee_id="operator-a"),
               order(id="stock-b", assigned_employee_id="operator-b")]
    rows = prepared_saved_stock_receiving_candidates(sources, [], owner_id=OWNER)["findings"]
    assert {r["monitor_party_kind"] for r in rows} == {"workspace_user"}
    expected = {identity_fields(OWNER, "stock_order", source["id"], "workspace_user",
                               source["assigned_employee_id"])["monitor_party_key"] for source in sources}
    assert {r["monitor_party_key"] for r in rows} == expected


@pytest.mark.parametrize("kind", ["customer", "general_ledger", ""])
def test_customer_or_unrecognized_party_cannot_enter_grouping(kind):
    with pytest.raises(ValueError):
        identity_fields("owner", "invoice", "invoice", kind, "identity")
