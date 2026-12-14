"""Payment, later additions and statement fees remain separate journal events."""
from copy import deepcopy
from decimal import Decimal

import pytest

from operational_balance_access import AccessPolicy
from operational_balance_service import report
from operational_balance_workspace import ledger_items, _index_ledger_sources
from operational_order_payment_events import entries
from test_operational_statement_payment import state, sources, statement, calculate, NOW


def inputs(total="100.00", provider="salla", documents=(), *, paid=None):
    value = sources(list(documents), total=total)
    payment = value["orders"][0]["payment"]
    page = payment["order_page_balance"]
    page.update(provider=provider, recognition_basis="order_page_paid_v1", business_date_basis="order_creation_date",
                order_created_at=value["orders"][0]["created_at"])
    payment.update(provider=provider, currency="SAR", cancelled="0", refunds=[])
    if paid:
        page.update(paid=paid, remaining=format(Decimal(total)-Decimal(paid), ".2f"),
                    recognition_basis="order_page_increment_v1")
    return value


def rows(value, provider="salla", *, indexed=False):
    resource = {"kind": "provider", "id": provider, "currency": "SAR", "name": provider,
                "access": {"movements": "all", "balance": True}}
    policy = AccessPolicy({"id": "owner"}, "owner", True, True, 1, (), [])
    computed = report(value, provider_balances_net=True)
    source = _index_ledger_sources(value, computed, [resource])["provider", provider, "SAR"] if indexed else None
    return ledger_items(value, computed, resource, policy, sources=source)


def balance(value, provider="salla"):
    return next(row for row in report(value, provider_balances_net=True)["details"]["provider_balances"]["SAR"]
                if row["provider"] == provider)


def net(rows):
    return sum((Decimal(row["amount"]) * (1 if row["side"] == "for_us" else -1) for row in rows), Decimal(0))


def original_statement_for_receipt(provider):
    from test_operational_balance_statement_intake import content, workbook, sale
    if provider == 'emkan':
        from test_operational_balance_emkan_statement_fees import original
        return original()
    if provider == 'salla':
        return content(workbook('salla', [['91001', 88.88, 'مدى', 7.70, 81.18, 1.15, 80.03]]))
    if provider == 'tabby':
        return content(workbook('tabby', [sale(**{'Order Number': '91001',
            'Sale/Refund Date': '2026-11-03', 'Order Amount': 88.88,
            'Refundable Commission': 8.85, 'Non Refundable Commission': 0, 'Fixed Fee': 0,
            'Total Fee': 8.85, 'VAT Amount': 0, 'VAT Rate': 0,
            'Total Deduction': 8.85, 'Transferred amount': 80.03})]))
    return content(workbook('tamara', [['03/11/2026', 'synthetic-original-provider-order',
        '91001', None, 'PAY_BY_INSTALMENTS', 'partially_captured', 'SAR', 88.88,
        'Captured', 88.88, '03/11/2026', 0, 0, 8.85, 8.85, 0, 80.03, 4]]))


def named_inputs(total, provider, number='91001'):
    value = inputs(total, provider)
    value['orders'][0]['order_number'] = number
    value['orders'][0]['payment']['order_page_balance']['order_number'] = number
    return value


@pytest.mark.asyncio
@pytest.mark.parametrize('original_provider,later_provider', [
    ('emkan', 'tabby'), ('salla', 'tabby'), ('tabby', 'salla'), ('tamara', 'salla'),
])
async def test_late_original_statement_matches_its_immutable_receipt_after_another_platform_payment(original_provider, later_provider):
    from operational_balance_store import read
    from operational_provider_statement_fees import commission_entries
    from operational_provider_statement_intake import normalize_statement
    from test_operational_balance_statement_reconciliation import client_for, upload
    first = calculate(state(), named_inputs('88.88', original_provider))
    fresh = calculate(first, named_inputs('100.88', later_provider))
    receipts = deepcopy(entries(fresh, 'order-one'))
    assert [(r['provider'], r['amount']) for r in receipts] == [(original_provider, '88.88'), (later_provider, '12.00')]
    raw = original_statement_for_receipt(original_provider)
    source, = normalize_statement(raw)['rows']
    assert source['blockers'] == [] and source['principal_amount'] == '88.88'
    db, client = await client_for(fresh)
    async with client:
        response = await upload(client, raw, request='original-file-arrives-later')
        assert response.status_code == 200, response.text
        assert response.json()['counts']['matched'] == 1, response.text
        saved = await read(db, 'owner')
        commission, = commission_entries(saved)
        assert (commission['party_id'], commission['amount']) == (original_provider, '8.85')
        assert commission['covered_payment_id'] == receipts[0]['id']
        assert entries(saved, 'order-one') == receipts
        assert saved['engine']['facts'] == fresh['engine']['facts']
        assert saved['engine']['obligations'] == fresh['engine']['obligations']
        assert saved['movements'] == fresh['movements'] and saved['openings'] == fresh['openings']
        assert rows(saved, original_provider, indexed=True) == rows(saved, original_provider)
        replay = await upload(client, raw, request='original-file-arrives-later')
        assert replay.status_code == 200 and replay.json()['replayed'] is True
        assert await read(db, 'owner') == saved


