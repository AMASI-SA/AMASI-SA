"""Static integration guard for an explicit owner-only receipt preview.

These assertions are NOT a JSX compile test; they ensure the monitoring UI
and API remain wired as a separate, click-only, read-only feature on the draft.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "frontend/src/pages/operational/ApprovedMonitoringCenter.jsx"
PREVIEW = ROOT / "frontend/src/pages/operational/SettlementReceiptPreview.jsx"
CLIENT = ROOT / "frontend/src/pages/operational/operationalMonitoringApi.js"
ROUTES = ROOT / "backend/operational_monitoring_routes.py"


def test_receipt_preview_is_visible_only_in_settlements_category():
    page = PAGE.read_text(encoding="utf-8")
    assert "import SettlementReceiptPreview" in page
    assert "isSourcePanel && selected[0] === 'settlements' && <SettlementReceiptPreview/>" in page
    assert "isSourcePanel && selected[0] === 'orders' && <OriginalSallaSourceGaps/>" in page
    assert "className=\"monitor-sidebar\"" in page
    assert 'data-testid="monitor-mobile-select"' in page
    assert 'data-testid="monitor-tab-source"' in page
    assert "next.delete('detail')" in page


def test_preview_is_click_only_and_requires_explicit_owner_action():
    source = PREVIEW.read_text(encoding="utf-8")
    assert "const [opened, setOpened] = useState(false)" in source
    assert "if (!opened) return undefined;" in source
    assert "api.receiptPreview(target.offset, target.digest, controller.signal)" in source
    assert "onClick={start}" in source
    assert "data-testid=\"monitor-receipt-preview-start\"" in source
    assert "new AbortController()" in source


def test_client_call_cannot_mutate_financial_routes_and_uses_manifest_continuation():
    source = CLIENT.read_text(encoding="utf-8")
    assert "receiptPreview: (offset, manifestDigest, signal) => http.get(" in source
    assert "base + '/settlements/receipt-preview'" in source
    assert "manifest_digest: manifestDigest" in source
    assert "http.post(base + '/settlements/receipt-preview'" not in source
    assert "http.put(base + '/settlements/receipt-preview'" not in source


def test_preview_http_always_checks_owner_and_has_separate_disabled_source_switch():
    source = ROUTES.read_text(encoding="utf-8")
    assert '@router.get("/workspace/monitoring/settlements/receipt-preview")' in source
    assert 'MEZAN_MONITOR_PROVIDER_RECEIPT_HTTP_PREVIEW_ENABLED' in source
    assert "checked_read(user, read)" in source
    assert "await owner_scope(user)" in source
    assert 'response.headers["Cache-Control"] = "no-store"' in source


def test_receipt_preview_rows_are_separate_and_never_fabricate_whole_store_coverage():
    source = PREVIEW.read_text(encoding="utf-8")
    assert "data?.coverage === 'partial'" in source
    assert "data?.count == null" in source
    assert "عدم اكتمال" not in source or "الفحص الجزئي" in source
    assert "<th>مرجع السند</th>" in source
    assert "لا تغيّر النتائج المحفوظة أعلاه" in source
    assert "أي قيد" in source
