"""One linked order's native financial evidence; no financial writes or scans.

Posted recognition, refund and shipping journals are verified independently.
Payment fees retain the reviewed statement/file identity. Historical actual
costs use the existing cost authority, never today's catalog or fee settings.
Only the explicit review service may turn these observations into a final
outcome; absence of a refund row alone never establishes finality.
"""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import datetime, timezone
import hashlib
import json
from zoneinfo import ZoneInfo

MAX_ROWS = 32
SOURCE_INDEXES = {
    "mz2_recognition_events": [("user_id", 1), ("proposal.event.order_number", 1)],
    "mz2_customer_refunds": [("user_id", 1), ("order_number", 1)],
    "mz2_customer_refund_payments": [("user_id", 1), ("order_number", 1)],
    "mz2_shipping_accounting_events": [("user_id", 1), ("facts.order_number", 1)],
    "settlement_entries": [("user_id", 1), ("order_number", 1)],
    "accounting_settlements_v2": [("user_id", 1), ("source_file_id", 1)],
    "settlement_files": [("user_id", 1), ("id", 1)],
}
PROJECTIONS = {
    "mz2_recognition_events": {"_id": 1, "user_id": 1, "status": 1,
        "proposal.event": 1, "proposal.tax": 1, "original_key": 1, "txn_group_id": 1},
    "mz2_customer_refunds": {"_id": 1, "id": 1, "user_id": 1, "order_number": 1,
        "original_key": 1, "amount": 1, "recognized": 1, "accounting_version": 1,
        "state": 1, "paid": 1, "remaining": 1, "tax": 1, "due_txn_group_id": 1},
    "mz2_customer_refund_payments": {"_id": 0, "id": 1, "user_id": 1, "order_number": 1,
        "original_key": 1, "case_id": 1, "status": 1, "amount": 1, "txn_group_id": 1,
        "accounting_version": 1, "entitlement_txn_group_id": 1,
        "execution_channel": 1, "provider_refund_id": 1},
    "mz2_shipping_accounting_events": {"_id": 1, "user_id": 1, "kind": 1,
        "status": 1, "facts.order_number": 1, "facts.total_fee": 1,
        "facts.tax_treatment": 1, "txn_group_id": 1},
    "settlement_entries": {"_id": 0, "id": 1, "user_id": 1, "file_id": 1,
        "provider": 1, "order_number": 1, "matched": 1, "event_type": 1,
        "provider_order_id": 1, "source_order_number": 1,
        "actual_gross_amount": 1, "actual_payment_fee": 1, "actual_payment_vat": 1,
        "actual_refund_amount": 1, "actual_partial_refund_amount": 1},
    "accounting_settlements_v2": {"_id": 0, "id": 1, "user_id": 1, "provider": 1,
        "status": 1, "source_file_id": 1, "source_file_hash": 1, "ledger_txn_group_id": 1},
    "settlement_files": {"_id": 0, "id": 1, "user_id": 1, "provider": 1, "file_hash": 1},
}


class EvidenceUnavailable(ValueError):
    """A closed diagnostic code, never a source document or exception text."""


def money(value, *, signed=False, finer=False):
    try:
        if value is None or isinstance(value, bool) or str(value).strip() == "":
            raise ValueError
        amount = Decimal(str(value))
        if not amount.is_finite() or not signed and amount < 0:
            raise ValueError
        if not finer and amount != amount.quantize(Decimal("0.01")):
            raise ValueError
        return amount
    except (InvalidOperation, TypeError, ValueError):
        raise EvidenceUnavailable("financial_amount_unverified") from None


def text_money(value):
    return format(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), ".2f")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
        separators=(",", ":"), default=str).encode()).hexdigest()


def _index_name(info, keys):
    for name, definition in info.items():
        if (list(definition.get("key", []))[:len(keys)] == keys
                and not definition.get("partialFilterExpression")
                and not definition.get("sparse")):
            return name
    return None


async def source_indexes(db, *, install=False):
    """Explicit operator install/verify; GET never installs a source index."""
    result = {}
    for collection, keys in SOURCE_INDEXES.items():
        name = _index_name(await db[collection].index_information(), keys)
        if name is None and install:
            name = await db[collection].create_index(keys, name="wa_financial_outcome_order_v1")
        if name is None:
            raise EvidenceUnavailable("financial_source_indexes_missing")
        result[collection] = name
    return result