@pytest.mark.asyncio
async def test_another_orders_frozen_provider_does_not_authorize_the_statement_invoice():
    from operational_balance_store import read
    from operational_provider_statement_fees import commission_entries
    from test_operational_balance_statement_reconciliation import client_for, upload
    value = named_inputs('88.88', 'tabby')
    other = named_inputs('88.88', 'emkan', '91002')['orders'][0]
    other['id'] = 'order-two'
    other['payment']['order_page_balance']['order_id'] = 'order-two'
    value['orders'].append(other)
    booked = calculate(state(), value)
    assert entries(booked, 'order-one')[0]['provider'] == 'tabby'
    assert entries(booked, 'order-two')[0]['provider'] == 'emkan'
    db, client = await client_for(booked)
    async with client:
        response = await upload(client, original_statement_for_receipt('emkan'))
    assert response.status_code == 200, response.text
    row, = response.json()['rows']
    assert row['can_confirm'] is False and row['allowed_actions'] == []
    assert row['reason_code'] == 'statement_provider_or_currency_conflict'
    saved = await read(db, 'owner')
    assert commission_entries(saved) == []
    assert saved['engine']['facts'] == booked['engine']['facts']
    assert saved['engine']['obligations'] == booked['engine']['obligations']
    assert saved['movements'] == booked['movements'] and saved['openings'] == booked['openings']


def test_order_principal_is_full_even_when_commission_terms_exist():
    source = inputs()
    source["provider_fee_settings"] = {"payment_methods": [
        {"name": "مدى", "commission_percent": 10, "fixed_fee": 1, "vat_percent": 15}]}
    value = calculate(state(), source)
    assert balance(value)["known_net"] == "100.00"
    assert balance(value)["estimated_fees"] == "0.00"
    assert [(row["amount"], row["reason"]) for row in rows(value)] == [("100.00", "provider_payment")]
    assert rows(value, indexed=True) == rows(value)


@pytest.mark.parametrize("provider", ["salla", "tabby", "tamara", "emkan", "paypal"])
def test_later_payment_appends_only_delta_to_actual_platform(provider):
    first = calculate(state(), inputs())
    original = deepcopy(entries(first, "order-one")[0])
    value = calculate(first, inputs("150.00", provider))
    assert entries(value, "order-one")[0] == original
    assert [(row["provider"], row["amount"]) for row in entries(value, "order-one")] == [("salla", "100.00"), (provider, "50.00")]
    assert net(rows(value)) == (Decimal(150) if provider == "salla" else Decimal(100))
    assert net(rows(value, provider)) == (Decimal(150) if provider == "salla" else Decimal(50))
    assert balance(value, provider)["known_gross"] == ("150.00" if provider == "salla" else "50.00")
    replay = calculate(value, inputs("150.00", provider))
    assert replay["engine"]["facts"] == value["engine"]["facts"]
    assert replay["engine"]["obligations"] == value["engine"]["obligations"]


def test_an_added_partial_payment_is_a_delta_after_the_original_full_payment():
    first = calculate(state(), inputs())
    value = calculate(first, inputs("200.00", "tabby", paid="150.00"))
    assert [(row["provider"], row["amount"]) for row in entries(value, "order-one")] == [("salla", "100.00"), ("tabby", "50.00")]
    assert balance(value, "tabby")["known_net"] == "50.00"


