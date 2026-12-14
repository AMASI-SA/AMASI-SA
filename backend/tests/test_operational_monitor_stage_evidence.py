"""Synthetic tests for OFFLINE stage acceptance evidence STRUCTURE only.

All records below are invented. Passing these tests does not prove a real
owner session, source completeness, or authorization to release monitoring.
"""
import copy
import hashlib
import json

from operational_monitor_stage_evidence import (
    COLLECTIONS, SCHEMA, evaluate_sanitized_evidence, main,
)

SHA = "a" * 40
MANIFEST = "b" * 64


def example():
    state = {
        name: {"sha256": hashlib.sha256(name.encode()).hexdigest(), "row_count": 3}
        for name in COLLECTIONS
    }
    return {
        "schema": SCHEMA,
        "candidate_sha": SHA,
        "environment": "isolated_stage",
        "synthetic_only": False,
        "production_contacted": False,
        "financial_posting_performed": False,
        "independent_readonly_capture_attested": True,
        "sanitized_output_attested": True,
        "owner_session": {
            "stage_owner_authenticated": True, "journal_view_permission": True,
        },
        "access_tests": {
            "staff_status": 403, "foreign_owner_status": 403,
            "revoked_status": 403, "non_get_status": 405,
            "denials_contain_source_data": False,
        },
        "interaction": {
            "preview_gets_before_click": 0, "mutating_http_requests": 0,
            "explicit_owner_click": True, "previous_alerts_preserved": True,
            "switches_off_before": True, "switches_off_after": True,
            "source_logs_redacted": True, "manifest_change_rejected": True,
            "overlarge_manifest_rejected": True,
        },
        "immutable_before": copy.deepcopy(state),
        "immutable_after": copy.deepcopy(state),
        "pages": [
            {"coverage": "partial", "count": None, "page_offset": 0,
             "manifest_digest": MANIFEST, "inspected_receipts": 1,
             "next_offset": None, "financial_posting_performed": False,
             "source_full_inventory_verified": False, "source_reads_performed": True},
        ],
    }


def reasons(data):
    return evaluate_sanitized_evidence(data, expected_sha=SHA)


def test_fixture_is_structurally_valid_but_proves_no_real_stage():
    assert reasons(example()) == []


def test_wrong_sha_and_synthetic_or_production_stage_fail_closed():
    for key, value, reason in (
        ("candidate_sha", "c" * 40, "candidate_sha_mismatch"),
        ("synthetic_only", True, "invalid_synthetic_only"),
        ("production_contacted", True, "invalid_production_contacted"),
        ("independent_readonly_capture_attested", False,
         "invalid_independent_readonly_capture_attested"),
    ):
        data = example()
        data[key] = value
        assert reason in reasons(data)


def test_missing_collection_cannot_be_accepted_as_unchanged_ledger():
    data = example()
    del data["immutable_after"]["journal_entries"]
    assert "incomplete_immutable_inventory" in reasons(data)


def test_same_row_count_but_changed_ledger_digest_is_rejected():
    data = example()
    data["immutable_after"]["journal_entries"]["sha256"] = "c" * 64
    assert "immutable_inventory_changed" in reasons(data)


def test_bool_row_count_and_invalid_digest_rejected():
    data = example()
    data["immutable_after"]["bank_receipts"] = {
        "row_count": True, "sha256": "invalid",
    }
    assert "invalid_immutable_inventory" in reasons(data)


def test_auto_read_write_or_unreset_switch_rejected():
    for key, value in (
        ("preview_gets_before_click", 1),
        ("mutating_http_requests", 1),
        ("switches_off_after", False),
    ):
        data = example()
        data["interaction"][key] = value
        assert reasons(data)


def test_revocation_staff_cross_owner_and_method_denials_required():
    for key, value in (
        ("staff_status", 200), ("foreign_owner_status", 200),
        ("revoked_status", 200), ("non_get_status", 200),
        ("denials_contain_source_data", True),
    ):
        data = example()
        data["access_tests"][key] = value
        assert reasons(data)


def test_partial_page_must_never_fabricate_coverage_or_posting():
    for key, value in (
        ("coverage", "complete"), ("count", 0),
        ("financial_posting_performed", True),
        ("source_full_inventory_verified", True),
        ("source_reads_performed", False),
    ):
        data = example()
        data["pages"][0][key] = value
        assert "invalid_partial_page" in reasons(data)


