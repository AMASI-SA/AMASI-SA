"""Regression tests for real Qoyod invoice authority in reconciliation v2."""
import asyncio

from integrations.qoyod.reconciliation_v2 import _load_local_qoyod_invoices


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *args, **kwargs):
        return self

    def __aiter__(self):
        self._iterator = iter(self.rows)
        return self

    async def __anext__(self):
        try:
            return next(self._iterator)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


class _QoyodInvoices:
    def __init__(self, rows):
        self.rows = rows

    def find(self, query, projection=None):
        assert query == {"user_id": "main"}
        return _Cursor([dict(row) for row in self.rows])


class _DB:
    def __init__(self, rows):
        self.qoyod_invoices = _QoyodInvoices(rows)


def test_dry_and_preview_invoice_ids_are_not_authoritative():
    db = _DB([
        {
            "qoyod_invoice_id": "DRY:invoice:f0804da4",
            "reference": "273310114",
            "issue_date": "2026-08-06",
        },
        {
            "qoyod_invoice_id": "PREVIEW:invoice:abc",
            "reference": "273310115",
            "issue_date": "2026-08-06",
        },
        {
            "qoyod_invoice_id": None,
            "reference": "273310116",
            "issue_date": "2026-08-06",
        },
        {
            "qoyod_invoice_id": "712",
            "invoice_number": "712",
            "reference": "275957683",
            "qoyod_official_reference": "275957683",
            "reference_provenance": "qoyod.reference",
            "issue_date": "2026-08-06",
            "total": 239.41,
        },
    ])

    result = asyncio.run(_load_local_qoyod_invoices(
        db,
        markers_user_id="main",
    ))

    assert set(result) == {"275957683"}
    assert result["275957683"]["qoyod_invoice_id"] == "712"



def test_historical_fx_requires_exact_reference_total_and_direction():
    from integrations.qoyod.reconciliation_v2 import _verified_fx_total
    from decimal import Decimal
    node = {
        "reference_id": "306013453",
        "amounts": {"total": {"amount": "22.96", "currency": "KWD"}},
        "exchange_rate": {"base_currency": "SAR", "exchange_currency": "KWD", "rate": "12.096"},
    }
    args = dict(reference="306013453", currency="KWD", original_total="22.96")
    assert _verified_fx_total(node, **args) == Decimal("277.72")
    assert _verified_fx_total(node, **{**args, "reference": "999999999"}) is None
    assert _verified_fx_total(node, **{**args, "original_total": "23"}) is None
    assert _verified_fx_total({**node, "exchange_rate": {**node["exchange_rate"], "base_currency": "KWD"}}, **args) is None
    assert _verified_fx_total({**node, "exchange_rate": {}}, **args) is None
    assert _verified_fx_total({**node, "currency": "SAR"}, **args) is None


def test_missing_or_nonfinite_amount_does_not_become_zero():
    from integrations.qoyod.reconciliation_v2 import _fmt
    assert _fmt(None) is None
    assert _fmt("NaN") is None
    assert _fmt("invalid") is None
    assert _fmt("0") == 0


class _ScanCursor(_Cursor):
    def batch_size(self, *args):
        return self


class _ScanState:
    def __init__(self, saved):
        self.saved = saved

    async def find_one(self, query, projection):
        assert query == {"_id": "main"}
        return {"last_success": self.saved}


class _ScanRows:
    def __init__(self, chunks):
        self.chunks = chunks

    def find(self, query, projection):
        assert query == {"tenant": "main", "generation": "generation-1"}
        return _ScanCursor(self.chunks)


def test_reconciliation_filters_complete_generation_before_paging():
    from integrations.qoyod.scheduled_scan import read_reconciliation_page
    from types import SimpleNamespace
    rows = [{"match": "مطابق", "salla_date": "2026-07-02"}] * 1000 + [
        {"match": "موجود في قيود فقط", "qoyod_date": "2026-07-03", "order_number": "1"},
        {"match": "موجود في قيود فقط", "qoyod_date": "2026-07-04", "order_number": "2"},
        {"match": "موجود في قيود فقط", "qoyod_date": "2026-06-30", "order_number": "3"},
    ]
    saved = {
        "orders_user_id": "owner", "generation": "generation-1",
        "report": {"ok": True, "rows": rows[:1000], "matched_row_count": len(rows), "truncated": True},
        "reconciliation_meta": {"row_count": len(rows)},
    }
    chunks = [{"offset": i, "rows": rows[i:i + 100]} for i in range(0, len(rows), 100)]
    db = SimpleNamespace(qoyod_full_scans=_ScanState(saved), qoyod_reconciliation_scan_views=_ScanRows(chunks))

    def read(owner="owner", page=2):
        return asyncio.run(read_reconciliation_page(db, tenant="main", owner=owner,
            match="موجود في قيود فقط", page=page, page_size=1,
            from_date="2026-07-01", to_date="2026-07-04"))

    result = read()
    assert result["rows_complete"] is True
    assert result["filtered_row_count"] == 2
    assert result["rows"][0]["order_number"] == "2"
    assert read(owner="other")["snapshot_available"] is False
    # Missing chunk: never claim the category is empty or complete.
    db.qoyod_reconciliation_scan_views.chunks = chunks[1:]
    result = read()
    assert result["rows_complete"] is False
    assert result["filtered_row_count"] is None
    assert result["rows"] == []
    # A pre-upgrade truncated snapshot is explicitly incomplete.
    saved.pop("reconciliation_meta")
    result = read()
    assert result["rows_complete"] is False
    assert result["filtered_row_count"] is None


def test_unified_only_amount_preview_fails_closed_without_verified_lines():
    from integrations.qoyod_manual import diagnose
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch
    inbox = SimpleNamespace(find_one=AsyncMock(return_value=None))
    unified = SimpleNamespace(find_one=AsyncMock(return_value={"payment_method": "mada"}))
    db = SimpleNamespace(integration_inbox=inbox, unified_orders=unified)
    with patch.object(diagnose, "_find_unified_salla_accounting_canon",
                      new=AsyncMock(return_value=None)) as get_details:
        legacy = asyncio.run(diagnose.diagnose_totals(db, user_id="main",
            orders_user_id="owner", order_number="123456789"))
        assert legacy["code"] == "order_not_found"
        get_details.assert_not_called()
        outcome = asyncio.run(diagnose.diagnose_totals(db, user_id="main",
            orders_user_id="owner", order_number="123456789", allow_unified_preview=True))
        assert outcome["code"] == "unified_salla_details_incomplete"
        unified.find_one.assert_awaited_once_with(
            {"user_id": "owner", "order_number": "123456789"},
            {"_id": 0, "payment_method": 1, "payment_method_native": 1})
        get_details.assert_awaited_once_with(db, unified_owner_id="owner", order_number="123456789")
        get_details.reset_mock()
        unified.find_one.return_value = {"payment_method": "cash_on_delivery"}
        outcome = asyncio.run(diagnose.diagnose_totals(db, user_id="main",
            orders_user_id="owner", order_number="123456789", allow_unified_preview=True))
        assert outcome["code"] == "unified_preview_excluded_payment"
        get_details.assert_not_called()
