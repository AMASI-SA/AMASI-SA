"""Synthetic-only source tests for read-only local BNPL provider reviews."""
import asyncio
import sys
import types
from datetime import datetime, timezone

import pytest

import operational_monitor_saved_bnpl_providers as adapter
from operational_monitor_partial_candidate_bridge import candidate_proof

OWNER = "owner-fixture"
START = "2026-12-07"
END = "2026-12-13"


def report(provider, *, fees_complete=True, data_source="provider_official_file",
           linked=True, net=500.00, remaining=100.00, **extra):
    value = {
        "provider": provider,
        "fees_complete": fees_complete,
        "fee_review_reasons": [],
        "data_source": data_source,
        "period": {"from": START, "to": END},
        "totals": {
            "net_payable": net,
            "commission": 23.00,
            "original_customer": "PRIVATE_CUSTOMER_ID",
        },
        "bank": {
            "is_linked": linked,
            "remaining_with_provider": remaining,
            "linked_account_id": "PRIVATE_BANK_ID",
            "linked_account_name": "PRIVATE_BANK_NAME",
            "transferred_amount": 400.00,
        },
        "provider_raw_transactions": "PRIVATE_PROVIDER_PAYLOAD",
    }
    value.update(extra)
    return value


def reports(**patch):
    rows = [report(name) for name in adapter.PROVIDERS]
    for name, changes in patch.items():
        rows[list(adapter.PROVIDERS).index(name)].update(changes)
    return rows


def project(rows=None, owner=OWNER, start=START, end=END):
    return adapter.prepared_saved_bnpl_provider_reviews(
        reports() if rows is None else rows,
        owner_id=owner, expected_from=start, expected_to=end,
    )


def test_three_linked_official_providers_no_alert_but_partial_global_total():
    out = project()
    assert out["category"] == "providers"
    assert out["coverage"] == "partial" and out["count"] is None
    assert out["findings"] == [] and out["observed_count"] == 0
    assert out["financial_posting_performed"] is False
    assert out["source_reads_performed"] is True


def test_official_provider_fee_unavailable_cannot_create_missing_gl_case():
    rows = reports(tabby={"fees_complete": False, "totals": {"net_payable": None},
                          "bank": {"is_linked": True, "remaining_with_provider": None}})
    out = project(rows)
    assert out["observed_count"] == 1
    item = out["findings"][0]
    assert item["status"] == "source_unavailable"
    assert item["reason_code"] == "bnpl_provider_fee_source_incomplete"
    assert "amount" not in item


def test_verified_weekly_payable_without_linked_bank_account_needs_review_only():
    rows = reports(tamara={"bank": {
        "is_linked": False, "remaining_with_provider": 500.0,
        "linked_account_id": None,
    }})
    item = project(rows)["findings"][0]
    assert item["status"] == "needs_review"
    assert item["reason_code"] == "bnpl_provider_account_link_review"
    assert item["source_id"] == "bnpl-provider-week:tamara:" + START + ":" + END
    assert "expected_effect" not in item and "not_posted" not in str(item)


def test_estimated_provider_with_unlinked_account_is_unverified_not_confirmed():
    rows = reports(tamara={
        "data_source": "computed",
        "bank": {"is_linked": False, "remaining_with_provider": 500.0},
    })
    item = project(rows)["findings"][0]
    assert item["status"] == "source_unavailable"
    assert item["reason_code"] == "bnpl_provider_unverified_account_link"


def test_negative_weekly_period_balance_is_only_review_of_timing():
    rows = reports(emkan={
        "bank": {"is_linked": True, "remaining_with_provider": -50.0},
    })
    item = project(rows)["findings"][0]
    assert item["status"] == "needs_review"
    assert item["reason_code"] == "bnpl_provider_period_settlement_delta_review"
    assert "amount" not in item


def test_negative_computed_estimate_is_never_asserted_as_bank_overpayment():
    rows = reports(emkan={
        "data_source": "computed",
        "bank": {"is_linked": True, "remaining_with_provider": -50.0},
    })
    item = project(rows)["findings"][0]
    assert item["status"] == "source_unavailable"
    assert item["reason_code"] == "bnpl_provider_unverified_period_comparison"


def test_missing_provider_account_with_no_payable_does_not_invent_liability():
    rows = reports(tamara={
        "totals": {"net_payable": 0.0},
        "bank": {"is_linked": False, "remaining_with_provider": 0.0},
    })
    assert project(rows)["observed_count"] == 0


