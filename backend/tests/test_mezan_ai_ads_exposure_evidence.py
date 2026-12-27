"""Native transport contracts for a diagnostic, non-authorizing cost ceiling."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import asyncio
import json

from fastapi import HTTPException
import httpx
import pytest

from integrations_control_center import google_ads_client as native
import mezan_ai_ads_exposure_evidence as exposure


ACCOUNT = "1234567890"
NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)


def campaign_row(identity="101", budget="201", total="123456789", status="ENABLED"):
    return {
        "customer": {"id": ACCOUNT, "currencyCode": "SAR", "timeZone": "Asia/Riyadh"},
        "campaign": {
            "resourceName": f"customers/{ACCOUNT}/campaigns/{identity}", "id": identity,
            "status": status, "campaignBudget": f"customers/{ACCOUNT}/campaignBudgets/{budget}",
            "startDateTime": "2026-12-01 00:00:00", "endDateTime": "2026-12-31 23:59:59",
        },
        "campaignBudget": {
            "resourceName": f"customers/{ACCOUNT}/campaignBudgets/{budget}",
            "period": "CUSTOM_PERIOD", "totalAmountMicros": total,
            "explicitlyShared": False, "referenceCount": "1",
        },
    }


class NativeWire:
    """Only HTTP is replaced: the original native client and field reader run."""
    def __init__(self):
        self.rows = [campaign_row(), campaign_row("102", "202", "10000000", "REMOVED")]
        self.receipt = {"provider": "google_ads", "account_id": ACCOUNT,
                        "generation": NOW.isoformat(), "observed_at": NOW}
        self.requests = []
        self.metadata_calls = 0
        self.unavailable = set()
        self.next_page = None
        self.total_count = None
        self.after_metadata = {}
        self.initial_metadata = {}
        self.change_generation = False

    def observation(self):
        return deepcopy(self.receipt)

    def respond(self, request):
        assert request.method == "POST"
        body = json.loads(request.content)
        self.requests.append((request.url.path, body))
        assert "mutate" not in request.url.path
        query = body["query"]
        if request.url.path.endswith("/googleAdsFields:search"):
            fields = query.split("WHERE name IN (", 1)[1].rstrip(")").split(",")
            return httpx.Response(200, json={"results": [
                {"name": field.strip().strip("'"), "selectable": field.strip().strip("'") not in self.unavailable}
                for field in fields
            ]})
        assert request.url.path.endswith(f"/customers/{ACCOUNT}/googleAds:search")
        if " FROM customer " in query:
            self.metadata_calls += 1
            customer = {"id": ACCOUNT, "currencyCode": "SAR", "timeZone": "Asia/Riyadh", "manager": False}
            customer.update(self.initial_metadata)
            if self.metadata_calls > 1:
                customer.update(self.after_metadata)
            return httpx.Response(200, json={"results": [{"customer": customer}], "totalResultsCount": "1"})
        # Current and removed campaigns are read without a metrics/date filter.
        assert " FROM campaign WHERE campaign.status IN ('ENABLED','PAUSED','REMOVED') LIMIT 501" in query
        assert "metrics." not in query and "segments." not in query
        if self.change_generation:
            self.receipt["generation"] = "newer-native-cycle"
        result = {"results": deepcopy(self.rows), "totalResultsCount": str(
            len(self.rows) if self.total_count is None else self.total_count)}
        if self.next_page:
            result["nextPageToken"] = self.next_page
        return httpx.Response(200, json=result)


@pytest.fixture
def wire(monkeypatch):
    monkeypatch.setattr(native, "google_ads_api_version", lambda: "v25")
    return NativeWire()


async def read_wire(wire, **kwargs):
    client = native.GoogleAdsClient("fixture-token", {"ad_account_id": ACCOUNT},
        transport=httpx.MockTransport(wire.respond), developer_token="fixture-developer-token")
    try:
        return await exposure.read_google_billable_media_lifetime_upper_bound(
            client, account_id=ACCOUNT, observation=wire.observation, clock=NOW, **kwargs)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_native_total_campaigns_supply_limited_lifetime_ceiling_without_authority(wire):
    result = await read_wire(wire)
    # Independently: (123456789 + 10000000) micros / 1000000.
    assert result["billable_media_lifetime_upper_bound_native"] == "133.456789"
    assert result["conservative_remaining_upper_bound_native"] == "133.456789"
    assert result["conservative_reporting_lag_upper_bound_native"] == "133.456789"
    assert result["scope"] == "billable_media_lifetime_upper_bound"
    assert result["currency_native"] == "SAR" and result["native_returned_campaigns"] == 2
    assert result["bounds_are_independent"] is False
    assert result["bounds_may_be_added_as_accounting_facts"] is False
    assert result["authority_eligible"] is False and result["global_budget_evidence_complete"] is False
    assert result["all_account_completeness_proven"] is False
    assert result["non_atomic"] is True and result["externally_mutable"] is True
    assert result["read_only"] is True and wire.metadata_calls == 2
    assert {item["campaign_status"] for item in result["budget_partition"]} == {"ENABLED", "REMOVED"}
    assert len(wire.requests) == 4
    assert "actual_spend_sar" not in result and "source_observation" in result


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "daily", "missing_period", "missing_total", "zero_total", "bool_total", "float_total",
    "negative_total", "nan_total", "fractional_total", "int64_overflow", "both_budget_amounts",
    "shared", "missing_shared", "two_references", "bool_references", "float_references",
    "missing_references", "foreign_budget", "wrong_budget_link", "foreign_customer", "mixed_currency",
    "mixed_timezone", "wrong_campaign_id", "unknown_status", "malformed_status", "missing_start", "reversed_dates",
    "duplicate_campaign", "duplicate_budget", "next_page", "count_mismatch", "sentinel_501", "empty",
])
async def test_incomplete_or_nonexclusive_native_bounds_fail_closed(wire, case):
    row = wire.rows[0]
    budget = row["campaignBudget"]
    if case == "daily": budget["period"] = "DAILY"
    elif case == "missing_period": budget.pop("period")
    elif case == "missing_total": budget.pop("totalAmountMicros")
    elif case == "zero_total": budget["totalAmountMicros"] = "0"
    elif case == "bool_total": budget["totalAmountMicros"] = True
    elif case == "float_total": budget["totalAmountMicros"] = 123456789.0
    elif case == "negative_total": budget["totalAmountMicros"] = "-1"
    elif case == "nan_total": budget["totalAmountMicros"] = "NaN"
    elif case == "fractional_total": budget["totalAmountMicros"] = "1.5"
    elif case == "int64_overflow": budget["totalAmountMicros"] = str(2**63)
    elif case == "both_budget_amounts": budget["amountMicros"] = "1000"
    elif case == "shared": budget["explicitlyShared"] = True
    elif case == "missing_shared": budget.pop("explicitlyShared")
    elif case == "two_references": budget["referenceCount"] = "2"
    elif case == "bool_references": budget["referenceCount"] = True
    elif case == "float_references": budget["referenceCount"] = 1.0
    elif case == "missing_references": budget.pop("referenceCount")
    elif case == "foreign_budget": budget["resourceName"] = "customers/999/campaignBudgets/201"
    elif case == "wrong_budget_link": row["campaign"]["campaignBudget"] = f"customers/{ACCOUNT}/campaignBudgets/999"
    elif case == "foreign_customer": row["customer"]["id"] = "999"
    elif case == "mixed_currency": wire.rows[1]["customer"]["currencyCode"] = "USD"
    elif case == "mixed_timezone": wire.rows[1]["customer"]["timeZone"] = "UTC"
    elif case == "wrong_campaign_id": row["campaign"]["id"] = "999"
    elif case == "unknown_status": row["campaign"]["status"] = "UNKNOWN"
    elif case == "malformed_status": row["campaign"]["status"] = ["ENABLED"]
    elif case == "missing_start": row["campaign"].pop("startDateTime")
    elif case == "reversed_dates": row["campaign"]["endDateTime"] = "2026-11-01 00:00:00"
    elif case == "duplicate_campaign": wire.rows.append(deepcopy(row))
    elif case == "duplicate_budget": wire.rows[1] = campaign_row("102", "201", "123456789")
    elif case == "next_page": wire.next_page = "unread-provider-page"
    elif case == "count_mismatch": wire.total_count = 3
    elif case == "sentinel_501": wire.rows = [campaign_row(str(1000+i), str(2000+i)) for i in range(501)]
    elif case == "empty": wire.rows = []
    with pytest.raises(HTTPException):
        await read_wire(wire)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", [
    "campaign.status", "campaign.campaign_budget", "campaign_budget.total_amount_micros",
    "campaign_budget.period", "campaign_budget.explicitly_shared", "campaign_budget.reference_count",
    "customer.currency_code", "campaign.start_date_time",
])
async def test_native_compatibility_cannot_drop_a_bound_sensitive_field(wire, field):
    wire.unavailable.add(field)
    with pytest.raises(HTTPException) as captured:
        await read_wire(wire)
    assert captured.value.detail["code"] == "google_ads_read_contract_unavailable"
    assert not any(" FROM campaign " in request[1]["query"] for request in wire.requests)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["currency", "timezone", "account", "generation"])
async def test_source_metadata_and_original_observation_are_rechecked(wire, change):
    if change == "currency": wire.after_metadata = {"currencyCode": "USD"}
    elif change == "timezone": wire.after_metadata = {"timeZone": "UTC"}
    elif change == "account": wire.after_metadata = {"id": "999"}
    else: wire.change_generation = True
    with pytest.raises(HTTPException):
        await read_wire(wire)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing", "naive", "future", "stale", "foreign", "bool_generation"])
async def test_observation_never_comes_from_missing_or_unbound_input(wire, case):
    if case == "missing": wire.receipt = None
    elif case == "naive": wire.receipt["observed_at"] = NOW.replace(tzinfo=None)
    elif case == "future": wire.receipt["observed_at"] = NOW + timedelta(seconds=1)
    elif case == "stale": wire.receipt["observed_at"] = NOW - timedelta(seconds=90)
    elif case == "foreign": wire.receipt["account_id"] = "999"
    else: wire.receipt["generation"] = True
    with pytest.raises(HTTPException):
        await read_wire(wire)
    assert not wire.requests


@pytest.mark.asyncio
@pytest.mark.parametrize("clock", [NOW.replace(tzinfo=None), "2026-12-26", False])
async def test_invalid_clock_denies_before_native_transport(wire, clock):
    client = native.GoogleAdsClient("fixture-token", {"ad_account_id": ACCOUNT},
        transport=httpx.MockTransport(wire.respond), developer_token="fixture-developer-token")
    try:
        with pytest.raises(HTTPException):
            await exposure.read_google_billable_media_lifetime_upper_bound(
                client, account_id=ACCOUNT, observation=wire.observation, clock=clock)
    finally:
        await client.close()
    assert not wire.requests


@pytest.mark.asyncio
async def test_integer_wire_values_remain_exact_and_private_payload_is_not_echoed(wire):
    wire.rows = [campaign_row(total=1000001)]
    wire.rows[0]["campaignBudget"]["referenceCount"] = 1
    wire.rows[0]["campaign"]["private_note"] = "fixture-private-token buyer@example.test"
    result = await read_wire(wire)
    assert result["billable_media_lifetime_upper_bound_native"] == "1.000001"
    assert "fixture-private-token" not in repr(result) and "buyer@example.test" not in repr(result)


@pytest.mark.asyncio
async def test_payload_budget_refuses_before_projecting_large_rows(wire):
    wire.rows[0]["campaign"]["private_note"] = "x" * (2 * 1024 * 1024)
    with pytest.raises(HTTPException) as captured:
        await read_wire(wire)
    assert captured.value.detail["code"] == "ai_ads_exposure_payload_capacity"


@pytest.mark.asyncio
async def test_client_scope_must_match_the_authorized_native_account(wire):
    client = native.GoogleAdsClient("fixture-token", {"ad_account_id": ACCOUNT},
        transport=httpx.MockTransport(wire.respond), developer_token="fixture-developer-token")
    try:
        with pytest.raises(HTTPException):
            await exposure.read_google_billable_media_lifetime_upper_bound(
                client, account_id="999", observation=wire.observation, clock=NOW)
    finally:
        await client.close()
    assert not wire.requests


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [
    {"id": "999"}, {"currencyCode": None}, {"timeZone": "Unknown/Zone"}, {"manager": True},
])
async def test_initial_native_metadata_denies_before_campaign_query(wire, invalid):
    wire.initial_metadata = invalid
    with pytest.raises(HTTPException):
        await read_wire(wire)
    assert not any(" FROM campaign " in request[1]["query"] for request in wire.requests)


@pytest.mark.asyncio
async def test_existing_transport_byte_limit_remains_effective(wire, monkeypatch):
    monkeypatch.setattr(native, "MAX_RESPONSE_BYTES", 8192)
    wire.rows[0]["campaign"]["private_note"] = "x" * 9000
    with pytest.raises(HTTPException) as captured:
        await read_wire(wire)
    assert captured.value.detail["code"] == "google_ads_response_limit"
    assert wire.metadata_calls == 1


@pytest.mark.asyncio
async def test_outer_deadline_cancels_native_read_without_retry(wire, monkeypatch):
    monkeypatch.setattr(exposure, "MAX_SECONDS", 0.02)
    original = wire.respond
    slow_requests = []
    async def slow(request):
        slow_requests.append(request.url.path)
        if " FROM campaign " in json.loads(request.content)["query"]:
            await asyncio.sleep(0.1)
        return original(request)
    wire.respond = slow
    with pytest.raises(HTTPException) as captured:
        await read_wire(wire)
    assert captured.value.detail["code"] == "ai_ads_exposure_read_timeout"
    assert len(slow_requests) == 3 and wire.metadata_calls == 1
