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
    # The third read is the owner-only cached original Salla source-audit
    # view. No new mutation or background scan path is allowed.
    assert text.count("@router.get(") == 3
    assert '@router.get("/workspace/monitoring/orders/native-salla-gaps")' in text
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
