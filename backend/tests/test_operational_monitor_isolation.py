"""Structural regression: monitoring must never enter financial write/read paths."""
from pathlib import Path
import re

from operational_monitor_read_model import CATEGORIES as READ_CATEGORIES
from operational_monitor_snapshot_publisher import VALID_CATEGORIES

ROOT = Path(__file__).resolve().parents[1]
FRONT = ROOT.parent / "frontend" / "src" / "pages" / "operational"


def source(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_monitor_workers_never_run_in_existing_financial_writers_or_reports():
    forbidden = (
        "operational_monitor_saved_worker",
        "collect_saved_refund_candidates",
        "collect_saved_driver_receipt_candidates",
        "collect_saved_receiving_candidates",
        "publish_partial_candidates",
        "publish_verified_projection",
        "operational_monitor_native_paid_probe",
        "read_one_native_paid_effect",
        "classify_verified_native_capture",
        "operational_monitor_one_native_input_vat_journal",
        "read_one_native_input_vat_journal",
        "operational_monitor_one_legacy_expense_gl",
        "read_one_legacy_general_expense_gl",
        "operational_monitor_one_supplier_payment_gl",
        "read_one_native_supplier_payment_gl",
        "operational_monitor_one_driver_receipt_effect",
        "read_one_approved_operational_driver_receipt",
        "operational_monitor_one_manual_driver_receipt",
        "read_one_durable_manual_courier_receipt",
        "operational_monitor_one_native_driver_receipt_v2",
        "read_one_native_approved_courier_receipt_v2",
    )
    for path in (
        "operational_balance_service.py",
        "operational_balance_store.py",
        "operational_financial_position_core.py",
        "operational_financial_report_read.py",
        "operational_balance_routes.py",
        "operational_new_supplier_posting.py",
        "operational_new_shipping_posting.py",
        "operational_new_driver_cash_posting.py",
        "operational_new_driver_noncash_posting.py",
        "operational_workspace_refunds.py",
    ):
        text = source(path)
        assert not any(name in text for name in forbidden), path


def test_monitoring_router_exposes_only_owner_scoped_get_endpoints():
    text = source("operational_monitoring_routes.py")
    # Four saved-monitor reads plus one independently default-off owner
    # receipt-preview GET. No financial mutation or automatic source scan.
    assert text.count("@router.get(") == 5
    assert '@router.get("/workspace/monitoring/{category}/parties")' in text
    assert '@router.get("/workspace/monitoring/orders/native-salla-gaps")' in text
    assert '@router.get("/workspace/monitoring/settlements/receipt-preview")' in text
    assert "MEZAN_MONITOR_PROVIDER_RECEIPT_HTTP_PREVIEW_ENABLED" in text
    assert "checked_read(user, read)" in text
    assert 'response.headers["Cache-Control"] = "no-store"' in text
    assert "@router.post(" not in text
    assert "@router.put(" not in text
    assert "@router.delete(" not in text
    assert 'scope(db, user, "workspace")' in text
    assert 'source != "mezan2"' in text
    assert 'actor.get("role") != "owner"' in text


def test_source_runner_is_default_off_and_has_no_timer_or_web_registration():
    text = source("operational_monitor_saved_worker.py")
    assert 'MEZAN_MONITOR_SAVED_SCAN_ENABLED' in text
    assert "if not enabled():" in text
    assert "asyncio.create_task(" not in text
    assert "add_job(" not in text
    assert "while True:" not in text
    assert "@router" not in text
    assert "from fastapi" not in text
    assert "await publish_partial_candidates(" in text


def test_all_monitor_categories_agree_and_finance_reports_import_no_monitor_client():
    assert set(READ_CATEGORIES) == set(VALID_CATEGORIES)
    text = (FRONT / "ApprovedMonitoringCenter.jsx").read_text(encoding="utf-8")
    cards = set(re.findall(r"\['([a-z_]+)',\s*'[^']+',", text))
    assert cards == set(READ_CATEGORIES)
    ordinary = (FRONT / "ApprovedReports.jsx").read_text(encoding="utf-8")
    assert "operationalMonitoringApi" not in ordinary
    assert "ApprovedMonitoringCenter" not in ordinary


def test_paid_capture_monitor_proof_is_default_off_and_never_registered_as_a_writer():
    client = source("operational_monitor_native_paid_probe.py")
    proof = source("operational_monitor_verified_paid_effects.py")
    assert 'MEZAN_MONITOR_NATIVE_PAID_EFFECT_READ_ENABLED' in client
    assert 'if not enabled():' in client
    assert 'existing_writer_eligibility_verified=False' in client
    assert 'committed_effects_complete=False' in client
    assert 'alternative_paths_complete=False' in client
    for text in (client, proof):
        assert "@router" not in text
        assert "from fastapi" not in text
        assert "await mutate(" not in text
        assert "insert_one(" not in text
        assert "update_one(" not in text
        assert "replace_one(" not in text
        assert "delete_one(" not in text
