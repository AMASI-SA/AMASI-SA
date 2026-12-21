"""Offline guard tests. No external calls or invoice writes."""
import asyncio
from unittest.mock import AsyncMock

from integrations.qoyod_manual import send_jobs


def test_status_failure_is_definite_but_inflight_is_not():
    assert "manual_prewrite_salla_refresh_failed" in send_jobs.PRE_WRITE_REFUSALS
    assert {"salla_status_refresh_failed", "in_progress", "qoyod_http_error", "invoice_created_payment_failed",
            "manual_job_interrupted"}.isdisjoint(send_jobs.PRE_WRITE_REFUSALS)


def test_only_verified_empty_line_diagnosis_is_rechecked():
    from integrations.qoyod_manual.payment_recheck import _diagnose_for_payment
    for code in ("no_items", "order_not_found", "zero_total_refused"):
        blocked = {"ok": False, "code": code}
        recovered = {"ok": True, "salla_total": 100}
        diagnose = AsyncMock(side_effect=[blocked, recovered])
        result = asyncio.run(_diagnose_for_payment(
            diagnose, None, user_id="main", orders_user_id="owner", order_number="123"))
        assert result == (recovered if code == "no_items" else blocked)
        assert diagnose.await_count == (2 if code == "no_items" else 1)
        if code == "no_items":
            assert diagnose.await_args.kwargs == dict(
                user_id="main", orders_user_id="owner", order_number="123",
                allow_verified_salla_recovery=True)


def test_automatic_and_legacy_paths_unchanged():
    from integrations.qoyod_manual.send import _check_prepaid_scope, ManualSendRefused
    for method in ("cod", "cash_on_delivery", "unknown", "", None):
        _check_prepaid_scope(False, method, method)
        for pair in [(method, "mada"), ("mada", method)]:
            try:
                _check_prepaid_scope(True, *pair)
            except ManualSendRefused as error:
                assert error.code == "prepaid_scope_changed"
            else:
                raise AssertionError("unverified payment was accepted")
    _check_prepaid_scope(True, "mada", "mada")


def test_snapshot_filter_before_page_limit():
    from integrations.qoyod.scheduled_scan import read_unsent_view
    from types import SimpleNamespace

    class Cursor:
        def sort(self, *_):
            return self

        def batch_size(self, *_):
            return self

        async def __aiter__(self):
            for page in range(51):
                yield {"rows": [{
                    "order_number": str(index), "order_date": "2026-07-02",
                    "status": "لم يُرسل" if index == 5001 else "أُرسل",
                } for index in range(page * 100, page * 100 + 100)]}

    saved = {"orders_user_id": "owner", "generation": "g", "updated_at": "2026-07-03",
             "unsent_meta": {"truncated": False, "returned_order_count": 5100}}
    db = SimpleNamespace(
        qoyod_full_scans=SimpleNamespace(find_one=AsyncMock(return_value={"last_success": saved})),
        qoyod_scan_views=SimpleNamespace(find=lambda *args: Cursor()))
    view = asyncio.run(read_unsent_view(
        db, tenant="main", owner="owner", from_date="2026-07-01",
        status="لم يُرسل", limit=1))
    assert [row["order_number"] for row in view["orders"]] == ["5001"]
    assert view["counts_complete"]


def test_attempt_diagnostic_is_owner_scoped_and_redacted(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(send_jobs, "require_qoyod_security_owner",
                        AsyncMock(return_value={"id": "owner"}))
    lookup = AsyncMock(return_value={"status": "needs_review",
                                    "error": {"code": "interrupted", "message": "private"}})
    db = SimpleNamespace(qoyod_manual_send_jobs=SimpleNamespace(find_one=lookup))
    result = asyncio.run(send_jobs.read_order_attempt(db, user={}, order_number="123"))
    assert result == {"status": "needs_review", "code": "interrupted"}
    assert lookup.call_args.args[0] == {"_id": send_jobs._key("owner", "123"),
                                       "orders_user_id": "owner", "order_number": "123"}
    lookup.return_value = None
    assert asyncio.run(send_jobs.read_order_attempt(
        db, user={}, order_number="123")) == {"status": "no_manual_job"}