@pytest.mark.parametrize("indexed", [False, True])
def test_upload_adds_actual_commission_without_reposting_principal_or_touching_cash(indexed):
    first = calculate(state(), inputs())
    original = deepcopy(entries(first, "order-one"))
    value = calculate(first, inputs(documents=[statement()]))
    assert entries(value, "order-one") == original
    assert value["engine"]["obligations"]["provider:order-one"]["confirmed"] == "100.00"
    journal = rows(value, indexed=indexed)
    assert {(row["amount"], row["reason"]) for row in journal} == {("100.00", "provider_payment"), ("3.45", "provider_commission")}
    assert next(row for row in journal if row["reason"] == "provider_commission")["order_number"] == "1001"
    assert net(journal) == Decimal("96.55") == Decimal(balance(value)["known_net"])
    assert not value["movements"] and not value["openings"]


def test_old_statement_prices_only_original_receipt_without_hiding_new_payment():
    document = statement()
    first = calculate(state(), inputs(documents=[document]))
    value = calculate(first, inputs("150.00", documents=[document]))
    assert [row["amount"] for row in entries(value, "order-one")] == ["100.00", "50.00"]
    assert balance(value)["known_gross"] == "150.00"
    assert balance(value)["actual_statement_fees"] == "3.45"
    assert Decimal(balance(value)["known_net"]) == Decimal("146.55") == net(rows(value))


def test_settlement_does_not_charge_commission_twice_or_add_a_bank_debit():
    value = calculate(state(), inputs(documents=[statement()]))
    value["movements"].append({"id": "settlement", "kind": "settlement", "party_type": "provider", "party_id": "salla",
        "currency": "SAR", "amount": "96.55", "actual_fee_amount": "3.45", "direction": "incoming",
        "bank_kind": "bank", "bank_id": "bank", "occurred_at": NOW, "actor_id": "owner",
        "allocations": [{"obligation_id": "provider:order-one", "amount": "100.00"}]})
    journal = rows(value)
    assert sum(row["reason"] == "provider_commission" for row in journal) == 1
    assert not any(row["reason"] == "settlement_fee" for row in journal)
    assert net(journal) == Decimal(0)
    assert rows(value, indexed=True) == journal
    provider = next(row for row in report(value, provider_balances_net=True)["parties"] if row["party_id"] == "salla")
    assert provider["outstanding_receivable"] == "0.00"
    assert report(value)["summary"]["actual_liquidity"] == "96.55"


def test_repeated_statement_and_refresh_replay_commission_once():
    doc = statement()
    first = calculate(state(), inputs(documents=[doc, deepcopy(doc)]))
    second = calculate(first, inputs(documents=[doc]))
    assert rows(second) == rows(first)
    assert len(rows(second)) == 2
    assert second["engine"]["facts"] == first["engine"]["facts"]


@pytest.mark.asyncio
async def test_actual_upload_endpoint_adds_fee_only_and_replays_without_a_gateway_reference():
    from operational_balance_store import read
    from test_operational_balance_statement_reconciliation import client_for, upload
    from test_operational_balance_statement_intake import content, workbook
    before = calculate(state(), inputs())
    db, client = await client_for(before)
    raw = content(workbook("salla", [["1001", 100, "مدى", 3.45, 96.55, 0, 96.55]]))
    async with client:
        response = await upload(client, raw)
        assert response.status_code == 200, response.text
        assert len(response.json()["applied_row_ids"]) == 1
        after = await read(db, "owner")
        assert entries(after, "order-one") == entries(before, "order-one")
        assert after["engine"]["obligations"] == before["engine"]["obligations"]
        assert after["movements"] == before["movements"] and after["openings"] == before["openings"]
        assert net(rows(after)) == Decimal("96.55")
        again = await upload(client, raw)
        assert again.status_code == 200 and again.json()["replayed"]
        assert rows(await read(db, "owner")) == rows(after)


def test_manual_additional_receipt_and_later_page_are_one_principal():
    from operational_customer_collection_effects import provider_recognition, collection_projection
    first = calculate(state(), inputs())
    first["customer_collections"] = [{"id": "manual", "status": "confirmed", "order_id": "order-one",
        "order_number": "1001", "destination_type": "provider", "destination_id": "salla", "currency": "SAR",
        "amount": "50.00", "reference": "manual-only", "paid_basis": "100.00", "destination_paid_basis": "100.00",
        "fee_mode": "new_transaction", "fee_amount": None, "fee_status": "pending"}]
    value = calculate(first, inputs("150.00"))
    assert provider_recognition(value, "order-one", "salla")["gross"] == Decimal(150)
    assert collection_projection(value, value["customer_collections"][0])["principal_delta"] == 0
    assert balance(value)["known_gross"] == "150.00"


