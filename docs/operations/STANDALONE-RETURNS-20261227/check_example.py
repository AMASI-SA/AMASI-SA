"""Offline consistency check for the three synthetic snapshots. No ERP or DB."""
import json
from decimal import Decimal
from pathlib import Path


def check(data):
    assert data["synthetic"] is True
    receipts, exits, credits = {}, {}, {}
    for phase, balance, count in (("after_receipts", "71.88", 5),
                                  ("after_exit", "71.88", 4),
                                  ("after_credit", "57.50", 4)):
        response = data[phase]
        assert response["return_contract"] == "standalone_purchase_return_v1"
        assert response["financial_writer"] == "mezan_operational"
        assert response["erp_mode"] == "draft_only"
        assert response["erp_payable_allowed"] is response["erp_credit_allowed"] is False
        inv = response["invoice"]
        assert inv["outstanding"] == balance and inv["currency"] == "SAR"
        line, = inv["lines"]
        assert line["net_received_quantity"] == count and line["pending_receipt_quantity"] == 0
        for _ in range(2):
            for batch in inv["receipt_history"]:
                row, = batch["lines"]
                assert row["receipt_id"] == batch["id"] and row["invoice_id"] == inv["id"]
                assert row["invoice_line_id"] == line["line_id"] == row["line_id"]
                original = {k: v for k, v in row.items() if k != "returnable_quantity"}
                assert receipts.setdefault(row["proof_id"], original) == original
            for event in inv["return_history"]:
                original = receipts[event["proof_id"]]
                assert event["source_type"] == "standalone_inventory_purchase_receipt"
                assert event["event_type"] == "standalone_inventory_purchase_return"
                assert event["financial_effect"] == "none"
                assert event["quantity"] == 1 and original["quantity"] == 3
                binding = ("invoice_id", "invoice_line_id", "receipt_id", "source_line_id",
                           "proof_id", "warehouse_id", "location_id")
                assert all(event[k] == original[k] for k in (*binding, "unit", "original_quantity"))
                stable = {k: v for k, v in event.items() if k != "credit_id"}
                assert exits.setdefault(event["id"], stable) == stable
                if phase == "after_exit":
                    assert event["credit_id"] is None and not inv["adjustments"]
                    continue
                credit, = inv["adjustments"]
                assert credit["id"] == event["credit_id"] and credit["physical_return_id"] == event["id"]
                assert credit["accepted"] is True and credit["kind"] == "return"
                assert credit["lines"][0]["quantity"] == event["quantity"]
                assert all(credit[k] == event[k] for k in (*binding, "financial_writer", "supplier_id"))
                assert all(credit[k] == event["amounts"][k] for k in ("gross", "net", "tax"))
                assert Decimal(credit["net"]) + Decimal(credit["tax"]) == Decimal(credit["gross"])
                assert Decimal(inv["gross"]) - Decimal(credit["gross"]) == Decimal(balance)
                assert credits.setdefault(credit["id"], credit) == credit
        assert sorted(r["quantity"] for r in receipts.values()) == [2, 3]
        assert len(exits) == int(count == 4) and len(credits) == int(phase == "after_credit")


if __name__ == "__main__":
    check(json.loads(Path(__file__).with_name("example.json").read_text(encoding="utf-8")))
    print("PASS. Two original batches, one linked exit, one source credit on replay.")
