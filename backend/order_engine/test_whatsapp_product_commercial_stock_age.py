import unittest
from datetime import datetime, timedelta, timezone
if __package__:
    from .whatsapp_product_stock_age import summarize_lot_age
else:
    from whatsapp_product_stock_age import summarize_lot_age

NOW=datetime(2026,12,7,19,tzinfo=timezone.utc)

def lot(n=1, **changes):
    return dict({"lot_id":str(n),"product_id":"fixture-product","variant_id":None,
                 "unit":"piece","available":"2","availability_verified":True,
                 "origin_lineage_verified":True,"origin_receipt_id":str(n)}, **changes)

def receipt(n=1, days=10, **changes):
    return dict({"receipt_id":str(n),"product_id":"fixture-product","variant_id":None,
                 "status":"posted","original_receipt_verified":True,
                 "posted_at":(NOW-timedelta(days=days)).isoformat()}, **changes)

def age(lots, receipts, coverage=True):
    return summarize_lot_age(lots,receipts,now=NOW,coverage_verified=coverage)

class StockAgeTests(unittest.TestCase):
    def test_quantity_weighted_age(self):
        result=age([lot(),lot(2,available="6")],[receipt(),receipt(2,days=30)])
        self.assertEqual(result["weighted_age_days"],"25.00")
        self.assertEqual(result["oldest_available_lot_days"],30)
        self.assertFalse(result["can_commit_offer"])
    def test_missing_lineage_or_receipt_is_unknown(self):
        self.assertIsNone(age([lot(origin_lineage_verified=False)],[receipt()]))
        self.assertIsNone(age([lot()],[]))
        self.assertIsNone(age([lot()],[receipt(status="pending")]))
        self.assertIsNone(age([lot()],[receipt(days=-1)]))
    def test_duplicate_or_wrong_product(self):
        self.assertIsNone(age([lot(),lot()],[receipt()]))
        self.assertIsNone(age([lot()],[receipt(),receipt()]))
        self.assertIsNone(age([lot()],[receipt(product_id="other")]))
    def test_zero_and_coverage(self):
        self.assertIsNone(age([lot(available="0")],[]))
        self.assertIsNone(age([lot()],[receipt()],False))
        self.assertIsNone(age([lot(available=None)],[receipt()]))
    def test_zero_available_lot_not_in_weight(self):
        result=age([lot(),lot(2,available="0")],[receipt()])
        self.assertEqual(result["weighted_age_days"],"10.00")
