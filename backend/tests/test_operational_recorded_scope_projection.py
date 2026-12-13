"""Recorded-only financial-scope output is independent of absent source events."""
import copy
import pytest

from operational_recorded_scope_projection import recorded_scope_projection


def party(kind,identity,**patch):
    row={
        "party_type":kind,"party_id":identity,"currency":"SAR",
        "actual":"0.00",
        "outstanding_receivable":"0.00",
        "outstanding_payable":"0.00",
        "custody_remaining":"0.00",
        "ad_wallet_balance":"0.00",
    }
    row.update(patch)
    return row


def stored_report():
    return {
        "status":"active","as_of":"2026-12-13T04:00:00+03:00",
        "parties":[
            party("bank","b1",actual="900.00"),
            party("cash","cash",actual="100.00"),
            party("provider","tamara",outstanding_receivable="500.00"),
            party("courier","courier",outstanding_payable="80.00"),
            party("supplier","supplier-1",outstanding_payable="200.00"),
            party("ad_account","snap",ad_wallet_balance="50.00"),
            party("employee_custody","driver-1",custody_remaining="30.00"),
        ],
        "issues":[
            {"code":"operational_delivery_timestamp_missing","source_id":"shipping:77"},
            {"code":"operational_source_read_timeout"},
            {"code":"provider_fee_source_unavailable","currency":"SAR"},
        ],
    }


def test_recorded_scope_reports_only_existing_entries_despite_missing_salla_source():
    report=stored_report()
    before=copy.deepcopy(report)
    result=recorded_scope_projection(report)
    assert result["recorded_scope_complete"] is True
    assert result["external_source_inventory_checked"] is False
    assert result["source_discovery_complete"] is None
    assert result["monitoring_reads"]==0
    assert result["financial_posting_performed"] is False
    assert result["scope"]=="recorded_entries_received_only"
    sar=result["currencies"]["SAR"]
    assert sar["recorded_cash"]=="1000.00"
    assert sar["recorded_receivable"]=="500.00"
    assert sar["recorded_payable"]=="280.00"
    assert sar["recorded_monetary_position"]=="1220.00"
    assert sar["prepaid_ad_credit"]=="50.00"
    assert sar["employee_custody"]=="30.00"
    assert sar["recorded_scope_processed_percent"]==100
    assert report==before


def test_known_confirmed_part_only_not_external_unknown_balances():
    p=party("provider","tabby",outstanding_receivable="500.00",
            known_outstanding_receivable="125.00")
    report={"status":"active","as_of":"2026-12-13T04:00:00+03:00",
            "parties":[p],"issues":[{"code":"provider_statement_unavailable"}]}
    result=recorded_scope_projection(report)
    assert result["currencies"]["SAR"]["recorded_receivable"]=="125.00"
    assert result["currencies"]["SAR"]["recorded_scope_processed_percent"]==100


def test_unknown_recorded_amount_is_not_zero_and_cannot_claim_100_percent():
    report=stored_report()
    report["parties"][2]["known_outstanding_receivable"]=None
    with pytest.raises(ValueError,match="monetary field"):
        recorded_scope_projection(report)


def test_external_refresh_failure_does_not_break_saved_only_scope():
    report=stored_report()
    report["issues"].append({"code":"operational_refresh_failed"})
    result=recorded_scope_projection(report)
    assert result["recorded_scope_complete"] is True


@pytest.mark.parametrize("code",[
    "operational_audit_archive_invalid",
    "operational_financial_snapshot_invalid",
    "operational_capacity_requires_archive",
    "operational_balance_internal_integrity_invalid",
    "ledger_financial_integrity_unknown",
    "financial_corrupt_packet",
])
def test_internal_financial_or_storage_error_not_masked_as_100_percent(code):
    report=stored_report()
    report["issues"].append({"code":code})
    with pytest.raises(ValueError,match="integrity"):
        recorded_scope_projection(report)


@pytest.mark.parametrize("damage",[
    lambda x:x.update(status="draft"),
    lambda x:x.pop("as_of"),
    lambda x:x.update(as_of="2026-12-13T04:00:00"),
    lambda x:x["parties"].append(copy.deepcopy(x["parties"][0])),
    lambda x:x["parties"][0].update(actual="NaN"),
    lambda x:x["parties"][0].update(actual="1000.001"),
    lambda x:x["parties"][0].update(currency="invalid"),
    lambda x:x["parties"][0].update(party_id=""),
    lambda x:x["issues"].append("raw error text"),
])
def test_invalid_saved_financial_packet_never_yields_complete_report(damage):
    report=stored_report()
    damage(report)
    with pytest.raises(ValueError):
        recorded_scope_projection(report)


def test_currencies_separate_and_negative_balances_preserved():
    report=stored_report()
    report["parties"].append(
        party("bank","usd-bank",currency="USD",actual="-5.25"))
    value=recorded_scope_projection(report)
    assert value["currencies"]["SAR"]["recorded_monetary_position"]=="1220.00"
    assert value["currencies"]["USD"]["recorded_monetary_position"]=="-5.25"
    assert value["currencies"]["USD"]["recorded_scope_processed_percent"]==100


def test_empty_ledger_is_complete_only_for_empty_recorded_scope_not_shop():
    value=recorded_scope_projection({
        "status":"active","as_of":"2026-12-13T04:00:00+03:00",
        "parties":[],"issues":[{"code":"external_source_not_connected"}],
    })
    assert value["recorded_scope_complete"] is True
    assert value["currencies"]=={}
    assert value["source_discovery_complete"] is None


def test_no_registered_party_is_created_by_source_incidents():
    report=stored_report()
    report["issues"].append({
        "code":"order_not_posted","source_id":"salla:missing-123",
    })
    value=recorded_scope_projection(report)
    assert value["currencies"]["SAR"]["recorded_party_count"]==7
    assert "salla:missing-123" not in str(value)


def test_advertising_credit_and_debt_are_separate_and_once_only():
    report=stored_report()
    ad=next(row for row in report["parties"] if row["party_type"]=="ad_account")
    ad["outstanding_payable"]="10.00"
    result=recorded_scope_projection(report)
    sar=result["currencies"]["SAR"]
    assert sar["prepaid_ad_credit"]=="50.00"
    assert sar["recorded_payable"]=="290.00"
    assert sar["recorded_monetary_position"]=="1210.00"
    assert sar["recorded_scope_processed_percent"]==100


def test_unrecorded_partial_refund_from_salla_cannot_reduce_saved_bank_cash():
    report=stored_report()
    report["issues"].append({
        "code":"salla_refund_unmatched",
        "source_id":"order:123",
        "candidate_refund_amount":"80.00",
        "refund_source_type":None,
    })
    original=recorded_scope_projection(report)
    sar=original["currencies"]["SAR"]
    assert sar["recorded_cash"]=="1000.00"
    assert sar["recorded_monetary_position"]=="1220.00"
    assert original["source_discovery_complete"] is None

    # Only a genuine, already booked bank effect inside the saved ledger may
    # reduce booked cash. Monitoring a refund action is not an accounting debit.
    report["parties"][0]["actual"]="820.00"
    booked=recorded_scope_projection(report)["currencies"]["SAR"]
    assert booked["recorded_cash"]=="920.00"
    assert booked["recorded_monetary_position"]=="1140.00"