def test_invalid_period_owner_duplicate_provider_or_unknown_status_rejected():
    samples = [
        reports(tabby={"period": {"from": "2026-12-01", "to": END}}),
        reports(tabby={"provider": "tamara"}),
        reports(tabby={"provider": "paypal"}),
        reports(tabby={"fees_complete": "yes"}),
        reports(tabby={"data_source": "future_source"}),
        reports(tabby={"bank": {"is_linked": 1, "remaining_with_provider": 20}}),
        reports(tabby={"totals": None}),
        reports()[:2],
        reports() + [report("tabby")],
    ]
    for rows in samples:
        with pytest.raises(ValueError):
            project(rows)
    with pytest.raises(ValueError):
        project(owner=" ")


@pytest.mark.parametrize("bad", [None, True, float("nan"), float("inf"), "bad"])
def test_invalid_complete_provider_amount_is_source_unavailable(bad):
    rows = reports(tabby={"totals": {"net_payable": bad}})
    out = project(rows)
    assert out["findings"][0]["status"] == "source_unavailable"
    assert out["findings"][0]["reason_code"] == "bnpl_provider_settlement_amount_unverified"


def test_original_bank_account_and_provider_payment_details_are_redacted():
    out = project(reports(tabby={
        "bank": {"is_linked": False, "remaining_with_provider": 500.0,
                 "linked_account_id": "PRIVATE_BANK_ID",
                 "linked_account_name": "PRIVATE_BANK_NAME"},
    }))
    exposed = repr(out)
    for token in ("PRIVATE_CUSTOMER_ID", "PRIVATE_BANK_ID",
                  "PRIVATE_BANK_NAME", "PRIVATE_PROVIDER_PAYLOAD",
                  "23.0", "500.0"):
        assert token not in exposed


def test_only_previous_completed_riyadh_monday_sunday_is_selected():
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Asia/Riyadh")
    assert adapter.completed_riyadh_week(datetime(2026, 12, 14, 9, tzinfo=tz)) == (START, END)
    assert adapter.completed_riyadh_week(datetime(2026, 12, 16, 9, tzinfo=tz)) == (START, END)
    assert adapter.completed_riyadh_week(datetime(2026, 12, 20, 9, tzinfo=tz)) == (START, END)
    with pytest.raises(ValueError):
        adapter.completed_riyadh_week(datetime(2026, 12, 14))


def test_candidate_bridge_stays_partial_and_never_posting():
    rows = reports(tabby={"bank": {
        "is_linked": False, "remaining_with_provider": 500.0}})
    proof, findings = candidate_proof(
        OWNER, project(rows), observed_at="2026-12-14T08:00:00+00:00"
    )
    assert proof["category"] == "providers"
    assert proof["source_complete"] is False and proof["effects_complete"] is False
    assert findings[0]["owner_id"] == OWNER
    assert "linked_account_id" not in findings[0]
    assert "transferred_amount" not in findings[0]


def test_native_bnpl_settlement_engine_called_read_only_for_all_three_providers(monkeypatch):
    calls = []
    async def fake_compute(db, owner, name, date_from=None, date_to=None):
        calls.append((db, owner, name, date_from, date_to))
        return report(name)
    fake = types.ModuleType("bnpl.settlements_service")
    fake.PROVIDERS = adapter.PROVIDERS
    fake.compute_settlement_for_provider = fake_compute
    monkeypatch.setitem(sys.modules, "bnpl.settlements_service", fake)
    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            # Keep the mocked instant an instance of the patched clock type,
            # as required by the source's strict timezone-aware validator.
            t = cls(2026, 12, 14, 9, tzinfo=timezone.utc)
            return t if tz is None else t.astimezone(tz)
    monkeypatch.setattr(adapter, "datetime", FixedDateTime)
    db = object()
    out = asyncio.run(adapter.collect_saved_bnpl_provider_reviews(db, OWNER))
    assert out["observed_count"] == 0
    assert out["count"] is None
    assert out["financial_posting_performed"] is False
    assert calls == [
        (db, OWNER, name, START, END) for name in adapter.PROVIDERS
    ]


def test_native_provider_source_drift_fails_closed_before_computation(monkeypatch):
    calls = []
    async def fake(*args, **kwargs):
        calls.append(True)
    mod = types.ModuleType("bnpl.settlements_service")
    mod.PROVIDERS = ("tabby", "tamara")
    mod.compute_settlement_for_provider = fake
    monkeypatch.setitem(sys.modules, "bnpl.settlements_service", mod)
    with pytest.raises(ValueError, match="native source schema"):
        asyncio.run(adapter.collect_saved_bnpl_provider_reviews({}, OWNER))
    assert calls == []


def test_invalid_owner_makes_no_provider_source_queries():
    with pytest.raises(ValueError):
        asyncio.run(adapter.collect_saved_bnpl_provider_reviews({}, " "))


def test_missing_weekly_provider_inventory_fails_closed():
    with pytest.raises(ValueError):
        project([report("tabby"), report("tamara")])