async def _rows(db, collection, query, indexes, limit=MAX_ROWS):
    cursor = db[collection].find(query, PROJECTIONS[collection]).hint(indexes[collection])
    cursor = cursor.max_time_ms(1000).limit(limit + 1)
    try:
        rows = await cursor.to_list(length=limit + 1)
    finally:
        await cursor.close()
    if len(rows) > limit:
        raise EvidenceUnavailable("financial_order_evidence_limit")
    return rows


def _instant(value):
    try:
        value = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError
        return value.astimezone(timezone.utc)
    except (ValueError, TypeError):
        raise EvidenceUnavailable("financial_event_time_unverified") from None


async def _journal(db, owner, group_id, expected, *, now):
    from accounting_ledger_v2 import (
        has_bounded_journal_reversal_v2, read_bounded_verified_journal_v2,
    )
    if not isinstance(group_id, str) or not group_id or len(group_id) > 200:
        raise EvidenceUnavailable("financial_journal_unverified")
    try:
        journal = await read_bounded_verified_journal_v2(db, user_id=owner, txn_group_id=group_id)
        group = journal["group"]
        if _instant(group.get("effective_at")) > now:
            raise EvidenceUnavailable("financial_event_time_conflict")
        reversal = await has_bounded_journal_reversal_v2(db, user_id=owner, txn_group_id=group_id)
        if group.get("reversal_of_txn_group_id") or reversal:
            raise EvidenceUnavailable("financial_journal_reversed")
        metadata = group.get("metadata") or {}
        if any(metadata.get(key) != value for key, value in expected.items()):
            raise EvidenceUnavailable("financial_journal_source_conflict")
        return journal
    except EvidenceUnavailable:
        raise
    except Exception:
        raise EvidenceUnavailable("financial_journal_unverified") from None


def _tax(value):
    if not isinstance(value, dict):
        raise EvidenceUnavailable("sales_tax_evidence_missing")
    gross, net, tax = (money(value.get(key)) for key in ("gross", "net", "tax"))
    if net + tax != gross:
        raise EvidenceUnavailable("sales_tax_evidence_conflict")
    return gross, net, tax


def _emkan_recognition_identity(event, journal):
    """Bind the provider UUID using only the already verified native journal.

    The mutable proposal must agree with that identity but cannot supply it.
    Missing/legacy identities remain unusable for an Emkan statement remap.
    """
    group = journal["group"]
    metadata = group.get("metadata") or {}
    provider_id = metadata.get("provider_id")
    if (event.get("kind") != "sale" or metadata.get("provider") != "emkan"
            or type(provider_id) is not str or not 1 <= len(provider_id) <= 200
            or provider_id.strip() != provider_id
            or provider_id.startswith(("synthetic:", "aggregate:", "payout-fee:"))
            or event.get("provider") != "emkan"
            or event.get("provider_payment_id") != provider_id
            or event.get("canonical_event_id") != provider_id
            or event.get("order_number") != metadata.get("order_reference_id")):
        return None
    return {"provider": "emkan", "provider_id": provider_id,
        "order_number": metadata["order_reference_id"], "journal": group["txn_group_id"]}