def test_executed_refund_is_separate_from_immutable_payment_and_duplicate_refund_replays_once():
    first = calculate(state(), inputs(documents=[statement()]))
    source = inputs()
    refund = {"id": "executed-refund", "amount": "20.00", "status": "executed", "refunded_at": NOW}
    source["orders"][0]["payment"] = {"provider": "salla", "currency": "SAR", "gross": "100.00", "refunds": [refund, deepcopy(refund)]}
    value = calculate(first, source)
    assert entries(value, "order-one") == entries(first, "order-one")
    assert value["engine"]["obligations"]["provider:order-one"]["confirmed"] == "80.00"
    assert len([key for key in value["engine"]["facts"] if key.startswith("refund:")]) == 1
    assert net(rows(value)) == Decimal("76.55") == Decimal(balance(value)["known_net"])
    assert rows(value, indexed=True) == rows(value)
    replay = calculate(value, source)
    assert replay["engine"]["obligations"] == value["engine"]["obligations"]
    assert replay["engine"]["facts"] == value["engine"]["facts"]
    assert not replay["movements"]


def test_native_payment_currency_is_preserved_in_the_journal():
    source = inputs()
    order = source["orders"][0]
    order["currency"] = order["payment"]["currency"] = order["payment"]["order_page_balance"]["currency"] = "USD"
    value = calculate(state(), source)
    from operational_balance_workspace import ledger_items
    target = {"kind": "provider", "id": "salla", "currency": "USD", "name": "salla",
              "access": {"movements": "all", "balance": True}}
    policy = AccessPolicy({"id": "owner"}, "owner", True, True, 1, (), [])
    journal = ledger_items(value, report(value), target, policy)
    assert len(journal) == 1 and journal[0]["currency"] == "USD" and journal[0]["amount"] == "100.00"


def foreign_inputs(total="100.00"):
    source = inputs(total)
    order = source["orders"][0]
    order["currency"] = order["payment"]["currency"] = order["payment"]["order_page_balance"]["currency"] = "USD"
    order["customer_payment_sar"] = {"currency": "USD", "native": {"salla": total},
        "shares": {"salla": format(Decimal(total) * Decimal("3.75"), ".2f")}, "basis": "salla_order_fx"}
    return source


def accept_receipt_fee(value, receipt, fee):
    from operational_balance_store import digest
    from operational_provider_statement_fees import freeze_statement_fee_events
    event = {"event_key": "fee:" + receipt["id"], "provider": "salla", "order_id": "order-one", "kind": "capture",
        "native_currency": "USD", "principal_amount": receipt["amount"], "fee_net": fee, "fee_vat": "0.00", "fee_total": fee,
        "event_date": "2026-11-03", "date_precision": "day", "confirmation": "owner_approved",
        "accepted_at": "2026-11-10T12:00:00+00:00", "covered_event": {"kind": "fact", "id": receipt["id"],
            "fingerprint": digest(receipt), "amount": receipt["amount"], "financial_effect": "fee_only"},
        "source": {"statement_ref": "synthetic-week", "file_hash": "a" * 64, "row_fingerprint": digest(receipt["id"])}}
    value.setdefault("provider_statement_reconciliation", {}).setdefault("events", {})[event["event_key"]] = event
    freeze_statement_fee_events(value)


