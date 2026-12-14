"""Synthetic tests for an isolated, owner-only, read-only legacy GL expense probe."""
import asyncio
from copy import deepcopy

import pytest

import operational_monitor_one_legacy_expense_gl as probe

OWNER = "expense-owner"
MV = "expense-2026-001"
GROUP = "legacy-expense-group-001"


def movement(**updates):
    doc = {
        "user_id": OWNER, "id": MV, "movement_type": "general_expense",
        "status": "posted", "ledger_txn_group_id": GROUP,
        "ledger_idempotency_key": "iter245:" + MV,
        "category_id": "expenses-rent", "supplier_id": None,
        "total_amount": 150.25, "paid_amount": 150.25,
        "remaining_amount": 0.0, "paid_from_account_id": "bank-a",
        "doc_date": "2026-12-14",
        "custody_employee_id": None, "pay_source": "bank",
        "customer_phone": "PRIVATE_CUSTOMER_PHONE",
        "doc_number": "PRIVATE_DOCUMENT_NUMBER",
    }
    doc.update(updates)
    return doc


def leg(id, role, side, entity_type, entity_id, amount, sub=None, extra=None):
    metadata = {
        "iter": "iter246d", "txn_type": "general_expense",
        "movement_type": "general_expense", "movement_id": MV,
        "idempotency_key": "iter245:" + MV, "leg": role,
        "supplier_name": "PRIVATE_SUPPLIER_NAME",
    }
    metadata.update(extra or {})
    return {
        "id": id, "user_id": OWNER, "txn_group_id": GROUP,
        "entry_type": "expense_record", "status": "posted",
        "currency": "SAR", "side": side, "entity_type": entity_type,
        "entity_id": entity_id, "amount": amount, "sub_account": sub,
        "metadata": metadata, "reverses_entry_id": None,
        "reversed_by_entry_id": None,
    }


def bank_legs():
    return [
        leg("gl-debit", "expense", "debit", "expense_category", "expenses-rent", 150.25),
        leg("gl-cash", "cash", "credit", "bank", "bank-a", 150.25,
            sub="main", extra={"source": "account_transaction_double_write"}),
    ]


def partial_legs():
    return [
        leg("gl-debit", "expense", "debit", "expense_category", "expenses-rent", 150.25),
        leg("gl-cash", "cash", "credit", "bank", "bank-a", 50.25,
            sub="main", extra={"source": "account_transaction_double_write"}),
        leg("gl-payable", "payable", "credit", "supplier", "supplier-a",
            100.0, sub="payable"),
    ]


class Cursor:
    def __init__(self, collection, rows):
        self.collection, self.rows, self.limit_value = collection, rows, None

    def limit(self, value):
        self.limit_value = value
        return self

    async def to_list(self, value):
        assert value == self.limit_value == probe.MAX_LEGS + 1
        self.collection.queries.append(("to_list", value))
        self.collection.read_count += 1
        return deepcopy(self.rows[:value])


class Source:
    def __init__(self, row):
        self.row = row
        self.queries = []
        self.read_count = 0
        self.change_on_second = False

    async def find_one(self, query, projection, *, max_time_ms):
        self.queries.append(("find_one", deepcopy(query), projection, max_time_ms))
        self.read_count += 1
        row = deepcopy(self.row)
        if row is not None and query.get("user_id") != row.get("user_id"):
            return None
        if self.change_on_second and self.read_count == 2:
            row["total_amount"] = 149.25
        return row


class Ledger:
    def __init__(self, rows):
        self.rows = rows
        self.queries = []
        self.read_count = 0
        self.change_on_second = False

    def find(self, query, projection, *, max_time_ms):
        self.queries.append(("find", deepcopy(query), projection, max_time_ms))
        rows = [
            x for x in self.rows if x["user_id"] == query["user_id"]
            and x["txn_group_id"] == query["txn_group_id"]
        ]
        if self.change_on_second and self.read_count:
            rows = deepcopy(rows)
            rows[0]["amount"] = 149.25
        return Cursor(self, rows)


