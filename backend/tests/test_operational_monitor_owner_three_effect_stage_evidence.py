"""Synthetic-only checks for offline third original source payment stage handoff.

No test authenticates a real owner, consults production or verifies an actual
bank transfer. All fixture evidence is invented and NEVER release approval.
"""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from operational_monitor_owner_three_effect_stage_evidence import (
    SCHEMA, ONE_NEW_COLLECTION, PROTECTED, _supplier_proof,
    evaluate_owner_three_effect_stage_evidence, main, MAX_BYTES,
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




def sample():
    record = fixture()
    record["schema"] = SCHEMA
    record["probes"]["native_supplier_payment"] = {
        "enabled": True,
        "scope": "one_native_supplier_payment_v2",
        "status": "verified",
        "coverage": "partial",
        "count": None,
        "source_reads_performed": True,
        "original_source_full_inventory_verified": False,
        "committed_gl_full_inventory_verified": False,
        "one_sealed_journal_verified": True,
        "bank_statement_or_balance_verified": False,
        "financial_posting_performed": False,
        "writes_performed": False,
        # This is an UNTRUSTED reviewer assertion, not proof of authenticity.
        "source_date_riyadh_utc_seal_compared": True,
    }
    row = {
        "sha256": sha256(ONE_NEW_COLLECTION.encode()).hexdigest(),
        "row_count": 3,
    }
    record["immutable_before"][ONE_NEW_COLLECTION] = deepcopy(row)
    record["immutable_after"][ONE_NEW_COLLECTION] = deepcopy(row)
    return record


def reasons(record=None):
    return evaluate_owner_three_effect_stage_evidence(
        sample() if record is None else record,
        expected_sha=HEAD,
        expected_base_sha=BASE,
    )


def test_invented_structure_can_pass_but_does_not_prove_owner_or_release():
    assert reasons() == []
    assert len(PROTECTED) == 15


@pytest.mark.parametrize("key,value", [
    ("enabled", False),
    ("scope", "all_supplier_payments"),
    ("status", "needs_review"),
    ("coverage", "complete"),
    ("count", 0),
    ("source_reads_performed", False),
    ("original_source_full_inventory_verified", True),
    ("committed_gl_full_inventory_verified", True),
    ("one_sealed_journal_verified", False),
    ("bank_statement_or_balance_verified", True),
    ("financial_posting_performed", True),
    ("writes_performed", True),
    ("source_date_riyadh_utc_seal_compared", False),
    ("source_date_riyadh_utc_seal_compared", 1),
])
def test_all_financial_supplier_source_journal_and_date_flags_fail_closed(key,value):
    r=sample()
    r["probes"]["native_supplier_payment"][key]=value
    assert "supplier_payment_original_journal_or_date_unverified" in reasons(r)


def test_raw_payment_id_or_bank_amount_in_stage_proof_rejected():
    r=sample()
    r["probes"]["native_supplier_payment"]["account_id"]="PRIVATE_ACCOUNT"
    assert "invalid_supplier_payment_proof_fields" in reasons(r)


@pytest.mark.parametrize("kind", ["native_input_vat", "legacy_general_expense", "native_supplier_payment"])
def test_missing_selected_original_effect_proof_rejected(kind):
    r=sample()
    del r["probes"][kind]
    assert "missing_or_extra_probes" in reasons(r)


def test_other_unrequested_effect_cannot_be_extra():
    r=sample()
    r["probes"]["all_supplier_balances"]={"verified": True}
    assert "missing_or_extra_probes" in reasons(r)


def test_v1_vat_source_verification_still_mandatory():
    r=sample()
    r["probes"]["native_input_vat"]["one_journal_verified"]=False
    assert "native_vat_one_journal_not_verified" in reasons(r)


def test_v1_legacy_expense_group_cannot_suddenly_claim_v2_seal():
    r=sample()
    r["probes"]["legacy_general_expense"]["sealed_journal_verified"]=True
    assert "legacy_expense_one_group_not_verified" in reasons(r)


def test_v1_owner_revoke_denial_still_mandatory():
    r=sample()
    r["owner"]["revoked_owner_denied"]=False
    assert "owner_security_unverified" in reasons(r)


def test_v1_production_flags_off_still_mandatory():
    r=sample()
    r["flags"]["production_monitor_flags_off"]=False
    assert "unsafe_activation_or_writer_state" in reasons(r)


@pytest.mark.parametrize("which", ["immutable_before","immutable_after"])
def test_absent_supplier_operation_inventory_never_becomes_a_pass(which):
    r=sample()
    del r[which][ONE_NEW_COLLECTION]
    assert "three_effect_protected_inventory_incomplete" in reasons(r)


@pytest.mark.parametrize("field,value", [
    ("sha256", "not-valid"),
    ("row_count", True),
    ("row_count", -1),
    ("row_count", 1_000_000_001),
])
def test_invalid_supplier_inventory_digest_or_count_rejected(field,value):
    r=sample()
    r["immutable_before"][ONE_NEW_COLLECTION][field]=value
    assert "invalid_supplier_payment_snapshot" in reasons(r)


def test_changed_supplier_operation_digest_with_same_row_count_is_inconclusive():
    r=sample()
    r["immutable_after"][ONE_NEW_COLLECTION]["sha256"]="f"*64
    assert "supplier_payment_snapshot_changed_or_inconclusive" in reasons(r)


def test_changed_legacy_gl_digest_remains_rejected_by_v1_checks():
    r=sample()
    r["immutable_after"]["general_ledger"]["sha256"]="f"*64
    assert "snapshot_changed_or_concurrent_writer_inconclusive" in reasons(r)


def test_new_supplier_inventory_cannot_include_private_bank_message():
    r=sample()
    r["immutable_after"][ONE_NEW_COLLECTION]["note"]="PRIVATE_BANK_MESSAGE"
    assert "invalid_supplier_payment_snapshot" in reasons(r)


def test_input_v1_schema_or_extra_top_level_field_is_rejected():
    r=sample()
    r["schema"]="mezan-monitor-owner-effect-stage-evidence-v1"
    assert "invalid_evidence_schema" in reasons(r)
    r=sample()
    r["bank_account_balance"]=100.0
    assert "unrecognized_or_missing_evidence_fields" in reasons(r)


def test_wrong_candidate_or_accounting_base_sha_is_rejected():
    r=sample()
    r["candidate_sha"]="c"*40
    assert "candidate_sha_mismatch" in reasons(r)
    r=sample()
    r["accounting_base_sha"]="c"*40
    assert "accounting_base_sha_mismatch" in reasons(r)


def test_missing_all_source_snapshots_cannot_certify_any_ledger():
    r=sample()
    del r["immutable_after"]["accounting_general_ledger_v2"]
    assert "three_effect_protected_inventory_incomplete" in reasons(r)


def test_cli_structural_pass_never_authorizes_release(tmp_path,capsys):
    p=tmp_path/"only-synthetic-metadata.json"
    p.write_text(json.dumps(sample()),encoding="utf-8")
    assert main(["--evidence",str(p),"--expected-sha",HEAD,
                 "--expected-accounting-base-sha",BASE])==0
    output=json.loads(capsys.readouterr().out)
    assert output["status"]=="structure_valid_manual_verification_required"
    assert output["real_owner_stage_independently_verified"] is False
    assert output["deployment_authorized"] is False


def test_cli_rejects_private_extra_fields_without_echoing_them(tmp_path,capsys):
    r=sample()
    r["raw_bank_message"]="PRIVATE_PAYMENT_BANK_MESSAGE_47"
    p=tmp_path/"rejected.json"
    p.write_text(json.dumps(r),encoding="utf-8")
    assert main(["--evidence",str(p),"--expected-sha",HEAD,
                 "--expected-accounting-base-sha",BASE])==1
    data=capsys.readouterr().out
    assert "PRIVATE_PAYMENT_BANK_MESSAGE_47" not in data
    assert "unrecognized_or_missing_evidence_fields" in data
    assert '"deployment_authorized": false' in data


@pytest.mark.parametrize("raw",[
    '{"candidate_sha":"x","candidate_sha":"y"}',
    '{"probes":{"native_supplier_payment":{"one_sealed_journal_verified":NaN}}}',
    '{"probes":{"native_supplier_payment":{"status":"PRIVATE_PAYLOAD"}}}',
])
def test_duplicate_nonfinite_or_incomplete_json_never_approves(tmp_path,capsys,raw):
    p=tmp_path/"invalid.json"
    p.write_text(raw,encoding="utf-8")
    assert main(["--evidence",str(p),"--expected-sha",HEAD,
                 "--expected-accounting-base-sha",BASE]) != 0
    result=json.loads(capsys.readouterr().out)
    assert result["deployment_authorized"] is False
    assert result["real_owner_stage_independently_verified"] is False


def test_oversized_metadata_cannot_be_parsed_or_echoed(tmp_path,capsys):
    p=tmp_path/"too-large.json"
    p.write_text(json.dumps({"private_receipt":"Q"*(MAX_BYTES+9)}),
                 encoding="utf-8")
    assert main(["--evidence",str(p),"--expected-sha",HEAD,
                 "--expected-accounting-base-sha",BASE])==2
    result=json.loads(capsys.readouterr().out)
    assert result["reason_codes"]==["unreadable_evidence"]
    assert result["deployment_authorized"] is False
