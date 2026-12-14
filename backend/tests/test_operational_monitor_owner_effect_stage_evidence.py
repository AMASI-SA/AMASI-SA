"""Synthetic-only OFFLINE metadata-shape tests, NEVER original-owner stage proof."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json

import pytest

from operational_monitor_owner_effect_stage_evidence import (
    SCHEMA, PROTECTED, MAX_BYTES, evaluate_owner_effect_stage_evidence, main,
)

HEAD = "a" * 40
BASE = "b" * 40


def fixture():
    state = {
        name: {"sha256": sha256(name.encode()).hexdigest(), "row_count": 3}
        for name in PROTECTED
    }
    return {
        "schema": SCHEMA,
        "candidate_sha": HEAD,
        "accounting_base_sha": BASE,
        "environment": "isolated_stage",
        # This is a synthetic test illustration. These self-declared values
        # are NOT genuine owner/stage attestations.
        "synthetic_only": False,
        "production_contacted": False,
        "readonly_capture_attested": True,
        "sanitization_attested": True,
        "owner": {
            "server_bound_owner_authenticated": True,
            "foreign_owner_binding_denied": True,
            "revoked_owner_denied": True,
            "journal_view_permission_checked": True,
            "no_new_http_route_exposed": True,
            "denials_disclosed_original_data": False,
        },
        "flags": {
            "production_monitor_flags_off": True,
            "stage_flags_off_before": True,
            "stage_flags_off_after": True,
            "worker_not_started": True,
            "finance_writer_unchanged": True,
            "posting_or_replay_requested": False,
        },
        "probes": {
            "native_input_vat": {
                "enabled": True, "scope": "one_native_supplier_input_vat",
                "status": "verified", "coverage": "partial", "count": None,
                "source_reads_performed": True,
                "original_source_full_inventory_verified": False,
                "committed_gl_full_inventory_verified": False,
                "one_journal_verified": True,
                "financial_posting_performed": False, "writes_performed": False,
            },
            "legacy_general_expense": {
                "enabled": True, "scope": "one_legacy_general_expense_group",
                "status": "verified_partial", "coverage": "partial", "count": None,
                "source_reads_performed": True,
                "original_source_full_inventory_verified": False,
                "committed_gl_full_inventory_verified": False,
                "sealed_journal_verified": False,
                "one_legacy_group_shape_matched": True,
                "one_bank_cash_mirror_checked": True,
                "one_bank_cash_mirror_matched": True,
                "bank_statement_or_balance_verified": False,
                "financial_posting_performed": False, "writes_performed": False,
                "bank_paid_expense": True,
            },
        },
        "immutable_before": deepcopy(state),
        "immutable_after": deepcopy(state),
    }


def errors(record=None):
    return evaluate_owner_effect_stage_evidence(
        fixture() if record is None else record, expected_sha=HEAD,
        expected_base_sha=BASE,
    )


def test_synthetic_fixture_is_structurally_valid_but_not_owner_proof():
    assert errors() == []


@pytest.mark.parametrize("key,value,reason", [
    ("candidate_sha", "c"*40, "candidate_sha_mismatch"),
    ("accounting_base_sha", "c"*40, "accounting_base_sha_mismatch"),
    ("environment", "production", "not_isolated_stage"),
    ("synthetic_only", True, "invalid_synthetic_only"),
    ("production_contacted", True, "invalid_production_contacted"),
    ("readonly_capture_attested", False, "invalid_readonly_capture_attested"),
    ("sanitization_attested", False, "invalid_sanitization_attested"),
])
def test_shas_environment_and_independent_operator_claims_fail_closed(key,value,reason):
    record = fixture()
    record[key] = value
    assert reason in errors(record)


def test_wrong_expected_identity_rejected():
    assert evaluate_owner_effect_stage_evidence(fixture(),expected_sha="x",expected_base_sha=BASE) == ["invalid_expected_sha"]


@pytest.mark.parametrize("field,bad", [
    ("server_bound_owner_authenticated", False),
    ("foreign_owner_binding_denied", False),
    ("revoked_owner_denied", False),
    ("journal_view_permission_checked", 1),
    ("no_new_http_route_exposed", False),
])
def test_missing_or_inexact_owner_security_fails_closed(field,bad):
    record = fixture()
    record["owner"][field] = bad
    assert "owner_security_unverified" in errors(record)


def test_access_denial_cannot_claim_data_leak():
    record=fixture()
    record["owner"]["denials_disclosed_original_data"]=True
    assert "owner_denial_leak_unexcluded" in errors(record)


@pytest.mark.parametrize("key,value,reason", [
    ("production_monitor_flags_off", False, "unsafe_activation_or_writer_state"),
    ("stage_flags_off_before", False, "unsafe_activation_or_writer_state"),
    ("stage_flags_off_after", False, "unsafe_activation_or_writer_state"),
    ("worker_not_started", False, "unsafe_activation_or_writer_state"),
    ("finance_writer_unchanged", False, "unsafe_activation_or_writer_state"),
    ("posting_or_replay_requested", True, "unsafe_post_or_replay_activity"),
])
def test_monitor_writer_switches_and_replay_state_are_rejected(key,value,reason):
    record = fixture()
    record["flags"][key] = value
    assert reason in errors(record)


@pytest.mark.parametrize("key,value", [
    ("enabled", False), ("status", "needs_review"),
    ("coverage", "complete"), ("count", 0),
    ("source_reads_performed", False),
    ("one_journal_verified", False),
    ("original_source_full_inventory_verified", True),
    ("committed_gl_full_inventory_verified", True),
    ("financial_posting_performed", True),
    ("writes_performed", True),
])
def test_native_vat_requires_one_true_journal_and_never_entire_book(key,value):
    record=fixture()
    record["probes"]["native_input_vat"][key]=value
    assert "native_vat_one_journal_not_verified" in errors(record)


@pytest.mark.parametrize("key,value", [
    ("enabled", False), ("status", "needs_review"),
    ("coverage", "complete"), ("count", 0),
    ("one_legacy_group_shape_matched", False),
    ("sealed_journal_verified", True),
    ("bank_statement_or_balance_verified", True),
    ("source_reads_performed", False),
    ("original_source_full_inventory_verified", True),
    ("committed_gl_full_inventory_verified", True),
    ("financial_posting_performed", True),
    ("writes_performed", True),
])
def test_expense_can_prove_only_one_legacy_group_not_seal_or_bank(key,value):
    record=fixture()
    record["probes"]["legacy_general_expense"][key]=value
    assert "legacy_expense_one_group_not_verified" in errors(record)


@pytest.mark.parametrize("key,value", [
    ("one_bank_cash_mirror_checked", False),
    ("one_bank_cash_mirror_matched", False),
    ("bank_paid_expense", "yes"),
])
def test_bank_paid_expense_requires_exact_saved_cash_mirror(key,value):
    record=fixture()
    record["probes"]["legacy_general_expense"][key]=value
    assert "bank_cash_mirror_state_unverified" in errors(record)


def test_non_bank_expense_must_not_pretend_to_have_verified_bank_mirror():
    record=fixture()
    exp=record["probes"]["legacy_general_expense"]
    exp.update(bank_paid_expense=False, one_bank_cash_mirror_checked=False,
               one_bank_cash_mirror_matched=False)
    assert errors(record)==[]
    exp["one_bank_cash_mirror_matched"]=True
    assert "bank_cash_mirror_state_unverified" in errors(record)


@pytest.mark.parametrize("scope", ["native_input_vat", "legacy_general_expense"])
def test_probe_fails_closed_on_unknown_and_missing_fields(scope):
    record=fixture()
    record["probes"][scope]["private_supplier_phone"]="SECRET"
    assert ("invalid_vat_proof_fields" if scope=="native_input_vat"
            else "invalid_expense_proof_fields") in errors(record)


def test_disallowed_additional_probe_and_missing_probe_are_rejected():
    record=fixture()
    record["probes"]["source_all_store_orders"]={"count":0}
    assert "missing_or_extra_probes" in errors(record)
    del record["probes"]["source_all_store_orders"]
    del record["probes"]["native_input_vat"]
    assert "missing_or_extra_probes" in errors(record)


def test_missing_protected_sources_fail_even_when_everything_else_claims_valid():
    record=fixture()
    del record["immutable_after"]["general_ledger"]
    assert "protected_inventory_incomplete" in errors(record)


def test_same_row_counts_with_changed_digest_are_inconclusive():
    record=fixture()
    record["immutable_after"]["accounts"]["sha256"]="d"*64
    assert "snapshot_changed_or_concurrent_writer_inconclusive" in errors(record)


@pytest.mark.parametrize("payload", [
    {"sha256": "0"*63, "row_count": 3},
    {"sha256": "a"*64, "row_count": True},
    {"sha256": "a"*64, "row_count": -1},
    {"sha256": "a"*64, "row_count": 1_000_000_001},
    {"sha256": "a"*64, "row_count": 3, "bank_message": "PRIVATE"},
])
def test_malformed_or_extra_snapshot_metadata_rejected(payload):
    record=fixture()
    record["immutable_before"]["financial_movements"]=payload
    assert "invalid_protected_snapshot" in errors(record)


def test_unknown_nested_owner_and_flags_fields_rejected():
    record=fixture()
    record["owner"]["owner_phone"]="PRIVATE"
    assert "invalid_owner_fields" in errors(record)
    record=fixture()
    record["flags"]["financial_amount"]=123
    assert "invalid_flag_fields" in errors(record)


def test_unknown_top_level_field_cannot_leak_private_bank_records():
    record=fixture()
    record["raw_customer_receipt"]={"notes":"PRIVATE_BANK_MESSAGE"}
    assert "unrecognized_or_missing_evidence_fields" in errors(record)


def test_cli_structural_pass_never_verifies_real_stage_or_authorizes_release(tmp_path,capsys):
    p=tmp_path/"synthetic_only_evidence.json"
    p.write_text(json.dumps(fixture()),encoding="utf-8")
    assert main([
        "--evidence",str(p),"--expected-sha",HEAD,
        "--expected-accounting-base-sha",BASE,
    ])==0
    result=json.loads(capsys.readouterr().out)
    assert result["status"]=="structure_valid_manual_verification_required"
    assert result["real_owner_stage_independently_verified"] is False
    assert result["deployment_authorized"] is False


def test_cli_rejected_evidence_emits_only_codes_not_original_payload(tmp_path,capsys):
    p=tmp_path/"bad.json"
    record=fixture()
    record["secret_token"]="PRIVATE_TOKEN_4711"
    p.write_text(json.dumps(record),encoding="utf-8")
    assert main([
        "--evidence",str(p),"--expected-sha",HEAD,
        "--expected-accounting-base-sha",BASE,
    ])==1
    out=capsys.readouterr().out
    assert "PRIVATE_TOKEN_4711" not in out
    assert "unrecognized_or_missing_evidence_fields" in out
    assert '"deployment_authorized": false' in out


@pytest.mark.parametrize("input_json", [
    '{"candidate_sha":"x","candidate_sha":"y"}',
    '{"probes":{"native_input_vat":{"status":NaN}}}',
    '{"owner":{"session":"PRIVATE_COOKIE"}}',
])
def test_duplicate_invalid_or_nonnumeric_json_must_not_approve(tmp_path,capsys,input_json):
    p=tmp_path/"invalid.json"
    p.write_text(input_json,encoding="utf-8")
    code=main([
        "--evidence",str(p),"--expected-sha",HEAD,
        "--expected-accounting-base-sha",BASE,
    ])
    assert code != 0
    output=json.loads(capsys.readouterr().out)
    assert output["deployment_authorized"] is False
    assert output["real_owner_stage_independently_verified"] is False


def test_oversized_payload_is_not_parsed_or_echoed(tmp_path,capsys):
    p=tmp_path/"too_large.json"
    p.write_text(json.dumps({"private_customer_name":"Z"*(MAX_BYTES+2)}),
                 encoding="utf-8")
    assert main([
        "--evidence",str(p),"--expected-sha",HEAD,
        "--expected-accounting-base-sha",BASE,
    ])==2
    output=json.loads(capsys.readouterr().out)
    assert output["reason_codes"]==["unreadable_evidence"]
    assert output["deployment_authorized"] is False