def test_manifest_changes_and_cursor_errors_rejected():
    data = example()
    data["pages"][0].update(inspected_receipts=25, next_offset=25)
    page2 = copy.deepcopy(data["pages"][0])
    page2.update(page_offset=25, inspected_receipts=1, next_offset=None)
    data["pages"].append(page2)
    assert reasons(data) == []
    data["pages"][1]["manifest_digest"] = "d" * 64
    assert "changed_source_manifest" in reasons(data)
    data["pages"][1]["manifest_digest"] = MANIFEST
    data["pages"][0]["next_offset"] = 26
    assert "invalid_continuation" in reasons(data)


def test_oversize_receipt_scan_rejected():
    data = example()
    data["pages"] = [
        dict(data["pages"][0], page_offset=i * 25, inspected_receipts=25,
             next_offset=(i + 1) * 25 if i < 20 else None)
        for i in range(21)
    ]
    assert "manifest_too_large" in reasons(data)


def test_offline_cli_never_certifies_release(tmp_path, capsys):
    path = tmp_path / "only-synthetic-unit-test-evidence.json"
    path.write_text(json.dumps(example()), encoding="utf-8")
    assert main(["--evidence", str(path), "--expected-sha", SHA]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "structure_valid_manual_verification_required"
    assert output["real_owner_stage_independently_verified"] is False
    assert output["deployment_authorized"] is False


def test_cli_rejects_broken_evidence_without_echoing_private_strings(tmp_path, capsys):
    path = tmp_path / "reject.json"
    bad = example()
    bad["immutable_after"]["bank_receipts"]["sha256"] = "x" * 64
    bad["private_bank_message"] = "DO_NOT_LEAK"
    path.write_text(json.dumps(bad), encoding="utf-8")
    assert main(["--evidence", str(path), "--expected-sha", SHA]) == 1
    output = capsys.readouterr().out
    assert "DO_NOT_LEAK" not in output
    assert "invalid_immutable_inventory" in output
    assert "deployment_authorized" in output


def test_raw_bank_message_or_unknown_top_level_fields_are_rejected():
    data = example()
    data["bank_source_payload"] = {"message": "PRIVATE_REDACTED_UNIT_TEST"}
    assert "unrecognized_or_missing_evidence_fields" in reasons(data)


def test_extra_owner_staff_identity_or_access_fields_rejected():
    data = example()
    data["owner_session"]["owner_email"] = "not-a-real-address"
    assert "invalid_owner_field_schema" in reasons(data)
    data = example()
    data["access_tests"]["response_body"] = "PRIVATE_REDACTED_UNIT_TEST"
    assert "invalid_access_field_schema" in reasons(data)


def test_extra_interaction_or_receipt_page_fields_rejected():
    data = example()
    data["interaction"]["auth_cookie"] = "PRIVATE_REDACTED_UNIT_TEST"
    assert "invalid_interaction_field_schema" in reasons(data)
    data = example()
    data["pages"][0]["bank_reference"] = "PRIVATE_REDACTED_UNIT_TEST"
    assert "invalid_page_field_schema" in reasons(data)


def test_missing_required_evidence_field_must_fail_closed():
    data = example()
    del data["sanitized_output_attested"]
    assert "unrecognized_or_missing_evidence_fields" in reasons(data)


def test_cli_does_not_echo_sensitive_extra_fields(tmp_path, capsys):
    path = tmp_path / "reject-unknown.json"
    data = example()
    data["bank_source_message"] = "PRIVATE_REDACTED_UNIT_TEST"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert main(["--evidence", str(path), "--expected-sha", SHA]) == 1
    result = capsys.readouterr().out
    assert "unrecognized_or_missing_evidence_fields" in result
    assert "PRIVATE_REDACTED_UNIT_TEST" not in result
    assert "deployment_authorized" in result


def test_duplicate_json_keys_cannot_hide_ambiguous_attestations(tmp_path, capsys):
    path = tmp_path / "duplicated.json"
    raw = json.dumps(example())
    raw = raw.replace('"candidate_sha": "' + SHA + '"',
                      '"candidate_sha": "' + SHA + '", "candidate_sha": "' + SHA + '"', 1)
    path.write_text(raw, encoding="utf-8")
    assert main(["--evidence", str(path), "--expected-sha", SHA]) == 2
    output = json.loads(capsys.readouterr().out)
    assert output["reason_codes"] == ["unreadable_evidence"]
    assert output["deployment_authorized"] is False


def test_nonfinite_json_numbers_are_rejected(tmp_path, capsys):
    path = tmp_path / "nonfinite.json"
    raw = json.dumps(example())
    raw = raw.replace('"preview_gets_before_click": 0', '"preview_gets_before_click": NaN', 1)
    path.write_text(raw, encoding="utf-8")
    assert main(["--evidence", str(path), "--expected-sha", SHA]) == 2
    output = json.loads(capsys.readouterr().out)
    assert output["reason_codes"] == ["unreadable_evidence"]
    assert output["deployment_authorized"] is False