@pytest.mark.parametrize("indexed", [False, True])
@pytest.mark.parametrize("fee", [None, "1.00"])
def test_converted_refund_and_commission_use_the_same_basis_as_the_provider_balance(indexed, fee):
    from operational_provider_balance_sar import refresh_basis
    source = foreign_inputs()
    value = calculate(state(), source)
    refresh_basis(value, source["orders"], [])
    receipt = deepcopy(entries(value, "order-one")[0])
    if fee:
        accept_receipt_fee(value, receipt, fee)
    source["orders"][0]["payment"] = {"provider": "salla", "currency": "USD", "gross": "100.00",
        "refunds": [{"id": "R", "amount": "20.00", "status": "executed", "refunded_at": NOW}]}
    value = calculate(value, source)
    computed = report(value, provider_balances_sar=True, provider_balances_net=True)
    resource = {"kind": "provider", "id": "salla", "currency": "SAR", "name": "salla",
                "access": {"movements": "all", "balance": True}}
    policy = AccessPolicy({"id": "owner"}, "owner", True, True, 1, (), [])
    scoped = _index_ledger_sources(value, computed, [resource])["provider", "salla", "SAR"] if indexed else None
    journal = ledger_items(value, computed, resource, policy, sources=scoped)
    assert next(row for row in journal if row["reason"] == "provider_refund")["amount"] == "75.00"
    assert net(journal) == Decimal("296.25" if fee else "300.00")
    assert Decimal(next(row for row in computed["details"]["provider_balances"]["SAR"] if row["provider"] == "salla")["known_net"]) == net(journal)
    assert entries(value, "order-one")[0] == receipt and receipt["currency"] == "USD"


def test_converted_commission_entries_conserve_the_combined_cent_boundary():
    from operational_provider_balance_sar import refresh_basis
    value = state()
    for total in ("1.00", "2.00", "3.00"):
        source = foreign_inputs(total)
        value = calculate(value, source)
    refresh_basis(value, source["orders"], [])
    for receipt in entries(value, "order-one"):
        accept_receipt_fee(value, receipt, "0.01")
    computed = report(value, provider_balances_sar=True, provider_balances_net=True)
    resource = {"kind": "provider", "id": "salla", "currency": "SAR", "name": "salla", "access": {"movements": "all", "balance": True}}
    policy = AccessPolicy({"id": "owner"}, "owner", True, True, 1, (), [])
    journal = ledger_items(value, computed, resource, policy)
    assert sum((Decimal(row["amount"]) for row in journal if row["reason"] == "provider_commission"), Decimal(0)) == Decimal("0.11")
    assert net(journal) == Decimal("11.14")


def test_persisted_order_refresh_appends_actual_platform_deltas_without_transaction_ids():
    from operational_balance_service import refresh
    from operational_balance_store import read
    from test_operational_balance_integration import run
    from test_operational_balance_order_page_payment_flow import order_document, remaining_action, start, T1, T2, T3, T4
    async def scenario(db):
        await start(db, "tamara")
        doc = order_document("tamara_installment", "100.00", "0.00")
        await db.unified_orders.insert_one(doc)
        first = await refresh(db, "owner", clock=T1)
        oid = doc["salla_order_id"]
        original = deepcopy(entries(first, oid)[0])
        raw = doc["raw_by_source"]["salla_direct"]
        raw.update(payment_method="mada", updated_at=T2, total={"amount": "150.00", "currency": "SAR"},
                   payment_methods=[{"payment_method": "mada", "amount": "50.00"}])
        raw["payment_actions"]["remaining_action"] = remaining_action("150.00", "0.00")
        await db.unified_orders.update_one({"order_number": doc["order_number"]}, {"$set": {"raw_by_source.salla_direct": raw}})
        second = await refresh(db, "owner", clock=T2)
        assert entries(second, oid)[0] == original
        assert [(row["provider"], row["amount"]) for row in entries(second, oid)] == [("tamara", "100.00"), ("salla", "50.00")]
        assert entries(await read(db, "owner"), oid) == entries(second, oid)
        raw.update(updated_at=T3, total={"amount": "200.00", "currency": "SAR"},
                   payment_methods=[{"payment_method": "mada", "amount": "25.00"}])
        raw["payment_actions"]["remaining_action"] = remaining_action("175.00", "25.00")
        await db.unified_orders.update_one({"order_number": doc["order_number"]}, {"$set": {"raw_by_source.salla_direct": raw}})
        third = await refresh(db, "owner", clock=T3)
        assert entries(third, oid)[:2] == entries(second, oid)
        assert [(row["provider"], row["amount"]) for row in entries(third, oid)] == [("tamara", "100.00"), ("salla", "50.00"), ("salla", "25.00")]
        assert third["engine"]["obligations"]["provider:" + oid]["confirmed"] == "100.00"
        assert third["engine"]["obligations"]["provider:" + oid + ":salla"]["confirmed"] == "75.00"
        replay = await refresh(db, "owner", clock=T4)
        assert entries(replay, oid) == entries(third, oid)
        assert not replay["movements"]
    run(scenario)
