"""Offline example only. No tokens, HTTP client, DB or ERP posting."""
import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path


def one(rows):
    match, = rows
    return match


def project(response):
    assert response["erp_mode"] == "draft_only"
    assert response["erp_payable_allowed"] is response["erp_credit_allowed"] is False
    assert response["return_contract"] == "standalone_purchase_return_v1"
    inv = response["invoice"]
    event = one(inv["return_history"])
    assert event["source_type"] == "standalone_inventory_purchase_receipt"
    assert event["event_type"] == "standalone_inventory_purchase_return"
    assert event["financial_writer"] == response["financial_writer"] == "mezan_operational"
    assert event["financial_effect"] == "none"
    assert inv["id"] == event["invoice_id"] and inv["supplier_id"] == event["supplier_id"]
    assert inv["currency"] == event["currency"] == "SAR"
    batch = one(b for b in inv["receipt_history"] if b["id"] == event["receipt_id"])
    detail = one(d for d in batch["lines"] if d["proof_id"] == event["proof_id"])
    line = one(l for l in inv["lines"] if l["line_id"] == event["invoice_line_id"])
    keys = ("invoice_id", "invoice_line_id", "source_line_id", "proof_id",
            "receipt_id", "warehouse_id", "location_id")
    assert all(detail[k] == event[k] for k in (*keys, "original_quantity", "unit"))
    assert detail["line_id"] == line["line_id"] and detail["unit"] == line["unit"]
    assert 0 < event["quantity"] <= detail["quantity"] == event["original_quantity"]
    assert event["recorded_by"] and event["occurred_at"] and event["id"]
    linked = [c for c in inv["adjustments"] if c.get("physical_return_id") == event["id"]]
    credit = None
    if event["credit_id"] is None:
        assert not linked
    else:
        credit = one(linked)
        assert credit["accepted"] is True and credit["kind"] == "return" and credit["id"] == event["credit_id"]
        assert all(credit[k] == event[k] for k in (*keys, "financial_writer", "supplier_id"))
        cl = one(credit["lines"])
        assert cl["quantity"] == event["quantity"] and cl["purchase_line_key"] == line["purchase_line_key"]
        assert all(credit[k] == cl[k] == event["amounts"][k] for k in ("net", "tax", "gross"))
        assert Decimal(credit["gross"]) == Decimal(credit["net"]) + Decimal(credit["tax"])
    return dict(receipt_recorded_at=batch["recorded_at"], item_id=line["item_id"],
                purchase_configuration=line["purchase_configuration"], purchase_line_key=line["purchase_line_key"],
                unit_price=line["unit_price"], declared_return_cost_sar=str(Decimal(line["unit_price"])*event["quantity"]),
                exit=event, accepted_credit=credit)


def classify(row, cutoff, membership):
    if cutoff is None:
        return "draft_only"
    received = datetime.fromisoformat(row["receipt_recorded_at"])
    occurred = datetime.fromisoformat(row["exit"]["occurred_at"])
    assert received <= occurred
    if membership != (received <= cutoff, occurred <= cutoff):
        return "reconcile"
    if occurred <= cutoff:
        return "already_in_opening"
    if received <= cutoff:
        return "hold_for_original_child"
    return "new_draft_requires_original_child"


if __name__ == "__main__":
    data = json.loads(Path(__file__).with_name("example.json").read_text(encoding="utf-8"))
    assert data["synthetic"] is True
    before = project(data["after_exit"])
    after = project(data["after_credit"])
    assert before["accepted_credit"] is None and after["accepted_credit"]
    assert before["exit"] == {**after["exit"], "credit_id": None}
    assert before["declared_return_cost_sar"] == after["declared_return_cost_sar"] == "12.50"
    r = datetime.fromisoformat(after["receipt_recorded_at"])
    e = datetime.fromisoformat(after["exit"]["occurred_at"])
    assert classify(after, None, None) == "draft_only"
    assert classify(after, e, (True, True)) == "already_in_opening"
    assert classify(after, r, (True, False)) == "hold_for_original_child"
    assert classify(after, r - timedelta(seconds=1), (False, False)) == "new_draft_requires_original_child"
    assert classify(after, e, (True, False)) == "reconcile"
    print(json.dumps(dict(synthetic=True, production_cutoff=None, erp_mode="draft_only",
                          read_path=data["read_path"], before_credit=before, after_credit=after),
                     ensure_ascii=False, indent=2))
