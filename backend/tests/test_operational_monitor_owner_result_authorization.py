"""Every one-record observer must authorize after its final evidence read.

Reuse existing synthetic source contracts. Revoke the owning permission only
after a selected asynchronous read returns; never stub the observer or its
authorization decision. No Mongo connection or financial writer is used.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from functools import cache
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest


CONTRACTS = {
    "operational": (
        "driver_receipt_effect", "stubs", "read_one_approved_operational_driver_receipt",
        "review_id", "REVIEW", ("REVIEWS", "RECEIPTS", "EVENTS"),
    ),
    "legacy": (
        "legacy_expense_gl", None, "read_one_legacy_general_expense_gl",
        "movement_id", "MV", ("SOURCE", "GL", "CASH"),
    ),
    "manual": (
        "manual_driver_receipt", "mock_originals", "read_one_durable_manual_courier_receipt",
        "review_id", "REVIEW", ("REVIEWS", "EVENTS"),
    ),
    "native": (
        "native_driver_receipt_v2", "stubs", "read_one_native_approved_courier_receipt_v2",
        "review_id", "REVIEW", ("REVIEWS", "RECEIPTS", "EVENTS", "BANK"),
    ),
    "vat": (
        "native_input_vat_journal", "native_stubs", "read_one_native_input_vat_journal",
        "invoice_id", "INVOICE_ID", ("INVOICES", "SESSIONS"),
    ),
    "supplier": (
        "supplier_payment_gl", "native", "read_one_native_supplier_payment_gl",
        "operation_id", "OP", ("OPERATIONS",),
    ),
}
CASES = {
    "operational_bank": ("operational", {"method": "bank_transfer"}, "verified_partial"),
    "operational_pos": ("operational", {"method": "card_terminal"}, "verified_partial"),
    "legacy": ("legacy", {}, "verified_partial"),
    "legacy_cash": ("legacy", {}, "verified_partial"),
    "manual_queued": ("manual", {"mode": "queued"}, "awaiting_execution"),
    "manual_pending": ("manual", {"mode": "pending_accounting"}, "needs_review"),
    "manual_bank": ("manual", {"mode": "posted", "method": "bank_transfer"}, "verified_partial"),
    "manual_pos": ("manual", {"mode": "posted", "method": "card_terminal"}, "verified_partial"),
    "native_bank": ("native", {"method": "bank_transfer"}, "verified_partial"),
    "native_pos": ("native", {"method": "card_terminal"}, "verified_partial"),
    "vat": ("vat", {}, "verified"),
    "supplier": ("supplier", {}, "verified"),
}
EARLY_CASES = [
    ("operational_bank", "missing_source", "source_unavailable"),
    ("operational_bank", "not_finalized", "needs_review"),
    ("operational_bank", "missing_link", "needs_review"),
    ("legacy", "missing_source", "source_unavailable"),
    ("legacy", "not_finalized", "needs_review"),
    ("legacy", "missing_link", "needs_review"),
    ("manual_queued", "missing_source", "source_unavailable"),
    ("manual_queued", "missing_link", "needs_review"),
    ("manual_queued", "missing_event", "needs_review"),
    ("native_bank", "missing_source", "source_unavailable"),
    ("native_bank", "not_finalized", "needs_review"),
    ("native_bank", "missing_link", "needs_review"),
    ("vat", "missing_source", "source_unavailable"),
    ("vat", "wrong_tax", "source_unavailable"),
    ("vat", "not_finalized", "awaiting_approval"),
    ("vat", "missing_link", "needs_review"),
    ("vat", "missing_session", "source_unavailable"),
    ("supplier", "missing_source", "source_unavailable"),
    ("supplier", "not_finalized", "needs_review"),
    ("supplier", "missing_link", "needs_review"),
]


@cache
def fixture_module(suffix):
    path = Path(__file__).with_name("test_operational_monitor_one_" + suffix + ".py")
    spec = importlib.util.spec_from_file_location("_owner_result_fixture_" + suffix, path)
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    return fixture


def build_case(monkeypatch, name):
    kind, options, expected = CASES[name]
    suffix, install, reader, key, identity, collections = CONTRACTS[kind]
    fixture = fixture_module(suffix)
    db = fixture.DB(**options)
    if install:
        getattr(fixture, install)(monkeypatch)
    probe = fixture.probe
    monkeypatch.setenv(probe.FLAG, "1")
    if kind == "legacy":
        if name == "legacy_cash":
            monkeypatch.setenv(probe.CASH_FLAG, "1")
        else:
            monkeypatch.delenv(probe.CASH_FLAG, raising=False)
    sources = {key: db[getattr(probe, key)] for key in collections}
    return SimpleNamespace(
        kind=kind, name=name, fixture=fixture, probe=probe, db=db,
        reader=getattr(probe, reader), owner=fixture.OWNER,
        identity={key: getattr(fixture, identity)}, sources=sources,
        source=sources[collections[0]], expected=expected,
    )


def saved_data(case):
    return {
        "collections": {
            name: {key: deepcopy(getattr(collection, key))
                   for key in ("row", "rows", "items", "doc")
                   if hasattr(collection, key)}
            for name, collection in case.sources.items()
        },
        "state": deepcopy(getattr(case.db, "state", None)),
        "journal": deepcopy(getattr(case.db, "journal", None)),
    }


def source_row(collection):
    for key in ("row", "doc"):
        if hasattr(collection, key):
            return getattr(collection, key)
    for key in ("rows", "items"):
        if hasattr(collection, key):
            return getattr(collection, key)[0]
    raise AssertionError("synthetic source collection has no saved row")


def empty_source(collection):
    for key in ("row", "doc"):
        if hasattr(collection, key):
            setattr(collection, key, None)
            return
    for key in ("rows", "items"):
        if hasattr(collection, key):
            setattr(collection, key, [])
            return
    raise AssertionError("synthetic source collection cannot be emptied")


def prepare_early(case, scenario):
    source = case.source
    if scenario == "missing_source":
        empty_source(source)
    elif scenario == "not_finalized":
        source_row(source)["status"] = "pending"
    elif scenario == "missing_link":
        field = {
            "operational": "operational_event_id",
            "legacy": "ledger_txn_group_id",
            "manual": "manual_approval_event_id",
            "native": "financial_txn_group_id",
            "vat": "mz2_txn_group_id",
            "supplier": "txn_group_id",
        }[case.kind]
        source_row(source)[field] = None
    elif scenario == "wrong_tax":
        source_row(source)["purchase_tax"]["treatment"] = "EXEMPT"
    elif scenario == "missing_event":
        source = case.sources["EVENTS"]
        empty_source(source)
    elif scenario == "missing_session":
        source = case.sources["SESSIONS"]
        empty_source(source)
    else:
        raise AssertionError("unknown early-result scenario")
    return source


def observe_async_read(monkeypatch, target, method, revoke, number):
    original = getattr(target, method)
    reads = 0

    async def observed(*args, **kwargs):
        nonlocal reads
        result = await original(*args, **kwargs)
        reads += 1
        if reads == number:
            revoke()
        return result

    monkeypatch.setattr(target, method, observed)


def observe_collection(monkeypatch, collection, revoke, number):
    if hasattr(collection, "find_one"):
        observe_async_read(monkeypatch, collection, "find_one", revoke, number)
        return
    original = collection.find
    reads = 0

    class Cursor:
        def __init__(self, cursor):
            self.cursor = cursor

        def limit(self, count):
            self.cursor = self.cursor.limit(count)
            return self

        async def to_list(self, *args, **kwargs):
            nonlocal reads
            result = await self.cursor.to_list(*args, **kwargs)
            reads += 1
            if reads == number:
                revoke()
            return result

    def find(*args, **kwargs):
        return Cursor(original(*args, **kwargs))

    monkeypatch.setattr(collection, "find", find)


def observe_final_read(monkeypatch, case, revoke):
    if case.kind == "legacy":
        observe_collection(monkeypatch, case.sources[
            "CASH" if case.name == "legacy_cash" else "GL"
        ], revoke, 2)
    elif case.kind == "vat":
        observe_collection(monkeypatch, case.sources["SESSIONS"], revoke, 2)
    elif case.kind in ("supplier", "native"):
        observe_async_read(
            monkeypatch, sys.modules["accounting_ledger_v2"],
            "has_bounded_journal_reversal_v2", revoke, 2,
        )
    elif case.name in ("manual_queued", "manual_pending"):
        observe_collection(monkeypatch, case.sources["EVENTS"], revoke, 2)
    else:
        observe_async_read(
            monkeypatch, sys.modules["operational_financial_position_state"],
            "read_financial_position_state", revoke, 2,
        )


def authorization(case, grant, failure):
    async def authorize():
        if grant["active"]:
            return case.owner
        if failure == "unavailable":
            raise TimeoutError("synthetic authorization unavailable")
        return "revoked"
    return authorize


async def invoke(case, authorize):
    return await case.reader(
        case.db, owner_id=case.owner, bound_owner_id=case.owner,
        authorize_owner=authorize, **case.identity,
    )


@pytest.mark.parametrize("failure", ["revoked", "unavailable"])
@pytest.mark.parametrize("name,scenario,status", EARLY_CASES,
                         ids=[f"{name}-{scenario}" for name, scenario, _ in EARLY_CASES])
def test_early_source_result_requires_current_owner(monkeypatch, name, scenario, status, failure):
    case = build_case(monkeypatch, name)
    final_source = prepare_early(case, scenario)
    before = saved_data(case)
    grant = {"active": True}
    authorize = authorization(case, grant, failure)
    assert asyncio.run(invoke(case, authorize))["status"] == status
    observe_collection(monkeypatch, final_source,
                       lambda: grant.update(active=False), 1)
    error = TimeoutError if failure == "unavailable" else ValueError
    with pytest.raises(error, match="unavailable" if failure == "unavailable" else "revoked"):
        asyncio.run(invoke(case, authorize))
    assert saved_data(case) == before


@pytest.mark.parametrize("failure", ["revoked", "unavailable"])
@pytest.mark.parametrize("name", CASES)
def test_final_evidence_result_requires_current_owner(monkeypatch, name, failure):
    case = build_case(monkeypatch, name)
    before = saved_data(case)
    grant = {"active": True}
    authorize = authorization(case, grant, failure)
    assert asyncio.run(invoke(case, authorize))["status"] == case.expected
    observe_final_read(monkeypatch, case, lambda: grant.update(active=False))
    error = TimeoutError if failure == "unavailable" else ValueError
    with pytest.raises(error, match="unavailable" if failure == "unavailable" else "revoked"):
        asyncio.run(invoke(case, authorize))
    assert saved_data(case) == before