def bank_cash(**changes):
    row = {
        "id": "bank-payment-cash-001", "user_id": OWNER,
        "peer_movement_id": MV, "account_id": "bank-a", "amount": 150.25,
        "transaction_date": "2026-12-14", "direction": "out",
        "transaction_type": "general_expense", "notes": "PRIVATE_BANK_MESSAGE",
    }
    row.update(changes)
    return row


class CashCursor:
    def __init__(self, cash, rows):
        self.cash, self.rows, self.max = cash, rows, None

    def limit(self, value):
        self.max = value
        return self

    async def to_list(self, count):
        assert self.max == count == probe.MAX_CASH_ROWS + 1
        self.cash.read_count += 1
        return deepcopy(self.rows[:count])


class CashCollection:
    def __init__(self, rows):
        self.rows, self.queries = rows, []
        self.read_count = 0
        self.change_on_second = False

    def find(self, query, projection, *, max_time_ms):
        self.queries.append((deepcopy(query), deepcopy(projection), max_time_ms))
        rows = [x for x in self.rows if x["user_id"] == query["user_id"]
                and x["peer_movement_id"] == query["peer_movement_id"]]
        if self.change_on_second and self.read_count:
            rows = deepcopy(rows)
            rows[0]["amount"] = 1.25
        return CashCursor(self, rows)


class DB:
    def __init__(self, source=None, ledger=None, cash_rows=None):
        self.source = Source(movement() if source is None else source)
        self.ledger = Ledger(bank_legs() if ledger is None else ledger)
        self.cash = CashCollection([bank_cash()] if cash_rows is None else cash_rows)
        self.names = []

    def __getitem__(self, name):
        self.names.append(name)
        return {probe.SOURCE: self.source, probe.GL: self.ledger,
                probe.CASH: self.cash}[name]


async def inspect(db, auth=None, *, owner=OWNER, bound=OWNER, invoice=MV):
    if auth is None:
        async def auth():
            return OWNER
    return await probe.read_one_legacy_general_expense_gl(
        db, owner_id=owner, bound_owner_id=bound,
        authorize_owner=auth, movement_id=invoice,
    )


def enabled(monkeypatch):
    monkeypatch.setenv(probe.FLAG, "1")


def test_default_off_never_authorizes_or_reads(monkeypatch):
    monkeypatch.delenv(probe.FLAG, raising=False)
    db = DB()
    called = []
    async def auth():
        called.append(True)
        return OWNER
    result = asyncio.run(inspect(db, auth))
    assert result["enabled"] is False
    assert result["source_reads_performed"] is False
    assert db.names == called == []


def test_cash_expense_balanced_source_linked_group_is_partial_not_sealed(monkeypatch):
    enabled(monkeypatch)
    db = DB()
    result = asyncio.run(inspect(db))
    assert result["status"] == "verified_partial"
    assert result["one_legacy_group_shape_matched"] is True
    assert result["sealed_journal_verified"] is False
    assert result["coverage"] == "partial" and result["count"] is None
    assert result["committed_gl_full_inventory_verified"] is False
    assert result["financial_posting_performed"] is False
    assert result["writes_performed"] is False
    assert db.names == [probe.SOURCE, probe.GL, probe.SOURCE, probe.GL]
    assert db.source.queries[0][1] == {
        "user_id": OWNER, "id": MV, "movement_type": "general_expense",
    }
    assert db.ledger.queries[0][1] == {
        "user_id": OWNER, "txn_group_id": GROUP,
    }
    assert db.source.queries[0][2] == probe.SOURCE_FIELDS
    assert db.ledger.queries[0][2] == probe.LEG_FIELDS
    assert "metadata" not in probe.LEG_FIELDS
    assert "metadata.doc_number" not in probe.LEG_FIELDS
    assert "metadata.supplier_id" not in probe.LEG_FIELDS
    assert "metadata.custody_employee_name" not in probe.LEG_FIELDS


def test_partial_cash_and_supplier_payable_matches(monkeypatch):
    enabled(monkeypatch)
    db = DB(source=movement(
        paid_amount=50.25, remaining_amount=100.0, supplier_id="supplier-a",
    ), ledger=partial_legs())
    result = asyncio.run(inspect(db))
    assert result["status"] == "verified_partial"


