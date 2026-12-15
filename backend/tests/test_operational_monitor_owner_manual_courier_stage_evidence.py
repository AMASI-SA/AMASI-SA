"""Synthetic-only offline manual courier stage metadata. No real owner proof."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json

import pytest

from operational_monitor_owner_manual_courier_stage_evidence import (
    SCHEMA, PROTECTED, MAX_BYTES, _all_equal,
    evaluate_owner_manual_courier_stage_evidence, main,
)

HEAD = "a" * 40
BASE = "b" * 40


def sample(*, pending=False):
    states = {
        name: {"sha256": sha256(name.encode()).hexdigest(), "row_count": 3}
        for name in PROTECTED
    }
    common = {
        "coverage": "partial", "count": None,
        "original_source_read": True,
        "one_original_acknowledgement_verified": True,
        "signed_decision_identity_verified": True,
        "source_receipt_bank_reference_matches": True,
        "financial_posting_performed": False, "writes_performed": False,
    }
    queue = {
        **common,
        "scope": "one_durable_manual_courier_receipt_queued",
        "status": "awaiting_execution",
        "accounting_posting_status": "queued", "financial_source": "manual",
        "one_saved_operational_effect_verified": False,
    }
    posted = {
        **common,
        "scope": "one_durable_manual_courier_receipt_posted",
        "status": "verified_partial",
        "one_saved_operational_effect_verified": True,
        "posting_result_event_and_effect_match": True,
        "effect_kind": "saved_operational_bank_movement_unmatched_statement",
        "one_native_v2_journal_verified": False,
        "external_bank_or_pos_settlement_verified": False,
        "original_receipt_bytes_verified": False,
        "original_source_full_inventory_verified": False,
        "committed_gl_full_inventory_verified": False,
    }
    hold = {
        **common,
        "scope": "one_durable_manual_courier_receipt_pending_accounting",
        "status": "needs_review",
        "accounting_posting_status": "pending_accounting",
        "one_saved_operational_effect_verified": False,
        "posting_result_same_event_no_effect": True,
    }
    return {
        "schema": SCHEMA, "candidate_sha": HEAD,
        "accounting_base_sha": BASE, "environment": "isolated_stage",
        # This is an INVENTED synthetic shape and is never genuine evidence.
        "synthetic_only": False, "production_contacted": False,
        "readonly_capture_attested": True, "sanitization_attested": True,
        "owner": {
            "server_bound_owner_authenticated": True,
            "foreign_owner_binding_denied": True,
            "revoked_owner_denied": True,
            "journal_view_permission_checked": True,
            "no_new_http_route_exposed": True,
            "denials_disclosed_original_data": False,
            "receipt_review_permission_checked": True,
            "revoked_receipt_permission_denied": True,
        },
        "flags": {
            "production_monitor_flags_off": True,
            "stage_flags_off_before": True,
            "stage_flags_off_after": True,
            "worker_not_started": True,
            "finance_writer_unchanged": True,
            "posting_or_replay_requested": False,
            "monitor_worker_disabled": True,
            "original_worker_not_invoked_by_monitor": True,
            "receipt_approval_or_posting_not_requested": True,
        },
        "probes": {
            "manual_ack_queued": queue, "manual_posted_effect": posted,
            "pending_accounting": hold if pending else None,
        },
        "immutable_before": deepcopy(states),
        "immutable_after": deepcopy(states),
    }


def errors(record=None):
    return evaluate_owner_manual_courier_stage_evidence(
        sample() if record is None else record,
        expected_sha=HEAD, expected_base_sha=BASE,
    )


def test_synthetic_ack_and_posted_structure_accepted_but_never_authentic():
    assert errors() == []
    assert len(PROTECTED) == 21
    assert "operational_driver_review_events_v1" in PROTECTED
    assert "store_delivery_receipts" in PROTECTED
    assert "operational_driver_bank_movements_v1" in PROTECTED


def test_optional_original_pending_case_shape_without_certifying_presence():
    assert errors(sample(pending=True)) == []
    assert errors(sample(pending=False)) == []


@pytest.mark.parametrize("field,value,reason", [
    ("candidate_sha", "c" * 40, "candidate_sha_mismatch"),
    ("accounting_base_sha", "d" * 40, "accounting_base_sha_mismatch"),
    ("environment", "production", "not_isolated_stage"),
    ("synthetic_only", True, "invalid_synthetic_only"),
    ("production_contacted", True, "invalid_production_contacted"),
    ("readonly_capture_attested", False, "invalid_readonly_capture_attested"),
    ("sanitization_attested", False, "invalid_sanitization_attested"),
])
def test_private_stage_identity_and_sanitization_claims_fail_closed(field,value,reason):
    r=sample()
    r[field]=value
    assert reason in errors(r)


@pytest.mark.parametrize("field,bad", [
    ("server_bound_owner_authenticated", False),
    ("foreign_owner_binding_denied", False),
    ("revoked_owner_denied", 1),
    ("journal_view_permission_checked", False),
    ("no_new_http_route_exposed", False),
    ("receipt_review_permission_checked", False),
    ("revoked_receipt_permission_denied", False),
])
def test_actual_owner_and_receipt_permissions_required_in_metadata(field,bad):
    r=sample()
    r["owner"][field]=bad
    assert "owner_stage_authorization_unverified" in errors(r)


def test_denied_owner_must_not_disclose_original_receipts():
    r=sample()
    r["owner"]["denials_disclosed_original_data"]=True
    assert "owner_stage_denial_data_leak_unexcluded" in errors(r)


@pytest.mark.parametrize("field,bad", [
    ("production_monitor_flags_off", False),
    ("stage_flags_off_before", False),
    ("stage_flags_off_after", False),
    ("worker_not_started", False),
    ("finance_writer_unchanged", False),
    ("monitor_worker_disabled", False),
    ("original_worker_not_invoked_by_monitor", False),
    ("receipt_approval_or_posting_not_requested", False),
])
def test_disallowed_worker_or_writer_activity_rejected(field,bad):
    r=sample()
    r["flags"][field]=bad
    assert "manual_receipt_worker_or_writer_unsafe" in errors(r)


def test_posting_or_replay_request_is_not_stage_proof():
    r=sample()
    r["flags"]["posting_or_replay_requested"]=True
    assert "manual_receipt_unapproved_post_or_replay" in errors(r)


@pytest.mark.parametrize("field,bad", [
    ("scope", "all_courier_receipts"),
    ("status", "verified_partial"),
    ("coverage", "complete"),
    ("count", 0),
    ("original_source_read", False),
    ("one_original_acknowledgement_verified", False),
    ("signed_decision_identity_verified", False),
    ("source_receipt_bank_reference_matches", False),
    ("accounting_posting_status", "posted"),
    ("financial_source", "operational"),
    ("one_saved_operational_effect_verified", True),
    ("financial_posting_performed", True),
    ("writes_performed", True),
])
def test_one_queued_ack_never_elevated_to_posted_or_complete(field,bad):
    r=sample()
    r["probes"]["manual_ack_queued"][field]=bad
    assert "manual_receipt_queued_ack_unverified" in errors(r)


@pytest.mark.parametrize("field,bad", [
    ("scope", "all_original_receipts"),
    ("status", "awaiting_execution"),
    ("coverage", "complete"),
    ("count", 1),
    ("original_source_read", False),
    ("one_original_acknowledgement_verified", False),
    ("one_saved_operational_effect_verified", False),
    ("signed_decision_identity_verified", False),
    ("source_receipt_bank_reference_matches", False),
    ("posting_result_event_and_effect_match", False),
    ("effect_kind", "real_bank_settlement"),
    ("one_native_v2_journal_verified", True),
    ("external_bank_or_pos_settlement_verified", True),
    ("original_receipt_bytes_verified", True),
    ("original_source_full_inventory_verified", True),
    ("committed_gl_full_inventory_verified", True),
    ("financial_posting_performed", True),
    ("writes_performed", True),
])
def test_one_posted_operational_effect_never_certifies_bank_or_v2(field,bad):
    r=sample()
    r["probes"]["manual_posted_effect"][field]=bad
    assert "manual_receipt_posted_effect_unverified" in errors(r)


def test_correct_pos_receivable_is_a_valid_one_effect_kind():
    r=sample()
    r["probes"]["manual_posted_effect"]["effect_kind"]="saved_operational_pos_receivable"
    assert errors(r)==[]


@pytest.mark.parametrize("field,bad", [
    ("scope", "all_pending_receipts"),
    ("status", "not_posted"),
    ("coverage", "complete"),
    ("count", 0),
    ("one_original_acknowledgement_verified", False),
    ("one_saved_operational_effect_verified", True),
    ("posting_result_same_event_no_effect", False),
    ("accounting_posting_status", "posted"),
    ("financial_posting_performed", True),
    ("writes_performed", True),
])
def test_observed_pending_cannot_claim_money_posted_or_missing(field,bad):
    r=sample(pending=True)
    r["probes"]["pending_accounting"][field]=bad
    assert "manual_receipt_pending_case_unverified" in errors(r)


@pytest.mark.parametrize("collection", [
    "store_delivery_payment_reviews",
    "store_delivery_receipts",
    "operational_driver_review_events_v1",
    "operational_balance_states_v1",
    "accounting_general_ledger_v2",
    "operational_accounting_monitor_items_v1",
])
def test_every_original_source_requires_pre_and_post_digest(collection):
    r=sample()
    del r["immutable_after"][collection]
    assert "manual_receipt_snapshot_inventory_incomplete" in errors(r)


@pytest.mark.parametrize("field,value", [
    ("sha256", "not-a-digest"),
    ("row_count", True),
    ("row_count", -1),
    ("row_count", 1000000001),
])
def test_bad_collection_fingerprint_or_row_count_rejected(field,value):
    r=sample()
    r["immutable_before"]["store_delivery_receipts"][field]=value
    assert "invalid_manual_receipt_snapshot" in errors(r)


def test_changed_collection_even_when_row_count_stable_is_inconclusive():
    r=sample()
    r["immutable_after"]["operational_driver_review_events_v1"]["sha256"]="f"*64
    assert "manual_receipt_snapshot_changed_or_inconclusive" in errors(r)


def test_raw_customer_bank_or_original_ids_are_not_accepted():
    r=sample()
    r["original_receipt_token"]="SECRET_RECEIPT_TOKEN"
    assert "manual_receipt_unrecognized_or_missing_fields" in errors(r)
    r=sample()
    r["immutable_after"]["accounts"]["bank_account_number"]="SECRET"
    assert "invalid_manual_receipt_snapshot" in errors(r)
    r=sample()
    r["probes"]["manual_ack_queued"]["bank_amount"]="PRIVATE"
    assert "manual_receipt_queued_ack_unverified" in errors(r)


def test_unrecognized_owner_or_flag_field_is_not_allowed():
    r=sample()
    r["owner"]["owner_phone"]="PRIVATE"
    assert "owner_stage_authorization_fields_invalid" in errors(r)
    r=sample()
    r["flags"]["production_balance"]="PRIVATE"
    assert "manual_receipt_flags_invalid" in errors(r)


def test_missing_or_extra_manual_probe_is_not_allowed():
    r=sample()
    del r["probes"]["manual_posted_effect"]
    assert "manual_courier_probes_missing_or_extra" in errors(r)
    r=sample()
    r["probes"]["native_supplier_payment"]={"status":"claimed"}
    assert "manual_courier_probes_missing_or_extra" in errors(r)


def test_expected_sha_must_be_sha1_exact_shape():
    assert evaluate_owner_manual_courier_stage_evidence(
        sample(), expected_sha="not-a-sha", expected_base_sha=BASE,
    )==["invalid_expected_sha"]


def test_cli_accepts_only_synthetic_metadata_shape_and_never_authorizes(tmp_path,capsys):
    p=tmp_path/"synthetic-manual-stage.json"
    p.write_text(json.dumps(sample()),encoding="utf-8")
    assert main(["--evidence",str(p),"--expected-sha",HEAD,
                 "--expected-accounting-base-sha",BASE])==0
    r=json.loads(capsys.readouterr().out)
    assert r["status"]=="structure_valid_manual_verification_required"
    assert r["pending_case_included"] is False
    assert r["real_owner_stage_independently_verified"] is False
    assert r["deployment_authorized"] is False


def test_cli_marks_only_presence_of_optional_pending_case_not_its_authenticity(tmp_path,capsys):
    p=tmp_path/"pending-shape.json"
    p.write_text(json.dumps(sample(pending=True)),encoding="utf-8")
    assert main(["--evidence",str(p),"--expected-sha",HEAD,
                 "--expected-accounting-base-sha",BASE])==0
    r=json.loads(capsys.readouterr().out)
    assert r["pending_case_included"] is True
    assert r["deployment_authorized"] is False


def test_cli_rejects_private_extra_data_without_echo(tmp_path,capsys):
    r=sample()
    r["raw_bank_account"]="PRIVATE_ACCOUNT_F1"
    p=tmp_path/"bad.json"
    p.write_text(json.dumps(r),encoding="utf-8")
    assert main(["--evidence",str(p),"--expected-sha",HEAD,
                 "--expected-accounting-base-sha",BASE])==1
    out=capsys.readouterr().out
    assert "PRIVATE_ACCOUNT_F1" not in out
    assert "manual_receipt_unrecognized_or_missing_fields" in out
    assert '"deployment_authorized": false' in out


@pytest.mark.parametrize("payload",[
    '{"candidate_sha":"x","candidate_sha":"y"}',
    '{"owner":{"flag":NaN}}',
    '{"probes":{"manual_ack_queued":{"status":Infinity}}}',
])
def test_cli_rejects_duplicate_keys_and_nonfinite_input(tmp_path,capsys,payload):
    p=tmp_path/"invalid.json"
    p.write_text(payload,encoding="utf-8")
    assert main(["--evidence",str(p),"--expected-sha",HEAD,
                 "--expected-accounting-base-sha",BASE])==2
    out=json.loads(capsys.readouterr().out)
    assert out["reason_codes"]==["unreadable_evidence"]
    assert out["deployment_authorized"] is False


def test_oversized_evidence_never_parsed_or_echoed(tmp_path,capsys):
    p=tmp_path/"huge.json"
    p.write_text(json.dumps({"private_receipt":"X"*(MAX_BYTES+1)}),encoding="utf-8")
    assert main(["--evidence",str(p),"--expected-sha",HEAD,
                 "--expected-accounting-base-sha",BASE])==2
    out=json.loads(capsys.readouterr().out)
    assert out["deployment_authorized"] is False
    assert out["reason_codes"]==["unreadable_evidence"]