async def _recognition(db, owner, number, indexes, *, created_at, now):
    rows = await _rows(db, "mz2_recognition_events",
        {"user_id": owner, "proposal.event.order_number": number}, indexes)
    sales, refunds, groups = [], [], set()
    for row in rows:
        event = (row.get("proposal") or {}).get("event") or {}
        tax = (row.get("proposal") or {}).get("tax")
        if (row.get("user_id") != owner or row.get("status") != "posted"
                or event.get("currency") != "SAR" or event.get("order_number") != number
                or event.get("kind") not in {"sale", "refund"}):
            raise EvidenceUnavailable("sales_recognition_pending")
        values = _tax(tax)
        if values[0] != money(event.get("amount")) or values[0] <= 0:
            raise EvidenceUnavailable("sales_recognition_conflict")
        group = row.get("txn_group_id")
        if group in groups:
            raise EvidenceUnavailable("duplicate_financial_evidence")
        groups.add(group)
        journal = await _journal(db, owner, group, {"recognition_event_key": row.get("_id"),
            "order_reference_id": number, "sales_tax": tax,
            "original_recognition_key": row.get("original_key")}, now=now)
        posted = _instant(journal["group"].get("effective_at"))
        created = _instant(created_at)
        # Posting dates can be day-resolution Salla export evidence. Do not
        # invent intraday precision: reject an earlier Riyadh accounting day.
        if posted.astimezone(ZoneInfo("Asia/Riyadh")).date() < created.astimezone(ZoneInfo("Asia/Riyadh")).date():
            raise EvidenceUnavailable("financial_event_precedes_order")
        native_source = (journal["group"].get("metadata") or {}).get("recognition_source") or {}
        # Provider-native capture/delivery instants do carry exact precision.
        # Their sealed source is stronger than a day-only posting date.
        if "captured_at" in native_source or "delivered_at" in native_source:
            for field in ("captured_at", "delivered_at"):
                if not created <= _instant(native_source.get(field)) <= now:
                    raise EvidenceUnavailable("financial_event_precedes_order")
        row = {**row, "journal_effective_at": posted.isoformat()}
        identity = _emkan_recognition_identity(event, journal)
        if identity is not None:
            row["verified_provider_identity"] = identity
        (sales if event["kind"] == "sale" else refunds).append((row, values))
    if len(sales) != 1:
        raise EvidenceUnavailable("unique_posted_sale_required")
    sale, amounts = sales[0]
    if sale.get("original_key") is not None:
        raise EvidenceUnavailable("sales_recognition_conflict")
    used = set()
    for row, _ in refunds:
        event = row["proposal"]["event"]
        identity = (event.get("provider"), event.get("canonical_event_id"))
        if row.get("original_key") != sale["_id"] or not all(identity) or identity in used:
            raise EvidenceUnavailable("refund_identity_conflict")
        used.add(identity)
    return sale, amounts, refunds, used, [row for row, _ in sales + refunds]


async def _refunds(db, owner, number, indexes, sale, legacy, used, *, now):
    cases = await _rows(db, "mz2_customer_refunds", {"user_id": owner, "order_number": number}, indexes)
    payments = await _rows(db, "mz2_customer_refund_payments", {"user_id": owner, "order_number": number}, indexes)
    gross = sum((amounts[0] for _, amounts in legacy), Decimal(0))
    net = sum((amounts[1] for _, amounts in legacy), Decimal(0))
    known_cases = set()
    for case in cases:
        cid = case.get("id")
        if (not cid or cid in known_cases or case.get("original_key") != sale["_id"]
                or case.get("accounting_version") != 2 or case.get("recognized") is not True
                or case.get("state") != "paid" or money(case.get("remaining")) != 0):
            raise EvidenceUnavailable("refund_reconciliation_pending")
        known_cases.add(cid)
        values = _tax(case.get("tax"))
        if values[0] != money(case.get("amount")) or values[0] != money(case.get("paid")):
            raise EvidenceUnavailable("refund_reconciliation_pending")
        await _journal(db, owner, case.get("due_txn_group_id"), {"refund_case_id": cid,
            "original_recognition_key": sale["_id"], "sales_tax": case["tax"]}, now=now)
        case_paid = Decimal(0)
        for payment in [row for row in payments if row.get("case_id") == cid]:
            if (payment.get("status") != "posted" or payment.get("accounting_version") != 2
                    or payment.get("entitlement_txn_group_id") != case.get("due_txn_group_id")):
                raise EvidenceUnavailable("refund_payment_pending")
            channel, identity = payment.get("execution_channel"), payment.get("provider_refund_id")
            if channel != "bank":
                if not channel or not identity or (channel, identity) in used:
                    raise EvidenceUnavailable("refund_identity_conflict")
                used.add((channel, identity))
            journal = await _journal(db, owner, payment.get("txn_group_id"),
                {"refund_case_id": cid, "refund_payment_id": payment.get("id"),
                 "entitlement_txn_group_id": case["due_txn_group_id"]}, now=now)
            posted = sum((money(leg["amount"]) for leg in journal["entries"]
                if leg.get("entity_type") == "liability" and leg.get("entity_id") == cid
                and leg.get("side") == "debit"), Decimal(0))
            if posted != money(payment.get("amount")):
                raise EvidenceUnavailable("refund_payment_conflict")
            case_paid += posted
        if case_paid != values[0]:
            raise EvidenceUnavailable("refund_payment_pending")
        gross += values[0]
        net += values[1]
    if any(row.get("case_id") not in known_cases for row in payments):
        raise EvidenceUnavailable("refund_identity_conflict")
    return gross, net, cases, payments