def test_employee_custody_expense_matches_with_no_bank_leg(monkeypatch):
    enabled(monkeypatch)
    debit = bank_legs()[0]
    credit = leg(
        "gl-custody", "custody", "credit", "employee", "employee-a",
        150.25, sub="custody", extra={"pay_source": "custody"},
    )
    db = DB(source=movement(
        paid_from_account_id=None, custody_employee_id="employee-a",
        pay_source="custody",
    ), ledger=[debit, credit])
    result = asyncio.run(inspect(db))
    assert result["one_legacy_group_shape_matched"] is True


@pytest.mark.parametrize("mutation", [
    lambda rows: rows[1].update(amount=140.25),
    lambda rows: rows[1].update(status="reversed"),
    lambda rows: rows[1].update(reversed_by_entry_id="rev-001"),
    lambda rows: rows[1].update(user_id="other-owner"),
    lambda rows: rows[0]["metadata"].update(movement_id="someone-else"),
    lambda rows: rows[1]["metadata"].update(source="fake"),
    lambda rows: rows[1].update(side="debit"),
    lambda rows: rows[1].update(txn_group_id="different"),
])
def test_mismatch_tamper_or_reversal_is_review_not_missing(monkeypatch, mutation):
    enabled(monkeypatch)
    rows = bank_legs()
    mutation(rows)
    result = asyncio.run(inspect(DB(ledger=rows)))
    assert result["status"] == "needs_review"
    assert result["one_legacy_group_shape_matched"] is False
    assert "not_posted" not in repr(result)


def test_group_id_without_gl_is_not_proof_of_missing_posting(monkeypatch):
    enabled(monkeypatch)
    result = asyncio.run(inspect(DB(ledger=[])))
    assert result["status"] == "needs_review" and result["count"] is None
    assert result["committed_gl_full_inventory_verified"] is False


def test_writer_failed_source_is_not_replayed_or_even_gl_scanned(monkeypatch):
    enabled(monkeypatch)
    db = DB(source=movement(status="ledger_failed", ledger_txn_group_id=None))
    result = asyncio.run(inspect(db))
    assert result["status"] == "needs_review"
    assert db.names == [probe.SOURCE]


def test_invalid_owner_binding_fails_without_any_query(monkeypatch):
    enabled(monkeypatch)
    db = DB()
    with pytest.raises(ValueError, match="binding"):
        asyncio.run(inspect(db, owner="other", bound=OWNER))
    assert db.names == []


def test_explicit_foreign_owner_cannot_query_this_owners_invoice(monkeypatch):
    enabled(monkeypatch)
    db = DB()
    foreign = "foreign-owner"
    async def foreign_auth():
        return foreign
    result = asyncio.run(inspect(db, foreign_auth, owner=foreign, bound=foreign))
    assert result["status"] == "source_unavailable"
    assert db.names == [probe.SOURCE]
    assert result["one_legacy_group_shape_matched"] is False


def test_revocation_after_gl_read_aborts(monkeypatch):
    enabled(monkeypatch)
    db = DB()
    checks = []
    async def auth():
        checks.append(True)
        return OWNER if len(checks) == 1 else "revoked"
    with pytest.raises(ValueError, match="revoked"):
        asyncio.run(inspect(db, auth))
    assert len(checks) == 2
    assert db.names == [probe.SOURCE, probe.GL]


@pytest.mark.parametrize("changed", ["source", "ledger"])
def test_source_or_gl_changed_during_read_fails_closed(monkeypatch, changed):
    enabled(monkeypatch)
    db = DB()
    if changed == "source":
        db.source.change_on_second = True
    else:
        db.ledger.change_on_second = True
    with pytest.raises(ValueError, match="changed"):
        asyncio.run(inspect(db))


def test_private_supplier_bank_and_movement_ids_never_return(monkeypatch):
    enabled(monkeypatch)
    result = asyncio.run(inspect(DB()))
    payload = repr(result)
    for sensitive in (
        MV, GROUP, "PRIVATE_CUSTOMER_PHONE", "PRIVATE_DOCUMENT_NUMBER",
        "PRIVATE_SUPPLIER_NAME", "expenses-rent", "bank-a", "150.25",
    ):
        assert sensitive not in payload


