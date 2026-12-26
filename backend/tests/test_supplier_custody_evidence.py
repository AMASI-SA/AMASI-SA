"""Synthetic comparison of identities only. No balance, provider or ERP writes."""
import unittest
from supplier_custody_evidence import approved_piece, match_receipt, EvidenceGap


class CustodyTests(unittest.TestCase):
    def setUp(self):
        self.line = dict(line_number=1, product_v2_id='P',variant_id='V',product_charge_eligible=True,
                         quantity=2,piece_ids=['A','B'],product_unit_price_halalas=1025,
                         product_total_halalas=2050,services_total_halalas=600)
        self.inv = dict(user_id='m',id='msiv2_i',session_id='s',supplier_id='v',approved_by='a',
                        ledger_entry_ids=['d','c'],ledger_txn_group_id='g',mz2_txn_group_id='g',
                        mz2_financial_contract='mz2_supplier_invoice_v1',status='payable_posted',
                        experiment_mode=False,currency='SAR',lines=[self.line])
        self.piece = dict(user_id='m',piece_id='A',supplier_receiving_history=[
            dict(invoice_id='msiv2_i',session_id='s',supplier_id='v',received_by_id='a')])
        self.proof = dict(source_type='operational_physical_receipt',schema_version='physical-receipt-v1',
                          status='posted',id='r',_id='r',receipt_id='r',user_id='m',supplier_id='v',
                          source_document_id='msiv2_i',source_id='msiv2_i',source_line_id='A',
                          location_id='l',warehouse_id='w',recorded_by='b',unit='piece',
                          operational_unit_cost='10.25',quantity=1,adopted_quantity=0,returned_quantity=0,
                          inventory_identity=dict(product_id='P',item_type='product',variant_id='V'))
        self.loc = dict(user_id='m',id='l',warehouse_id='w')
        self.event = dict(user_id='m',receipt_id='r',event_type='physical_supplier_return',
                          quantity=1,recorded_by='c',id='e',_id='e')

    def check(self, event=None):
        return match_receipt(approved_piece(self.inv,self.piece),self.proof,self.loc,event)

    def test_replay_never_opens_second_payable(self):
        a = self.check()
        self.assertEqual(a,self.check())
        self.assertEqual(a['quantity'],1)
        self.assertEqual(a['product_unit_price_halalas'],1025)
        self.assertFalse(a['erp_payable_allowed'])
        self.assertFalse(a['available_for_sale'])

    def test_physical_return_is_not_credit(self):
        self.proof['returned_quantity']=1
        result = self.check(self.event)
        self.assertFalse(result['credit_proven'])
        self.assertEqual(result['returned_by'],'c')

    def test_no_return_without_exact_evidence(self):
        with self.assertRaises(EvidenceGap): self.check(self.event)
        self.proof['returned_quantity']=1
        with self.assertRaises(EvidenceGap): self.check()
        for key in ('receipt_id','event_type','user_id','id','recorded_by'):
            with self.subTest(key=key), self.assertRaises(EvidenceGap):
                self.check(dict(self.event,**{key:''}))

    def test_cannot_merge_lines(self):
        self.inv['lines'].append(dict(self.line,line_number=2))
        with self.assertRaises(EvidenceGap): self.check()

    def test_no_source_substitution(self):
        for obj,key,value in [
            (self.line,'product_charge_eligible',False),(self.line,'quantity',3),
            (self.line,'piece_ids',['A','A']),(self.line,'product_v2_id',None),
            (self.inv,'ledger_entry_ids',[]),(self.inv,'experiment_mode',True),
            (self.inv,'mz2_txn_group_id','other'),(self.inv,'status','reversed'),
            (self.piece,'user_id','other'),(self.piece,'supplier_receiving_history',[]),
            (self.proof,'source_type','standalone_inventory_purchase_receipt'),
            (self.proof,'source_line_id','B'),(self.proof,'operational_unit_cost','13.25'),
            (self.proof,'location_id','other'),(self.proof,'quantity',2),(self.proof,'adopted_quantity',1),
            (self.proof['inventory_identity'],'variant_id','other')]:
            with self.subTest(key=key):
                old=obj[key]
                obj[key]=value
                try:
                    with self.assertRaises(EvidenceGap): self.check()
                finally: obj[key]=old

    def test_stock_service_is_not_purchase(self):
        self.piece['stock_service_only']=True
        with self.assertRaises(EvidenceGap): self.check()
