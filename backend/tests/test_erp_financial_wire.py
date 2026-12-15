"""Pure, purpose-separated financial request/response contracts."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json

import pytest

from erp_order_source import financial_wire as wire
from erp_order_source.config import SourceConfig
from erp_order_source.financial_projection import describe_manual_receipt
from test_erp_financial_projection import decision


NOW = datetime(2026, 12, 15, 21, 1, tzinfo=timezone.utc)
CONFIG = SourceConfig("synthetic-financial-owner-2457", "financial-public-fixture-v1", b"F" * 32)


def request(*, nonce=1, selection=None, kind="collection"):
    return wire.make_request(**CONFIG.expected_scope(), kind=kind,
                             selection=selection or {"mode": "by_id", "event_ids": [decision()["_id"]]},
                             request_id=f"{nonce:064x}", requested_at=NOW.isoformat())



def synthetic_protocol_event():
    # Protocol-shape fixture only: the actual manual producer deliberately
    # emits transfer_identity_unproven and cannot authorize this event.
    fact = describe_manual_receipt(decision(), owner_id=CONFIG.owner_id)["document"]
    fact.pop("party_role")
    return {"status": "ready", "event": fact}

def seal(value=None):
    req = request()
    page = value or {"results": [synthetic_protocol_event()],
                     "coverage": {"mode": "by_id", "reason": "selected_ids", "next_cursor": None,
                                  "replay_required": True, "discovery_complete": False}}
    return req, wire.seal_response(req, page, key_id=CONFIG.key_id, secret=CONFIG.secret,
                                   observed_at=NOW.isoformat(), exported_at=NOW.isoformat())


def test_request_and_response_round_trip_retain_original_scope_identity_and_decimal_strings():
    req, raw = seal()
    body = wire.canonical(req, wire.MAX_REQUEST_BYTES)
    headers = wire.make_request_headers(body, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    assert wire.verify_request(body, headers, key_id=CONFIG.key_id, secret=CONFIG.secret,
                               expected_scope=CONFIG.expected_scope(), now=NOW) == req
    accepted = wire.verify_response(raw, expected_request=req, key_id=CONFIG.key_id,
                                    secret=CONFIG.secret, now=NOW)
    assert accepted["results"][0]["event"]["amount"] == "115.00"
    assert accepted["coverage"]["discovery_complete"] is False
    assert accepted["coverage"]["replay_required"] is True


@pytest.mark.parametrize("changes", [
    {"company": "another-company"}, {"mezan_owner_id": "another-owner"},
    {"salla_store_id": "1"}, {"tenant_id": "another-tenant"},
    {"request_id": "f" * 64}, {"purpose": "erp_original_order_read"},
])
def test_authenticated_response_cannot_select_another_scope_request_or_purpose(changes):
    req, raw = seal()
    other = {**req, **changes}
    with pytest.raises(wire.FinancialProtocolError):
        wire.verify_response(raw, expected_request=other, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)


@pytest.mark.parametrize("selection", [
    {"mode": "by_id", "event_ids": []},
    {"mode": "by_id", "event_ids": ["f" * 64] * 2},
    {"mode": "by_id", "event_ids": [f"{i:064x}" for i in range(51)]},
    {"mode": "by_id", "event_ids": ["invalid"]},
    {"mode": "by_id", "event_ids": ["f" * 64], "offset": 0},
    {"mode": "window_replay", "window": {"from": "2026-12-15", "to": "2026-12-16"},
     "limit": 50, "cursor": None},
])
def test_bounded_closed_request_contract_rejects_duplicates_overflow_offsets_and_ambiguous_dates(selection):
    with pytest.raises(wire.FinancialProtocolError):
        request(selection=selection)


@pytest.mark.parametrize("mutate", [
    lambda row: row["event"].update(amount=115.0),
    lambda row: row["event"].update(customer_name="private"),
    lambda row: row["event"].update(options=["private"]),
    lambda row: row["event"].update(exchange_rate_to_sar="2"),
    lambda row: row["event"]["destination"].update(url="https://private.invalid"),
    lambda row: row["event"].update(executed_at=NOW.isoformat()),
])
def test_financial_response_is_strict_and_cannot_silently_change_monetary_or_privacy_contract(mutate):
    row = synthetic_protocol_event()
    mutate(row)
    with pytest.raises(wire.FinancialProtocolError):
        seal({"results": [row], "coverage": {"mode": "by_id", "reason": "selected_ids",
              "next_cursor": None, "replay_required": True, "discovery_complete": False}})


def test_tampering_stale_observations_duplicate_keys_and_float_json_are_rejected():
    req, raw = seal()
    value = json.loads(raw)
    value["results"][0]["event"]["amount"] = "116.00"
    with pytest.raises(wire.FinancialProtocolError):
        wire.verify_response(wire.canonical(value), expected_request=req,
                             key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    with pytest.raises(wire.FinancialProtocolError):
        wire.verify_response(raw, expected_request=req, key_id=CONFIG.key_id,
                             secret=CONFIG.secret, now=NOW + timedelta(minutes=6))
    for raw_invalid in (b'{"a":1,"a":2}', b'{"a":1.0}', b'{"a":NaN}'):
        with pytest.raises(wire.FinancialProtocolError):
            wire.decode(raw_invalid)


def test_existing_original_and_period_purpose_signatures_are_not_financial_authority():
    from erp_order_source.vendor import order_source_request_auth as original_auth
    from erp_order_source.vendor.order_source_wire import make_source_request
    old = make_source_request(**CONFIG.expected_scope(), order_id="60001",
                              request_id="1" * 64, requested_at=NOW.isoformat())
    body = wire.canonical(old)
    headers = original_auth.make_request_headers(body, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    with pytest.raises(wire.FinancialProtocolError):
        wire.verify_request(body, headers, key_id=CONFIG.key_id, secret=CONFIG.secret,
                             expected_scope=CONFIG.expected_scope(), now=NOW)


def test_window_cursor_is_bound_to_scope_kind_window_and_key_and_expires():
    selection = {"mode": "window_replay", "window": {
        "from": "2026-12-15T00:00:00.000000+00:00", "to": "2026-12-15T21:00:00.000000+00:00"},
        "limit": 50, "cursor": None}
    req = request(selection=selection)
    after = {"at": "2026-12-15T20:00:00.000000+00:00", "id": decision()["_id"]}
    token = wire.seal_cursor(req, after, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    resumed = request(nonce=2, selection={**selection, "cursor": token})
    assert wire.verify_cursor(token, resumed, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW) == after
    for field, value in (("mezan_owner_id", "another-owner"), ("kind", "refund")):
        with pytest.raises(wire.FinancialProtocolError):
            wire.verify_cursor(token, {**resumed, field: value}, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    changed = deepcopy(resumed)
    changed["selection"]["window"]["from"] = "2026-12-14T00:00:00.000000+00:00"
    with pytest.raises(wire.FinancialProtocolError):
        wire.verify_cursor(token, changed, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    with pytest.raises(wire.FinancialProtocolError):
        wire.verify_cursor(token, resumed, key_id=CONFIG.key_id, secret=CONFIG.secret,
                           now=NOW + timedelta(hours=2))


def test_physical_cursor_can_step_over_a_damaged_original_timestamp_without_blessing_an_event():
    selection = {"mode": "window_replay", "window": {
        "from": "2026-12-15T00:00:00.000000+00:00", "to": "2026-12-15T21:00:00.000000+00:00"},
        "limit": 50, "cursor": None}
    req = request(selection=selection)
    position = {"at": "2026-12-15T20:broken+00:00", "id": decision()["_id"]}
    token = wire.seal_cursor(req, position, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW)
    assert wire.verify_cursor(token, req, key_id=CONFIG.key_id, secret=CONFIG.secret, now=NOW) == position