def test_reject_unbounded_gl_ledger(monkeypatch):
    enabled(monkeypatch)
    db = DB(ledger=bank_legs() + [
        leg("extra-" + str(n), "expense", "debit", "expense_category",
            "expenses-rent", 1)
        for n in range(probe.MAX_LEGS)
    ])
    with pytest.raises(ValueError, match="bounded"):
        asyncio.run(inspect(db))


def test_explicit_bank_cash_mirror_matches_original_source_and_gl(monkeypatch):
    enabled(monkeypatch)
    monkeypatch.setenv(probe.CASH_FLAG, "1")
    db = DB()
    out = asyncio.run(inspect(db))
    assert out["status"] == "verified_partial"
    assert out["one_legacy_group_shape_matched"] is True
    assert out["one_bank_cash_mirror_checked"] is True
    assert out["one_bank_cash_mirror_matched"] is True
    assert out["bank_statement_or_balance_verified"] is False
    assert db.names == [
        probe.SOURCE, probe.GL, probe.CASH,
        probe.SOURCE, probe.GL, probe.CASH,
    ]
    assert db.cash.queries == [
        ({"user_id": OWNER, "peer_movement_id": MV}, probe.CASH_FIELDS, 1500)
    ] * 2
    for secret in ("PRIVATE_BANK_MESSAGE", MV, GROUP, "150.25", "bank-a"):
        assert secret not in repr(out)


@pytest.mark.parametrize("rows", [
    [],
    [bank_cash(amount=150.20)],
    [bank_cash(account_id="other-bank")],
    [bank_cash(direction="in")],
    [bank_cash(transaction_date="2026-12-13")],
    [bank_cash(), bank_cash(id="another-bank-mirror")],
])
def test_missing_changed_or_duplicate_original_bank_cash_is_review_only(monkeypatch, rows):
    enabled(monkeypatch)
    monkeypatch.setenv(probe.CASH_FLAG, "1")
    out = asyncio.run(inspect(DB(cash_rows=rows)))
    assert out["status"] == "needs_review"
    assert out["one_legacy_group_shape_matched"] is True
    assert out["one_bank_cash_mirror_checked"] is True
    assert out["one_bank_cash_mirror_matched"] is False
    assert out["reason_code"] == "legacy_expense_cash_mirror_unverified"
    assert "not_posted" not in repr(out)


def test_cash_double_write_probe_still_disabled_without_second_switch(monkeypatch):
    enabled(monkeypatch)
    monkeypatch.delenv(probe.CASH_FLAG, raising=False)
    db = DB(cash_rows=[])
    result = asyncio.run(inspect(db))
    assert result["status"] == "verified_partial"
    assert result["one_bank_cash_mirror_checked"] is False
    assert db.cash.read_count == 0
    assert probe.CASH not in db.names


def test_optional_cash_mirror_rejects_changed_original_during_read(monkeypatch):
    enabled(monkeypatch)
    monkeypatch.setenv(probe.CASH_FLAG, "1")
    db = DB()
    db.cash.change_on_second = True
    with pytest.raises(ValueError, match="cash mirror changed"):
        asyncio.run(inspect(db))
    assert db.cash.read_count == 2


def test_optional_cash_mirror_rejects_oversized_original_source(monkeypatch):
    enabled(monkeypatch)
    monkeypatch.setenv(probe.CASH_FLAG, "1")
    db = DB(cash_rows=[
        bank_cash(id=f"cash-{i}") for i in range(probe.MAX_CASH_ROWS + 1)
    ])
    with pytest.raises(ValueError, match="outside bounded range"):
        asyncio.run(inspect(db))


def test_cash_mirror_off_for_employee_custody_even_when_enabled(monkeypatch):
    enabled(monkeypatch)
    monkeypatch.setenv(probe.CASH_FLAG, "1")
    debit = bank_legs()[0]
    credit = leg("gl-custody", "custody", "credit", "employee",
                 "employee-a", 150.25, sub="custody",
                 extra={"pay_source": "custody"})
    db = DB(source=movement(paid_from_account_id=None,
                            custody_employee_id="employee-a",
                            pay_source="custody"), ledger=[debit, credit])
    result = asyncio.run(inspect(db))
    assert result["status"] == "verified_partial"
    assert result["one_bank_cash_mirror_checked"] is False
    assert probe.CASH not in db.names
