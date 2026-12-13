"""Exact previously saved alternatives to an otherwise matched capture."""
from copy import deepcopy

import pytest

from operational_monitor_paid_effect_overlaps import explicit_order_effect_overlap

OID="123"
NUMBER="451"
REF="CAPTURE-1"

def financial():
    return {
        "engine":{"facts":{},"obligations":{}},
        "movements":[], "customer_collections":[],
        "customer_returns":[], "customer_exchanges":[],
    }

def check(data=None):
    return explicit_order_effect_overlap(
        financial() if data is None else data,
        order_id=OID,order_number=NUMBER,provider="tamara",
        capture_reference=REF)

def test_clean_saved_financial_scope_allows_exact_existing_capture_matching():
    row=financial()
    before=deepcopy(row)
    assert check(row)==(False,None)
    assert row==before

def test_approved_provider_statement_same_order_is_a_separate_recorded_money_path():
    row=financial()
    row["engine"]["facts"]["provider_statement_payment:"+OID+":tamara"]={
        "order_id":OID,"provider":"tamara",
    }
    assert check(row)==(True,"provider_statement_payment_already_recorded_or_conflicted")

def test_statement_with_legacy_key_but_same_order_is_not_silently_ignored():
    row=financial()
    row["engine"]["facts"]["provider_statement_payment:legacy:tamara"]={
        "order_id":OID,"provider":"tamara",
    }
    assert check(row)[1]=="provider_statement_payment_already_recorded_or_conflicted"

@pytest.mark.parametrize("effect",["cod_fact","cod_obligation"])
def test_cod_recorded_under_same_order_requires_alternative_review(effect):
    row=financial()
    if effect=="cod_fact":
        row["engine"]["facts"]["cod_collection:"+OID]={
            "order_id":OID,"amount":"300.00",
        }
    else:
        row["engine"]["obligations"]["cod:"+OID]={
            "id":"cod:"+OID,"kind":"cod","confirmed":"300.00",
        }
    assert check(row)==(True,"cod_collection_or_receivable_overlap")

@pytest.mark.parametrize("field",["customer_returns","customer_exchanges"])
def test_return_or_exchange_cannot_be_silently_matched_twice(field):
    row=financial()
    row[field]=[{"order_id":OID,"status":"pending"}]
    assert check(row)==(True,"customer_return_or_exchange_overlap")

def test_pending_manual_receipt_and_same_native_reference_trigger_review():
    row=financial()
    row["customer_collections"]=[{
        "order_id":OID,"status":"pending",
        "reference":REF,
    }]
    assert check(row)==(True,"customer_collection_pending_or_existing")
    row=financial()
    row["customer_collections"]=[{
        "order_id":"other","status":"confirmed","reference":REF,
    }]
    assert check(row)==(True,"customer_collection_pending_or_existing")

def test_bank_or_cash_order_receipt_stored_without_provider_allocation_vetoes_clean_match():
    for party_type in ("bank","cash"):
        row=financial()
        row["movements"]=[{
            "party_type":party_type,"order_id":OID,
            "order_number":NUMBER,"amount":"300.00",
        }]
        assert check(row)==(True,"bank_or_cash_order_receipt_overlap")

def test_provider_payout_of_an_unrelated_order_is_not_a_second_bank_receipt():
    row=financial()
    row["movements"]=[{
        "party_type":"provider","party_id":"tamara","kind":"settlement",
        "allocations":[{"obligation_id":"provider:999","amount":"100.00"}],
    }]
    assert check(row)==(False,None)

def test_reused_native_reference_in_other_order_provider_page_is_not_clean_match():
    row=financial()
    row["engine"]["facts"]["provider_order_balance:999"]={
        "order_id":"999","provider":"tamara",
        "transaction_reference":REF,
    }
    assert check(row)==(True,"capture_reference_reused_by_another_order")

def test_source_rows_for_unrelated_orders_do_not_trigger_false_deduplication():
    row=financial()
    row["customer_returns"]=[{"order_id":"999","order_number":"888"}]
    row["customer_collections"]=[{"order_id":"999","order_number":"888","reference":"TX-9"}]
    row["movements"]=[{"party_type":"bank","order_id":"999","amount":"15.00"}]
    assert check(row)==(False,None)

@pytest.mark.parametrize("missing",[
    {"customer_returns":None},
    {"customer_exchanges":None},
    {"customer_collections":None},
    {"movements":None},
    {"engine":{"facts":{},"obligations":None}},
    {"engine":{"facts":[],"obligations":{}}},
])
def test_partial_saved_financial_inventory_is_not_a_clean_match(missing):
    row=financial()
    row.update(missing)
    assert check(row)==(True,"explicit_provider_alternative_inventory_unverified")

def test_malformed_saved_financial_rows_cannot_be_used_as_empty_coverage():
    row=financial()
    row["customer_collections"]=[None]
    assert check(row)==(True,"explicit_provider_alternative_inventory_unverified")
    row=financial()
    row["engine"]["facts"][7]={"order_id":"foreign"}
    assert check(row)==(True,"explicit_provider_alternative_inventory_unverified")


@pytest.mark.parametrize("reference_field", ["reference", "transaction_reference"])
@pytest.mark.parametrize("party_type", ["bank", "cash"])
def test_unlinked_cash_or_bank_receipt_with_same_native_capture_reference_vetoes_clean_match(reference_field, party_type):
    row = financial()
    row["movements"] = [{
        "party_type": party_type, "order_id": "unlinked",
        reference_field: REF, "amount": "300.00",
    }]
    assert check(row) == (True, "bank_or_cash_order_receipt_overlap")


def test_unrelated_bank_reference_does_not_veto_clean_capture():
    row = financial()
    row["movements"] = [{
        "party_type": "bank", "order_id": "another-order",
        "reference": "ANOTHER-CAPTURE", "amount": "300.00",
    }]
    assert check(row) == (False, None)
