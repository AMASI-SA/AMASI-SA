"""A saved TikTok observation is usable only with its own canonical proof."""
from copy import deepcopy
from datetime import date
from decimal import Decimal
import hashlib
import json
from math import nextafter

import pytest

from dashboard_tiktok_coverage import (
    costed_tiktok_reporting_rows,
    verified_tiktok_reporting_rows,
)
from integrations_control_center.ad_daily_close_proof import close_proof


DAY = "2026-11-29"
ACCOUNT = "synthetic-tiktok-account"


def reporting_fact(**overrides):
    row = {
        "ad_account_id": ACCOUNT, "date": DAY,
        "currency_native": "USD", "spend_native": 10.5, "spend_sar": 39.375,
        "account_timezone": "Asia/Riyadh",
        "observed_at": DAY + "T12:00:00+03:00",
        "source_mode": "tiktok_marketing_reporting_v2",
        **overrides,
    }
    row["source_close_proof"] = close_proof(
        account_id=row["ad_account_id"], business_date=row["date"],
        timezone=row["account_timezone"], currency=row["currency_native"],
        spend=row["spend_native"], provider_row_count=1,
        complete_response=True, explicit_spend_present=True, identity_proven=True,
        source_mode=row["source_mode"], observed_at=row["observed_at"],
    )
    return row


def refingerprint(proof):
    value = {key: item for key, item in proof.items() if key != "fingerprint"}
    proof["fingerprint"] = hashlib.sha256(json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    ).encode()).hexdigest()


def assert_unknown(row):
    before = deepcopy(row)
    coverage, rows = verified_tiktok_reporting_rows([ACCOUNT], DAY, DAY, [row])
    assert coverage["coverage_complete"] is False
    assert coverage["covered_account_days"] == 0
    assert coverage["missing_account_days"] == 1
    assert rows == []
    assert row == before


@pytest.mark.parametrize("rehash", [False, True])
@pytest.mark.parametrize("field,value", [
    ("version", 2), ("version", True),
    ("account_id", "different-account"), ("business_date", "2026-11-28"),
    ("spend_native", "99"), ("spend_native", "NaN"),
    ("currency", "SAR"), ("timezone", "UTC"),
    ("observed_at", DAY + "T13:00:00+03:00"),
    ("source_mode", "unrelated-source"), ("reason", "unexpected"),
    ("provider_row_count", 0), ("provider_row_count", 2), ("provider_row_count", True),
    ("provider_row_count", 1.5), ("provider_row_count", "1"),
    ("complete", 1), ("complete_response", 1),
    ("explicit_spend_present", 1), ("zero_confirmed", True),
])
def test_changed_or_rehashed_proof_cannot_certify_a_different_saved_observation(field, value, rehash):
    row = reporting_fact()
    row["source_close_proof"][field] = value
    if rehash:
        refingerprint(row["source_close_proof"])
    assert_unknown(row)


@pytest.mark.parametrize("field,value", [
    ("spend_native", 99), ("currency_native", "SAR"),
    ("account_timezone", "UTC"), ("observed_at", DAY + "T13:00:00+03:00"),
    ("source_mode", "unrelated-source"),
])
def test_changed_saved_row_cannot_borrow_old_native_source_proof(field, value):
    row = reporting_fact()
    row[field] = value
    assert_unknown(row)


@pytest.mark.parametrize("mode", ["daily_api", "tiktok_marketing_reporting_v1"])
def test_self_consistent_proof_cannot_certify_an_unapproved_tiktok_source_mode(mode):
    assert_unknown(reporting_fact(source_mode=mode))


@pytest.mark.parametrize("field", [
    "fingerprint", "version", "spend_native", "currency", "timezone", "observed_at",
])
def test_missing_canonical_proof_member_is_unknown(field):
    row = reporting_fact()
    del row["source_close_proof"][field]
    assert_unknown(row)


@pytest.mark.parametrize("stamp", [None, "not-a-date", DAY, DAY + "T12:00:00"])
def test_observation_timestamp_must_be_timezone_aware_even_if_proof_matches(stamp):
    assert_unknown(reporting_fact(observed_at=stamp))