async def _fees(db, owner, number, indexes, principal, refunded, *, now, recognition_identity):
    rows = await _rows(db, "settlement_entries", {"user_id": owner, "order_number": number}, indexes)
    if not rows:
        raise EvidenceUnavailable("posted_payment_fees_missing")
    files, proof, groups, ids = {}, [], set(), set()
    fees = sale_gross = refund_gross = Decimal(0)
    for row in rows:
        rid, fid = row.get("id"), row.get("file_id")
        if (not rid or rid in ids or not fid or row.get("matched") is not True
                or row.get("event_type") not in {"sale", "refund"}):
            raise EvidenceUnavailable("payment_fee_evidence_conflict")
        ids.add(rid)
        if fid not in files:
            drafts = await _rows(db, "accounting_settlements_v2", {"user_id": owner, "source_file_id": fid}, indexes, 2)
            sources = await _rows(db, "settlement_files", {"user_id": owner, "id": fid}, indexes, 1)
            if len(drafts) != 1 or len(sources) != 1 or drafts[0].get("status") != "posted":
                raise EvidenceUnavailable("payment_settlement_not_posted")
            draft, source = drafts[0], sources[0]
            file_hash = source.get("file_hash")
            if (not isinstance(file_hash, str) or len(file_hash) != 64
                    or draft.get("source_file_hash") != file_hash
                    or draft.get("provider") != source.get("provider")
                    or draft.get("ledger_txn_group_id") in groups):
                raise EvidenceUnavailable("payment_settlement_source_conflict")
            groups.add(draft.get("ledger_txn_group_id"))
            journal = await _journal(db, owner, draft.get("ledger_txn_group_id"),
                {"settlement_draft_id": draft.get("id"), "source_file_id": fid,
                 "source_file_hash": file_hash, "provider": draft["provider"]}, now=now)
            metadata = journal["group"]["metadata"]
            # Shared statement costs have no per-order allocation. An explicit
            # posted zero is usable; a missing or nonzero amount is not zero.
            for field in ("settlement_fee", "settlement_fee_vat", "wallet_purchases", "other_deductions"):
                if money((metadata.get("amounts") or {}).get(field)) != 0:
                    raise EvidenceUnavailable("unallocated_provider_costs")
            files[fid] = (source, metadata)
            proof.append({"file_id": fid, "file_hash": file_hash, "journal": draft["ledger_txn_group_id"]})
        source, metadata = files[fid]
        if source.get("provider") != row.get("provider"):
            raise EvidenceUnavailable("payment_settlement_source_conflict")
        fee = money(row.get("actual_payment_fee"), signed=True)
        vat = money(row.get("actual_payment_vat"), signed=True)
        if fee < 0 or vat < 0:
            credits = metadata.get("fee_credit_evidence") or []
            if not any(item.get("id") == rid
                       and money(item.get("actual_payment_fee"), signed=True) == fee
                       and money(item.get("actual_payment_vat"), signed=True) == vat for item in credits):
                raise EvidenceUnavailable("payment_fee_credit_unverified")
        fees += fee + vat
        sale_gross += money(row.get("actual_gross_amount")) if row["event_type"] == "sale" else Decimal(0)
        refund_gross += money(row.get("actual_refund_amount")) + money(row.get("actual_partial_refund_amount"))
    if sale_gross != principal or refund_gross != refunded:
        raise EvidenceUnavailable("payment_settlement_order_reconciliation")
    from .whatsapp_financial_outcome_statement import verify_statement_order_rows
    for fid, (source, metadata) in files.items():
        proof.append(await verify_statement_order_rows(db, owner=owner, number=number, file_id=fid,
            file_hash=source["file_hash"], provider=source["provider"],
            rows=[row for row in rows if row["file_id"] == fid], metadata=metadata,
            recognition_identity=recognition_identity))
    return fees, {"rows": rows, "files": proof}


