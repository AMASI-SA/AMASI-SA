"""Synthetic TikTok authority boundaries; no live reads or financial writes."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json

import pytest

from integrations_control_center.ad_daily_close_proof import close_proof
from operational_balance_engine import reconcile
from operational_balance_sources import _advertising, start_baselines


OWNER = "synthetic-owner"
START = datetime(2026, 11, 23, tzinfo=timezone.utc)
NOW = datetime(2026, 11, 26, tzinfo=timezone.utc)
DAY = "2026-11-24"
OBSERVED = "2026-11-25T04:00:00+00:00"


def binding(identity="b1", advertiser="a1", integration="i1", **extra):
    return {"_id": identity, "user_id": OWNER, "platform": "tiktok",
        "integration_account_id": integration, "platform_account_id": advertiser,
        "funding_mode": "postpaid", "confirmed_by": OWNER,
        "confirmed_at": "2026-11-01T00:00:00+00:00", "status": "active", **extra}


def account(advertiser="a1", integration="i1", **extra):
    return {"_id": "account-" + integration, "user_id": OWNER,
        "mezan_integration_account_id": integration, "provider": "tiktok_ads",
        "external_account_id": advertiser, "connection_status": "connected",
        "currency": "SAR", "timezone": "Asia/Riyadh", **extra}


def fact(advertiser="a1", identity="f1", amount="100", *, day=DAY,
         observed=OBSERVED, currency="SAR", **extra):
    proof = close_proof(account_id=advertiser, business_date=day,
        timezone="Asia/Riyadh", currency=currency, spend=amount,
        provider_row_count=1, complete_response=True, explicit_spend_present=True,
        identity_proven=True, source_mode="tiktok_marketing_reporting_v2", observed_at=observed)
    return {"_id": identity, "user_id": OWNER, "provider": "tiktok_ads",
        "ad_account_id": advertiser, "date": day, "spend_native": amount,
        "currency_native": currency, "source_mode": "tiktok_marketing_reporting_v2",
        "observed_at": observed, "account_timezone": "Asia/Riyadh",
        "source_close_proof": proof, **extra}


def data_for(bindings=None, accounts=None, facts=None, **extra):
    return {"mz2_ad_account_bindings_v2": [binding()] if bindings is None else bindings,
        "mezan_integration_accounts_v2": [account()] if accounts is None else accounts,
        "mezan_tiktok_performance_daily_v2": [fact()] if facts is None else facts,
        "mz2_ad_automation_policies_v2": [], "mz2_ad_fx_snapshots_v2": [],
        "mezan_ad_account_cost_settings_v2": [], **extra}


def project(data, *, start=START, now=NOW, baselines=None):
    original = deepcopy(data)
    out = {"issues": [], "ad_snapshots": [], "ad_balance_sar_basis": {}}
    _advertising(data, out, start, now, baselines=baselines)
    assert data == original
    return out


def state():
    return {"_id": OWNER, "owner_id": OWNER, "status": "active", "revision": 1,
        "started_at": START.isoformat(), "openings": {}, "movements": [],
        "requests": {}, "audit": []}


def rehash(proof):
    proof["fingerprint"] = sha256(json.dumps(
        {key: value for key, value in proof.items() if key != "fingerprint"},
        sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


@pytest.mark.parametrize("change", ["bool_version", "zero_rows", "multiple_rows", "source_mode",
                                    "self_consistent_source", "extra_field", "non_dict"])
def test_invalid_canonical_proof_cannot_create_a_tiktok_obligation(change):
    row = fact()
    proof = row["source_close_proof"]
    if change == "non_dict":
        row["source_close_proof"] = ["invalid"]
    else:
        if change == "bool_version":
            proof["version"] = True
        elif change == "zero_rows":
            proof["provider_row_count"] = 0
        elif change == "multiple_rows":
            proof["provider_row_count"] = 2
        elif change == "source_mode":
            proof["source_mode"] = "unbound_source"
        elif change == "self_consistent_source":
            row["source_mode"] = proof["source_mode"] = "daily_api"
        else:
            proof["unbound_field"] = True
        rehash(proof)
    out = project(data_for(facts=[row]))
    assert out["ad_snapshots"] == []
    assert {item["code"] for item in out["issues"]} == {"ad_daily_close_evidence_incomplete"}
    result = reconcile(state(), out, NOW.isoformat())
    assert result["engine"]["obligations"] == {}


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("reconnect", [False, True])
def test_competing_live_binding_cannot_duplicate_the_same_advertiser_obligation(reverse, reconnect):
    bindings = [binding(), binding("b2", "a1", "i2" if reconnect else "i1"),
                binding("b3", "a2", "i3")]
    accounts = [account(), account("a2", "i3")]
    if reconnect:
        accounts.append(account("a1", "i2"))
    if reverse:
        bindings.reverse()
    out = project(data_for(bindings, accounts, [fact(), fact("a2", "f2", "50")]))
    assert [(item["account_id"], item["amount"]) for item in out["ad_snapshots"]] == [("b3", "50")]
    assert {item["source_id"] for item in out["issues"]
            if item["code"] == "tiktok_ad_binding_authority_conflict"} == {"b1", "b2"}
    result = reconcile(state(), out, NOW.isoformat())
    assert set(result["engine"]["obligations"]) == {"advertising:b3:" + DAY}
    assert result["engine"]["obligations"]["advertising:b3:" + DAY]["confirmed"] == "50.00"


@pytest.mark.parametrize("field", ["integration_account_id", "_id"])
def test_binding_identity_collision_cannot_alias_distinct_advertisers(field):
    first, second = binding(), binding("b2", "a2", "i2")
    second[field] = first[field]
    accounts = [account(), account("a2", second["integration_account_id"])]
    out = project(data_for([first, second], accounts, [fact(), fact("a2", "f2", "50")]))
    assert out["ad_snapshots"] == []
    assert all(item["code"] == "tiktok_ad_binding_authority_conflict" for item in out["issues"])


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("alias", [False, True])
def test_competing_daily_facts_do_not_choose_the_first_closed_amount(reverse, alias):
    rows = [fact(), fact(identity="f2", amount="120", date="20261124" if alias else DAY),
            fact("a2", "f3", "50")]
    if reverse:
        rows.reverse()
    out = project(data_for([binding(), binding("b2", "a2", "i2")],
                          [account(), account("a2", "i2")], rows))
    assert [(item["account_id"], item["amount"]) for item in out["ad_snapshots"]] == [("b2", "50")]
    assert {item["source_id"] for item in out["issues"]
            if item["code"] == "tiktok_ad_daily_source_ambiguous"} == {"f1", "f2"}


def test_prestart_duplicate_facts_do_not_degrade_current_period_completeness():
    rows = [fact(day="2026-11-20", observed="2026-11-21T04:00:00+00:00", identity="old1"),
            fact(day="2026-11-20", observed="2026-11-21T05:00:00+00:00", identity="old2", date="20261120"),
            fact()]
    out = project(data_for(facts=rows))
    assert out["issues"] == []
    assert [(item["date"], item["closed"]) for item in out["ad_snapshots"]] == [(DAY, True)]


def test_old_only_competing_bindings_emit_no_new_period_issue_or_snapshot():
    old = fact(day="2026-11-20", observed="2026-11-21T04:00:00+00:00")
    out = project(data_for([binding(), binding("b2")], facts=[old]))
    assert out["ad_snapshots"] == []
    assert out["issues"] == []


@pytest.mark.parametrize("change", ["bindings", "facts", "proof"])
def test_quarantine_preserves_prior_closed_obligations_and_input_state(change):
    before = reconcile(state(), project(data_for()), NOW.isoformat())
    original = deepcopy(before)
    if change == "bindings":
        data = data_for([binding(), binding("b2")])
    elif change == "facts":
        data = data_for(facts=[fact(), fact(identity="f2", amount="120")])
    else:
        row = fact(amount="120")
        row["source_close_proof"]["version"] = True
        rehash(row["source_close_proof"])
        data = data_for(facts=[row])
    after = reconcile(before, project(data), NOW.isoformat())
    for name in ("obligations", "ad_days", "facts"):
        assert after["engine"][name] == original["engine"][name]
    assert before == original


def test_inactive_and_other_platform_bindings_do_not_quarantine_tiktok():
    bindings = [binding(), binding("inactive", status="inactive"),
                binding("meta", platform="meta")]
    accounts = [account(), account(provider="meta_ads")]
    out = project(data_for(bindings, accounts,
        mezan_meta_performance_daily_v2=[fact(provider="meta_ads")]))
    assert {item["account_id"] for item in out["ad_snapshots"]} == {"b1", "meta"}
    assert all(item["closed"] is True for item in out["ad_snapshots"])
    assert out["issues"] == []


def test_confirmed_zero_and_unproved_zero_remain_distinct():
    proved = project(data_for(facts=[fact(amount="0")]))["ad_snapshots"][0]
    assert proved["amount"] == "0" and proved["complete"] and proved["closed"]
    row = fact(amount="0")
    row["source_close_proof"]["zero_confirmed"] = False
    rehash(row["source_close_proof"])
    missing = project(data_for(facts=[row]))
    assert missing["ad_snapshots"] == []
    assert {item["code"] for item in missing["issues"]} == {"ad_daily_close_evidence_incomplete"}


def test_valid_native_observation_still_requires_ledger_close_time():
    now = datetime(2026, 11, 25, 0, 30, tzinfo=timezone.utc)
    observed = "2026-11-24T21:30:00+00:00"
    out = project(data_for(facts=[fact(observed=observed)]), now=now)
    # Riyadh day ends at21:00UTC; observation is after day end, but ledger
    # confirmation requires the existing two-hour close boundary as well.
    earlier = project(data_for(facts=[fact(observed=observed)]),
                      now=datetime(2026, 11, 24, 22, 0, tzinfo=timezone.utc))
    assert out["ad_snapshots"][0]["closed"] is True
    assert earlier["ad_snapshots"][0]["complete"] is True
    assert earlier["ad_snapshots"][0]["closed"] is False


def test_valid_intraday_observation_remains_expected_without_confirming_spend():
    now = datetime(2026, 11, 24, 14, tzinfo=timezone.utc)
    out = project(data_for(facts=[fact(observed="2026-11-24T13:00:00+00:00")]), now=now)
    assert out["issues"] == []
    assert out["ad_snapshots"][0]["complete"] is True
    assert out["ad_snapshots"][0]["closed"] is False
    result = reconcile(state(), out, now.isoformat())
    obligation = result["engine"]["obligations"]["advertising:b1:" + DAY]
    assert obligation["confirmed"] == "0.00" and obligation["expected"] == "100.00"


def test_canonical_proof_accepts_only_its_exact_producer_float_storage():
    native = "0.1234567890123456789"
    row = fact(amount=native, spend_native=float(native))
    out = project(data_for(facts=[row]))
    assert out["issues"] == [] and out["ad_snapshots"][0]["closed"] is True
    result = reconcile(state(), out, NOW.isoformat())
    obligation = result["engine"]["obligations"]["advertising:b1:" + DAY]
    assert obligation["confirmed"] == "0.12" and obligation["expected"] == "0.00"
    row["spend_native"] += 0.000001
    assert project(data_for(facts=[row]))["ad_snapshots"] == []


def test_valid_usd_native_close_keeps_separate_confirmed_fx_evidence():
    fx = {"id": "synthetic-fx", "user_id": OWNER, "currency": "USD", "business_date": DAY,
          "status": "active", "fx_rate_to_sar": "3.75", "fx_source": "synthetic_owner_review",
          "fx_at": OBSERVED, "confirmed_by": OWNER, "confirmed_at": OBSERVED,
          "evidence": "synthetic_fx_evidence"}
    data = data_for(accounts=[account(currency="USD")], facts=[fact(amount="12.34", currency="USD")],
                    mz2_ad_fx_snapshots_v2=[fx])
    out = project(data)
    assert out["issues"] == []
    snapshot = out["ad_snapshots"][0]
    assert snapshot["amount"] == "12.34" and snapshot["sar_amount"] == "46.28"
    assert snapshot["currency"] == "USD" and snapshot["closed"] is True
    assert snapshot["fx_snapshot_id"] == "synthetic-fx"
    data["mz2_ad_fx_snapshots_v2"] = []
    missing = project(data)
    assert "sar_amount" not in missing["ad_snapshots"][0]
    assert {item["code"] for item in missing["issues"]} == {"ad_fx_snapshot_incomplete"}


def test_partial_first_day_still_requires_an_exact_verified_baseline():
    start = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)
    baseline = {"ad_days": [{"account_id": "b1", "date": DAY, "verified": True,
        "currency": "SAR", "observed_at": start.isoformat(), "amount": "20"}]}
    result = project(data_for(), start=start, baselines=baseline)
    assert result["issues"] == []
    snapshot = result["ad_snapshots"][0]
    assert snapshot["amount"] == "80" and snapshot["baseline_amount"] == "20"
    assert snapshot["source_cumulative_amount"] == "100" and snapshot["closed"] is True
    missing = project(data_for(), start=start)
    assert missing["ad_snapshots"] == []
    assert {item["code"] for item in missing["issues"]} == {"ad_start_day_partial_baseline_required"}


def test_tiktok_valid_closed_restatement_still_requires_explicit_correction():
    before = reconcile(state(), project(data_for()), NOW.isoformat())
    restatement = project(data_for(facts=[fact(amount="120", observed=NOW.isoformat())]))
    held = reconcile(before, restatement, NOW.isoformat())
    assert held["engine"]["obligations"] == before["engine"]["obligations"]
    assert any(item["code"] == "advertising_closed_day_correction_required"
               for item in held["engine"]["issues"])
    # Exercise the existing reducer correction contract without recording an
    # approval or financial movement; the authority API remains unchanged.
    reviewed = deepcopy(restatement)
    reviewed["ad_snapshots"][0].update(correction_approved=True, correction_id="synthetic-owner-approval")
    after = reconcile(before, reviewed, NOW.isoformat())
    key = "advertising:b1:" + DAY
    assert after["engine"]["obligations"][key]["confirmed"] == "120.00"
    assert "ad_correction:synthetic-owner-approval" in after["engine"]["facts"]
    assert after["movements"] == before["movements"]


class ReadOnlyDB:
    def __init__(self, data):
        self.data = data
        self.reads = []

    def __getitem__(self, name):
        db = self
        class Collection:
            def find(self, query, projection=None):
                assert query == {"user_id": OWNER} and projection is None
                db.reads.append(name)
                class Cursor:
                    async def to_list(self, count):
                        assert count == 20001
                        return deepcopy(db.data.get(name, []))
                return Cursor()
        return Collection()


def test_start_day_baseline_quarantines_competing_binding_authority_read_only():
    at = "2026-11-24T12:00:00+00:00"
    data = data_for([binding(), binding("b2"), binding("b3", "a2", "i3")],
        [account(), account("a2", "i3")],
        [fact(observed=at), fact("a2", "f2", "50", observed=at)])
    db, original = ReadOnlyDB(data), deepcopy(data)
    result = asyncio.run(start_baselines(db, OWNER, at))
    assert [(item["account_id"], item["amount"], item["verified"])
            for item in result["ad_days"]] == [("b3", "50", True)]
    assert {item["source_id"] for item in result["issues"]
            if item["code"] == "tiktok_ad_binding_authority_conflict"} == {"b1", "b2"}
    assert db.data == original
    assert set(db.reads) == {"mz2_ad_account_bindings_v2", "mezan_integration_accounts_v2",
                             "mezan_tiktok_performance_daily_v2"}


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("damage", ["alias", "proof", "multiple_rows", "source_mode", "timezone"])
def test_new_start_day_baseline_cannot_freeze_ambiguous_or_unproved_source(damage, reverse):
    at = "2026-11-24T12:00:00+00:00"
    row = fact(observed=at)
    rows = [row]
    if damage == "alias":
        rows.append(fact(identity="alias", observed=at, date="20261124"))
    elif damage == "timezone":
        row["account_timezone"] = row["source_close_proof"]["timezone"] = "UTC"
        rehash(row["source_close_proof"])
    elif damage == "source_mode":
        row["source_mode"] = row["source_close_proof"]["source_mode"] = "daily_api"
        rehash(row["source_close_proof"])
    else:
        row["source_close_proof"]["provider_row_count"] = 2 if damage == "multiple_rows" else 0
        rehash(row["source_close_proof"])
    if reverse:
        rows.reverse()
    result = asyncio.run(start_baselines(ReadOnlyDB(data_for(facts=rows)), OWNER, at))
    assert result["ad_days"] == []
    assert {item["code"] for item in result["issues"]} == {"ad_start_snapshot_incomplete"}


def test_new_baseline_ignores_duplicate_observations_from_another_day():
    at = "2026-11-24T12:00:00+00:00"
    rows = [fact(identity="old1", day="2026-11-20"),
            fact(identity="old2", day="2026-11-20", date="20261120"), fact(observed=at)]
    result = asyncio.run(start_baselines(ReadOnlyDB(data_for(facts=rows)), OWNER, at))
    assert result["issues"] == []
    assert [(item["date"], item["amount"], item["verified"])
            for item in result["ad_days"]] == [(DAY, "100", True)]


def test_correction_date_filter_includes_monday_week_year_aliases_and_preserves_other_providers():
    from datetime import date
    from operational_ad_corrections import _native_date_filter

    selection = {"account_id": "b1", "date_from": "2025-12-29", "date_to": "2025-12-29"}
    aliases = _native_date_filter("tiktok", selection)["$in"]
    assert set(aliases) == {"2025-12-29", "20251229", "2026-W01-1",
                            "2026W011", "2026-W01", "2026W01"}
    assert all(date.fromisoformat(value).isoformat() == "2025-12-29" for value in aliases)
    for platform in ("snapchat", "meta", "google_ads"):
        assert _native_date_filter(platform, selection) == {"$gte": "2025-12-29", "$lte": "2025-12-29"}

def test_tiktok_explicit_aggregate_zero_is_reporting_only_not_a_financial_close():
    from dashboard_tiktok_coverage import verified_tiktok_reporting_rows
    from integrations_control_center.ad_daily_close_proof import tiktok_evidence
    from integrations_control_center.tiktok_reporting_zero_observation import (
        build_zero_observation, EVIDENCE, PAGE,
    )
    advertiser = "123"
    row = fact(advertiser=advertiser, amount="0", spend_sar=0,
               impressions=0, clicks=0, conversions=0, source_only=True,
               accounting_eligible=False, empty_provider_row=True,
               request_id="native-zero")
    row["source_close_proof"] = close_proof(
        account_id=advertiser, business_date=DAY, timezone="Asia/Riyadh",
        currency="SAR", source_mode=row["source_mode"], observed_at=OBSERVED,
        **tiktok_evidence({"list": [], "page_info": PAGE}, advertiser))
    row["reporting_zero_observation"] = build_zero_observation(
        owner=OWNER, account_id=advertiser, business_date=DAY,
        timezone="Asia/Riyadh", currency="SAR", observed_at=OBSERVED,
        request_id=row["request_id"], evidence=EVIDENCE)
    coverage, selected = verified_tiktok_reporting_rows([advertiser], DAY, DAY, [row])
    assert coverage["coverage_complete"] and selected == [row]
    out = project(data_for(bindings=[binding(advertiser=advertiser)],
                           accounts=[account(advertiser=advertiser)], facts=[row]))
    assert out["ad_snapshots"] == []
    assert {item["code"] for item in out["issues"]} == {"ad_daily_close_evidence_incomplete"}
    assert reconcile(state(), out, NOW.isoformat())["engine"]["obligations"] == {}


def test_reporting_zero_aggregate_cannot_be_used_as_opening_baseline():
    from integrations_control_center.ad_daily_close_proof import tiktok_evidence
    from integrations_control_center.tiktok_reporting_zero_observation import (
        build_zero_observation, EVIDENCE, PAGE,
    )
    from dashboard_tiktok_coverage import (
        _source_proof_matches_row, verified_tiktok_reporting_rows,
    )
    advertiser = "123"
    day = START.astimezone(__import__("zoneinfo").ZoneInfo("Asia/Riyadh")).date().isoformat()
    observed = START.isoformat()
    row = fact(advertiser=advertiser, day=day, observed=observed,
               amount="0", spend_sar=0, impressions=0, clicks=0, conversions=0,
               source_only=True, accounting_eligible=False,
               empty_provider_row=True, request_id="native-opening-zero")
    row["source_close_proof"] = close_proof(
        account_id=advertiser, business_date=day, timezone="Asia/Riyadh",
        currency="SAR", source_mode=row["source_mode"], observed_at=observed,
        **tiktok_evidence({"list": [], "page_info": PAGE}, advertiser))
    row["reporting_zero_observation"] = build_zero_observation(
        owner=OWNER, account_id=advertiser, business_date=day,
        timezone="Asia/Riyadh", currency="SAR", observed_at=observed,
        request_id=row["request_id"], evidence=EVIDENCE)
    coverage, selected = verified_tiktok_reporting_rows([advertiser], day, day, [row])
    assert coverage["coverage_complete"] and selected == [row]
    assert not _source_proof_matches_row(row, advertiser, day)
    data = data_for(bindings=[binding(advertiser=advertiser)],
                    accounts=[account(advertiser=advertiser)], facts=[row])
    result = asyncio.run(start_baselines(ReadOnlyDB(data), OWNER, START))
    assert result["ad_days"] == []
    assert "ad_start_snapshot_incomplete" in {item["code"] for item in result["issues"]}