@pytest.mark.parametrize("timezone_name", ["", "Mars/Olympus", None])
def test_matching_but_invalid_account_timezone_is_unknown(timezone_name):
    assert_unknown(reporting_fact(account_timezone=timezone_name))


def test_invalid_fingerprint_is_unknown():
    row = reporting_fact()
    row["source_close_proof"]["fingerprint"] = "0" * 64
    assert_unknown(row)


@pytest.mark.parametrize("amount", [0.0, 10.5, "10.500"])
def test_exact_current_day_native_observation_does_not_require_ledger_day_close(amount):
    row = reporting_fact(spend_native=amount, spend_sar=float(amount) * 3.75)
    before = deepcopy(row)
    coverage, rows = verified_tiktok_reporting_rows([ACCOUNT], DAY, DAY, [row])
    assert coverage["coverage_complete"] is True
    assert rows == [row]
    assert row == before
    assert row["source_close_proof"]["zero_confirmed"] is (float(amount) == 0)


async def fetched_reporting_fact(provider_spend):
    """Exercise the real API parser and the sync's separate storage/proof inputs."""
    from integrations_control_center.tiktok_native_reporting import (
        TIKTOK_REPORTING_SOURCE_MODE, _fetch_day,
    )

    class Response:
        status_code = 200

        def json(self):
            return {"code": 0, "data": {
                "list": [{"dimensions": {"advertiser_id": ACCOUNT},
                          "metrics": {"spend": provider_spend, "impressions": "1",
                                      "clicks": "0", "conversion": "0"}}],
                "page_info": {"page": 1, "total_page": 1, "total_number": 1},
            }}

    class Client:
        async def get(self, _url, **kwargs):
            assert kwargs["params"]["advertiser_id"] == ACCOUNT
            assert kwargs["params"]["start_date"] == kwargs["params"]["end_date"] == DAY
            return Response()

    fetched = await _fetch_day(Client(), "synthetic-token", {"ad_account_id": ACCOUNT},
                               date.fromisoformat(DAY))
    observed_at = DAY + "T12:00:00+00:00"
    return {
        "ad_account_id": ACCOUNT, "date": DAY, "currency_native": "USD",
        "spend_native": fetched["spend_native"],
        "spend_sar": round(fetched["spend_native"] * 3.75, 2),
        "account_timezone": "Asia/Riyadh", "observed_at": observed_at,
        "source_mode": TIKTOK_REPORTING_SOURCE_MODE,
        "source_close_proof": close_proof(
            account_id=ACCOUNT, business_date=DAY, timezone="Asia/Riyadh", currency="USD",
            source_mode=TIKTOK_REPORTING_SOURCE_MODE, observed_at=observed_at,
            **fetched["close_evidence"],
        ),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_spend", ["0.10000000000000001", "100.223069", "10.500", "0"])
async def test_real_api_native_float_roundtrip_keeps_original_decimal_proof(provider_spend):
    row = await fetched_reporting_fact(provider_spend)
    before = deepcopy(row)
    assert type(row["spend_native"]) is float
    assert row["spend_native"] == float(provider_spend)
    assert Decimal(row["source_close_proof"]["spend_native"]) == Decimal(provider_spend)
    coverage, rows = verified_tiktok_reporting_rows([ACCOUNT], DAY, DAY, [row])
    assert coverage["coverage_complete"] is True
    assert rows == [row] and row == before
    assert row["source_close_proof"]["zero_confirmed"] is (Decimal(provider_spend) == 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("direction", [0.0, float("inf")])
async def test_one_float_step_from_the_exact_api_storage_projection_is_rejected(direction):
    row = await fetched_reporting_fact("0.10000000000000001")
    row["spend_native"] = nextafter(row["spend_native"], direction)
    assert_unknown(row)


@pytest.mark.parametrize("saved,original", [
    ("0.1", "0.10000000000000001"),
    (Decimal("0.1"), "0.10000000000000001"),
    (1, "1.00000000000000001"),
])
def test_precise_saved_native_value_requires_decimal_equality_without_float_projection(saved, original):
    row = reporting_fact(spend_native=original)
    row["spend_native"] = saved
    assert_unknown(row)


@pytest.mark.parametrize("saved", ["0.10000000000000001", Decimal("0.10000000000000001")])
def test_exact_precise_saved_native_value_retains_canonical_proof(saved):
    row = reporting_fact(spend_native=saved)
    coverage, rows = verified_tiktok_reporting_rows([ACCOUNT], DAY, DAY, [row])
    assert coverage["coverage_complete"] is True and rows == [row]


@pytest.mark.asyncio
async def test_positive_api_spend_underflow_is_not_a_proven_zero():
    row = await fetched_reporting_fact("1e-400")
    assert row["spend_native"] == 0.0
    assert row["source_close_proof"]["complete"] is True
    assert row["source_close_proof"]["zero_confirmed"] is False
    assert_unknown(row)
    row["source_close_proof"]["zero_confirmed"] = True
    refingerprint(row["source_close_proof"])
    assert_unknown(row)


@pytest.mark.parametrize("saved", [float("inf"), 1.0])
def test_overflowing_proof_decimal_cannot_certify_nonfinite_or_different_saved_float(saved):
    row = reporting_fact(spend_native="1e400")
    row["spend_native"] = saved
    assert_unknown(row)


@pytest.mark.asyncio
async def test_api_parser_already_rejects_native_float_overflow():
    from integrations_control_center.tiktok_native_reporting import TikTokReportingError

    with pytest.raises(TikTokReportingError, match="invalid or non-finite"):
        await fetched_reporting_fact("1e400")


def test_account_fx_conversion_preserves_and_revalidates_original_native_proof():
    from dashboard_v2_ad_costs import apply_cost_settings_to_fact_rows

    row = reporting_fact()
    before = deepcopy(row)
    raw, verified = verified_tiktok_reporting_rows([ACCOUNT], DAY, DAY, [row])
    settings = [{
        "provider": "tiktok_ads", "external_account_id": ACCOUNT,
        "native_currency": "USD", "exchange_rate_to_sar": 4.0,
        "bank_commission_pct": 0, "apply_bank_commission": False,
    }]
    costed = apply_cost_settings_to_fact_rows({"tiktok": verified}, [], settings)
    costed_row = costed["platform_rows"]["tiktok"][0]
    assert costed_row["spend_native"] == 10.5
    assert costed_row["effective_spend_sar"] == 42.0
    assert costed_row["source_close_proof"] == before["source_close_proof"]
    complete, rows = costed_tiktok_reporting_rows([ACCOUNT], DAY, DAY, raw, [costed_row])
    assert complete["coverage_complete"] is True
    assert rows == [costed_row]
    changed = deepcopy(costed_row)
    changed["spend_native"] = 42.0
    incomplete, rows = costed_tiktok_reporting_rows([ACCOUNT], DAY, DAY, raw, [changed])
    assert incomplete["coverage_complete"] is False
    assert rows == []
    assert row == before


@pytest.mark.asyncio
async def test_historical_repair_refetches_inconsistent_proof_instead_of_skipping_it():
    from integrations_control_center.tiktok_native_reporting import (
        TIKTOK_REPORTING_COLLECTION, _legacy_evidence_repair_start,
    )
    from tests.test_tiktok_multi_advertiser import DB

    first, second = "2026-11-25", "2026-11-26"
    rows = [reporting_fact(date=day, observed_at=day + "T12:00:00+03:00")
            for day in (first, second)]
    for row in rows:
        row.update(user_id="synthetic-owner", provider="tiktok_ads")
    db = DB()
    db.data[TIKTOK_REPORTING_COLLECTION] = deepcopy(rows)
    assert await _legacy_evidence_repair_start(
        db, "synthetic-owner", ACCOUNT, date(2026, 11, 27), date(2026, 11, 29),
    ) is None
    db.data[TIKTOK_REPORTING_COLLECTION][0]["source_close_proof"]["spend_native"] = "99"
    refingerprint(db.data[TIKTOK_REPORTING_COLLECTION][0]["source_close_proof"])
    assert await _legacy_evidence_repair_start(
        db, "synthetic-owner", ACCOUNT, date(2026, 11, 27), date(2026, 11, 29),
    ) == date(2026, 11, 25)
    # The repair selector only identifies work; it does not create financial
    # entries or mutate the stored facts while reading them.
    assert db.writes == []


def aggregate_zero_fact():
    from integrations_control_center.tiktok_reporting_zero_observation import (
        build_zero_observation, EVIDENCE, PAGE,
    )
    from integrations_control_center.ad_daily_close_proof import tiktok_evidence
    row = reporting_fact(spend_native=0.0, spend_sar=0.0,
                         ad_account_id="123", user_id="owner", provider="tiktok_ads",
                         source_only=True, accounting_eligible=False,
                         empty_provider_row=True, impressions=0, clicks=0, conversions=0,
                         request_id="native-request")
    row["source_close_proof"] = close_proof(
        account_id="123", business_date=DAY, timezone=row["account_timezone"],
        currency=row["currency_native"], source_mode=row["source_mode"],
        observed_at=row["observed_at"],
        **tiktok_evidence({"list": [], "page_info": PAGE}, "123"),
    )
    row["reporting_zero_observation"] = build_zero_observation(
        owner="owner", account_id="123", business_date=DAY,
        timezone=row["account_timezone"], currency=row["currency_native"],
        observed_at=row["observed_at"], request_id=row["request_id"], evidence=EVIDENCE,
    )
    return row


def test_aggregate_observation_completes_reporting_only_and_survives_cost_projection():
    from dashboard_v2_ad_costs import apply_cost_settings_to_fact_rows
    row = aggregate_zero_fact()
    raw, selected = verified_tiktok_reporting_rows(["123"], DAY, DAY, [row])
    assert raw["coverage_complete"] and selected == [row]
    settings = [{"provider": "tiktok_ads", "external_account_id": "123",
                 "native_currency": "USD", "exchange_rate_to_sar": 4.0,
                 "bank_commission_pct": 2.3, "apply_bank_commission": True}]
    costed = apply_cost_settings_to_fact_rows({"tiktok": selected}, [], settings)
    covered, rows = costed_tiktok_reporting_rows(
        ["123"], DAY, DAY, raw, costed["platform_rows"]["tiktok"])
    assert covered["coverage_complete"] and rows[0]["effective_spend_sar"] == 0
    assert row["source_close_proof"]["complete"] is False
    assert row["reporting_zero_observation"]["accounting_eligible"] is False


@pytest.mark.parametrize("field,value", [
    ("spend_native", 1), ("spend_sar", 1), ("effective_spend_sar", 1),
    ("impressions", 1), ("clicks", 1), ("conversions", 1),
    ("accounting_eligible", True), ("source_only", False), ("empty_provider_row", False),
    ("observed_at", DAY + "T14:00:00+03:00"), ("user_id", "another-owner"),
    ("request_id", "other-request"), ("currency_native", "SAR"),
    ("account_timezone", "UTC"), ("source_mode", "legacy"),
    ("reporting_zero_observation", None),
])
def test_aggregate_zero_cannot_certify_changed_or_legacy_row(field, value):
    row = aggregate_zero_fact()
    row[field] = value
    coverage, selected = verified_tiktok_reporting_rows(["123"], DAY, DAY, [row])
    assert coverage["coverage_complete"] is False and selected == []


@pytest.mark.parametrize("key,value", [
    ("account_id", "999"), ("business_date", "2026-11-28"),
    ("owner_id", "other"), ("day_close_proven", True),
    ("accounting_eligible", True), ("reporting_only", False), ("version", True),
])
def test_rehashed_aggregate_proof_cannot_change_identity_or_financial_authority(key, value):
    row = aggregate_zero_fact()
    proof = row["reporting_zero_observation"]
    proof[key] = value
    refingerprint(proof)
    coverage, selected = verified_tiktok_reporting_rows(["123"], DAY, DAY, [row])
    assert coverage["coverage_complete"] is False and selected == []


def test_aggregate_zero_never_overwrites_prior_nonzero_or_stronger_or_newer_observation():
    from integrations_control_center.tiktok_reporting_zero_observation import protect_prior_observation
    row = aggregate_zero_fact()
    assert protect_prior_observation(None, row["observed_at"])
    assert protect_prior_observation(row, row["observed_at"])
    for changed in (dict(row, spend_native=1), dict(row, clicks=1),
                    dict(row, source_close_proof={"complete": True}),
                    dict(row, observed_at=DAY + "T13:00:00+03:00")):
        assert not protect_prior_observation(changed, row["observed_at"])
