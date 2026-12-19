"""Real saved-report adapter parity, without changing existing financial authority."""
from copy import deepcopy

from operational_balance_service import report
from operational_financial_position import build_financial_position
from operational_recorded_scope_projection import recorded_scope_projection
from test_operational_balance_financial_position import (
    state_for, opening, provider_state, delivery_state,
)


def sample():
    state=state_for()
    opening(state,"bank","bank","1000.00")
    opening(state,"cash","cash","100.00")
    opening(state,"terminal","pos_receivable","50.00")
    opening(state,"supplier-debt","supplier","200.00","for_party")
    opening(state,"supplier-advance","supplier","50.00")
    opening(state,"employee-debt","employee","80.00","for_party",party="employee")
    opening(state,"employee-advance","employee","20.00",party="employee")
    opening(state,"external-receivable","external_person","70.00")
    opening(state,"external-payable","external_person","30.00","for_party")
    opening(state,"ad-credit","ad_account","40.00",party="ad")
    opening(state,"ad-debt","ad_account","10.00","for_party",party="ad")
    opening(state,"custody","employee_custody","60.00")
    opening(state,"carrier-collection","courier","80.00")
    opening(state,"carrier-fees","courier","20.00","for_party")
    opening(state,"provider-capture","provider","100.00")
    return state


def test_recorded_sidecar_equals_existing_authoritative_saved_report_components():
    state=sample()
    before=deepcopy(state)
    official=build_financial_position(state)
    saved=report(state,provider_balances_sar=True,ad_balances_sar=True,
                 provider_balances_net=True)
    recorded=recorded_scope_projection(saved)
    a=official["currencies"]["SAR"]
    r=recorded["currencies"]["SAR"]
    assert r["recorded_cash"] == a["metrics"]["liquidity"]
    assert r["recorded_receivable"] == a["debt_totals"]["receivable"]
    assert r["recorded_payable"] == a["debt_totals"]["payable"]
    assert r["recorded_monetary_position"] == a["metrics"]["monetary_position"]
    assert r["prepaid_ad_credit"] == a["metrics"]["prepaid_ad_credit"]
    assert r["employee_custody"] == a["metrics"]["employee_custody"]
    assert r["recorded_scope_processed_percent"] == 100
    assert state == before


def test_recorded_sidecar_does_not_change_existing_source_coverage_or_post_money():
    state=sample()
    state["engine"]["issues"].append({
        "code":"operational_delivery_timestamp_missing",
        "source_id":"shipping:missing-in-ledger",
    })
    before=deepcopy(state)
    official=build_financial_position(state)
    saved=report(state,provider_balances_sar=True,ad_balances_sar=True,
                 provider_balances_net=True)
    recorded=recorded_scope_projection(saved)
    assert official["currencies"]["SAR"]["completeness"]["actual"] is False
    assert recorded["recorded_scope_complete"] is True
    assert recorded["source_discovery_complete"] is None
    assert state==before


def test_recorded_scope_matches_saved_provider_settlement_and_fee_once():
    state=provider_state()
    state["movements"]=[{
        "id":"settlement-one", "kind":"settlement", "direction":"incoming",
        "party_type":"provider", "party_id":"provider-one", "currency":"SAR",
        "bank_kind":"bank", "bank_id":"bank", "amount":"35.00",
        "actual_fee_amount":"5.00",
        "allocations":[{"obligation_id":"provider:order-one","amount":"40.00"}],
    }]
    before=deepcopy(state)
    official=build_financial_position(state)
    saved=report(state,provider_balances_sar=True,ad_balances_sar=True,
                 provider_balances_net=True)
    recorded=recorded_scope_projection(saved)
    a=official["currencies"]["SAR"]
    r=recorded["currencies"]["SAR"]
    assert r["recorded_cash"]==a["metrics"]["liquidity"]=="1035.00"
    assert r["recorded_receivable"]==a["debt_totals"]["receivable"]
    assert r["recorded_payable"]==a["debt_totals"]["payable"]
    assert r["recorded_monetary_position"]==a["metrics"]["monetary_position"]=="1089.00"
    assert recorded["monitoring_reads"]==0
    assert state==before


def test_recorded_scope_matches_confirmed_driver_cod_and_fee_without_doubling_cash():
    state,_=delivery_state()
    before=deepcopy(state)
    official=build_financial_position(state)
    saved=report(state,provider_balances_sar=True,ad_balances_sar=True,
                 provider_balances_net=True)
    recorded=recorded_scope_projection(saved)
    a=official["currencies"]["SAR"]
    r=recorded["currencies"]["SAR"]
    assert r["recorded_cash"]==a["metrics"]["liquidity"]=="1000.00"
    assert r["recorded_receivable"]==a["debt_totals"]["receivable"]
    assert r["recorded_payable"]==a["debt_totals"]["payable"]
    assert r["recorded_monetary_position"]==a["metrics"]["monetary_position"]
    assert state==before
