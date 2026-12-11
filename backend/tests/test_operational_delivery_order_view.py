"""Shipment preparation must not repeatedly decode unrelated order payloads."""
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
import asyncio
import os

import pytest

import operational_balance_sources as sources
import operational_order_read_pages as pages
from operational_balance_engine import reconcile
from test_operational_balance_order_source_projection import parity_fixture
from test_operational_balance_sources import HardBoundaryDB, NOW, START


@pytest.fixture(autouse=True)
def portable_spool(monkeypatch):
    # Production uses POSIX positional reads. This single-reader test adapter
    # also runs on Windows; it is never installed in application code.
    if not hasattr(os, "pread"):
        def pread(fd, length, offset):
            os.lseek(fd, offset, os.SEEK_SET)
            return os.read(fd, length)
        monkeypatch.setattr(os, "pread", pread, raising=False)
    monkeypatch.setattr(pages, "PAGE_ROWS", 1)
    monkeypatch.setattr("operational_financial_activity.now", lambda: NOW)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [
    "dated_courier", "undated_delivery", "prepaid_completion", "driver_collection",
    "completed_capture", "split_tender", "shared_waybill_on_future_cancelled_order",
    "approved_tariff", "conflicting_cod", "native_driver_fee", "full_owner_cohort",
])
async def test_shipping_preparation_reuses_small_view_and_preserves_full_result(monkeypatch, kind):
    data, state = await asyncio.to_thread(parity_fixture, kind)
    documents = deepcopy(data["unified_orders"])
    for document in documents:
        document["raw_by_source"]["salla_direct"]["items"].append({
            "id": "display-only", "description": "synthetic unused item payload" * 8000,
        })
    # Ensure the identity witnesses are on different encrypted pages.
    if len(documents) == 1:
        documents.append({"user_id": "owner", "order_number": "old-order",
                          "raw_by_source": {"salla_direct": {
                              "id": "old-order", "reference_id": "old-order",
                              "created_at": "2020-01-01T00:00:00Z", "items": []}}})
    data["unified_orders"] = documents
    database = HardBoundaryDB(deepcopy(data))
    before = deepcopy(database.data)
    expected = await sources.collect_sources(database, "owner", START, NOW, operational_state=state)
    original_reader, original_page, original_stage = sources.refresh_source_rows, pages.OrderPages._page, sources.refresh_stage
    parent, reads, stage = pages.OrderPages("owner"), Counter(), [None]
    for document in documents:
        if document.get("user_id") == "owner":
            await parent.append(document)
    assert parent.finish() is parent

    async def reader(db, owner, name):
        return parent if name == "unified_orders" else await original_reader(db, owner, name)

    def counted_page(self, index):
        if self is parent:
            reads[stage[0]] += 1
        return original_page(self, index)

    @contextmanager
    def observed_stage(name):
        previous, stage[0] = stage[0], name
        try:
            with original_stage(name):
                yield
        finally:
            stage[0] = previous

    monkeypatch.setattr(sources, "refresh_source_rows", reader)
    monkeypatch.setattr(pages.OrderPages, "_page", counted_page)
    monkeypatch.setattr(sources, "refresh_stage", observed_stage)
    try:
        actual = await sources.collect_sources(database, "owner", START, NOW, operational_state=state)
        assert actual == expected
        if state is not None:
            assert reconcile(state, actual, NOW) == reconcile(state, expected, NOW)
        assert database.data == before
        assert reads["source_delivery_history"] == 0, dict(reads)
    finally:
        parent.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", ["LOOKUP_INPUT_BYTES", "LOOKUP_STORED_BYTES"])
async def test_optional_view_capacity_falls_back_without_losing_financial_rows(monkeypatch, limit):
    documents = [{"user_id": "owner", "raw_by_source": {"salla_direct": {
        "id": str(index), "reference_id": "duplicate" if index < 2 else str(index),
        "shipments": [{"id": "shared", "tracking_number": "shared-waybill"}],
        "items": [{"amount": "123.45", "quantity": 7}],
    }}} for index in range(3)]
    parent = pages.OrderPages("owner")
    try:
        for document in documents:
            await parent.append(document)
        parent.finish()
        monkeypatch.setattr(pages, limit, 1)
        raw = await asyncio.to_thread(pages.RawOrders, parent, prepare_lookups=True)
        assert raw.lookup_rows is parent
        assert raw.by_number == {"2": 2}
        assert raw.numbers["duplicate"] == 2
        assert list(raw) == [document["raw_by_source"]["salla_direct"] for document in documents]
        assert not parent.derived_pages
    finally:
        parent.close()


@pytest.mark.asyncio
async def test_owned_encrypted_view_closes_with_parent_and_keeps_full_input(monkeypatch):
    documents = [{"user_id": "owner", "salla_shipping_current": {"shipment_id": index},
        "raw_by_source": {"salla_direct": {"id": index, "reference_id": index,
            "payment": {"method": "mada", "malformed": [False, None]},
            "shipments": [False, {"id": index}], "status": {"customized": None},
            "items": [{"description": "synthetic full financial evidence" * 1000}]}}}
        for index in (1, 2, 3)]
    parent = pages.OrderPages("owner")
    try:
        for document in documents:
            await parent.append(document)
        parent.finish()
        raw = await asyncio.to_thread(pages.RawOrders, parent, prepare_lookups=True)
        assert isinstance(raw.lookup_rows, pages.OrderPages)
        view = raw.lookup_rows
        assert view.raw_size < parent.raw_size / 10
        projected = list(view)
        assert [row["raw_by_source"]["salla_direct"]["payment"] for row in projected] == [
            row["raw_by_source"]["salla_direct"]["payment"] for row in documents]
        assert list(parent) == documents
        handle = view.file
        handle.seek(0)
        assert b"synthetic full financial evidence" not in handle.read()
    finally:
        parent.close()
    assert handle.closed and view.file is None


@pytest.mark.asyncio
async def test_cancelled_preparation_keeps_view_under_parent_cleanup(monkeypatch):
    parent = pages.OrderPages("owner")
    for index in range(3):
        await parent.append({"user_id": "owner", "raw_by_source": {
            "salla_direct": {"id": index, "reference_id": index}}})
    parent.finish()
    original = pages.OrderPages.append_in_worker
    def interrupted(self, row):
        original(self, row)
        if len(self) == 3:
            raise asyncio.CancelledError
    monkeypatch.setattr(pages.OrderPages, "append_in_worker", interrupted)
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.to_thread(pages.RawOrders, parent, prepare_lookups=True)
        assert len(parent.derived_pages) == 1
        handle = parent.derived_pages[0].file
    finally:
        parent.close()
    assert handle.closed