async def _shipping(db, owner, number, indexes, *, now):
    rows = await _rows(db, "mz2_shipping_accounting_events",
        {"user_id": owner, "facts.order_number": number}, indexes)
    fees = [row for row in rows if row.get("kind") == "courier_fee"]
    if len(fees) != 1:
        raise EvidenceUnavailable("posted_shipping_cost_missing")
    row = fees[0]
    facts = row.get("facts") or {}
    if row.get("status") != "posted" or facts.get("tax_treatment") != "gross_expense_no_input_vat":
        raise EvidenceUnavailable("posted_shipping_cost_missing")
    journal = await _journal(db, owner, row.get("txn_group_id"),
        {"shipping_event_id": row.get("_id"), "shipping_event_kind": "courier_fee",
         "order_reference_id": number, "tax_treatment": "gross_expense_no_input_vat"}, now=now)
    amount = sum((money(leg["amount"]) * (1 if leg.get("side") == "debit" else -1)
        for leg in journal["entries"] if leg.get("entity_type") == "expense"
        and leg.get("entity_id") == "shipping"), Decimal(0))
    if amount != money(facts.get("total_fee")):
        raise EvidenceUnavailable("shipping_journal_source_conflict")
    return amount, rows


async def _products(db, owner, number, order):
    from order_cost_authority import (item_dict, line_fingerprint, load_order_cost_authority,
                                      resolve_order_line_cost)
    items = [item_dict(item) for item in order.items]
    authority = await load_order_cost_authority(db, owner,
        [{"order_number": number, "products": items}], bounded_single_order=True,
        current_profitability_estimate=False)
    values, proof = [], []
    for item in items:
        cost = resolve_order_line_cost(item, order_number=number, catalog_cost={}, authority=authority)
        if (cost.get("historical_cost_verified") is not True or cost.get("cost_stage") != "actual"
                or cost.get("mezan_cost_complete") is not True or cost.get("uses_salla_fallback")
                or cost.get("calculation_cost_available") is not True):
            raise EvidenceUnavailable("actual_product_costs_missing")
        values.append(money(cost.get("line_total"), finer=True))
        proof.append({"line": line_fingerprint(item), "cost": cost})
    if not values:
        raise EvidenceUnavailable("actual_product_costs_missing")
    return sum(values, Decimal(0)), proof


async def collect_financial_evidence(db, *, owner, number, order, now):
    """Return known components and closed pending codes for one canonical order."""
    indexes = await source_indexes(db)
    result = {"gross_sales_sar": None, "refunded_gross_sar": None, "net_revenue_sar": None,
        "product_cost_sar": None, "shipping_cost_sar": None, "payment_fees_sar": None,
        "candidate_contribution_sar": None, "financial_state": "unknown", "reasons": [], "proof": {}}
    principal = refunded = None
    try:
        sale, amounts, legacy, used, rows = await _recognition(db, owner, number, indexes,
            created_at=order.created_at, now=now)
        principal = amounts[0]
        result["gross_sales_sar"] = text_money(principal)
        result["proof"]["recognition"] = rows
        refunded, refunded_net, cases, payments = await _refunds(db, owner, number, indexes, sale, legacy, used, now=now)
        if refunded > principal or refunded_net > amounts[1]:
            raise EvidenceUnavailable("refund_exceeds_sale")
        result.update(refunded_gross_sar=text_money(refunded),
            net_revenue_sar=text_money(amounts[1] - refunded_net),
            financial_state="fully_refunded" if refunded == principal else "paid_retained")
        result["proof"]["refunds"] = {"cases": cases, "payments": payments}
        if refunded > 0:
            result["reasons"].append("refund_inventory_recovery_unverified")
    except EvidenceUnavailable as exc:
        result["reasons"].append(str(exc))
    for field, reader in (("product_cost_sar", lambda: _products(db, owner, number, order)),
                          ("shipping_cost_sar", lambda: _shipping(db, owner, number, indexes, now=now))):
        try:
            amount, proof = await reader()
            result[field], result["proof"][field] = text_money(amount), proof
        except Exception as exc:
            result["reasons"].append(str(exc) if isinstance(exc, EvidenceUnavailable) else field + "_unverified")
    if principal is not None and refunded is not None:
        try:
            amount, proof = await _fees(db, owner, number, indexes, principal, refunded, now=now,
                recognition_identity=sale.get("verified_provider_identity"))
            result["payment_fees_sar"], result["proof"]["fees"] = text_money(amount), proof
        except EvidenceUnavailable as exc:
            result["reasons"].append(str(exc))
    else:
        result["reasons"].append("payment_settlement_order_reconciliation")
    fields = ("net_revenue_sar", "product_cost_sar", "shipping_cost_sar", "payment_fees_sar")
    if not result["reasons"] and all(result[field] is not None for field in fields):
        net, products, shipping, fees = (money(result[field], signed=True) for field in fields)
        result["candidate_contribution_sar"] = text_money(net - products - shipping - fees)
    return result
